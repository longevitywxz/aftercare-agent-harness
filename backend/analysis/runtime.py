import json
import hashlib
import time
import uuid
from sqlalchemy import select, insert, update, or_, and_, func
from ..db import (
    tickets,
    events,
    outbox,
    completions,
    activity,
    knowledge,
    workers,
    provider_calls,
    skills,
    now,
)
from ..contracts import Problem
from ..agents.workflow import AgentWorkflow
from ..agents.multidevice import DeviceWorkflow
from ..knowledge import paper_memory
from ..agents.devices import verify_references
from ..infra.retrieval import KnowledgeSearch


class DurableBudget:
    def __init__(self, db, settings, event_id, token, clock=time.time):
        self.db, self.settings, self.event_id, self.token, self.clock = (
            db,
            settings,
            event_id,
            token,
            clock,
        )

    def _row(self, conn):
        row = (
            conn.execute(select(events).where(events.c.id == self.event_id))
            .mappings()
            .one()
        )
        if (
            row["worker_token"] != self.token
            or row["status"] != "RUNNING"
            or row["lease_until"] <= self.clock()
        ):
            raise Problem("LostLease", "本次执行已失去提交资格。", 409, False)
        if row["snapshot"].get("profile") != self.settings.profile():
            raise Problem(
                "ConfigurationChanged",
                "执行配置已变化，旧事件停止，需人工新建分析。",
                409,
                False,
            )
        ticket = (
            conn.execute(select(tickets).where(tickets.c.id == row["ticket_id"]))
            .mappings()
            .one()
        )
        if (
            ticket["version"] != row["ticket_version"]
            or ticket["active_event_id"] != row["id"]
            or ticket["status"] != "OPEN"
        ):
            raise Problem("StaleEvent", "工单已更新，旧分析停止。", 409, False)
        if self.clock() - row["first_started_at"] >= self.settings.deadline_seconds:
            raise Problem(
                "DeadlineExceeded", "本轮协作期限已到，停止后续调用和保存。", 504, False
            )
        return row

    def _update(self, conn, **values):
        changed = conn.execute(
            update(events)
            .where(
                events.c.id == self.event_id,
                events.c.worker_token == self.token,
                events.c.status == "RUNNING",
                events.c.lease_until > self.clock(),
            )
            .values(**values)
        )
        if changed.rowcount != 1:
            raise Problem(
                "LostLease", "预算预留或提交资格已失效，后续调用被阻止。", 409, False
            )

    def remaining_model_calls(self):
        with self.db.engine.connect() as conn:
            row = self._row(conn)
            return max(0, self.settings.max_model_calls - row["model_calls"])

    def check(self):
        with self.db.engine.connect() as conn:
            self._row(conn)

    def _charge(self, conn, kind, agent, tool=None, service=None, request_id=None):
        row = self._row(conn)
        column = "model_calls" if kind == "model" else "tool_calls"
        limit = (
            self.settings.max_model_calls
            if kind == "model"
            else self.settings.max_tool_calls
        )
        if row[column] >= limit:
            raise Problem(
                "BudgetExceeded", "跨角色模型服务或工具预算已用尽。", 502, False
            )
        trace = list(row["trace"] or []) + [
            {
                "type": kind,
                "agent": agent,
                "tool": tool,
                "service": service,
                "requestId": request_id,
                "status": "STARTED",
            }
        ]
        changed = conn.execute(
            update(events)
            .where(
                events.c.id == self.event_id,
                events.c.worker_token == self.token,
                events.c.status == "RUNNING",
                events.c.lease_until > self.clock(),
                getattr(events.c, column) == row[column],
            )
            .values(**{column: row[column] + 1, "trace": trace[-100:]})
        )
        if changed.rowcount != 1:
            raise Problem(
                "LostLease", "调用预算未成功预留，未向外发起请求。", 409, False
            )

    def charge(self, kind, agent, tool=None, service=None):
        with self.db.engine.begin() as conn:
            self._charge(conn, kind, agent, tool, service)

    def reserve_provider(self, agent, service):
        identifier = str(uuid.uuid4())
        with self.db.engine.begin() as conn:
            self._charge(conn, "model", agent, service=service, request_id=identifier)
            conn.execute(
                insert(provider_calls).values(
                    id=identifier,
                    event_id=self.event_id,
                    agent=agent,
                    service=service,
                    status="STARTED",
                    created_at=now(),
                    updated_at=now(),
                )
            )
        return identifier

    def finish_provider(self, identifier, status):
        # Only this request's factual outcome changes; this cannot grant event-write permission.
        with self.db.engine.begin() as conn:
            changed = conn.execute(
                update(provider_calls)
                .where(
                    provider_calls.c.id == identifier,
                    provider_calls.c.event_id == self.event_id,
                    provider_calls.c.status == "STARTED",
                )
                .values(status=status, updated_at=now())
            )
            if changed.rowcount != 1:
                conn.execute(
                    update(provider_calls)
                    .where(
                        provider_calls.c.id == identifier,
                        provider_calls.c.event_id == self.event_id,
                        provider_calls.c.status == "UNKNOWN",
                    )
                    .values(
                        status="LATE_RETURNED" if status == "RETURNED" else "UNKNOWN",
                        updated_at=now(),
                    )
                )

    def trace(self, item):
        with self.db.engine.begin() as conn:
            row = self._row(conn)
            self._update(conn, trace=(list(row["trace"] or []) + [item])[-100:])

    def raw(self, agent, value):
        with self.db.engine.begin() as conn:
            row = (
                conn.execute(select(events).where(events.c.id == self.event_id))
                .mappings()
                .one()
            )
            if row["worker_token"] != self.token or row["status"] != "RUNNING":
                return
            self._update(
                conn,
                raw_outputs=(
                    list(row["raw_outputs"] or [])
                    + [
                        {
                            "agent": agent,
                            "response": json.dumps(value, ensure_ascii=False)[:4000],
                        }
                    ]
                )[-12:],
            )

    def checkpoint(self, output):
        with self.db.engine.begin() as conn:
            self._row(conn)
            self._update(conn, result=output)


class Runtime:
    def __init__(self, db, settings, queue, chat=None, search=None, clock=time.time):
        self.db, self.settings, self.queue, self.chat, self.clock = (
            db,
            settings,
            queue,
            chat,
            clock,
        )
        self.search = search or KnowledgeSearch(db, settings)
        self.worker_id = "worker-" + str(uuid.uuid4())

    def heartbeat(self, error=None):
        with self.db.engine.begin() as conn:
            row = conn.execute(
                select(workers.c.id).where(workers.c.id == self.worker_id)
            ).first()
            if row:
                conn.execute(
                    update(workers)
                    .where(workers.c.id == self.worker_id)
                    .values(heartbeat_at=self.clock(), error=error)
                )
            else:
                conn.execute(
                    insert(workers).values(
                        id=self.worker_id, heartbeat_at=self.clock(), error=error
                    )
                )

    def _complete(self, conn, event_id, status):
        found = conn.execute(
            select(completions.c.event_id).where(
                completions.c.event_id == event_id, completions.c.stage == "ANALYZE"
            )
        ).first()
        if not found:
            conn.execute(
                insert(completions).values(
                    event_id=event_id, stage="ANALYZE", outcome=status, created_at=now()
                )
            )

    def _dlq(self, conn, event, error):
        conn.execute(
            insert(outbox).values(
                id=str(uuid.uuid4()),
                payload={
                    "schema": "hm.ticket.dlq.v1",
                    "stage": "DEAD_LETTER",
                    "eventId": event["id"],
                    "ticketId": event["ticket_id"],
                    "ticketVersion": event["ticket_version"],
                    "error": error,
                },
                status="PENDING",
                attempts=0,
                next_at=0,
            )
        )

    def dispatch_once(self, limit=20):
        instant = self.clock()
        available = or_(
            and_(outbox.c.status == "PENDING", outbox.c.next_at <= instant),
            and_(outbox.c.status == "PUBLISHING", outbox.c.lease_until <= instant),
        )
        with self.db.engine.connect() as conn:
            candidates = [
                dict(r)
                for r in conn.execute(
                    select(outbox).where(available).limit(limit)
                ).mappings()
            ]
        published = 0
        for row in candidates:
            token = str(uuid.uuid4())
            with self.db.engine.begin() as conn:
                claim = conn.execute(
                    update(outbox)
                    .where(
                        outbox.c.id == row["id"],
                        available,
                        outbox.c.attempts == row["attempts"],
                    )
                    .values(
                        status="PUBLISHING",
                        claim_token=token,
                        lease_until=self.clock() + 15,
                        attempts=row["attempts"] + 1,
                    )
                )
                if claim.rowcount != 1:
                    continue
            guard = and_(
                outbox.c.id == row["id"],
                outbox.c.status == "PUBLISHING",
                outbox.c.claim_token == token,
            )
            try:
                if row["payload"]["stage"] == "DEAD_LETTER":
                    self.queue.dead_letter(row["payload"])
                else:
                    with self.db.engine.connect() as conn:
                        done = conn.execute(
                            select(completions.c.event_id).where(
                                completions.c.event_id == row["payload"]["eventId"],
                                completions.c.stage == "ANALYZE",
                            )
                        ).first()
                    if not done:
                        self.queue.send(row["payload"])
                with self.db.engine.begin() as conn:
                    changed = conn.execute(
                        update(outbox)
                        .where(guard)
                        .values(
                            status="PUBLISHED",
                            claim_token=None,
                            lease_until=0,
                            error=None,
                        )
                    )
                    if changed.rowcount == 1:
                        published += 1
            except Exception as exc:
                problem = (
                    exc
                    if isinstance(exc, Problem)
                    else Problem(
                        "QueueUnavailable",
                        "队列投递未确认，outbox保留待人工或有限重试。",
                        503,
                        True,
                    )
                )
                attempts = row["attempts"] + 1
                exhausted = attempts >= self.settings.max_attempts
                with self.db.engine.begin() as conn:
                    changed = conn.execute(
                        update(outbox)
                        .where(guard)
                        .values(
                            status="FAILED" if exhausted else "PENDING",
                            claim_token=None,
                            lease_until=0,
                            next_at=self.clock() + min(2**attempts, 15),
                            error=problem.message,
                        )
                    )
                    if changed.rowcount != 1:
                        continue
                    event = (
                        conn.execute(
                            select(events).where(
                                events.c.id == row["payload"]["eventId"]
                            )
                        )
                        .mappings()
                        .first()
                    )
                    if (
                        row["payload"]["stage"] == "ANALYZE"
                        and event
                        and event["status"] == "QUEUED"
                    ):
                        changed = conn.execute(
                            update(events)
                            .where(
                                events.c.id == event["id"],
                                events.c.status == "QUEUED",
                                events.c.worker_token.is_(None),
                            )
                            .values(
                                error=problem.json(),
                                status="DLQ" if exhausted else "QUEUED",
                                updated_at=now(),
                            )
                        )
                        if changed.rowcount == 1 and exhausted:
                            self._complete(conn, event["id"], "DLQ")
                            self._dlq(conn, event, problem.json())
        return published

    def recover_expired(self):
        instant = self.clock()
        recovered = 0
        with self.db.engine.begin() as conn:
            rows = (
                conn.execute(
                    select(events).where(
                        events.c.status == "RUNNING", events.c.lease_until <= instant
                    )
                )
                .mappings()
                .all()
            )
            for row in rows:
                calls = conn.execute(
                    select(provider_calls.c.id)
                    .where(provider_calls.c.event_id == row["id"])
                    .limit(1)
                ).first()
                status = "FAILED" if calls else "QUEUED"
                error = {
                    "code": "ProviderExecutionInterrupted"
                    if calls
                    else "WorkerInterrupted",
                    "message": "模型服务已发请求的执行中断，不自动重放；人工新请求可能再次计费。"
                    if calls
                    else "上次本地执行中断，等待有界恢复。",
                    "retryable": not bool(calls),
                }
                changed = conn.execute(
                    update(events)
                    .where(
                        events.c.id == row["id"],
                        events.c.status == "RUNNING",
                        events.c.worker_token == row["worker_token"],
                        events.c.model_calls == row["model_calls"],
                        events.c.tool_calls == row["tool_calls"],
                        events.c.lease_until <= instant,
                    )
                    .values(
                        status=status, worker_token=None, lease_until=0, error=error
                    )
                )
                if changed.rowcount != 1:
                    continue
                recovered += 1
                if calls:
                    conn.execute(
                        update(provider_calls)
                        .where(
                            provider_calls.c.event_id == row["id"],
                            provider_calls.c.status == "STARTED",
                        )
                        .values(status="UNKNOWN", updated_at=now())
                    )
                    self._complete(conn, row["id"], "FAILED")
                else:
                    conn.execute(
                        update(outbox)
                        .where(outbox.c.id == row["id"])
                        .values(
                            status="PENDING",
                            claim_token=None,
                            lease_until=0,
                            next_at=instant,
                        )
                    )
            return recovered

    def _claim(self, event_id):
        instant = self.clock()
        token = str(uuid.uuid4())
        with self.db.engine.begin() as conn:
            event = (
                conn.execute(select(events).where(events.c.id == event_id))
                .mappings()
                .first()
            )
            if not event:
                return None
            if conn.execute(
                select(completions.c.event_id).where(
                    completions.c.event_id == event_id, completions.c.stage == "ANALYZE"
                )
            ).first():
                return None
            if event["status"] == "RUNNING" and event["lease_until"] > instant:
                return None
            if event["status"] != "QUEUED" or event["next_at"] > instant:
                return None
            if event["snapshot"].get("profile") != self.settings.profile():
                changed = conn.execute(
                    update(events)
                    .where(
                        events.c.id == event_id,
                        events.c.status == event["status"],
                        events.c.attempts == event["attempts"],
                    )
                    .values(
                        status="FAILED",
                        error={
                            "code": "ConfigurationChanged",
                            "message": "执行配置与事件冻结版本不同，请人工新建分析。",
                            "retryable": False,
                        },
                    )
                )
                if changed.rowcount == 1:
                    self._complete(conn, event_id, "FAILED")
                return None
            ticket = (
                conn.execute(select(tickets).where(tickets.c.id == event["ticket_id"]))
                .mappings()
                .one()
            )
            if (
                ticket["version"] != event["ticket_version"]
                or ticket["active_event_id"] != event_id
                or ticket["status"] != "OPEN"
            ):
                conn.execute(
                    update(events)
                    .where(events.c.id == event_id)
                    .values(
                        status="STALE",
                        error={
                            "code": "StaleEvent",
                            "message": "已有更新工单版本，旧事件不再分析。",
                            "retryable": False,
                        },
                    )
                )
                self._complete(conn, event_id, "STALE")
                return None
            if event["attempts"] >= self.settings.max_attempts:
                error = {
                    "code": "AttemptsExceeded",
                    "message": "处理重试次数已用尽，等待人工恢复。",
                    "retryable": False,
                }
                conn.execute(
                    update(events)
                    .where(events.c.id == event_id)
                    .values(status="DLQ", error=error)
                )
                self._complete(conn, event_id, "DLQ")
                self._dlq(conn, event, error)
                return None
            condition = events.c.status == "QUEUED"
            changed = conn.execute(
                update(events)
                .where(events.c.id == event_id, condition)
                .values(
                    status="RUNNING",
                    worker_token=token,
                    lease_until=instant + self.settings.lease_seconds,
                    attempts=event["attempts"] + 1,
                    first_started_at=event["first_started_at"] or instant,
                    error=None,
                    updated_at=now(),
                )
            )
            if changed.rowcount != 1:
                return None
            return token, event["snapshot"]

    def _roles(self, trace, status):
        extracted = any(
            t.get("agent") == "extractor" and t.get("type") == "handoff" for t in trace
        )
        roles = []
        stages = [("extractor", "受理"), ("diagnostician", "研判")]
        if self.settings.workflow_variant == "single":
            stages = [("single", "综合诊断")]
        elif self.settings.workflow_variant == "three":
            stages.insert(1, ("evidence", "查证"))
        elif self.settings.workflow_variant == "legacy":
            stages = [("extractor", "内容提取"), ("diagnostician", "诊断处理")]
        for ident, label in stages:
            invoked = any(
                t.get("agent") == ident
                and t.get("type") == "model"
                and t.get("status") == "STARTED"
                for t in trace
            )
            completed = (ident == "extractor" and extracted) or (
                ident in {"diagnostician", "single"} and status == "COMPLETED" and
                (invoked or self.settings.workflow_variant == "legacy")
            ) or (
                ident == "evidence" and any(t.get("agent") == ident and
                t.get("type") == "stage" and t.get("status") == "COMPLETED" for t in trace)
            )
            roles.append(
                {
                    "id": ident,
                    "label": label,
                    "status": "COMPLETED"
                    if completed
                    else "FAILED"
                    if invoked
                    else "SKIPPED",
                    "modelCalls": 0,
                    "toolCalls": 0,
                }
            )
        return roles

    def _commit(self, event_id, token, output, budget):
        budget.check()
        with self.db.engine.begin() as conn:
            event = budget._row(conn)
            if conn.execute(
                select(completions.c.event_id).where(
                    completions.c.event_id == event_id, completions.c.stage == "ANALYZE"
                )
            ).first():
                return
            # Atomic business-version CAS also locks the ticket row until the result transaction commits.
            guarded = conn.execute(
                update(tickets)
                .where(
                    tickets.c.id == event["ticket_id"],
                    tickets.c.version == event["ticket_version"],
                    tickets.c.active_event_id == event_id,
                    tickets.c.status == "OPEN",
                )
                .values(updated_at=tickets.c.updated_at)
            )
            if guarded.rowcount != 1:
                raise Problem(
                    "StaleEvent", "提交前工单版本已变化，旧结果不保存。", 409, False
                )
            verify_references(event["snapshot"], output.get("sourceRefs", []))
            checks = (output.get("plan") or {}).get("historyChecks", [])
            if not paper_memory.validate(conn, event["snapshot"], checks):
                raise Problem("StalePaperMemory", "历史核对项的来源或适用范围已变化。", 409)
            for evidence in output.get("evidence", []):
                current = conn.execute(
                    select(knowledge).where(
                        knowledge.c.id == evidence["id"],
                        knowledge.c.status == "APPROVED",
                        knowledge.c.version == evidence["version"],
                        or_(
                            knowledge.c.owner_id.is_(None),
                            knowledge.c.owner_id == event["snapshot"]["ownerId"],
                        ),
                    )
                ).first()
                if not current:
                    raise Problem(
                        "UnapprovedEvidence",
                        "保存前发现知识审批或版本变化。",
                        409,
                        False,
                    )
            fixed = output.get("skill")
            if fixed:
                current = (
                    conn.execute(
                        select(skills).where(
                            skills.c.key == fixed["key"],
                            skills.c.version == fixed["version"],
                            skills.c.published == True,
                        )
                    )
                    .mappings()
                    .first()
                )
                active = conn.execute(
                    select(func.max(skills.c.version)).where(
                        skills.c.key == fixed["key"], skills.c.published == True
                    )
                ).scalar_one()
                if (
                    not current
                    or active != fixed["version"]
                    or hashlib.sha256(current["content"].encode()).hexdigest()
                    != fixed.get("hash")
                ):
                    raise Problem(
                        "StaleSkill",
                        "保存前SOP已更新、停用或正文变化，请重新核实。",
                        409,
                        False,
                    )
            status = (
                "NEEDS_INFO" if output["extraction"]["missingFields"] else "COMPLETED"
            )
            output = {
                **output,
                "agents": self._roles(event["trace"], status),
                "elapsedMs": round((self.clock() - event["first_started_at"]) * 1000),
            }
            self._complete(conn, event_id, status)
            changed = conn.execute(
                update(events)
                .where(
                    events.c.id == event_id,
                    events.c.worker_token == token,
                    events.c.status == "RUNNING",
                    events.c.lease_until > self.clock(),
                )
                .values(
                    status=status,
                    result=output,
                    error=None,
                    lease_until=0,
                    worker_token=None,
                    updated_at=now(),
                )
            )
            if changed.rowcount != 1:
                raise Problem("LostLease", "分析失去提交资格。", 409, False)
            conn.execute(
                insert(activity).values(
                    ticket_id=event["ticket_id"],
                    action="ANALYSIS_" + status,
                    message="分析完成，等待人工核对采纳。"
                    if status == "COMPLETED"
                    else "需要补充信息，诊断角色未触发。",
                    created_at=now(),
                )
            )

    def _failure(self, event_id, token, problem):
        with self.db.engine.begin() as conn:
            event = (
                conn.execute(select(events).where(events.c.id == event_id))
                .mappings()
                .one()
            )
            if (
                event["worker_token"] != token
                or event["status"] != "RUNNING"
                or event["lease_until"] <= self.clock()
            ):
                return
            ticket = (
                conn.execute(select(tickets).where(tickets.c.id == event["ticket_id"]))
                .mappings()
                .one()
            )
            stale = (
                ticket["version"] != event["ticket_version"]
                or ticket["active_event_id"] != event_id
                or problem.code == "StaleEvent"
            )
            calls = conn.execute(
                select(provider_calls.c.id)
                .where(provider_calls.c.event_id == event_id)
                .limit(1)
            ).first()
            if calls and problem.retryable:
                problem = Problem(
                    problem.code,
                    problem.message
                    + " 本轮已发模型服务请求，不自动重放已完成步骤；需人工决定新请求。",
                    problem.status,
                    False,
                )
            exhausted = event["attempts"] >= self.settings.max_attempts
            can_retry = (
                not stale
                and not calls
                and problem.retryable
                and not exhausted
                and self.clock() - event["first_started_at"]
                < self.settings.deadline_seconds
            )
            status = (
                "STALE"
                if stale
                else "QUEUED"
                if can_retry
                else "DLQ"
                if exhausted
                else "FAILED"
            )
            trace = list(event["trace"] or []) + [
                {
                    "type": "failure",
                    "agent": "coordinator",
                    "status": status,
                    "message": problem.message,
                    "code": problem.code,
                }
            ]
            result = {
                **(event["result"] or {}),
                "agents": self._roles(trace, status),
                "elapsedMs": round((self.clock() - event["first_started_at"]) * 1000),
            }
            changed = conn.execute(
                update(events)
                .where(
                    events.c.id == event_id,
                    events.c.worker_token == token,
                    events.c.status == "RUNNING",
                    events.c.lease_until > self.clock(),
                )
                .values(
                    status=status,
                    result=result,
                    error=problem.json(),
                    trace=trace[-100:],
                    worker_token=None,
                    lease_until=0,
                    next_at=self.clock() + min(2 ** event["attempts"], 15)
                    if can_retry
                    else 0,
                    updated_at=now(),
                )
            )
            if changed.rowcount != 1:
                return
            if can_retry:
                conn.execute(
                    update(outbox)
                    .where(outbox.c.id == event_id)
                    .values(
                        status="PENDING",
                        claim_token=None,
                        lease_until=0,
                        next_at=self.clock() + min(2 ** event["attempts"], 15),
                    )
                )
            else:
                self._complete(conn, event_id, status)
                if status == "DLQ":
                    self._dlq(conn, event, problem.json())
            conn.execute(
                insert(activity).values(
                    ticket_id=event["ticket_id"],
                    action="ANALYSIS_" + status,
                    message=problem.message,
                    created_at=now(),
                )
            )

    def process_once(self):
        delivery = self.queue.poll()
        if not delivery:
            return False
        claim = self._claim(delivery.event_id)
        if not claim:
            self.queue.ack(delivery)
            return True
        token, ticket = claim
        budget = DurableBudget(
            self.db, self.settings, delivery.event_id, token, self.clock
        )
        try:
            workflow = AgentWorkflow if self.settings.workflow_variant == "legacy" else DeviceWorkflow
            output = workflow(
                self.db, self.settings, self.search, budget, self.chat
            ).run(ticket)
            self._commit(delivery.event_id, token, output, budget)
        except Exception as exc:
            problem = (
                exc
                if isinstance(exc, Problem)
                else Problem(
                    "ProcessingError",
                    "后台分析异常；原轨迹已保留，请人工查看后重试。",
                    502,
                    False,
                )
            )
            self._failure(delivery.event_id, token, problem)
        # Completion/failure and retry intent are durable before committing the broker offset.
        self.queue.ack(delivery)
        return True

    def tick(self):
        self.recover_expired()
        self.dispatch_once()
        processed = self.process_once()
        self.heartbeat()
        return processed
