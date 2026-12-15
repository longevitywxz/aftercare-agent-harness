"""Offline paired replay. Run from repository root with python -m evaluation.mcp_replay."""
import json
import statistics
import tempfile
from pathlib import Path

from backend.config import Settings
from evaluation.compare_devices import HarnessRun, p95


def main():
    cases = json.loads(Path(__file__).with_name("device_cases_v2.json").read_text(encoding="utf8"))
    modes = [("native", "off"), ("direct", "routed"), ("mcp", "off"),
             ("mcp", "all"), ("mcp", "routed")]
    results = {}
    with tempfile.TemporaryDirectory() as root:
        runs = {}
        try:
            for transport, mode in modes:
                folder = Path(root) / (transport + mode)
                folder.mkdir()
                runs[folder.name] = HarnessRun(folder, Settings(
                    workflow_variant="two", tool_transport=transport, skill_mode=mode))
                results[folder.name] = []
            for i, case in enumerate(cases):
                order = list(runs)
                offset = i % len(order)
                for name in order[offset:] + order[:offset]:
                    row = runs[name].run(case)
                    results[name].append(row)
        finally:
            for run in runs.values():
                run.close()

    def signature(row):
        return [(t["status"], t["ticketVersion"], t.get("extraction"), t["sourceRefs"],
                 (t.get("plan") or {}).get("steps"), (t.get("plan") or {}).get("needsHuman"),
                 (t.get("plan") or {}).get("evidenceIds")) for t in row["turns"]]

    for name, rows in results.items():
        times = [r["wallMs"] for r in rows]
        entries = [e for r in rows for t in r["turns"] for e in t["trace"] if e["type"] == "skill"]
        diff = [a["id"] for a, b in zip(rows, results["nativeoff"]) if signature(a) != signature(b)]
        failed = [r["id"] for r in rows if not r["correct"]["all"]]
        print(name, "pass", len(rows)-len(failed), "failed", failed, "diff", diff,
              "tools", sum(r["toolCalls"] for r in rows), "chat", sum(r["modelCalls"] for r in rows),
              "skills", len(entries), "chars", sum(e["chars"] for e in entries),
              "p50/p95 ms", round(statistics.median(times), 2), p95(times))
        if failed or diff:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
