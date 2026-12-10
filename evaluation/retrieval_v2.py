"""Oracle-topic retrieval ablation over relevance judgments, no model calls."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean

from backend.agents.devices import REFERENCES, allowed, rank_references
from .compare_devices import ROOT, dump


def paired_rows(cases, k):
    rows = []
    for case in cases:
        if not case["expectedAny"]:
            continue
        ticket = dict(case["ticket"])
        if case["supplement"]:
            change = dict(case["supplement"])
            ticket["description"] += "\n补充：" + change.pop("content")
            ticket.update(change)
        gold = set(case["expectedAny"])
        for name, options in (("lexical_global", {"scoped": False}),
                              ("device_only", {}),
                              ("device_and_topic", {"topic": case["topic"]})):
            returned = rank_references(ticket, **options)[:k]
            ids = [item.id for item in returned]
            hit = len(gold.intersection(ids))
            rows.append({"id": case["id"], "device": ticket["deviceFamily"], "mode": name,
                         "gold": sorted(gold), "returned": ids, "hits": hit,
                         "recall": hit/len(gold), "any_hit": bool(hit),
                         "precision_returned": hit/len(ids) if ids else 0,
                         "wrong_scope": sum(not allowed(ticket, ref) for ref in returned)})
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--k", type=int, default=3)
    args = parser.parse_args()
    out = ROOT / "runs" / args.name
    out.mkdir(parents=True)
    data = (ROOT/"evaluation/device_cases_v2.json").read_bytes()
    rows = paired_rows(json.loads(data), args.k)
    summary = {}
    for mode in sorted({row["mode"] for row in rows}):
        part = [row for row in rows if row["mode"] == mode]
        summary[mode] = {"queries": len(part), "anyHit": sum(row["any_hit"] for row in part),
                         "recallAtK": mean(row["recall"] for row in part),
                         "precisionOfReturnedTopK": mean(row["precision_returned"] for row in part),
                         "meanReturned": mean(len(row["returned"]) for row in part),
                         "wrongScopeCandidates": sum(row["wrong_scope"] for row in part)}
    dump(out/"rows.json", rows)
    dump(out/"summary.json", {"k": args.k, "corpusSize": len(REFERENCES),
                             "fixtureSha256": sha256(data).hexdigest(),
                             "usesGoldTopic": ["device_and_topic"], "scores": summary})
    assert summary["device_and_topic"]["wrongScopeCandidates"] == 0


if __name__ == "__main__":
    main()
