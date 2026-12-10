"""Frozen selection and closed-parent accounting for the one bounded quality-v2 retest."""

import hashlib
import json
import sqlite3
from pathlib import Path
from backend.config import ROOT
from backend.contracts import Problem

BASE = ROOT / "evaluation"
LEDGER_NAME = "ledger-quality-v2-targeted.sqlite"


def targeted_config(ledger):
    if ledger.path.name != LEDGER_NAME:
        return None
    config = json.loads((BASE / "targeted-v2.json").read_text())
    if (
        config["caseIds"] != ["L02", "L08"]
        or config["hardRequests"] != 26
        or config["hardCents"] != 156
    ):
        raise Problem(
            "TargetedPlanChanged", "仅允许固定L02/L08与剩余26次/1.56元。", 403
        )
    total = 0
    for parent in config["parents"]:
        for name, expected in parent["sha256"].items():
            if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != expected:
                raise Problem(
                    "ParentEvidenceChanged", "旧账本或原始结果改变，停止复验。", 409
                )
        path = ROOT / parent["ledger"]
        with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as conn:
            enabled, closed, started = conn.execute(
                "SELECT enabled,closed,started FROM settings WHERE id=1"
            ).fetchone()
            count = conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
        if enabled or not closed or count != parent["requests"]:
            raise Problem("ParentBudgetNotClosed", "父轮必须已闭账且请求数不变。", 409)
        total += count
    if total != 54 or total + config["hardRequests"] != 80:
        raise Problem("TargetedBudgetMismatch", "累计请求上限与原授权不一致。", 403)
    status = ledger.status()
    if status["maxRequests"] != 26 or round(status["maxReservationCny"] * 100) != 156:
        raise Problem("TargetedLimitsMismatch", "新账本必须先收紧为26次/1.56元。", 403)
    if (
        hashlib.sha256((BASE / "cases.json").read_bytes()).hexdigest()
        != config["originalCaseSha256"]
    ):
        raise Problem("FrozenPlanChanged", "原题目不可改变。", 409)
    return config


def selected_cases(ledger, cases):
    config = targeted_config(ledger)
    if config is None:
        return cases
    selected = {
        **cases,
        "scenarios": [
            case for case in cases["scenarios"] if case["id"] in config["caseIds"]
        ],
    }
    if [case["id"] for case in selected["scenarios"]] != config["caseIds"] or sum(
        len(c["turns"]) for c in selected["scenarios"]
    ) != 2:
        raise Problem("TargetedPlanChanged", "仅允许原L02与L08各一轮。", 403)
    return selected
