import json

from sqlalchemy import select, update

from backend.config import Settings
from backend.db import knowledge, paper_memory_cards
from backend.knowledge import paper_memory
from evaluation.compare_devices import HarnessRun
from evaluation.paper_memory import FIXTURE, run, seed


def test_card_deduplicates_with_sources_and_checks_current_approval(tmp_path):
    fixture = json.loads(FIXTURE.read_bytes())
    runner = HarnessRun(tmp_path, Settings(workflow_variant="two", paper_memory_mode="wiki"))
    try:
        seed(runner, fixture)
        ticket = {"ownerId": 1, "deviceFamily": "printer", "deviceModel": "Brother HL-L2460DW",
                  "connectionType": "wifi", "description": "屏幕提示纸张尺寸不匹配。"}
        with runner.db.engine.begin() as conn:
            card = conn.execute(select(paper_memory_cards.c.entries)).scalar_one()
            assert sorted(len(group) for group in card) == [3, 3, 3]
            groups = paper_memory.options(conn, ticket, "wiki")
            assert len(groups) == 3
            assert len({item["action"] for item in groups.values()}) == 3
            assert paper_memory.options(conn, {**ticket, "ownerId": 2}, "wiki") == {}
            picked = groups["H1"]
            removed = picked["evidence"][0]["id"]
            check = {"sourceIds": [removed], "action": picked["action"]}
            assert paper_memory.validate(conn, ticket, [check])
            conn.execute(update(knowledge).where(knowledge.c.id == removed).values(status="REJECTED"))
            assert not paper_memory.validate(conn, ticket, [check])
            assert all(note["id"] != removed for item in paper_memory.options(conn, ticket, "wiki").values()
                       for note in item["evidence"])
    finally:
        runner.close()


def test_worker_returns_manual_and_audit_links_for_selected_history(tmp_path):
    fixture = json.loads(FIXTURE.read_bytes())
    runner = HarnessRun(tmp_path, Settings(workflow_variant="two", paper_memory_mode="wiki"))
    prompts = []

    def chat(role, messages, tools):
        prompts.append(json.loads(messages[-1]["content"]))
        return {"content": json.dumps({"ids": ["P6"], "needsHuman": False, "historyIds": ["H1", "H999"]})}

    try:
        runner.runtime.chat = chat
        references = seed(runner, fixture)
        row = run(runner, fixture["cases"][0], fixture, references, "wiki")
        assert row["manual"] and row["grounded"]
        assert row["refs"] == ["P6"]
        assert len(row["result"]["plan"]["historyChecks"]) == 1
        assert prompts[0]["history"][0]["check"] == row["result"]["plan"]["historyChecks"][0]["action"]
        assert len(row["result"]["plan"]["historyChecks"][0]["sourceIds"]) >= 2
    finally:
        runner.close()
