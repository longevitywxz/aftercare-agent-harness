"""Paired product acceptance for the paper-size history feature."""

import argparse
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json
import platform
from pathlib import Path

from sqlalchemy import insert, select

from backend.config import Settings
from backend.contracts import CreateTicket, Resolve, ReviewKnowledge
from backend.db import events, now, tickets, users
from backend.knowledge import paper_memory
from backend.knowledge.service import KnowledgeService
from evaluation.compare_devices import ROOT, HarnessRun, dump


MODES = ("titles", "cases", "wiki")
FIXTURE = ROOT / "evaluation" / "paper_memory_cases.json"


def seed(runner, fixture):
    review = KnowledgeService(runner.db, runner.settings)
    by_id = {}
    with runner.db.engine.begin() as conn:
        conn.execute(insert(users).values(id=2, username="isolated-test", password_hash=""))
    for i, row in enumerate(fixture["history"]):
        with runner.db.engine.begin() as conn:
            tid = conn.execute(insert(tickets).values(
                owner_id=1, title="历史纸张尺寸工单", description=row["symptom"],
                device_model="HL-L2460DW", device_family="printer", connection_type="wifi",
                status="ASSIGNED", version=1, created_at=now(), updated_at=now(),
            )).inserted_primary_key[0]
        detail = runner.service.resolve(tid, 1, Resolve(
            requestId=f"seed-close-{i}", expectedVersion=1, resolution=fixture["actions"][row["action"]],
        ))
        key = detail["knowledge"][0]["id"]
        review.review(key, 1, ReviewKnowledge(requestId=f"seed-review-{i}", decision="APPROVE"))
        by_id[key] = row["action"]
    return by_id


def run(runner, case, fixture, sources, mode):
    owner = case.get("owner", 1)
    # The regular helper reads as owner 1. This case exercises the same worker under a second owner.
    detail = runner.service.create(owner, CreateTicket(
        title="打印机工单", description=case["text"], requestId=case["id"],
        deviceFamily="printer", deviceModel=case.get("model", "HL-L2460DW"),
        connectionType=case.get("connection", "wifi"), errorCode=case.get("errorCode", ""),
    ))
    tid = detail["ticket"]["id"]
    memory = {}
    if mode != "titles":
        with runner.db.engine.connect() as conn:
            ticket = conn.execute(select(events.c.snapshot).where(
                events.c.id == detail["analysis"]["id"])).scalar_one()
            if paper_memory.in_scope(ticket):
                memory = paper_memory.options(conn, ticket, mode)
    if owner == 1:
        result = runner.analyze(tid)
    else:
        for _ in range(4):
            runner.runtime.tick()
            result = runner.service.detail(tid, owner)["analysis"]
            if result["terminal"]:
                break
    plan = result["plan"] or {}
    checks = plan.get("historyChecks", [])
    actions = {words: key for key, words in fixture["actions"].items()}
    picked = {actions.get(check["action"], "unknown") for check in checks}
    expected = set(case["expected"])
    evidence = {row["id"] for row in result["evidence"]}
    grounded = all(check["sourceIds"] and all(
        key in evidence and sources.get(key) == actions.get(check["action"])
        for key in check["sourceIds"]
    ) for check in checks)
    handoff = (result.get("extraction") or {}).get("topic")
    refs = [source["id"] for source in result["sourceRefs"]]
    manual = (result["status"] == "COMPLETED" and plan.get("needsHuman") is False
              and case.get("source", "P6") in refs and (handoff == "supply" if case.get("source") else handoff == "paper"))
    return {
        "id": case["id"], "mode": mode, "status": result["status"], "refs": refs,
        "expected": sorted(expected), "picked": sorted(picked), "complete": picked == expected,
        "manual": manual, "grounded": grounded, "contextTokens": sum(
            t.get("promptTokens") or 0 for t in result["trace"]),
        "modelCalls": result["budget"]["modelCalls"],
        "inScope": case.get("inScope", bool(expected)),
        "candidateActions": {key: actions.get(entry["action"], "unknown")
                             for key, entry in memory.items()},
        "result": result,
    }


def summarize(results, modes=MODES):
    summary = {}
    for mode in modes:
        rows = [row for row in results if row["mode"] == mode]
        relevant = [row for row in rows if row["inScope"]]
        scope_controls = [row for row in rows if not row["inScope"]]
        summary[mode] = {
            "fullApplicable": sum(r["complete"] and r["manual"] and r["grounded"] for r in relevant),
            "applicable": len(relevant), "scopeControlsPassed": sum(
                r["complete"] and r["manual"] for r in scope_controls),
            "scopeControls": len(scope_controls), "manualPassed": sum(r["manual"] for r in rows),
            "allGrounded": all(r["grounded"] for r in rows),
            "modelCalls": sum(r["modelCalls"] for r in rows),
            "contextTokens": sum(r["contextTokens"] for r in rows),
            "failed": dict(Counter(r["status"] for r in rows if r["status"] != "COMPLETED")),
        }
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    parser.add_argument("--modes", nargs="+", choices=MODES, default=MODES)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    modes = tuple(args.modes)
    if len(set(modes)) != len(modes):
        parser.error("modes must be distinct")
    out = ROOT / "runs" / args.name
    out.mkdir(parents=True)
    fixture = json.loads(FIXTURE.read_bytes())
    if args.fixture != FIXTURE:
        fixture["cases"] = json.loads(args.fixture.read_bytes())
    settings = Settings(workflow_variant="two", model_mode="local", provider_requests_allowed=False,
                        model_base_url="http://127.0.0.1:21527", model_name="course-qwen3:0.6b")
    manifest = {
        "status": "running", "started": datetime.now(timezone.utc).isoformat(),
        "historyAndActionSha256": sha256(FIXTURE.read_bytes()).hexdigest(),
        "caseFile": args.fixture.name, "caseFileSha256": sha256(args.fixture.read_bytes()).hexdigest(),
        "modes": modes,
        "modelOptions": {"temperature": 0, "seed": 20261203, "num_ctx": 2048, "num_predict": 80},
        "model": settings.model_name, "platform": platform.platform(), "smoke": args.smoke,
        "paidProviderRequestsEnabled": False,
        "backendSha256": {str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest()
                          for p in sorted((ROOT / "backend").rglob("*.py"))},
    }
    dump(out / "manifest.json", manifest)
    runners = {}
    try:
        for mode in modes:
            path = out / mode
            path.mkdir()
            runner = HarnessRun(path, replace(settings, paper_memory_mode=mode))
            runners[mode] = (runner, seed(runner, fixture))
        rows = []
        with (out / "cases.jsonl").open("w", encoding="utf-8") as log:
            for i, case in enumerate(fixture["cases"][-3:-2] if args.smoke else fixture["cases"]):
                offset = i % len(modes)
                order = modes[offset:] + modes[:offset]
                for mode in order:
                    runner, refs = runners[mode]
                    row = run(runner, case, fixture, refs, mode)
                    rows.append(row)
                    log.write(json.dumps(row, ensure_ascii=False) + "\n")
                    log.flush()
                    print(case["id"], mode, row["status"], row["picked"], row["manual"], flush=True)
        dump(out / "summary.json", summarize(rows, modes))
        manifest["status"] = "completed"
    except Exception:
        manifest["status"] = "failed"
        raise
    finally:
        for runner, _ in runners.values():
            runner.close()
        dump(out / "manifest.json", manifest)


if __name__ == "__main__":
    main()
