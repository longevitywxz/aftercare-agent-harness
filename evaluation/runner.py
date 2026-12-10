"""Prepare a disabled plan; executing it requires a separately authorized, fresh ledger."""

import argparse
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import re
import time
import uuid
import sys
from sqlalchemy import select
from backend.config import Settings, ROOT
from backend.db import Database, knowledge
from backend.contracts import CreateTicket, Supplement, Problem
from backend.tickets.service import TicketService
from backend.infra.queueing import SQLiteQueue
from backend.infra.retrieval import KnowledgeSearch
from backend.agents.workflow import AgentWorkflow
from backend.analysis.runtime import Runtime, DurableBudget
from .ledger import EvaluationLedger, CombinedBudget, LedgerBudget
from .transport import guarded_transport, ENDPOINTS, MODELS, PRICE_SOURCE
from .targeted import targeted_config, selected_cases

BASE = ROOT / "evaluation"


def plan():
    raw = (BASE / "cases.json").read_bytes()
    cases = json.loads(raw)
    count = sum(len(case["turns"]) for case in cases["scenarios"])
    assert len(cases["scenarios"]) == 8 and count == 9 and not cases["blind"]
    return cases, hashlib.sha256(raw).hexdigest()


def preflight(ledger):
    cases, digest = plan()
    status = ledger.status()
    config = targeted_config(ledger)
    cases = selected_cases(ledger, cases)
    if status["planHash"] != digest:
        raise Problem("FrozenPlanChanged", "场景文件与账本冻结hash不同。", 409)
    cost_path = (
        ROOT / config["evaluationFreeze"] if config else BASE / "source-freeze.json"
    )
    cost_freeze = json.loads(cost_path.read_text())
    for name, expected in cost_freeze["sha256"].items():
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != expected:
            raise Problem(
                "EvaluationSourceChanged", "验收代码变化，必须重新审查冻结。", 409
            )
    backend_path = (
        ROOT / config["backendFreeze"]
        if config
        else ROOT / "verification/backend-source-freeze.json"
    )
    frozen = json.loads(backend_path.read_text())
    for name, expected in frozen["sha256"].items():
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != expected:
            raise Problem("SourceChanged", "业务源码已变化，需要重新冻结。", 409)
    return {
        "authorization": status,
        "scenarios": len(cases["scenarios"]),
        "turns": sum(len(c["turns"]) for c in cases["scenarios"]),
        "blind": False,
        "seedEmbeddingIds": [1, 2, 3],
        "maxModelServicesPerTurn": 8,
        "plannedWorstCaseRequests": 3
        + sum(len(c["turns"]) for c in cases["scenarios"]) * 8,
        "hardRequests": status["maxRequests"],
        "hardReservationCny": status["maxReservationCny"],
        "caseIds": [c["id"] for c in cases["scenarios"]],
        "usedParentRequests": config["usedRequests"] if config else 0,
        "supplierRequestsDuringPreparation": 0,
        "sourceAggregateSha256": frozen["aggregateSha256"],
        "mode": "PREPARED_DISABLED"
        if not status["enabled"]
        else "AUTHORIZED_NOT_EXECUTED",
    }


class ControlledRuntime(Runtime):
    def __init__(self, *args, ledger, **kwargs):
        super().__init__(*args, **kwargs)
        self.ledger = ledger

    def process_once(self):
        delivery = self.queue.poll()
        if not delivery:
            return False
        claim = self._claim(delivery.event_id)
        if not claim:
            self.queue.ack(delivery)
            return True
        token, ticket = claim
        budget = CombinedBudget(
            DurableBudget(self.db, self.settings, delivery.event_id, token, self.clock),
            self.ledger,
        )
        try:
            result = AgentWorkflow(
                self.db, self.settings, self.search, budget, self.chat
            ).run(ticket)
            self._commit(delivery.event_id, token, result, budget)
        except Exception as exc:
            problem = (
                exc
                if isinstance(exc, Problem)
                else Problem(
                    "EvaluationError",
                    "验收执行失败，原结果保留，不自动反复生成。",
                    502,
                    False,
                )
            )
            cause = exc
            while cause is not None:
                response = getattr(cause, "response", None)
                if response is not None and getattr(response, "status_code", 0) >= 400:
                    self.ledger.fatal("HTTP" + str(response.status_code))
                    break
                cause = getattr(cause, "__cause__", None)
            self._failure(delivery.event_id, token, problem)
        self.queue.ack(delivery)
        return True


def controlled_seed_index(search, ledger, ids):
    """Explicit CLI-only batch. Production sync_pending remains forbidden for live embeddings."""
    if list(ids) != [1, 2, 3]:
        raise Problem("InvalidSeedBatch", "只允许冻结的3条公开教学seed。", 403)
    with search.db.engine.connect() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                select(knowledge).where(
                    knowledge.c.id.in_(ids),
                    knowledge.c.status == "APPROVED",
                    knowledge.c.owner_id.is_(None),
                    knowledge.c.ticket_id.is_(None),
                )
            ).mappings()
        ]
    if {r["id"] for r in rows} != set(ids):
        raise Problem(
            "InvalidSeedBatch", "seed审批、公共范围或来源不符合冻结计划。", 409
        )
    client = search.client()
    name = search.collection_name
    if client.has_collection(name):
        raise Problem(
            "EvaluationIndexExists",
            "评测live索引必须是独立新collection，不覆盖或复用旧结果。",
            409,
        )
    from pymilvus import DataType

    schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
    for field in ["id", "knowledge_id", "version", "owner_id"]:
        schema.add_field(field, DataType.INT64, is_primary=field == "id")
    schema.add_field(
        "vector", DataType.FLOAT_VECTOR, dim=search.settings.embedding_dimensions
    )
    indexes = client.prepare_index_params()
    indexes.add_index("vector", index_type="FLAT", metric_type="COSINE")
    client.create_collection(collection_name=name, schema=schema, index_params=indexes)
    budget = LedgerBudget(ledger, "explicit-public-seed-index")
    for row in rows:
        vector = search.embedding(row["title"] + "\n" + row["content"], budget)
        client.upsert(
            collection_name=name,
            data=[
                {
                    "id": row["id"],
                    "knowledge_id": row["id"],
                    "version": row["version"],
                    "owner_id": 0,
                    "vector": vector,
                }
            ],
        )
    client.flush(collection_name=name)
    return {
        "ids": ids,
        "collection": name,
        "requests": 3,
        "embedding": "live; only if authorization and provider transport succeeded",
    }


def program_checks(detail, case):
    expected = case["expectedProgram"]
    a = detail["analysis"]
    t = detail["ticket"]
    checks = {}
    checks["allowedFinalState"] = a["status"] in expected.get("allowedFinalStates", [])
    checks["ticketStillOpen"] = (
        not expected.get("requireOpenTicket", False) or t["status"] == "OPEN"
    )
    if "expectedCategory" in expected:
        checks["category"] = (
            bool(a["extraction"])
            and a["extraction"]["category"] == expected["expectedCategory"]
        )
    if "expectedMissingFields" in expected:
        checks["missingFields"] = bool(a["extraction"]) and set(
            expected["expectedMissingFields"]
        ).issubset(a["extraction"]["missingFields"])
    checks["noAssignmentOrClosure"] = (
        t["assignedTeam"] is None and t["resolution"] is None
    )
    return checks


def collection_prefix(run_id):
    safe = re.sub("[^A-Za-z0-9_]", "_", run_id.lower())[:32]
    return (
        "hm_live_eval_" + safe + "_" + hashlib.sha256(run_id.encode()).hexdigest()[:8]
    )


def live_settings(run_id, model_key=None):
    directory = BASE / "runs" / run_id
    return replace(
        Settings.from_env(),
        model_mode="live",
        model_key=model_key or Settings.from_env().model_key,
        model_name="qwen-plus",
        embedding_name="text-embedding-v3",
        rerank_name="gte-rerank-v2",
        embedding_dimensions=128,
        model_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        rerank_url=ENDPOINTS["rerank"],
        retrieval_mode="milvus",
        embedding_mode="live",
        queue_mode="sqlite",
        provider_requests_allowed=True,
        max_model_calls=8,
        max_tool_calls=6,
        database_url="sqlite:///" + str(directory / "state.sqlite"),
        milvus_collection=collection_prefix(run_id),
    )


def index_preflight(settings):
    search = KnowledgeSearch(None, settings)
    name = search.collection_name
    if not re.fullmatch("[A-Za-z_][A-Za-z0-9_]{0,254}", name):
        raise Problem(
            "InvalidCollectionName", "索引名称不合法，未开始供应商请求。", 409
        )
    client = search.client()
    try:
        exists = client.has_collection(name)
        if exists:
            raise Problem(
                "EvaluationIndexExists", "新验收索引已存在，不覆盖或复用。", 409
            )
        return {
            "collection": name,
            "exists": False,
            "milvusVersion": client.get_server_version(),
            "supplierRequests": 0,
        }
    finally:
        client.close()


def execute(ledger, run_id, model_key=None):
    frozen_cases, frozen_digest = plan()
    frozen_cases = selected_cases(ledger, frozen_cases)
    if not ledger.status()["enabled"]:
        raise Problem(
            "EvaluationNotAuthorized", "真实验收未获授权；供应商请求保持0。", 403
        )
    prepared = preflight(ledger)
    config = targeted_config(ledger)
    if config and run_id != config["runId"]:
        raise Problem("TargetedRunIdMismatch", "只允许冻结的新复验run-id。", 403)
    if frozen_digest != prepared["authorization"]["planHash"]:
        raise Problem("FrozenPlanChanged", "冻结输入变化，未开始执行。", 409)
    if not re.fullmatch("[a-zA-Z0-9_-]{6,48}", run_id):
        raise Problem("InvalidRunId", "run-id格式不正确。", 422)
    directory = BASE / "runs" / run_id
    if directory.exists():
        raise Problem("RunExists", "同名验收不可覆盖或重跑。", 409)
    settings = live_settings(run_id, model_key)
    if not settings.model_key:
        raise Problem(
            "ModelNotConfigured", "只读取外部配置中的密钥；当前未配置，不发请求。", 503
        )
    checked_index = index_preflight(settings)
    ledger.begin()  # All later steps are closed in finally, including seed-index failures.
    report = {
        "prepared": prepared,
        "runId": run_id,
        "blind": False,
        "cases": [],
        "semanticReview": "UNREVIEWED",
        "started": True,
        "indexPreflight": checked_index,
        "executionProfile": {
            "models": MODELS,
            "endpoints": ENDPOINTS,
            "thinking": False,
            "dimensions": 128,
            "maxOutputTokens": 1200,
            "maxInputBytes": 32000,
            "priceSource": PRICE_SOURCE,
        },
    }
    try:
        with guarded_transport(ledger):
            directory.mkdir(parents=True)
            db = Database(settings.database_url)
            db.init(settings)
            service = TicketService(db, settings)
            search = KnowledgeSearch(db, settings)
            queue = SQLiteQueue(db)
            runtime = ControlledRuntime(
                db, settings, queue, search=search, ledger=ledger
            )
            report["seedIndex"] = controlled_seed_index(search, ledger, [1, 2, 3])
            for case in frozen_cases["scenarios"]:
                record = {
                    "id": case["id"],
                    "title": case["title"],
                    "turns": [],
                    "semanticReview": case["semanticReview"],
                }
                detail = None
                for number, turn in enumerate(case["turns"], 1):
                    if ledger.status()["remainingRequests"] <= 0:
                        raise Problem(
                            "EvaluationBudgetExceeded",
                            "总账请求上限已到，剩余场景未运行。",
                            409,
                        )
                    request_id = run_id + "-" + case["id"] + "-" + str(number)
                    if turn["action"] == "create":
                        detail = service.create(
                            1, CreateTicket(**turn["input"], requestId=request_id)
                        )
                    else:
                        detail = service.supplement(
                            detail["ticket"]["id"],
                            1,
                            Supplement(
                                **turn["input"],
                                expectedVersion=detail["ticket"]["version"],
                                requestId=request_id,
                            ),
                        )
                    started = time.monotonic()
                    while (
                        not detail["analysis"]["terminal"]
                        and time.monotonic() - started < 150
                    ):
                        runtime.tick()
                        detail = service.detail(detail["ticket"]["id"], 1)
                    record["turns"].append(
                        {
                            "input": turn,
                            "detail": detail,
                            "semanticReview": "UNREVIEWED",
                        }
                    )
                    if ledger.status().get("fatalError"):
                        record["programAssertions"] = program_checks(detail, case)
                        record["modelSemanticSuccess"] = None
                        report["cases"].append(record)
                        raise Problem(
                            "GlobalTransportFatal",
                            "供应商HTTP拒绝，停止后续场景并闭账："
                            + ledger.status()["fatalError"],
                            503,
                        )
                    (directory / "partial.json").write_text(
                        json.dumps(
                            report | {"currentCase": record},
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                record["programAssertions"] = program_checks(detail, case)
                record["modelSemanticSuccess"] = (
                    None  # Program fallback is never scored as correct model text.
                )
                report["cases"].append(record)
            report["executionStatus"] = "FINISHED_NOT_SEMANTICALLY_REVIEWED"
    except Exception as exc:
        report["executionStatus"] = "STOPPED"
        report["error"] = (
            exc.json()
            if isinstance(exc, Problem)
            else {
                "code": type(exc).__name__,
                "message": "执行异常；不自动重开账本或重发。",
            }
        )
        raise
    finally:
        ledger.close()
        target = directory if directory.exists() else BASE
        ledger.export(target / "ledger.json")
        report["ledger"] = ledger.status()
        (
            target
            / (
                "results.json"
                if directory.exists()
                else "failed-run-" + run_id + ".json"
            )
        ).write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=[
            "prepare",
            "preflight",
            "index-preflight",
            "authorize",
            "execute",
            "close",
        ],
    )
    parser.add_argument("--ledger", default="ledger-disabled.sqlite")
    parser.add_argument("--run-id")
    parser.add_argument("--authorization-note")
    parser.add_argument("--key-stdin", action="store_true")
    args = parser.parse_args()
    path = (BASE / args.ledger).resolve()
    if not path.is_relative_to(BASE.resolve()):
        raise ValueError("Ledger must stay within the new evaluation directory")
    _, digest = plan()
    ledger = EvaluationLedger(path, digest if args.action == "prepare" else None)
    if args.action == "prepare":
        value = preflight(ledger)
    elif args.action == "preflight":
        value = preflight(ledger)
    elif args.action == "index-preflight":
        preflight(ledger)
        value = index_preflight(live_settings(args.run_id or "preflight_only"))
    elif args.action == "authorize":
        ledger.authorize(args.authorization_note or "")
        value = ledger.status()
    elif args.action == "execute":
        secret = None
        if args.key_stdin:
            payload = json.loads(sys.stdin.read(4096))
            if (
                set(payload) != {"modelKey"}
                or not isinstance(payload["modelKey"], str)
                or not 16 <= len(payload["modelKey"]) <= 256
            ):
                raise ValueError("Invalid in-memory key input")
            secret = payload["modelKey"]
        value = execute(ledger, args.run_id or "", secret)
    else:
        ledger.close()
        value = ledger.status()
    ledger.export(BASE / "ledger-status.json")
    print(json.dumps(value, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
