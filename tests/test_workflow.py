import json
import time
from dataclasses import replace
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, insert, update, func
from backend.config import Settings
from backend.db import (
    Database,
    tickets,
    events,
    outbox,
    knowledge,
    completions,
    activity,
    users,
    hash_password,
)
from backend.contracts import (
    CreateTicket,
    Supplement,
    Mutation,
    Adopt,
    Resolve,
    ReviewKnowledge,
    Problem,
)
from backend.tickets.service import TicketService
from backend.knowledge.service import KnowledgeService
from backend.infra.queueing import SQLiteQueue
from backend.analysis.runtime import Runtime
from backend.agents.workflow import DemoChat
from backend.infra.retrieval import KnowledgeSearch
from backend.infra.providers import Provider
from backend.main import create_app


class Clock:
    def __init__(self):
        self.value = time.time()

    def __call__(self):
        return self.value

    def advance(self, n):
        self.value += n


@pytest.fixture
def rig(tmp_path, monkeypatch):
    # Any accidental vendor HTTP fails the test before opening a connection.
    def forbidden(*args, **kwargs):
        raise AssertionError("Supplier HTTP is prohibited in offline tests")

    monkeypatch.setattr("httpx.post", forbidden)
    settings = Settings(
        database_url="sqlite:///" + str(tmp_path / "test.sqlite"),
        jwt_secret="test-only-32-character-secret-harness",
    )
    db = Database(settings.database_url)
    db.init(settings)
    service = TicketService(db, settings)
    queue = SQLiteQueue(db)
    clock = Clock()
    runtime = Runtime(db, settings, queue, clock=clock)
    return db, settings, service, queue, clock, runtime


def create(service, **kwargs):
    values = dict(
        title="学习机拍照搜题闪退",
        description="拍照搜题应用经常闪退，重启后再次进入还是一样。",
        deviceModel="hm-pad",
        softwareVersion="1.0",
        requestId="create-1",
    )
    values.update(kwargs)
    return service.create(1, CreateTicket(**values))


def one(db, table, identifier):
    with db.engine.connect() as conn:
        return dict(
            conn.execute(select(table).where(table.c.id == identifier)).mappings().one()
        )


def adopt(service, detail):
    t = detail["ticket"]
    a = detail["analysis"]
    return service.adopt(
        t["id"],
        1,
        Adopt(
            expectedVersion=t["version"],
            analysisId=a["id"],
            planVersion=a["planVersion"],
            requestId="adopt-1",
        ),
    )


def test_full_human_confirmed_lifecycle_and_approval(rig):
    db, settings, service, queue, clock, runtime = rig
    first = create(service)
    identifier = first["ticket"]["id"]
    assert first["analysis"]["status"] == "QUEUED"
    assert runtime.tick()
    detail = service.detail(identifier, 1)
    a = detail["analysis"]
    assert a["status"] == "COMPLETED" and a["terminal"] and a["plan"] and a["evidence"]
    assert [r["status"] for r in a["agents"]] == ["COMPLETED", "COMPLETED"]
    assert a["budget"]["modelCalls"] == 4 and a["budget"]["toolCalls"] == 3
    assert (
        detail["ticket"]["status"] == "OPEN"
        and detail["ticket"]["assignedTeam"] is None
    )
    assigned = adopt(service, detail)
    assert assigned["ticket"]["status"] == "ASSIGNED"
    assert assigned["ticket"]["assignedTeam"] == "应用支持组"
    closed = service.resolve(
        identifier,
        1,
        Resolve(
            expectedVersion=assigned["ticket"]["version"],
            requestId="resolve-1",
            resolution="应用支持确认复现条件，清理非必要缓存后恢复，用户确认正常。",
        ),
    )
    item = closed["knowledge"][0]
    assert item["status"] == "PENDING"
    search = KnowledgeSearch(db, settings)
    assert item["id"] not in [r["id"] for r in search.search(item["content"], owner=1)]
    approved = KnowledgeService(db, settings).review(
        item["id"], 1, ReviewKnowledge(decision="APPROVE", requestId="review-1")
    )
    assert approved["status"] == "APPROVED"
    assert item["id"] in [r["id"] for r in search.search(item["content"], owner=1)]


@pytest.mark.parametrize(
    "text,team",
    [
        ("WiFi无法联网，视频课程一直卡顿。", "网络支持组"),
        ("登录总是提示账号或密码错误，无法进入课程。", "账号支持组"),
        ("学习机开机以后一直黑屏，无法操作。", "硬件支持组"),
    ],
)
def test_demo_categories_do_not_false_reject_negative_safety_text(rig, text, team):
    db, settings, service, queue, clock, runtime = rig
    d = create(service, description=text)
    runtime.tick()
    d = service.detail(d["ticket"]["id"], 1)
    assert d["analysis"]["status"] == "COMPLETED", d["analysis"]
    assert adopt(service, d)["ticket"]["assignedTeam"] == team


def test_missing_info_skips_diagnosis_and_supplement_restarts(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service, deviceModel="", description="有问题")
    runtime.tick()
    d = service.detail(d["ticket"]["id"], 1)
    assert (
        d["analysis"]["status"] == "NEEDS_INFO"
        and d["analysis"]["budget"]["modelCalls"] == 1
    )
    assert d["analysis"]["agents"][1]["status"] == "SKIPPED"
    new = service.supplement(
        d["ticket"]["id"],
        1,
        Supplement(
            expectedVersion=1,
            requestId="supp-1",
            content="拍照搜题时闪退，多次重启仍然这样。",
            deviceModel="hm-pad",
        ),
    )
    runtime.tick()
    assert service.detail(new["ticket"]["id"], 1)["analysis"]["status"] == "COMPLETED"


def test_duplicate_delivery_has_one_durable_completion_and_no_extra_model(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    eid = d["analysis"]["id"]
    row = one(db, outbox, eid)
    queue.send(
        row["payload"]
    )  # Simulate broker success followed by dispatcher crash before mark-published.
    runtime.dispatch_once()
    assert runtime.process_once()
    assert runtime.process_once()
    with db.engine.connect() as conn:
        assert (
            conn.execute(
                select(func.count())
                .select_from(completions)
                .where(completions.c.event_id == eid)
            ).scalar_one()
            == 1
        )
        assert (
            conn.execute(
                select(func.count())
                .select_from(activity)
                .where(activity.c.action == "ANALYSIS_COMPLETED")
            ).scalar_one()
            == 1
        )
    assert one(db, events, eid)["model_calls"] == 4


def test_out_of_order_old_event_is_stale(rig):
    db, settings, service, queue, clock, runtime = rig
    old = create(service)
    new = service.supplement(
        old["ticket"]["id"],
        1,
        Supplement(
            expectedVersion=1,
            requestId="supp",
            content="补充：系统版本1.0，拍照后直接退出。",
        ),
    )
    runtime.tick()
    runtime.tick()
    assert one(db, events, old["analysis"]["id"])["status"] == "STALE"
    latest = service.detail(new["ticket"]["id"], 1)
    assert (
        latest["analysis"]["id"] == new["analysis"]["id"]
        and latest["analysis"]["status"] == "COMPLETED"
    )


def test_late_model_result_cannot_overwrite_new_version(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    demo = DemoChat()
    changed = []

    def chat(role, messages, tools):
        response = demo(role, messages, tools)
        if not changed:
            changed.append(True)
            service.supplement(
                d["ticket"]["id"],
                1,
                Supplement(
                    expectedVersion=1,
                    requestId="new-info",
                    content="追加：今天再次发生拍照闪退。",
                ),
            )
        return response

    runtime.chat = chat
    runtime.tick()
    assert one(db, events, d["analysis"]["id"])["status"] == "STALE"
    assert one(db, events, d["analysis"]["id"])["raw_outputs"]
    runtime.tick()
    latest = service.detail(d["ticket"]["id"], 1)
    assert (
        latest["ticket"]["version"] == 2 and latest["analysis"]["status"] == "COMPLETED"
    )


def test_deadline_blocks_late_save_and_preserves_response(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    demo = DemoChat()

    def chat(role, messages, tools):
        response = demo(role, messages, tools)
        clock.advance(121)
        return response

    runtime.chat = chat
    runtime.tick()
    a = service.detail(d["ticket"]["id"], 1)["analysis"]
    assert (
        a["status"] == "FAILED"
        and a["error"]["code"] == "DeadlineExceeded"
        and a["plan"] is None
    )
    assert (
        a["rawOutputs"]
        and a["budget"]["modelCalls"] == 1
        and a["agents"][1]["status"] == "SKIPPED"
    )


def test_global_tool_budget_is_shared_and_bounded(rig):
    db, settings, service, queue, clock, runtime = rig
    settings.max_tool_calls = 1
    d = create(service)
    runtime.tick()
    a = service.detail(d["ticket"]["id"], 1)["analysis"]
    assert (
        a["status"] == "FAILED"
        and a["error"]["code"] == "BudgetExceeded"
        and a["budget"]["toolCalls"] == 1
    )


def test_retryable_tool_failure_accumulates_budget_then_recovers(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    original = runtime.search.search
    calls = []

    def flaky(query, **kwargs):
        calls.append(query)
        if len(calls) == 1:
            raise Problem("SearchTimeout", "经验检索暂时超时。", 503, True)
        return original(query, **kwargs)

    runtime.search.search = flaky
    runtime.tick()
    a = service.detail(d["ticket"]["id"], 1)["analysis"]
    assert a["status"] == "QUEUED" and not a["terminal"] and a["attempts"] == 1
    clock.advance(3)
    runtime.tick()
    a = service.detail(d["ticket"]["id"], 1)["analysis"]
    assert (
        a["status"] == "COMPLETED"
        and a["attempts"] == 2
        and a["budget"]["modelCalls"] == 6
    )


def test_exhaustion_goes_to_sql_dead_letter_then_manual_new_event(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    original = runtime.search.search

    def broken(query, **kwargs):
        raise Problem("SearchTimeout", "经验检索暂时超时。", 503, True)

    runtime.search.search = broken
    for _ in range(3):
        runtime.tick()
        clock.advance(10)
    old = service.detail(d["ticket"]["id"], 1)
    assert old["analysis"]["status"] == "DLQ" and old["analysis"]["attempts"] == 3
    assert one(db, events, old["analysis"]["id"])["model_calls"] == 6
    recovered = service.retry(
        d["ticket"]["id"], 1, Mutation(expectedVersion=1, requestId="retry-1")
    )
    assert recovered["analysis"]["id"] != old["analysis"]["id"]
    runtime.search.search = original
    runtime.tick()
    assert service.detail(d["ticket"]["id"], 1)["analysis"]["status"] == "COMPLETED"
    assert one(db, events, old["analysis"]["id"])["status"] == "DLQ"


def test_queue_unavailable_does_not_lose_outbox_or_fake_fallback(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)

    def broken(payload):
        raise Problem("QueueUnavailable", "Kafka不可用。", 503, True)

    queue.send = broken
    for _ in range(3):
        runtime.dispatch_once()
        clock.advance(10)
    a = service.detail(d["ticket"]["id"], 1)["analysis"]
    assert a["status"] == "DLQ" and a["budget"]["modelCalls"] == 0
    assert one(db, outbox, a["id"])["status"] == "FAILED"


def test_independent_context_and_no_write_tool(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    demo = DemoChat()
    seen = []

    def chat(role, messages, tools):
        seen.append((role, messages, tools))
        return demo(role, messages, tools)

    runtime.chat = chat
    runtime.tick()
    extractor = seen[0]
    diag = next(item for item in seen if item[0] == "diagnostician")
    assert (
        extractor[2] == []
        and len(diag[1]) == 2
        and diag[1][0]["content"] != extractor[1][0]["content"]
    )
    assert {t["function"]["name"] for t in diag[2]} == {
        "get_ticket",
        "search_knowledge",
        "load_skill",
        "finish_diagnosis",
    }
    assert "tool_calls" not in diag[1][1]


@pytest.mark.parametrize(
    "flaw,code",
    [
        ("citation", "FabricatedCitation"),
        ("skill", "UnloadedSkill"),
        ("claim", "UnsafeClaim"),
    ],
)
def test_reject_fabricated_citation_unloaded_skill_and_fake_execution(rig, flaw, code):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    demo = DemoChat()

    def chat(role, messages, tools):
        result = demo(role, messages, tools)
        for call in result.get("tool_calls", []):
            if call["function"]["name"] == "finish_diagnosis":
                args = json.loads(call["function"]["arguments"])
                if flaw == "citation":
                    args["evidenceIds"] = [99999]
                if flaw == "skill":
                    args["skillVersion"] = 999
                if flaw == "claim":
                    args["steps"] = ["不要提供密码，然后请拆机检查。"]
                call["function"]["arguments"] = json.dumps(args, ensure_ascii=False)
        return result

    runtime.chat = chat
    runtime.tick()
    a = service.detail(d["ticket"]["id"], 1)["analysis"]
    assert a["status"] == "FAILED" and a["error"]["code"] == code and not a["plan"]


def test_live_disabled_never_calls_vendor_or_demo_fallback(rig):
    db, settings, service, queue, clock, runtime = rig
    settings.model_mode = "live"
    d = create(service)
    runtime.tick()
    a = service.detail(d["ticket"]["id"], 1)["analysis"]
    assert (
        a["modelMode"] == "live"
        and a["status"] == "FAILED"
        and a["error"]["code"] == "ProviderRequestsDisabled"
    )
    assert a["budget"]["modelCalls"] == 0


def test_api_auth_idempotency_version_and_human_actions(rig):
    db, settings, service, queue, clock, runtime = rig
    client = TestClient(create_app(settings, db))
    assert client.get("/api/tickets").status_code == 401
    auth = client.post(
        "/api/auth/login", json={"username": "user", "password": "demo-password"}
    ).json()
    headers = {"Authorization": "Bearer " + auth["token"]}
    payload = {
        "title": "学习机拍照搜题闪退",
        "description": "拍照搜题应用闪退，多次重启还是失败。",
        "deviceModel": "hm-pad",
        "requestId": "api-create",
    }
    first = client.post("/api/tickets", json=payload, headers=headers)
    assert first.status_code == 202
    repeated = client.post("/api/tickets", json=payload, headers=headers)
    assert repeated.json() == first.json()
    assert (
        client.post(
            "/api/tickets",
            json={**payload, "description": "更改后的另一段问题说明。"},
            headers=headers,
        ).status_code
        == 409
    )
    identifier = first.json()["ticket"]["id"]
    runtime.tick()
    body = {
        "expectedVersion": 1,
        "requestId": "bad-adopt",
        "analysisId": "wrong",
        "planVersion": 1,
    }
    assert (
        client.post(
            f"/api/tickets/{identifier}/adopt", json=body, headers=headers
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/tickets/{identifier}/resolve",
            json={
                "expectedVersion": 1,
                "requestId": "close",
                "resolution": "还没有派单就关闭。",
            },
            headers=headers,
        ).status_code
        == 409
    )
    with db.engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=2, username="other", password_hash=hash_password("other-password")
            )
        )
    other = client.post(
        "/api/auth/login", json={"username": "other", "password": "other-password"}
    ).json()
    assert (
        client.get(
            f"/api/tickets/{identifier}",
            headers={"Authorization": "Bearer " + other["token"]},
        ).status_code
        == 404
    )
    assert (
        client.post("/api/tickets", json={"title": "x"}, headers=headers).status_code
        == 422
    )
