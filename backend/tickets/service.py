import hashlib
import json
import time
import uuid
from sqlalchemy import select, insert, update, or_, func
from ..db import (
    tickets,
    events,
    outbox,
    activity,
    knowledge,
    skills,
    provider_calls,
    idempotency,
    now,
)
from ..contracts import Problem
from ..agents.devices import verify_references
from ..knowledge import paper_memory
from ..knowledge import checks as check_policy

TEAMS = {
    "APP": "应用支持组",
    "NETWORK": "网络支持组",
    "ACCOUNT": "账号支持组",
    "HARDWARE": "硬件支持组",
    "UNKNOWN": "人工核实组",
}
TERMINAL = {"NEEDS_INFO", "COMPLETED", "FAILED", "STALE", "DLQ"}


def packed_knowledge(row):
    return {
        "id": row["id"],
        "ticketId": row["ticket_id"],
        "title": row["title"],
        "content": row["content"],
        "status": row["status"],
        "version": row["version"],
        "createdAt": row["created_at"],
        "indexStatus": row["index_status"],
        "indexError": row["index_error"],
    }


class TicketService:
    def __init__(self, db, settings):
        self.db, self.settings = db, settings

    def _ticket(self, conn, ticket_id, owner):
        row = (
            conn.execute(
                select(tickets).where(
                    tickets.c.id == ticket_id, tickets.c.owner_id == owner
                )
            )
            .mappings()
            .first()
        )
        if not row:
            raise Problem("TicketNotFound", "未找到可访问的工单。", 404)
        return dict(row)

    def _summary(self, row, analysis_status=None):
        return {
            "id": row["id"],
            "title": row["title"],
            "deviceModel": row["device_model"],
            "softwareVersion": row["software_version"],
            "deviceFamily": row.get("device_family") or "learning",
            "connectionType": row.get("connection_type") or "",
            "clientPlatform": row.get("client_platform") or "",
            "errorCode": row.get("error_code") or "",
            "status": row["status"],
            "version": row["version"],
            "assignedTeam": row["assigned_team"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "analysisStatus": analysis_status,
        }

    def _analysis(self, event):
        if not event:
            return None
        result = event["result"] or {}
        started = event["first_started_at"]
        default_status = (
            "RUNNING"
            if event["status"] == "RUNNING"
            else "SKIPPED"
            if event["status"] in TERMINAL
            else "QUEUED"
        )
        stages = [("extractor", "受理"), ("diagnostician", "研判")]
        if self.settings.workflow_variant == "single":
            stages = [("single", "综合诊断")]
        elif self.settings.workflow_variant == "three":
            stages.insert(1, ("evidence", "查证"))
        elif self.settings.workflow_variant == "legacy":
            stages = [("extractor", "内容提取"), ("diagnostician", "诊断处理")]
        roles = result.get("agents") or [
            {
                "id": key,
                "label": label,
                "status": default_status,
                "modelCalls": 0,
                "toolCalls": 0,
            }
            for key, label in stages
        ]
        trace = event["trace"] or []
        for role in roles:
            role["modelCalls"] = sum(
                t.get("agent") == role["id"]
                and t["type"] == "model"
                and t["status"] == "STARTED"
                for t in trace
            )
            role["toolCalls"] = sum(
                t.get("agent") == role["id"]
                and t["type"] == "tool"
                and t["status"] == "STARTED"
                for t in trace
            )
        return {
            "id": event["id"],
            "status": event["status"],
            "ticketVersion": event["ticket_version"],
            "planVersion": 1,
            "terminal": event["status"] in TERMINAL,
            "attempts": event["attempts"],
            "extraction": result.get("extraction"),
            "plan": result.get("plan"),
            "evidence": result.get("evidence", []),
            "skill": result.get("skill"),
            "sourceRefs": result.get("sourceRefs", []),
            "workflowVariant": result.get("workflowVariant", self.settings.workflow_variant),
            "agents": roles,
            "trace": trace,
            "rawOutputs": event["raw_outputs"] or [],
            "budget": {
                "modelCalls": event["model_calls"],
                "toolCalls": event["tool_calls"],
                "maxModelCalls": self.settings.max_model_calls,
                "maxToolCalls": self.settings.max_tool_calls,
                "elapsedMs": result.get(
                    "elapsedMs",
                    round((time.time() - started) * 1000) if started else None,
                ),
                "deadlineSeconds": self.settings.deadline_seconds,
            },
            "error": event["error"],
            "modelMode": event["snapshot"]["modes"]["model"],
            "retrievalMode": event["snapshot"]["modes"]["retrieval"],
            "embeddingMode": event["snapshot"]["modes"]["embedding"],
        }

    def _detail(self, conn, ticket_id, owner):
        row = self._ticket(conn, ticket_id, owner)
        event = (
            conn.execute(select(events).where(events.c.id == row["active_event_id"]))
            .mappings()
            .first()
        )
        ticket = {
            **self._summary(row, event["status"] if event else None),
            "diagnosticChecks": check_policy.facts(conn, row['id']),
            "description": row["description"],
            "resolution": row["resolution"],
        }
        actions = conn.execute(
            select(activity)
            .where(activity.c.ticket_id == ticket_id)
            .order_by(activity.c.id)
        ).mappings()
        records = conn.execute(
            select(knowledge)
            .where(knowledge.c.ticket_id == ticket_id)
            .order_by(knowledge.c.id)
        ).mappings()
        return {
            "ticket": ticket,
            "analysis": self._analysis(event),
            "activity": [
                {
                    "id": r["id"],
                    "action": r["action"],
                    "message": r["message"],
                    "createdAt": r["created_at"],
                }
                for r in actions
            ],
            "knowledge": [packed_knowledge(r) for r in records],
        }

    def detail(self, ticket_id, owner):
        with self.db.engine.connect() as conn:
            return self._detail(conn, ticket_id, owner)

    def list(self, owner):
        with self.db.engine.connect() as conn:
            rows = conn.execute(
                select(tickets)
                .where(tickets.c.owner_id == owner)
                .order_by(tickets.c.updated_at.desc(), tickets.c.id.desc())
                .limit(200)
            ).mappings()
            items = []
            for row in rows:
                state = conn.execute(
                    select(events.c.status).where(events.c.id == row["active_event_id"])
                ).scalar_one_or_none()
                items.append(self._summary(row, state))
            return {"items": items}

    def _log(self, conn, ticket_id, action, message):
        conn.execute(
            insert(activity).values(
                ticket_id=ticket_id, action=action, message=message, created_at=now()
            )
        )

    def _idempotent(self, conn, owner, scope, payload):
        key = hashlib.sha256(
            f"{owner}:{scope}:{payload.requestId}".encode()
        ).hexdigest()
        fields = payload.model_dump()
        defaults = {"deviceFamily": "learning", "connectionType": "" if scope == "create" else None,
                    "clientPlatform": "" if scope == "create" else None,
                    "errorCode": "" if scope == "create" else None}
        for field, default in defaults.items():
            if field in fields and fields[field] == default:
                del fields[field]
        digest = hashlib.sha256(
            json.dumps(
                fields, sort_keys=True, ensure_ascii=False
            ).encode()
        ).hexdigest()
        row = (
            conn.execute(select(idempotency).where(idempotency.c.key == key))
            .mappings()
            .first()
        )
        if row and row["input_hash"] != digest:
            raise Problem("RequestConflict", "同一请求编号不能用于不同内容。", 409)
        return key, digest, row["response"] if row else None

    def _remember(self, conn, key, digest, response):
        conn.execute(
            insert(idempotency).values(key=key, input_hash=digest, response=response)
        )
        return response

    def _check(self, row, payload, status):
        if row["version"] != payload.expectedVersion:
            raise Problem("VersionConflict", "工单已经更新，请刷新后确认。", 409)
        if row["status"] != status:
            raise Problem("StateConflict", "当前工单状态不允许此操作。", 409)

    def _cas(self, conn, row, **values):
        values.update(version=row["version"] + 1, updated_at=now())
        changed = conn.execute(
            update(tickets)
            .where(tickets.c.id == row["id"], tickets.c.version == row["version"])
            .values(**values)
        )
        if changed.rowcount != 1:
            raise Problem("VersionConflict", "工单已被其他操作更新。", 409)

    def _enqueue(self, conn, row):
        event_id = str(uuid.uuid4())
        snapshot = {
            **self._summary(row),
            "diagnosticChecks": check_policy.facts(conn, row['id']),
            "description": row["description"],
            "ownerId": row["owner_id"],
            "profile": self.settings.profile(),
            "modes": {
                "model": self.settings.model_mode,
                "retrieval": self.settings.retrieval_mode,
                "embedding": self.settings.embedding_mode,
            },
        }
        conn.execute(
            insert(events).values(
                id=event_id,
                ticket_id=row["id"],
                ticket_version=row["version"],
                snapshot=snapshot,
                status="QUEUED",
                attempts=0,
                lease_until=0,
                next_at=0,
                model_calls=0,
                tool_calls=0,
                trace=[],
                raw_outputs=[],
                created_at=now(),
                updated_at=now(),
            )
        )
        payload = {
            "schema": "hm.ticket.v1",
            "eventId": event_id,
            "ticketId": row["id"],
            "ticketVersion": row["version"],
            "stage": "ANALYZE",
        }
        conn.execute(
            insert(outbox).values(
                id=event_id, payload=payload, status="PENDING", attempts=0, next_at=0
            )
        )
        conn.execute(
            update(tickets)
            .where(tickets.c.id == row["id"])
            .values(active_event_id=event_id)
        )
        self._log(conn, row["id"], "ANALYSIS_QUEUED", "已记录分析事件，等待后台处理。")
        return event_id

    def create(self, owner, payload):
        if payload.deviceFamily == "printer" and self.settings.workflow_variant == "legacy":
            raise Problem("UnsupportedDeviceFamily", "打印机需要启用多品类诊断流程。", 422)
        with self.db.engine.begin() as conn:
            key, digest, cached = self._idempotent(conn, owner, "create", payload)
            if cached:
                return cached
            values = {
                "owner_id": owner,
                "title": payload.title,
                "description": payload.description,
                "device_model": payload.deviceModel,
                "software_version": payload.softwareVersion,
                "device_family": payload.deviceFamily,
                "connection_type": payload.connectionType,
                "client_platform": payload.clientPlatform,
                "error_code": payload.errorCode,
                "status": "OPEN",
                "version": 1,
                "created_at": now(),
                "updated_at": now(),
            }
            ticket_id = conn.execute(
                insert(tickets).values(**values)
            ).inserted_primary_key[0]
            self._log(conn, ticket_id, "CREATED", "客服创建工单。")
            self._enqueue(conn, {"id": ticket_id, **values, "assigned_team": None})
            return self._remember(
                conn, key, digest, self._detail(conn, ticket_id, owner)
            )

    def supplement(self, ticket_id, owner, payload):
        with self.db.engine.begin() as conn:
            key, digest, cached = self._idempotent(
                conn, owner, f"supplement:{ticket_id}", payload
            )
            if cached:
                return cached
            row = self._ticket(conn, ticket_id, owner)
            self._check(row, payload, "OPEN")
            description = (row["description"] + "\n补充：" + payload.content)[-16000:]
            values = {"description": description}
            if payload.deviceModel is not None:
                values["device_model"] = payload.deviceModel
            if payload.softwareVersion is not None:
                values["software_version"] = payload.softwareVersion
            for field, column in (
                ("connectionType", "connection_type"), ("clientPlatform", "client_platform"),
                ("errorCode", "error_code"),
            ):
                value = getattr(payload, field)
                if value is not None:
                    values[column] = value
            self._cas(conn, row, **values)
            row = self._ticket(conn, ticket_id, owner)
            self._enqueue(conn, row)
            self._log(
                conn,
                ticket_id,
                "SUPPLEMENTED",
                "客服补充信息，已创建新版本分析；旧结果不可覆盖。",
            )
            return self._remember(
                conn, key, digest, self._detail(conn, ticket_id, owner)
            )

    def retry(self, ticket_id, owner, payload):
        with self.db.engine.begin() as conn:
            key, digest, cached = self._idempotent(
                conn, owner, f"retry:{ticket_id}", payload
            )
            if cached:
                return cached
            row = self._ticket(conn, ticket_id, owner)
            self._check(row, payload, "OPEN")
            old = (
                conn.execute(
                    select(events).where(events.c.id == row["active_event_id"])
                )
                .mappings()
                .first()
            )
            if old and old["status"] not in {"FAILED", "DLQ", "STALE"}:
                raise Problem(
                    "RetryNotAllowed",
                    "处理中或已完成的分析不能重复发起；缺信息请补充。",
                    409,
                )
            if (
                old
                and conn.execute(
                    select(provider_calls.c.id)
                    .where(provider_calls.c.event_id == old["id"])
                    .limit(1)
                ).first()
            ):
                if not getattr(payload, "acknowledgeNewProviderRequest", False):
                    raise Problem(
                        "RequestConfirmationRequired",
                        "原供应商请求可能已执行或计费；请明确确认新建分析可能再次计费。",
                        409,
                    )
            self._cas(conn, row)
            row = self._ticket(conn, ticket_id, owner)
            self._enqueue(conn, row)
            self._log(
                conn, ticket_id, "RETRIED", "人工重试创建独立新事件，原失败记录保留。"
            )
            return self._remember(
                conn, key, digest, self._detail(conn, ticket_id, owner)
            )

    def adopt(self, ticket_id, owner, payload):
        with self.db.engine.begin() as conn:
            key, digest, cached = self._idempotent(
                conn, owner, f"adopt:{ticket_id}", payload
            )
            if cached:
                return cached
            row = self._ticket(conn, ticket_id, owner)
            self._check(row, payload, "OPEN")
            event = (
                conn.execute(
                    select(events).where(events.c.id == row["active_event_id"])
                )
                .mappings()
                .first()
            )
            if (
                not event
                or event["id"] != payload.analysisId
                or payload.planVersion != 1
                or event["ticket_version"] != row["version"]
                or event["status"] != "COMPLETED"
            ):
                raise Problem(
                    "StalePlan", "方案不属于当前工单版本，请刷新后核对。", 409
                )
            result = event["result"] or {}
            if not result.get("validated") or not result.get("plan"):
                raise Problem("UnverifiedPlan", "方案未通过程序校验。", 409)
            verify_references(self._summary(row), result.get("sourceRefs", []))
            checks = result["plan"].get("historyChecks", [])
            ticket = {**self._summary(row), "ownerId": owner, "description": row["description"],
                      "diagnosticChecks": check_policy.facts(conn, row['id'])}
            if not paper_memory.validate(conn, ticket, checks):
                raise Problem("StalePaperMemory", "历史核对项的来源或适用范围已变化。", 409)
            for evidence in result.get("evidence", []):
                current = conn.execute(
                    select(knowledge).where(
                        knowledge.c.id == evidence["id"],
                        knowledge.c.status == "APPROVED",
                        knowledge.c.version == evidence["version"],
                        or_(
                            knowledge.c.owner_id.is_(None),
                            knowledge.c.owner_id == owner,
                        ),
                    )
                ).first()
                if not current:
                    raise Problem(
                        "StaleEvidence", "采纳前知识依据发生变化，请重新核实。", 409
                    )
            fixed_skill = result.get("skill")
            if fixed_skill:
                active = conn.execute(
                    select(func.max(skills.c.version)).where(
                        skills.c.key == fixed_skill["key"], skills.c.published == True
                    )
                ).scalar_one()
                fixed_row = (
                    conn.execute(
                        select(skills).where(
                            skills.c.key == fixed_skill["key"],
                            skills.c.version == fixed_skill["version"],
                            skills.c.published == True,
                        )
                    )
                    .mappings()
                    .first()
                )
                if (
                    not fixed_row
                    or active != fixed_skill["version"]
                    or hashlib.sha256(fixed_row["content"].encode()).hexdigest()
                    != fixed_skill.get("hash")
                ):
                    raise Problem(
                        "StaleSkill",
                        "SOP版本已更新、停用或正文变化，请重新核实方案。",
                        409,
                    )
            if result.get("workflowVariant") in {"single", "two", "three"} and result["plan"]["needsHuman"]:
                team = "人工核实组"
            elif row.get("device_family") == "printer":
                category = result["extraction"]["category"]
                team = "打印机网络支持组" if category == "NETWORK" else "打印机设备支持组"
            else:
                team = TEAMS[result["extraction"]["category"]]
            self._cas(conn, row, status="ASSIGNED", assigned_team=team)
            self._log(
                conn,
                ticket_id,
                "ADOPTED",
                f"客服人工采纳方案，程序按分类映射派给{team}。",
            )
            return self._remember(
                conn, key, digest, self._detail(conn, ticket_id, owner)
            )

    def resolve(self, ticket_id, owner, payload):
        with self.db.engine.begin() as conn:
            key, digest, cached = self._idempotent(
                conn, owner, f"resolve:{ticket_id}", payload
            )
            if cached:
                return cached
            row = self._ticket(conn, ticket_id, owner)
            self._check(row, payload, "ASSIGNED")
            self._cas(conn, row, status="RESOLVED", resolution=payload.resolution)
            conn.execute(
                insert(knowledge).values(
                    ticket_id=ticket_id,
                    owner_id=owner,
                    title=row["title"],
                    content="问题："
                    + row["description"]
                    + "\n人工确认的处理记录："
                    + payload.resolution,
                    problem_context=row["description"],
                    resolution_text=payload.resolution,
                    status="PENDING",
                    version=1,
                    index_status="NOT_APPROVED",
                    created_at=now(),
                )
            )
            self._log(
                conn,
                ticket_id,
                "RESOLVED",
                "人工关闭工单；处理经验待审核，尚未进入检索。",
            )
            return self._remember(
                conn, key, digest, self._detail(conn, ticket_id, owner)
            )
