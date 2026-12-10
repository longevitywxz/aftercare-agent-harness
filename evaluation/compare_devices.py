"""Pair both graphs on a frozen set, through real TicketService and Runtime."""

import argparse
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import platform
import statistics
import sys
import time

from sqlalchemy import select

from backend.analysis.runtime import Runtime
from backend.config import Settings
from backend.contracts import CreateTicket, Supplement
from backend.db import Database, events, provider_calls
from backend.infra.queueing import build_queue
from backend.tickets.service import TicketService


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "evaluation/device_cases.json"


def dump(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


class HarnessRun:
    def __init__(self, directory, settings):
        path = directory / (settings.workflow_variant + ".sqlite")
        self.settings = replace(settings, database_url="sqlite:///" + path.as_posix())
        self.db = Database(self.settings.database_url)
        self.db.init(self.settings)
        self.queue = build_queue(self.db, self.settings)
        self.runtime = Runtime(self.db, self.settings, self.queue)
        self.service = TicketService(self.db, self.settings)

    def run(self, case):
        began = time.perf_counter()
        body = CreateTicket(**case["ticket"], requestId=case["id"] + "-create")
        detail = self.service.create(1, body)
        ticket_id = detail["ticket"]["id"]
        turns = [self.analyze(ticket_id)]
        if case["supplement"]:
            self.service.supplement(ticket_id, 1, Supplement(
                **case["supplement"], requestId=case["id"] + "-supplement", expectedVersion=1,
            ))
            turns.append(self.analyze(ticket_id))
        last = turns[-1]
        correct = self.score(case, turns)
        return {
            "id": case["id"], "family": case["ticket"]["deviceFamily"],
            "variant": self.settings.workflow_variant, "mode": self.settings.model_mode,
            "status": last["status"], "topic": (last.get("extraction") or {}).get("topic"),
            "sourceIds": [r["id"] for r in last["sourceRefs"]],
            "expectedAny": case["expectedAny"], "expectedMode": case["mode"],
            "correct": correct, "turns": turns,
            "wallMs": round((time.perf_counter()-began)*1000, 2),
            "executionMs": sum(row["runMs"] for row in turns),
            "queueMs": sum(row["queueMs"] for row in turns),
            "modelCalls": sum(row["budget"]["modelCalls"] for row in turns),
            "toolCalls": sum(row["budget"]["toolCalls"] for row in turns),
            "serviceCalls": dict(Counter(call["service"] for turn in turns for call in turn["providerCalls"])),
            "promptTokens": sum(entry.get("promptTokens") or 0 for turn in turns for entry in turn["trace"]),
            "outputTokens": sum(entry.get("outputTokens") or 0 for turn in turns for entry in turn["trace"]),
        }

    def analyze(self, ticket_id):
        for _ in range(4):
            self.runtime.tick()
            detail = self.service.detail(ticket_id, 1)
            analysis = detail["analysis"]
            if analysis["terminal"]:
                with self.db.engine.connect() as conn:
                    event = conn.execute(select(events).where(events.c.id == analysis["id"])).mappings().one()
                    calls = conn.execute(select(provider_calls.c.agent, provider_calls.c.service,
                                               provider_calls.c.status).where(
                        provider_calls.c.event_id == analysis["id"])).mappings().all()
                began = event["first_started_at"]
                created = datetime.fromisoformat(event["created_at"]).timestamp()
                ended = datetime.fromisoformat(event["updated_at"]).timestamp()
                return {**analysis, "providerCalls": list(map(dict, calls)),
                        "runMs": max(0, round((ended-began)*1000, 2)) if began else 0,
                        "queueMs": max(0, round((began-created)*1000, 2)) if began else 0}
        raise RuntimeError("Queued fixture did not terminate within four worker ticks")

    @staticmethod
    def score(case, turns):
        last = turns[-1]
        data = last["extraction"] or {}
        refs = last["sourceRefs"]
        result = last["plan"] or {}
        disposition = "missing" if last["status"] == "NEEDS_INFO" else (
            "failed" if last["status"] != "COMPLETED" else "human" if result.get("needsHuman") else "advice"
        )
        expected = set(case["expectedAny"])
        grounded = not expected or bool(expected & {ref["id"] for ref in refs})
        scope_ok = all(ref["family"] == case["ticket"]["deviceFamily"] for ref in refs)
        missing_ok = sorted(data.get("missingFields", [])) == sorted(case["missing"])
        first_ok = (not case["supplement"] or (
            turns[0]["status"] == "NEEDS_INFO"
            and sorted((turns[0]["extraction"] or {}).get("missingFields", [])) == sorted(case["firstMissing"])
            and last["ticketVersion"] == turns[0]["ticketVersion"] + 1
        ))
        topic_ok = case["mode"] == "missing" or data.get("topic") == case["topic"]
        supported_steps = not refs or result.get("steps") == [ref["action"] for ref in refs]
        return {"all": all([disposition == case["mode"], grounded, scope_ok, missing_ok, first_ok,
                            topic_ok, supported_steps]),
                "disposition": disposition == case["mode"], "referenceHit": grounded,
                "scope": scope_ok, "missing": missing_ok, "firstTurn": first_ok,
                "topic": topic_ok, "supportedSteps": supported_steps}

    def close(self):
        self.queue.close()
        self.db.engine.dispose()


def p95(values):
    return round(statistics.quantiles(values, n=20, method="inclusive")[-1], 2) if len(values)>1 else values[0]


def summarize(rows, variants):
    def group(part):
        if not part:
            return {"cases": 0}
        answerable = [row for row in part if row["expectedAny"]]
        latency = [row["wallMs"] for row in part]
        return {
            "cases": len(part), "pass": sum(row["correct"]["all"] for row in part),
            "disposition": sum(row["correct"]["disposition"] for row in part),
            "topic": sum(row["correct"]["topic"] for row in part),
            "sourceHits": sum(row["correct"]["referenceHit"] for row in answerable),
            "sourceEligibleCases": len(answerable),
            "scopeLeaks": sum(not row["correct"]["scope"] for row in part),
            "failedEvents": sum(t["status"] in {"FAILED", "DLQ"} for row in part for t in row["turns"]),
            "medianMs": round(statistics.median(latency), 2), "p95Ms": p95(latency),
            "executionP95Ms": p95([row["executionMs"] for row in part]),
            "queueP95Ms": p95([row["queueMs"] for row in part]),
            "modelCalls": sum(row["modelCalls"] for row in part),
            "toolCalls": sum(row["toolCalls"] for row in part),
            "services": dict(Counter(call["service"] for row in part for t in row["turns"] for call in t["providerCalls"])),
            "promptTokens": sum(row["promptTokens"] for row in part),
            "outputTokens": sum(row["outputTokens"] for row in part),
        }
    result = {}
    for variant in variants:
        part = [row for row in rows if row["variant"] == variant]
        result[variant] = {"all": group(part), "learning": group([r for r in part if r["family"] == "learning"]),
                           "printer": group([r for r in part if r["family"] == "printer"])}
    baseline = {r["id"]: r["correct"]["all"] for r in rows if r["variant"] == variants[0]}
    candidate = {r["id"]: r["correct"]["all"] for r in rows if r["variant"] == variants[1]}
    result["pairs"] = {"improved": [k for k in baseline if not baseline[k] and candidate[k]],
                       "regressed": [k for k in baseline if baseline[k] and not candidate[k]],
                       "both_pass": [k for k in baseline if baseline[k] and candidate[k]],
                       "both_fail": [k for k in baseline if not baseline[k] and not candidate[k]]}
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--name", required=True)
    p.add_argument("--mode", choices=("demo", "local"), default="demo")
    p.add_argument("--only", help="comma separated smoke case IDs")
    p.add_argument("--fixture", type=Path, default=FIXTURE)
    p.add_argument("--variants", nargs=2, choices=("single", "two", "three"), default=("two", "three"))
    args = p.parse_args()
    out = ROOT / "runs" / args.name
    out.mkdir(parents=True)
    if len(set(args.variants)) != 2:
        p.error("Choose two different variants")
    data = args.fixture.read_bytes()
    cases = json.loads(data)
    if args.only:
        cases = [r for r in cases if r["id"] in args.only.split(",")]
    settings = Settings(model_mode=args.mode, model_base_url="http://127.0.0.1:21527",
                        model_name="course-qwen3:0.6b", max_model_calls=8, max_tool_calls=5)
    manifest = {"status": "running", "started": datetime.now(timezone.utc).isoformat(),
                "command": sys.argv, "fixtureSha256": sha256(data).hexdigest(),
                "backendSha256": {
                    str(path.relative_to(ROOT)).replace("\\", "/"): sha256(path.read_bytes()).hexdigest()
                    for path in sorted((ROOT / "backend").rglob("*.py"))},
                "platform": platform.platform(), "python": platform.python_version(),
                "mode": args.mode, "variants": args.variants,
                "caseIds": [c["id"] for c in cases], "model": settings.model_name,
                "maxCallsPerEvent": settings.max_model_calls, "maxToolsPerEvent": settings.max_tool_calls,
                "deadlineSeconds": settings.deadline_seconds, "queueMode": settings.queue_mode,
                "retrievalMode": settings.retrieval_mode, "paidProviderRequestsEnabled": False}
    dump(out/"manifest.json", manifest)
    runners, results = {}, []
    try:
        for mode in args.variants:
            runners[mode] = HarnessRun(out, replace(settings, workflow_variant=mode))
        with (out/"cases.jsonl").open("w", encoding="utf-8") as log:
            for i, case in enumerate(cases):
                order = args.variants if i%2 == 0 else args.variants[::-1]
                for variant in order:
                    row = runners[variant].run(case)
                    results.append(row)
                    log.write(json.dumps(row, ensure_ascii=False) + "\n")
                    log.flush()
                    print(case["id"], variant, row["status"], row["topic"], row["sourceIds"],
                          row["correct"]["all"], row["wallMs"], flush=True)
        dump(out/"summary.json", summarize(results, args.variants))
        manifest["status"] = "completed"
    except Exception as exc:
        manifest.update(status="failed", error=repr(exc))
        raise
    finally:
        for runner in runners.values():
            runner.close()
        dump(out/"manifest.json", manifest)


if __name__ == "__main__":
    main()
