import json
import time
import uuid
from dataclasses import dataclass
from sqlalchemy import select, insert, update, and_, or_
from ..db import queue_messages, now, Database
from ..contracts import Problem


@dataclass
class Delivery:
    event_id: str
    handle: object
    payload: dict


class SQLiteQueue:
    mode = "sqlite"

    def __init__(self, db):
        self.db = db

    def send(self, payload):
        with self.db.engine.begin() as conn:
            conn.execute(
                insert(queue_messages).values(
                    id=str(uuid.uuid4()),
                    event_id=payload["eventId"],
                    state="READY",
                    lease_until=0,
                    created_at=now(),
                )
            )

    def poll(self):
        instant = time.time()
        with self.db.engine.begin() as conn:
            condition = or_(
                queue_messages.c.state == "READY",
                and_(
                    queue_messages.c.state == "LEASED",
                    queue_messages.c.lease_until < instant,
                ),
            )
            row = (
                conn.execute(
                    select(queue_messages)
                    .where(condition)
                    .order_by(queue_messages.c.created_at)
                    .limit(1)
                )
                .mappings()
                .first()
            )
            if not row:
                return None
            # The lease timestamp doubles as a claim token; old acknowledgements cannot finish a later lease.
            lease = instant + 150
            change = conn.execute(
                update(queue_messages)
                .where(queue_messages.c.id == row["id"], condition)
                .values(state="LEASED", lease_until=lease)
            )
            if change.rowcount != 1:
                return None
            return Delivery(
                row["event_id"], (row["id"], lease), {"eventId": row["event_id"]}
            )

    def ack(self, delivery):
        identifier, lease = delivery.handle
        with self.db.engine.begin() as conn:
            conn.execute(
                update(queue_messages)
                .where(
                    queue_messages.c.id == identifier,
                    queue_messages.c.lease_until == lease,
                )
                .values(state="DONE")
            )

    def dead_letter(self, payload):
        pass  # ht_event + ht_completion are the durable local dead-letter record.

    def close(self):
        pass


class KafkaQueue:
    mode = "kafka"

    def __init__(self, settings):
        from confluent_kafka import Producer, Consumer

        self.settings = settings
        self.producer = Producer(
            {"bootstrap.servers": settings.kafka_bootstrap, "message.timeout.ms": 5000}
        )
        self.consumer = Consumer(
            {
                "bootstrap.servers": settings.kafka_bootstrap,
                "group.id": settings.kafka_group,
                "auto.offset.reset": "earliest",
                "enable.auto.commit": False,
                "max.poll.interval.ms": 300000,
            }
        )
        self.consumer.subscribe([settings.kafka_topic])

    def _send(self, topic, payload):
        failures = []
        delivered = []

        def report(error, message):
            if error:
                failures.append(str(error))
            else:
                delivered.append(True)

        try:
            self.producer.produce(
                topic,
                key=str(payload.get("ticketId", payload.get("eventId", ""))),
                value=json.dumps(payload, ensure_ascii=False).encode(),
                on_delivery=report,
            )
            remaining = self.producer.flush(6)
        except Exception as exc:
            raise Problem(
                "QueueUnavailable",
                "Kafka投递未确认；事件保留在outbox等待重试。",
                503,
                True,
            ) from exc
        if remaining or failures or not delivered:
            raise Problem(
                "QueueUnavailable",
                "Kafka投递未确认；事件保留在outbox等待重试。",
                503,
                True,
            )

    def send(self, payload):
        self._send(self.settings.kafka_topic, payload)

    def poll(self):
        message = self.consumer.poll(0.2)
        if message is None:
            return None
        if message.error():
            raise Problem("QueueUnavailable", "Kafka消费暂时不可用。", 503, True)
        try:
            payload = json.loads(message.value())
            if (
                not isinstance(payload, dict)
                or payload.get("schema") != "hm.ticket.v1"
                or payload.get("stage") != "ANALYZE"
            ):
                raise ValueError("Invalid envelope")
            uuid.UUID(payload["eventId"])
        except Exception:
            # Preserve poison payload in the configured DLQ before acknowledging it. No silent drop.
            self.dead_letter(
                {
                    "eventId": "invalid",
                    "error": "InvalidEnvelope",
                    "raw": message.value().decode("utf-8", "replace")[:4000],
                }
            )
            self.consumer.commit(message=message, asynchronous=False)
            return None
        return Delivery(payload["eventId"], message, payload)

    def ack(self, delivery):
        self.consumer.commit(message=delivery.handle, asynchronous=False)

    def dead_letter(self, payload):
        self._send(self.settings.kafka_dlq_topic, payload)

    def close(self):
        self.consumer.close()


def build_queue(db, settings):
    if settings.queue_mode == "kafka":
        return KafkaQueue(settings)
    if settings.queue_mode != "sqlite":
        raise ValueError("No implicit queue fallback")
    if db.engine.dialect.name != "sqlite":
        from ..config import ROOT

        db = Database(f"sqlite:///{ROOT / 'data' / 'local-queue.sqlite'}")
        queue_messages.create(db.engine, checkfirst=True)
    return SQLiteQueue(db)
