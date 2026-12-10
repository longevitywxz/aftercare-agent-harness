from sqlalchemy import select, update
from ..db import knowledge, users
from ..contracts import Problem
from ..tickets.service import TicketService, packed_knowledge
from . import paper_memory


class KnowledgeService(TicketService):
    def review(self, knowledge_id, owner, payload):
        with self.db.engine.begin() as conn:
            if payload.decision == "APPROVE" and self.settings.paper_memory_mode == "wiki":
                conn.execute(select(users.c.id).where(users.c.id == owner).with_for_update()).first()
            key, digest, cached = self._idempotent(
                conn, owner, f"knowledge:{knowledge_id}", payload
            )
            if cached:
                return cached
            row = (
                conn.execute(
                    select(knowledge).where(
                        knowledge.c.id == knowledge_id, knowledge.c.owner_id == owner
                    )
                )
                .mappings()
                .first()
            )
            if not row:
                raise Problem("KnowledgeNotFound", "未找到可审核的处理经验。", 404)
            if row["status"] != "PENDING":
                raise Problem(
                    "AlreadyReviewed", "该经验已经审核，不能重复改变结果。", 409
                )
            status = "APPROVED" if payload.decision == "APPROVE" else "REJECTED"
            changed = conn.execute(
                update(knowledge)
                .where(knowledge.c.id == knowledge_id, knowledge.c.status == "PENDING")
                .values(
                    status=status,
                    reviewed_by=owner,
                    index_status="PENDING" if status == "APPROVED" else "NOT_APPROVED",
                )
            )
            if changed.rowcount != 1:
                raise Problem("ReviewConflict", "经验已被审核，请刷新。", 409)
            if status == "APPROVED" and self.settings.paper_memory_mode == "wiki":
                paper_memory.refresh(conn, owner)
            self._log(
                conn,
                row["ticket_id"],
                "KNOWLEDGE_" + status,
                "人工审核处理经验：" + status,
            )
            result = packed_knowledge(
                conn.execute(select(knowledge).where(knowledge.c.id == knowledge_id))
                .mappings()
                .one()
            )
            return self._remember(conn, key, digest, result)
