import time
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from .config import Settings
from .db import Database, workers
from .contracts import Problem
from .auth.router import router as auth_router
from .tickets.router import router as tickets_router
from .tickets.service import TicketService
from .knowledge.router import router as knowledge_router
from .knowledge.service import KnowledgeService
from .agents.devices import PRINTER_MODELS


def create_app(settings=None, db=None):
    from .knowledge import checks  # Register the additive table before create_all.
    settings = settings or Settings.from_env()
    db = db or Database(settings.database_url)
    db.init(settings)
    app = FastAPI(title="多品类终端设备售后诊断", version="2.0")
    app.state.settings = settings
    app.state.db = db
    app.state.tickets = TicketService(db, settings)
    app.state.knowledge = KnowledgeService(db, settings)

    @app.exception_handler(Problem)
    async def problem_handler(request: Request, error: Problem):
        return JSONResponse(status_code=error.status, content={"error": error.json()})

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, error: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "InvalidInput",
                    "message": "输入字段不符合要求，请检查长度和必填项。",
                    "retryable": False,
                },
                "fields": [str(e["loc"][-1]) for e in error.errors()],
            },
        )

    @app.exception_handler(IntegrityError)
    async def conflict_handler(request: Request, error: IntegrityError):
        return JSONResponse(
            status_code=409,
            content={
                "error": {
                    "code": "ConcurrentWrite",
                    "message": "并发写入冲突，请用原请求编号读取或重试。",
                    "retryable": True,
                }
            },
        )

    @app.get("/api/health")
    def health():
        with db.engine.connect() as conn:
            row = (
                conn.execute(
                    select(workers).order_by(workers.c.heartbeat_at.desc()).limit(1)
                )
                .mappings()
                .first()
            )
        return {
            "application": "hm-ticket-harness",
            "modelMode": settings.model_mode,
            "workflowVariant": settings.workflow_variant,
            "queueMode": settings.queue_mode,
            "retrievalMode": settings.retrieval_mode,
            "embeddingMode": settings.embedding_mode,
            "providerRequestsAllowed": settings.provider_requests_allowed,
            "worker": {
                "status": "ONLINE"
                if row and time.time() - row["heartbeat_at"] < 15
                else "STALE"
                if row
                else "NOT_STARTED",
                "message": "近期收到后台心跳。"
                if row and time.time() - row["heartbeat_at"] < 15
                else "心跳较旧，可能仍在处理中，请核对工单状态。"
                if row
                else "尚未收到后台心跳。",
                "lastHeartbeat": row["heartbeat_at"] if row else None,
                "error": row["error"] if row else None,
            },
        }

    @app.get("/api/device-profiles")
    def device_profiles():
        profiles = [{"id": "learning", "name": "学习机"}]
        if settings.workflow_variant != "legacy":
            profiles.append({"id": "printer", "name": "Brother 联网打印机",
                             "models": [model.replace("HLL", "HL-L", 1) for model in sorted(PRINTER_MODELS)],
                             "connections": ["wifi", "ethernet"]})
        return profiles

    app.include_router(auth_router)
    app.include_router(tickets_router)
    from .tickets.observability import router as trace_router
    app.include_router(trace_router)
    app.include_router(knowledge_router)
    return app


def app_factory():
    return create_app()
