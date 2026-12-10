"""Replay four old failures with the same history texts in a different order."""

import argparse
import json
from dataclasses import replace
from unittest.mock import patch

from backend.config import Settings
from backend.knowledge import paper_memory
from evaluation.compare_devices import ROOT, HarnessRun
from evaluation.paper_memory import FIXTURE, run, seed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="paper-memory-order-check")
    out = ROOT / "runs" / parser.parse_args().name
    out.mkdir()
    fixture = json.loads(FIXTURE.read_bytes())
    older = json.loads((ROOT / "evaluation" / "paper_memory_holdout.json").read_bytes())
    cases = [case for case in older if case["id"] in {"H21", "H22", "H23", "H27"}]
    settings = replace(Settings(), workflow_variant="two", model_mode="local",
                       paper_memory_mode="wiki", model_base_url="http://127.0.0.1:21527",
                       model_name="course-qwen3:0.6b")
    original_options = paper_memory.options

    def rotated_options(conn, ticket, mode):
        items = list(original_options(conn, ticket, mode).values())
        return {f"H{i}": row for i, row in enumerate(items[-1:] + items[:-1], 1)}

    with (out / "cases.jsonl").open("w", encoding="utf-8") as output:
        for variant in ("original", "rotated"):
            path = out / variant
            path.mkdir()
            runner = HarnessRun(path, settings)
            try:
                refs = seed(runner, fixture)
                chooser = rotated_options if variant == "rotated" else original_options
                with patch.object(paper_memory, "options", chooser):
                    for case in cases:
                        result = run(runner, case, fixture, refs, "wiki")
                        result["order"] = variant
                        output.write(json.dumps(result, ensure_ascii=False) + "\n")
                        output.flush()
                        print(case["id"], variant, result["candidateActions"], result["picked"],
                              flush=True)
            finally:
                runner.close()


if __name__ == "__main__":
    main()
