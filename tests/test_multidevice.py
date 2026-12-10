from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from backend.agents.devices import CATALOG
from backend.analysis.runtime import Runtime
from backend.config import Settings
from backend.db import Database, events, provider_calls
from backend.infra.queueing import build_queue
from backend.main import create_app


@pytest.fixture
def system(tmp_path):
    settings = Settings(database_url="sqlite:///" + (tmp_path/"tickets.db").as_posix(),
                        workflow_variant="three",
                        jwt_secret="test-only-no-deployment-secret-lab")
    db = Database(settings.database_url)
    app = create_app(settings, db)
    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"username": settings.username, "password": settings.password})
        assert login.status_code == 200
        client.headers["Authorization"] = "Bearer " + login.json()["token"]
        queue = build_queue(db, settings)
        try:
            yield client, db, settings, Runtime(db, settings, queue)
        finally:
            queue.close()
            db.engine.dispose()


def new_printer(client, **patch):
    body = {"title": "无线打印机不在线", "description": "无线网络安装失败，WLAN 报告显示 TS-02。",
            "deviceFamily": "printer", "deviceModel": "Brother HL-L2460DWXL",
            "connectionType": "wifi", "errorCode": "TS-02", "requestId": "printer-1"}
    body.update(patch)
    response = client.post("/api/tickets", json=body)
    assert response.status_code == 202, response.text
    return response.json()["ticket"]["id"]


def test_printer_api_from_missing_info_to_assignment(system):
    client, _, _, worker = system
    assert "printer" in {row["id"] for row in client.get("/api/device-profiles").json()}
    tid = new_printer(client, connectionType="")
    worker.tick()
    first = client.get(f"/api/tickets/{tid}").json()["analysis"]
    assert first["status"] == "NEEDS_INFO"
    assert first["extraction"]["missingFields"] == ["connectionType"]
    assert first["budget"]["modelCalls"] == 0
    result = client.post(f"/api/tickets/{tid}/supplements", json={
        "requestId": "supp-1", "expectedVersion": 1, "content": "补充连接方式。", "connectionType": "wifi",
    })
    assert result.status_code == 202, result.text
    worker.tick()
    detail = client.get(f"/api/tickets/{tid}").json()
    analysis = detail["analysis"]
    assert analysis["status"] == "COMPLETED" and analysis["ticketVersion"] == 2
    assert {r["id"] for r in analysis["sourceRefs"]} == {"P1", "P2"}
    assert all(r["url"].startswith("https://support.brother.com/") for r in analysis["sourceRefs"])
    assert [(r["id"], r["status"]) for r in analysis["agents"]] == [
        ("extractor", "COMPLETED"), ("evidence", "COMPLETED"), ("diagnostician", "COMPLETED"),
    ]
    assert analysis["budget"]["modelCalls"] == 3
    adopted = client.post(f"/api/tickets/{tid}/adopt", json={
        "requestId": "adopt-1", "expectedVersion": 2, "analysisId": analysis["id"], "planVersion": 1,
    })
    assert adopted.status_code == 200 and adopted.json()["ticket"]["assignedTeam"] == "打印机网络支持组"


def test_wrong_family_document_rejected_at_adopt(system):
    client, db, _, worker = system
    tid = new_printer(client)
    worker.tick()
    analysis = client.get(f"/api/tickets/{tid}").json()["analysis"]
    with db.engine.begin() as conn:
        saved = conn.execute(select(events.c.result).where(events.c.id == analysis["id"])).scalar_one()
        saved["sourceRefs"] = [CATALOG["L1"].public()]
        conn.execute(update(events).where(events.c.id == analysis["id"]).values(result=saved))
    rejected = client.post(f"/api/tickets/{tid}/adopt", json={
        "requestId": "adopt-fake", "expectedVersion": 1, "analysisId": analysis["id"], "planVersion": 1,
    })
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "InapplicableSource"


def test_unsupported_model_routes_to_manual_without_lookalike_document(system):
    client, _, _, worker = system
    tid = new_printer(client, deviceModel="HL-L2360DW")
    worker.tick()
    analysis = client.get(f"/api/tickets/{tid}").json()["analysis"]
    assert analysis["plan"]["needsHuman"] and not analysis["sourceRefs"]
    assert analysis["budget"]["modelCalls"] == 0


def test_malformed_response_consumes_budget_and_stops_worker(system):
    client, _, _, worker = system
    tid = new_printer(client)
    worker.chat = lambda *args: {"content": "not JSON"}
    worker.tick()
    analysis = client.get(f"/api/tickets/{tid}").json()["analysis"]
    assert analysis["status"] == "FAILED" and analysis["error"]["code"] == "InvalidRoleOutput"
    assert analysis["budget"]["modelCalls"] == 1


def test_three_roles_share_same_cap_and_return_manual_when_short(tmp_path):
    settings = Settings(database_url="sqlite:///" + (tmp_path/"budget.db").as_posix(),
                        workflow_variant="three", max_model_calls=1)
    db = Database(settings.database_url)
    app = create_app(settings, db)
    body = dict(title="无线任务无法执行", description="无线设置报 TS-02", deviceFamily="printer",
                deviceModel="HL-L2460DW", connectionType="wifi", errorCode="TS-02", requestId="small")
    from backend.contracts import CreateTicket
    ticket = app.state.tickets.create(1, CreateTicket(**body))["ticket"]
    queue = build_queue(db, settings)
    try:
        Runtime(db, settings, queue).tick()
        analysis = app.state.tickets.detail(ticket["id"], 1)["analysis"]
        assert analysis["status"] == "COMPLETED" and analysis["plan"]["needsHuman"]
        assert analysis["budget"]["modelCalls"] == 1
    finally:
        queue.close()
        db.engine.dispose()


def test_legacy_db_migration_preserves_existing_ticket(tmp_path):
    settings = Settings(database_url="sqlite:///" + (tmp_path/"old.db").as_posix())
    db = Database(settings.database_url)
    legacy = create_app(settings, db)
    from backend.contracts import CreateTicket
    tid = legacy.state.tickets.create(1, CreateTicket(title="拍照应用故障", description="闪退后回到软件桌面",
                                                  requestId="old"))["ticket"]["id"]
    with db.engine.begin() as conn:
        for field in ("device_family", "connection_type", "client_platform", "error_code"):
            conn.exec_driver_sql(f"ALTER TABLE ht_ticket DROP COLUMN {field}")
    newer = create_app(replace(settings, workflow_variant="three"), db)
    detail = newer.state.tickets.detail(tid, 1)["ticket"]
    assert detail["deviceFamily"] == "learning" and detail["title"] == "拍照应用故障"
    db.engine.dispose()


def test_local_transport_timeout_is_counted_and_not_replayed(tmp_path, monkeypatch):
    settings = Settings(database_url="sqlite:///" + (tmp_path/"timeout.db").as_posix(),
                        workflow_variant="three", model_mode="local",
                        model_base_url="http://127.0.0.1:9", model_name="fake-test")
    db = Database(settings.database_url)
    app = create_app(settings, db)
    from backend.contracts import CreateTicket
    request = CreateTicket(title="无线任务无法执行", description="无线设置报 TS-02",
                           deviceFamily="printer", deviceModel="HL-L2460DW", connectionType="wifi",
                           errorCode="TS-02", requestId="timeout")
    tid = app.state.tickets.create(1, request)["ticket"]["id"]
    attempts = []

    def time_out(_client, url, **kwargs):
        attempts.append(url)
        raise httpx.ReadTimeout("simulated loopback inference timeout")

    monkeypatch.setattr(httpx.Client, "post", time_out)
    queue = build_queue(db, settings)
    try:
        worker = Runtime(db, settings, queue)
        worker.tick()
        worker.tick()
        analysis = app.state.tickets.detail(tid, 1)["analysis"]
        assert analysis["status"] == "FAILED"
        assert analysis["error"]["code"] == "LocalModelOutcomeUnknown"
        assert analysis["budget"]["modelCalls"] == len(attempts) == 1
        with db.engine.connect() as conn:
            assert conn.execute(select(provider_calls.c.status)).scalars().all() == ["UNKNOWN"]
    finally:
        queue.close()
        db.engine.dispose()


def test_outdated_manual_reference_rejected_at_adopt(system):
    client, db, _, worker = system
    tid = new_printer(client)
    worker.tick()
    analysis = client.get(f"/api/tickets/{tid}").json()["analysis"]
    with db.engine.begin() as conn:
        saved = conn.execute(select(events.c.result).where(events.c.id == analysis["id"])).scalar_one()
        saved["sourceRefs"][0]["release"] = "previous"
        conn.execute(update(events).where(events.c.id == analysis["id"]).values(result=saved))
    response = client.post(f"/api/tickets/{tid}/adopt", json={
        "requestId": "adopt-stale", "expectedVersion": 1, "analysisId": analysis["id"], "planVersion": 1,
    })
    assert response.status_code == 409 and response.json()["error"]["code"] == "InapplicableSource"
