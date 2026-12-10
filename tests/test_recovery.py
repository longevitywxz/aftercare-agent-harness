from sqlalchemy import select, update, func
from backend.db import events, completions, outbox
from backend.contracts import Mutation, Problem
from backend.analysis.runtime import DurableBudget
from test_workflow import rig, create, one


def test_expired_lease_rearms_outbox_and_old_token_cannot_write(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    eid = d["analysis"]["id"]
    runtime.dispatch_once()
    old_token, ticket = runtime._claim(eid)
    clock.advance(settings.lease_seconds + 1)
    assert runtime.recover_expired() == 1
    event = one(db, events, eid)
    assert event["status"] == "QUEUED" and event["worker_token"] is None
    assert one(db, outbox, eid)["status"] == "PENDING"
    old = DurableBudget(db, settings, eid, old_token, clock)
    try:
        old.check()
        assert False, "Old worker must not retain write permission"
    except Problem as exc:
        assert exc.code == "LostLease"
    runtime.tick()
    assert service.detail(d["ticket"]["id"], 1)["analysis"]["status"] == "FAILED"
    assert (
        service.detail(d["ticket"]["id"], 1)["analysis"]["error"]["code"]
        == "DeadlineExceeded"
    )


def test_crash_after_sql_complete_before_queue_ack_does_not_repeat_model(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    runtime.dispatch_once()
    original = queue.ack
    delivery = []

    def ack(message):
        delivery.append(message)
        with db.engine.connect() as conn:
            assert conn.execute(
                select(completions.c.event_id).where(
                    completions.c.event_id == d["analysis"]["id"]
                )
            ).first()
        raise RuntimeError("simulate process stop before Kafka offset commit")

    queue.ack = ack
    try:
        runtime.process_once()
    except RuntimeError:
        pass
    assert one(db, events, d["analysis"]["id"])["model_calls"] == 4
    queue.ack = original
    queue.send({"eventId": d["analysis"]["id"]})
    runtime.process_once()
    assert one(db, events, d["analysis"]["id"])["model_calls"] == 4
    with db.engine.connect() as conn:
        assert (
            conn.execute(
                select(func.count())
                .select_from(completions)
                .where(completions.c.event_id == d["analysis"]["id"])
            ).scalar_one()
            == 1
        )


def test_retry_intent_is_persisted_before_ack(rig):
    db, settings, service, queue, clock, runtime = rig
    d = create(service)
    runtime.search.search = lambda q, **kwargs: (_ for _ in ()).throw(
        Problem("Temporary", "暂时故障", 503, True)
    )
    original = queue.ack
    observed = []

    def ack(delivery):
        event = one(db, events, delivery.event_id)
        box = one(db, outbox, delivery.event_id)
        observed.append((event["status"], box["status"]))
        original(delivery)

    queue.ack = ack
    runtime.tick()
    assert observed == [("QUEUED", "PENDING")]


def test_ticket_and_outbox_rollback_together(rig):
    from backend.db import tickets, idempotency
    import pytest

    db, settings, service, queue, clock, runtime = rig
    original = service._enqueue

    def interrupted(conn, row):
        original(conn, row)
        raise RuntimeError("simulated crash before transaction commit")

    service._enqueue = interrupted
    with pytest.raises(RuntimeError):
        create(service)
    with db.engine.connect() as conn:
        for table in (tickets, events, outbox, idempotency):
            assert (
                conn.execute(select(func.count()).select_from(table)).scalar_one() == 0
            )
    service._enqueue = original
    d = create(service)
    runtime.tick()
    assert service.detail(d["ticket"]["id"], 1)["analysis"]["status"] == "COMPLETED"
