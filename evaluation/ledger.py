"""A fresh, fail-closed evaluation ledger. Never imports or reopens an old budget."""

import json
from contextvars import ContextVar
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timezone
from backend.contracts import Problem

HARD_REQUESTS = 80
HARD_CENTS = 480
RESERVE_CENTS = 6
CURRENT_ATTEMPT = ContextVar("evaluation_attempt", default=None)


def now():
    return datetime.now(timezone.utc).isoformat()


class EvaluationLedger:
    def __init__(self, path, plan_hash=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            if plan_hash is None:
                raise Problem("LedgerNotPrepared", "评测账本尚未准备。", 409)
            with sqlite3.connect(self.path) as conn:
                conn.execute(
                    "CREATE TABLE settings (id INTEGER PRIMARY KEY,enabled INTEGER,closed INTEGER,started INTEGER,plan_hash TEXT,authorization_note TEXT,max_requests INTEGER,max_cents INTEGER)"
                )
                conn.execute(
                    "INSERT INTO settings VALUES (1,0,0,0,?,?,?,?)",
                    (plan_hash, "", HARD_REQUESTS, HARD_CENTS),
                )
                conn.execute(
                    "CREATE TABLE attempts (id TEXT PRIMARY KEY,scope TEXT,agent TEXT,service TEXT,status TEXT,reserved_cents INTEGER,created_at TEXT,updated_at TEXT)"
                )
            self.path.chmod(0o600)
        with sqlite3.connect(self.path) as conn:
            additions = {
                "settings": {"fatal": "TEXT"},
                "attempts": {
                    "transport_started": "INTEGER DEFAULT 0",
                    "http_status": "INTEGER",
                    "usage_json": "TEXT",
                    "elapsed_ms": "INTEGER",
                    "resolved_model": "TEXT",
                    "response_sha256": "TEXT",
                    "error_type": "TEXT",
                    "estimate_low": "REAL DEFAULT 0",
                    "estimate_high": "REAL DEFAULT 0",
                },
            }
            for table, columns in additions.items():
                present = {
                    r[1] for r in conn.execute("PRAGMA table_info(" + table + ")")
                }
                for name, definition in columns.items():
                    if name not in present:
                        conn.execute(
                            "ALTER TABLE "
                            + table
                            + " ADD COLUMN "
                            + name
                            + " "
                            + definition
                        )
        if plan_hash is not None and self.status()["planHash"] != plan_hash:
            raise Problem("FrozenPlanChanged", "评测材料已变化，不能复用旧账本。", 409)

    @contextmanager
    def transaction(self):
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def status(self):
        with sqlite3.connect(self.path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
            count, cents = conn.execute(
                "SELECT COUNT(*),COALESCE(SUM(reserved_cents),0) FROM attempts"
            ).fetchone()
            return {
                "enabled": bool(row["enabled"]),
                "closed": bool(row["closed"]),
                "started": bool(row["started"]),
                "planHash": row["plan_hash"],
                "maxRequests": row["max_requests"],
                "maxReservationCny": row["max_cents"] / 100,
                "requests": count,
                "reservedCny": cents / 100,
                "remainingRequests": min(HARD_REQUESTS, row["max_requests"]) - count,
                "perAttemptReservationCny": RESERVE_CENTS / 100,
                "authorizationNote": row["authorization_note"],
                "fatalError": row["fatal"],
                "actualTransportRequests": conn.execute(
                    "SELECT COALESCE(SUM(transport_started),0) FROM attempts"
                ).fetchone()[0],
                "knownUsageEstimateCnyLow": conn.execute(
                    "SELECT COALESCE(SUM(estimate_low),0) FROM attempts"
                ).fetchone()[0],
                "knownUsageEstimateCnyHigh": conn.execute(
                    "SELECT COALESCE(SUM(estimate_high),0) FROM attempts"
                ).fetchone()[0],
            }

    def constrain(self, max_requests, max_cents):
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
            used = conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
            if row["enabled"] or row["started"] or row["closed"] or used:
                raise Problem("LedgerImmutable", "只有未启用的新账本可收紧上限。", 409)
            if not 0 < max_requests <= min(
                HARD_REQUESTS, row["max_requests"]
            ) or not 0 < max_cents <= min(HARD_CENTS, row["max_cents"]):
                raise Problem("InvalidLimits", "只能收紧上限，不能扩大本轮授权。", 403)
            conn.execute(
                "UPDATE settings SET max_requests=?,max_cents=? WHERE id=1",
                (max_requests, max_cents),
            )

    def authorize(self, note):
        if len(note.strip()) < 12:
            raise Problem(
                "AuthorizationNoteRequired",
                "必须记录本轮明确授权及上限；当前没有自动授权。",
                403,
            )
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
            if row["closed"] or row["started"]:
                raise Problem("LedgerClosed", "开始过或关闭的账本不能重新授权。", 409)
            conn.execute(
                "UPDATE settings SET enabled=1,authorization_note=? WHERE id=1", (note,)
            )

    def begin(self):
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
            if not row["enabled"]:
                raise Problem(
                    "EvaluationNotAuthorized",
                    "真实验收未获授权；供应商请求保持0。",
                    403,
                )
            if row["closed"] or row["started"]:
                raise Problem(
                    "LedgerClosed", "该账本已开始或已关闭，不能重跑或重开。", 409
                )
            if (
                not 0 < row["max_requests"] <= HARD_REQUESTS
                or not 0 < row["max_cents"] <= HARD_CENTS
            ):
                raise Problem("InvalidLimits", "账本上限不符合冻结授权范围。", 403)
            conn.execute("UPDATE settings SET started=1 WHERE id=1")

    def reserve(self, scope, agent, service):
        identifier = str(uuid.uuid4())
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
            if (
                not row["enabled"]
                or row["closed"]
                or not row["started"]
                or row["fatal"]
            ):
                raise Problem(
                    "EvaluationNotAuthorized", "评测账本未启用或已关闭。", 403
                )
            count, cents = conn.execute(
                "SELECT COUNT(*),COALESCE(SUM(reserved_cents),0) FROM attempts"
            ).fetchone()
            if count >= min(
                HARD_REQUESTS, row["max_requests"]
            ) or cents + RESERVE_CENTS > min(HARD_CENTS, row["max_cents"]):
                raise Problem(
                    "EvaluationBudgetExceeded",
                    "本轮请求数或费用预留上限已到；不再发请求。",
                    409,
                )
            conn.execute(
                "INSERT INTO attempts (id,scope,agent,service,status,reserved_cents,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    identifier,
                    scope,
                    agent,
                    service,
                    "STARTED",
                    RESERVE_CENTS,
                    now(),
                    now(),
                ),
            )
        CURRENT_ATTEMPT.set((str(self.path.resolve()), identifier))
        return identifier

    def finish(self, identifier, status):
        with self.transaction() as conn:
            conn.execute(
                "UPDATE attempts SET status=?,updated_at=? WHERE id=? AND status=?",
                (status, now(), identifier, "STARTED"),
            )

    def mark_transport(self, identifier):
        with self.transaction() as conn:
            settings = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
            if (
                not settings["enabled"]
                or settings["closed"]
                or not settings["started"]
                or settings["fatal"]
            ):
                raise Problem(
                    "TransportNotAuthorized", "低层请求门禁已关闭，未发网络请求。", 403
                )
            changed = conn.execute(
                "UPDATE attempts SET transport_started=1 WHERE id=? AND status='STARTED' AND transport_started=0",
                (identifier,),
            )
            if changed.rowcount != 1:
                raise Problem(
                    "DuplicateTransportBlocked", "同一预留请求不能重复派发。", 403
                )

    def note_transport(self, identifier, **fields):
        allowed = {
            "http_status",
            "usage_json",
            "elapsed_ms",
            "resolved_model",
            "response_sha256",
            "error_type",
            "estimate_low",
            "estimate_high",
        }
        if not set(fields) <= allowed:
            raise ValueError("Unsafe metadata field")
        with self.transaction() as conn:
            conn.execute(
                "UPDATE attempts SET "
                + ",".join(name + "=?" for name in fields)
                + " WHERE id=?",
                (*fields.values(), identifier),
            )

    def fatal(self, code):
        with self.transaction() as conn:
            conn.execute("UPDATE settings SET fatal=? WHERE id=1", (code,))

    def close(self):
        with self.transaction() as conn:
            conn.execute("UPDATE settings SET enabled=0,closed=1 WHERE id=1")
            conn.execute(
                "UPDATE attempts SET status='UNKNOWN',updated_at=? WHERE status='STARTED'",
                (now(),),
            )

    def records(self):
        with sqlite3.connect(self.path) as conn:
            conn.row_factory = sqlite3.Row
            return [
                dict(r)
                for r in conn.execute("SELECT * FROM attempts ORDER BY created_at,id")
            ]

    def export(self, path):
        Path(path).write_text(
            json.dumps(
                {
                    "status": self.status(),
                    "attempts": self.records(),
                    "billing": "reserved cents are conservative accounting, not a supplier invoice",
                },
                ensure_ascii=False,
                indent=2,
            )
        )


class LedgerBudget:
    """A provider-only scope for the three explicit public seed Embedding requests."""

    def __init__(self, ledger, scope):
        self.ledger, self.scope = ledger, scope

    def reserve_provider(self, agent, service):
        return self.ledger.reserve(self.scope, agent, service)

    def finish_provider(self, identifier, status):
        self.ledger.finish(identifier, status)


class CombinedBudget:
    """Per-event durable budget + a single cross-scenario evaluation budget."""

    def __init__(self, inner, ledger):
        self.inner, self.ledger, self.mapping = inner, ledger, {}

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def remaining_model_calls(self):
        status = self.ledger.status()
        remaining_cents = round(
            (status["maxReservationCny"] - status["reservedCny"]) * 100
        )
        return max(
            0,
            min(
                self.inner.remaining_model_calls(),
                status["remainingRequests"],
                remaining_cents // RESERVE_CENTS,
            ),
        )

    def reserve_provider(self, agent, service):
        identifier = self.inner.reserve_provider(agent, service)
        try:
            global_id = self.ledger.reserve(self.inner.event_id, agent, service)
        except Exception:
            self.inner.finish_provider(identifier, "NOT_DISPATCHED")
            raise
        self.mapping[identifier] = global_id
        return identifier

    def finish_provider(self, identifier, status):
        self.inner.finish_provider(identifier, status)
        self.ledger.finish(self.mapping[identifier], status)
