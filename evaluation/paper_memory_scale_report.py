"""Summarize paired correctness, extra checks, and candidate coverage."""

import argparse
import json
from collections import Counter
from math import comb
from pathlib import Path


def correct(row):
    return row["complete"] and row["manual"] and row["grounded"]


def history_ids(row):
    for log in reversed(row["result"]["rawOutputs"]):
        if log["agent"] == "diagnostician":
            try:
                return json.loads(json.loads(log["response"])["content"]).get("historyIds", [])
            except (TypeError, KeyError, json.JSONDecodeError):
                return []
    return []


def metrics(rows):
    scoped = [row for row in rows if row["inScope"]]
    controls = [row for row in rows if not row["inScope"]]
    missing = [set(row["expected"]) - set(row["picked"]) for row in scoped]
    added = [set(row["picked"]) - set(row["expected"]) for row in scoped]
    actions = [
        [check["action"] for check in (row["result"]["plan"] or {}).get("historyChecks", [])]
        for row in scoped
    ]
    buckets = {str(n): [row for row in scoped if len(row["expected"]) == n] for n in (0, 1, 2)}
    return {
        "correct": sum(map(correct, scoped)),
        "inScope": len(scoped),
        "wrongExtraCases": sum(map(bool, added)),
        "wrongExtraActions": sum(map(len, added)),
        "missedActions": sum(map(len, missing)),
        "duplicateActions": sum(len(items) - len(set(items)) for items in actions),
        "countsByExpectedSize": {
            key: [sum(map(correct, group)), len(group)] for key, group in buckets.items()
        },
        "positiveGoldCovered": sum(
            bool(row["expected"]) and set(row["expected"]).issubset(row["candidateActions"].values())
            for row in scoped
        ),
        "candidateRows": sum(bool(row["candidateActions"]) for row in scoped),
        "rawHistoryIdSelections": dict(Counter(
            ",".join(history_ids(row)) or "(empty)" for row in scoped
        )),
        "controlCorrect": sum(map(correct, controls)),
        "controls": len(controls),
        "controlMisses": [row["id"] for row in controls if not correct(row)],
        "completed": sum(row["status"] == "COMPLETED" for row in rows),
        "allGrounded": all(row["grounded"] for row in rows),
        "manualPassed": sum(row["manual"] for row in rows),
        "modelCalls": sum(row["modelCalls"] for row in rows),
        "contextTokens": sum(row["contextTokens"] for row in rows),
    }


def paired(rows):
    cases = {row["id"]: row for row in rows if row["mode"] == "cases" and row["inScope"]}
    wiki = {row["id"]: row for row in rows if row["mode"] == "wiki" and row["inScope"]}
    if cases.keys() != wiki.keys():
        raise ValueError("Incomplete pairs")
    improved = [key for key in cases if not correct(cases[key]) and correct(wiki[key])]
    regressed = [key for key in cases if correct(cases[key]) and not correct(wiki[key])]
    n = len(improved) + len(regressed)
    p = min(1.0, 2 * sum(comb(n, k) for k in range(min(len(improved), len(regressed)) + 1)) / 2**n)
    return {"improved": improved, "regressed": regressed, "exactTwoSidedP": p}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    manifest = json.loads((args.run / "manifest.json").read_bytes())
    if manifest["status"] != "completed":
        parser.error("the run must be complete")
    raw = (args.run / "cases.jsonl").read_text(encoding="utf-8")
    rows = [json.loads(line) for line in raw.splitlines()]
    if len(rows) != 96 or len({(row["id"], row["mode"]) for row in rows}) != 96:
        parser.error("expected 48 unique paired cases")
    result = {mode: metrics([row for row in rows if row["mode"] == mode])
              for mode in ("cases", "wiki")}
    result["paired"] = paired(rows)
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    (args.run / "paired-summary.json").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
