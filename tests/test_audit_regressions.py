import json
import httpx
import pytest
from sqlalchemy import select, insert, update, func, event as sql_event
from backend.db import (
    knowledge,
    events,
    completions,
    outbox,
    skills,
    provider_calls,
    now,
)
from backend.contracts import Problem, Retry, Diagnosis
from backend.analysis.runtime import DurableBudget
from backend.infra.providers import Provider
from backend.infra.retrieval import KnowledgeSearch
from backend.agents.workflow import AgentWorkflow
from test_workflow import rig, create, one, adopt


class Response:
    def raise_for_status(self):
        pass

    def json(self):
        return {"ok": True}


def test_unknown_provider_outcome_is_terminal_and_manual_retry_requires_ack(
    rig, monkeypatch
):
    db, settings, service, queue, clock, runtime = rig
    settings.model_mode = "live"
    settings.provider_requests_allowed = True
    settings.model_key = "fake-not-a-real-secret"
    calls = []

    def timeout(*args, **kwargs):
        calls.append(True)
        raise httpx.ReadTimeout("injected, no network")

    monkeypatch.setattr("httpx.post", timeout)
    d = create(service)
    runtime.tick()
    a = service.detail(d["ticket"]["id"], 1)["analysis"]
    assert (
        a["status"] == "FAILED"
        and a["error"]["code"] == "ProviderOutcomeUnknown"
        and not a["error"]["retryable"]
    )
    assert a["attempts"] == 1 and a["budget"]["modelCalls"] == 1 and len(calls) == 1
    clock.advance(10)
    runtime.tick()
    assert len(calls) == 1
    with db.engine.connect() as conn:
        assert conn.execute(select(provider_calls.c.status)).scalar_one() == "UNKNOWN"
    with pytest.raises(Problem, match="再次计费"):
        service.retry(
            d["ticket"]["id"], 1, Retry(expectedVersion=1, requestId="retry-no-ack")
        )
    retried = service.retry(
        d["ticket"]["id"],
        1,
        Retry(
            expectedVersion=1, requestId="retry-ack", acknowledgeNewProviderRequest=True
        ),
    )
    assert retried["analysis"]["id"] != a["id"] and len(calls) == 1


def test_embedding_and_rerank_reserve_same_durable_model_budget(rig, monkeypatch):
    db, settings, service, queue, clock, runtime = rig
    settings.max_model_calls = 2
    settings.provider_requests_allowed = True
    settings.model_key = "fake-test-key"
    d = create(service)
    token, _ = runtime._claim(d["analysis"]["id"])
    budget = DurableBudget(db, settings, d["analysis"]["id"], token, clock)
    sent = []
    monkeypatch.setattr(
        "httpx.post", lambda *a, **kw: (sent.append(True) or Response())
    )
    provider = Provider(settings)
    provider.post(
        "https://unused.invalid/embedding", {}, budget=budget, service="embedding"
    )
    provider.post("https://unused.invalid/rerank", {}, budget=budget, service="rerank")
    with pytest.raises(Problem, match="预算"):
        provider.post("https://unused.invalid/chat", {}, budget=budget, service="chat")
    assert len(sent) == 2 and one(db, events, d["analysis"]["id"])["model_calls"] == 2
    with db.engine.connect() as conn:
        rows = conn.execute(select(provider_calls)).mappings().all()
        assert {r["service"] for r in rows} == {"embedding", "rerank"} and all(
            r["status"] == "RETURNED" for r in rows
        )


def test_event_profile_change_blocks_before_provider_or_demo_dispatch(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    settings.model_mode = "live"
    runtime.tick()
    a = service.detail(d["ticket"]["id"], 1)["analysis"]
    assert a["status"] == "FAILED" and a["error"]["code"] == "ConfigurationChanged"
    assert a["budget"]["modelCalls"] == 0 and a["modelMode"] == "demo"


def test_private_knowledge_is_filtered_before_model_and_rechecked_at_finish(rig):
    db, settings, service, queue, clock, runtime = rig
    with db.engine.begin() as conn:
        foreign = conn.execute(
            insert(knowledge).values(
                owner_id=2,
                title="他人的私有经验",
                content="私有处理记录不得进入其他账号上下文",
                status="APPROVED",
                version=1,
                index_status="PENDING",
                created_at=now(),
            )
        ).inserted_primary_key[0]
        own = conn.execute(
            insert(knowledge).values(
                owner_id=1,
                title="本人批准经验",
                content="本人拍照闪退经验",
                status="APPROVED",
                version=1,
                index_status="PENDING",
                created_at=now(),
            )
        ).inserted_primary_key[0]
    search = KnowledgeSearch(db, settings)
    assert foreign not in [
        r["id"] for r in search.search("私有处理记录", owner=1, limit=20)
    ]
    assert own in [r["id"] for r in search.search("本人拍照", owner=1, limit=20)]
    assert own not in [r["id"] for r in search.search("本人拍照", limit=20)]
    d = create(service)
    token, snapshot = runtime._claim(d["analysis"]["id"])
    budget = DurableBudget(db, settings, d["analysis"]["id"], token, clock)
    workflow = AgentWorkflow(db, settings, search, budget)
    plan = Diagnosis(
        summary="建议人工核实",
        steps=["请人工核实。"],
        confidence="LOW",
        needsHuman=True,
        evidenceIds=[foreign],
    )
    with pytest.raises(Problem, match="知识"):
        workflow._finish(
            snapshot,
            {"category": "APP", "summary": "闪退", "missingFields": []},
            plan,
            {
                "ticket": True,
                "searched": True,
                "evidence": {foreign: {"id": foreign, "version": 1}},
                "skill": None,
            },
        )


def test_milvus_owner_filter_and_sql_fallback_both_apply(rig):
    db, settings, service, queue, clock, runtime = rig
    with db.engine.begin() as conn:
        other = conn.execute(
            insert(knowledge).values(
                owner_id=2,
                title="私有",
                content="私有",
                status="APPROVED",
                version=1,
                index_status="PENDING",
                created_at=now(),
            )
        ).inserted_primary_key[0]

    class Index:
        def search(self, **kwargs):
            assert kwargs["filter"] == "owner_id in [0, 1]"
            return [
                [
                    {"id": other, "entity": {"knowledge_id": other, "version": 1}},
                    {"id": 1, "entity": {"knowledge_id": 1, "version": 1}},
                ]
            ]

    settings.retrieval_mode = "milvus"
    rows = KnowledgeSearch(db, settings, milvus=Index()).search("测试", owner=1)
    assert [r["id"] for r in rows] == [1]


def test_revoked_sop_blocks_human_adoption(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    runtime.tick()
    d = service.detail(d["ticket"]["id"], 1)
    assert d["analysis"]["status"] == "COMPLETED"
    with db.engine.begin() as conn:
        conn.execute(
            update(skills)
            .where(skills.c.key == "APP", skills.c.version == 1)
            .values(published=False)
        )
    with pytest.raises(Problem, match="SOP"):
        adopt(service, d)


def test_lost_token_between_read_and_budget_update_cannot_dispatch(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    eid = d["analysis"]["id"]
    token, _ = runtime._claim(eid)
    budget = DurableBudget(db, settings, eid, token, clock)
    fired = []

    def before(conn, cursor, statement, parameters, context, executemany):
        if (
            not fired
            and statement.startswith("UPDATE ht_event")
            and "AND ht_event.model_calls" in statement
        ):
            fired.append(True)
            cursor.execute(
                "UPDATE ht_event SET worker_token=? WHERE id=?", ("replacement", eid)
            )

    sql_event.listen(db.engine, "before_cursor_execute", before)
    try:
        with pytest.raises(Problem, match="预算未成功"):
            budget.charge("model", "extractor")
    finally:
        sql_event.remove(db.engine, "before_cursor_execute", before)
    assert fired and one(db, events, eid)["model_calls"] == 0


def test_lost_failure_token_does_not_complete_or_rearm_outbox(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    eid = d["analysis"]["id"]
    runtime.dispatch_once()
    token, _ = runtime._claim(eid)
    fired = []

    def before(conn, cursor, statement, parameters, context, executemany):
        if (
            not fired
            and statement.startswith("UPDATE ht_event")
            and "next_at" in statement
            and "AND ht_event.lease_until" in statement
        ):
            fired.append(True)
            cursor.execute(
                "UPDATE ht_event SET worker_token=? WHERE id=?", ("new-worker", eid)
            )

    sql_event.listen(db.engine, "before_cursor_execute", before)
    try:
        runtime._failure(eid, token, Problem("Temporary", "临时故障", 503, True))
    finally:
        sql_event.remove(db.engine, "before_cursor_execute", before)
    assert fired and one(db, events, eid)["worker_token"] == "new-worker"
    assert one(db, outbox, eid)["status"] == "PUBLISHED"
    with db.engine.connect() as conn:
        assert (
            conn.execute(select(func.count()).select_from(completions)).scalar_one()
            == 0
        )


def test_stale_dispatcher_failure_cannot_overwrite_new_published_claim(rig):
    db, settings, service, queue, clock, runtime = rig
    settings.max_attempts = 1
    d = create(service)
    eid = d["analysis"]["id"]

    def send(payload):
        with db.engine.begin() as conn:
            conn.execute(
                update(outbox)
                .where(outbox.c.id == eid)
                .values(status="PUBLISHED", claim_token="new-owner")
            )
        raise Problem("QueueUnavailable", "模拟旧publisher晚失败", 503, True)

    queue.send = send
    runtime.dispatch_once()
    assert (
        one(db, outbox, eid)["status"] == "PUBLISHED"
        and one(db, events, eid)["status"] == "QUEUED"
    )
    with db.engine.connect() as conn:
        assert (
            conn.execute(select(func.count()).select_from(completions)).scalar_one()
            == 0
        )


def test_live_bulk_index_is_explicitly_disabled_without_own_budget(rig):
    db, settings, service, queue, clock, runtime = rig
    settings.retrieval_mode = "milvus"
    settings.embedding_mode = "live"
    with pytest.raises(Problem, match="批量索引"):
        KnowledgeSearch(db, settings).sync_pending()


def test_loaded_sop_cannot_be_hidden_by_omitting_final_reference(rig):
    from backend.agents.workflow import DemoChat

    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    demo = DemoChat()

    def chat(role, messages, tools):
        result = demo(role, messages, tools)
        for item in result.get("tool_calls", []):
            if item["function"]["name"] == "finish_diagnosis":
                args = json.loads(item["function"]["arguments"])
                args["skillKey"] = None
                args["skillVersion"] = None
                item["function"]["arguments"] = json.dumps(args)
        return result

    runtime.chat = chat
    runtime.tick()
    a = service.detail(d["ticket"]["id"], 1)["analysis"]
    assert a["status"] == "FAILED" and a["error"]["code"] == "UnloadedSkill"


def test_private_evidence_cannot_be_committed_or_adopted_even_if_candidate_is_corrupted(
    rig,
):
    db, settings, service, queue, clock, runtime = rig
    with db.engine.begin() as conn:
        foreign = conn.execute(
            insert(knowledge).values(
                owner_id=2,
                title="private",
                content="private",
                status="APPROVED",
                version=1,
                index_status="PENDING",
                created_at=now(),
            )
        ).inserted_primary_key[0]
    d = create(service)
    runtime.tick()
    complete = service.detail(d["ticket"]["id"], 1)
    event_row = one(db, events, d["analysis"]["id"])
    result = event_row["result"]
    result["evidence"] = [
        {"id": foreign, "version": 1, "title": "private", "excerpt": "private"}
    ]
    with db.engine.begin() as conn:
        conn.execute(
            update(events).where(events.c.id == event_row["id"]).values(result=result)
        )
    with pytest.raises(Problem, match="知识"):
        adopt(service, complete)
    other = create(service, requestId="new-for-commit")
    token, _ = runtime._claim(other["analysis"]["id"])
    budget = DurableBudget(db, settings, other["analysis"]["id"], token, clock)
    with pytest.raises(Problem, match="知识"):
        runtime._commit(other["analysis"]["id"], token, result, budget)


@pytest.mark.parametrize(
    "point,previous_status",
    [("STARTED", "STARTED"), ("RETURNED_BEFORE_RAW", "RETURNED")],
)
def test_real_child_kill_and_restart_never_replays_issued_provider_request(
    tmp_path, point, previous_status
):
    import os, sys, time, subprocess
    from pathlib import Path
    from backend.config import Settings
    from backend.db import Database
    from backend.tickets.service import TicketService
    from backend.infra.queueing import SQLiteQueue
    from backend.analysis.runtime import Runtime

    root = Path(__file__).resolve().parent.parent
    settings = Settings(
        database_url="sqlite:///" + str(tmp_path / "kill.sqlite"),
        model_mode="live",
        provider_requests_allowed=True,
        model_key="fake-no-network-key",
        lease_seconds=2,
    )
    db = Database(settings.database_url)
    db.init(settings)
    service = TicketService(db, settings)
    d = create(service)
    marker = tmp_path / "fake-dispatch.txt"
    env = {k: v for k, v in os.environ.items() if not k.startswith("HMX_")}
    env.update(
        {
            "HMX_DATABASE_URL": settings.database_url,
            "HMX_MODEL_MODE": "live",
            "HMX_QUEUE_MODE": "sqlite",
            "HMX_RETRIEVAL_MODE": "demo",
            "HMX_EMBEDDING_MODE": "demo",
            "HMX_PROVIDER_REQUESTS_ALLOWED": "true",
            "HMX_MODEL_KEY": "fake-no-network-key",
            "HMX_LEASE_SECONDS": "2",
            "HMX_FAKE_MARKER": str(marker),
            "HMX_KILL_POINT": point,
        }
    )
    child = subprocess.Popen(
        [sys.executable, "-m", "scripts.blocking_provider_fixture"],
        cwd=root,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        until = time.monotonic() + 8
        while not marker.exists() and time.monotonic() < until:
            if child.poll() is not None:
                raise AssertionError(
                    "Fixture exited before reaching fake transport kill point"
                )
            time.sleep(0.03)
        assert marker.exists()
        child.kill()
        child.wait(timeout=3)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=3)
    event_row = one(db, events, d["analysis"]["id"])
    assert event_row["status"] == "RUNNING" and event_row["model_calls"] == 1
    with db.engine.connect() as conn:
        assert (
            conn.execute(select(provider_calls.c.status)).scalar_one()
            == previous_status
        )
    time.sleep(max(0, event_row["lease_until"] - time.time() + 0.05))
    # Restart a real second process with the same fake transport. A replay would append and block, failing timeout.
    subprocess.run(
        [sys.executable, "-m", "scripts.blocking_provider_fixture"],
        cwd=root,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=True,
    )
    final = service.detail(d["ticket"]["id"], 1)["analysis"]
    assert (
        final["status"] == "FAILED"
        and final["error"]["code"] == "ProviderExecutionInterrupted"
    )
    assert (
        final["budget"]["modelCalls"] == 1 and len(marker.read_text().splitlines()) == 1
    )
    with db.engine.connect() as conn:
        assert (
            conn.execute(select(func.count()).select_from(provider_calls)).scalar_one()
            == 1
        )


def test_long_problem_context_keeps_complete_human_resolution_in_search(rig):
    from backend.contracts import Resolve, ReviewKnowledge
    from backend.knowledge.service import KnowledgeService

    db, settings, service, queue, clock, runtime = rig
    background = "拍照搜题应用闪退。" + ("历史故障背景。" * 350)
    d = create(service, description=background)
    runtime.tick()
    d = service.detail(d["ticket"]["id"], 1)
    assigned = adopt(service, d)
    resolution = (
        "逐项确认处置条件："
        + ("未经确认不得修改账号。" * 250)
        + "最终唯一处置要点：关闭错误代理配置并重新认证网络。"
    )
    closed = service.resolve(
        d["ticket"]["id"],
        1,
        Resolve(
            expectedVersion=assigned["ticket"]["version"],
            requestId="long-close",
            resolution=resolution,
        ),
    )
    item = closed["knowledge"][0]
    KnowledgeService(db, settings).review(
        item["id"], 1, ReviewKnowledge(decision="APPROVE", requestId="long-approve")
    )
    hit = next(
        r
        for r in KnowledgeSearch(db, settings).search("错误代理配置", owner=1, limit=20)
        if r["id"] == item["id"]
    )
    assert resolution in hit["excerpt"] and "背景已截断" in hit["excerpt"]
    assert len(hit["excerpt"]) <= 4800


def test_direct_claim_cannot_bypass_paid_crash_recovery(rig):
    db, settings, service, queue, clock, runtime = rig
    settings.provider_requests_allowed = True
    settings.model_key = "fake"
    d = create(service)
    eid = d["analysis"]["id"]
    token, _ = runtime._claim(eid)
    budget = DurableBudget(db, settings, eid, token, clock)
    budget.reserve_provider("extractor", "chat")
    clock.advance(settings.lease_seconds + 1)
    assert (
        runtime._claim(eid) is None
    )  # Calling the entry directly must not take an expired RUNNING task.
    assert one(db, events, eid)["status"] == "RUNNING"
    runtime.recover_expired()
    assert one(db, events, eid)["status"] == "FAILED"
    assert one(db, events, eid)["model_calls"] == 1


def test_recovery_counter_cas_notices_late_committed_provider_reservation(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    eid = d["analysis"]["id"]
    token, _ = runtime._claim(eid)
    clock.advance(settings.lease_seconds + 1)
    fired = []

    def before(conn, cursor, statement, parameters, context, executemany):
        if (
            not fired
            and statement.startswith("UPDATE ht_event")
            and "AND ht_event.model_calls" in statement
        ):
            fired.append(True)
            cursor.execute(
                "UPDATE ht_event SET model_calls=model_calls+1 WHERE id=?", (eid,)
            )
            cursor.execute(
                "INSERT INTO ht_provider_call (id,event_id,agent,service,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                ("late-reserved", eid, "extractor", "chat", "STARTED", now(), now()),
            )

    sql_event.listen(db.engine, "before_cursor_execute", before)
    try:
        assert runtime.recover_expired() == 0
    finally:
        sql_event.remove(db.engine, "before_cursor_execute", before)
    assert fired and one(db, events, eid)["status"] == "RUNNING"
    assert runtime.recover_expired() == 1 and one(db, events, eid)["status"] == "FAILED"
    assert one(db, events, eid)["model_calls"] == 1


def test_loading_second_different_sop_cannot_hide_first_provenance(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    token, snapshot = runtime._claim(d["analysis"]["id"])
    budget = DurableBudget(db, settings, d["analysis"]["id"], token, clock)
    flow = AgentWorkflow(db, settings, runtime.search, budget)
    observed = {"skill": None}
    flow._tool("load_skill", {"key": "APP", "version": 1}, snapshot, observed)
    with pytest.raises(ValueError, match="One fixed SOP"):
        flow._tool("load_skill", {"key": "NETWORK", "version": 1}, snapshot, observed)
    assert observed["skill"]["key"] == "APP"


def test_changed_sop_body_with_same_version_blocks_adoption(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    runtime.tick()
    d = service.detail(d["ticket"]["id"], 1)
    assert d["analysis"]["skill"].get("hash")
    with db.engine.begin() as conn:
        conn.execute(
            update(skills)
            .where(skills.c.key == "APP", skills.c.version == 1)
            .values(content="changed without version bump")
        )
    with pytest.raises(Problem, match="SOP"):
        adopt(service, d)


def test_old_heartbeat_reports_stale_not_definite_offline(rig):
    import time
    from backend.db import workers
    from backend.main import create_app
    from fastapi.testclient import TestClient

    db, settings, service, queue, clock, runtime = rig
    client = TestClient(create_app(settings, db))
    assert client.get("/api/health").json()["worker"]["status"] == "NOT_STARTED"
    with db.engine.begin() as conn:
        conn.execute(
            insert(workers).values(
                id="slow-worker", heartbeat_at=time.time() - 25, error=None
            )
        )
    health = client.get("/api/health").json()
    assert (
        health["worker"]["status"] == "STALE"
        and "可能仍在处理中" in health["worker"]["message"]
    )
