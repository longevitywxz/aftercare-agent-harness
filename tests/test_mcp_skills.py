import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from sqlalchemy import update

from backend.agents import mcp_tools as tools, skill_loader as loader
from backend.config import Settings
from backend.db import skills, knowledge
from evaluation.compare_devices import HarnessRun


@pytest.mark.parametrize("family,topic,text,expected", [
    ("learning", "app", "作业应用白屏，课程都能打开", None),
    ("learning", "app", "应用闪退，课程播放正常", None),
    ("learning", "network", "课程没有卡顿", None),
    ("learning", "network", "播放卡顿。更正：账号无法登录", None),
    ("learning", "network", "更正：所有设备播放都缓冲", loader.VIDEO),
    ("printer", "wireless", "TS-02", loader.NETWORK),
    ("printer", "paper", "纸张尺寸不对", loader.PAPER),
    ("printer", "supply", "REPLACE TONER", loader.PAPER),
    ("printer", "unknown", "设备离线", None),
])
def test_select_one(family, topic, text, expected):
    body, trace = loader.load(dict(deviceFamily=family, description=text), topic, "routed")
    assert trace["loaded"] == ([expected] if expected else [])
    assert bool(body) == bool(expected)


def test_stdio():
    async def verify():
        config = StdioServerParameters(command=sys.executable, args=["-m", "backend.agents.mcp_tools"])
        async with stdio_client(config) as streams, ClientSession(*streams) as session:
            await session.initialize()
            listing = await session.list_tools()
            assert {t.name for t in listing.tools} == set(tools.TOOLS)
            assert all(t.annotations.readOnlyHint for t in listing.tools)
            assert (await tools.read(session, "get_ticket_snapshot"))["errorCode"] == "TS-02"
            assert {r["id"] for r in await tools.read(session, "find_approved_sources")} == {"P1", "P2"}
            assert (await tools.read(session, "get_diagnostic_sop"))["key"] == "NETWORK"
            assert await tools.read(session, "search_approved_history") == []
            assert (await session.call_tool("get_ticket_snapshot", {"ownerId": 99})).isError
            assert (await session.call_tool("close_ticket", {})).isError
    asyncio.run(asyncio.wait_for(verify(), 60))


@pytest.fixture
def run(tmp_path):
    runner = HarnessRun(tmp_path, Settings(workflow_variant="two", tool_transport="mcp", skill_mode="routed"))
    try:
        yield runner
    finally:
        runner.close()


def case():
    path = Path(__file__).parents[1] / "evaluation/device_cases_v2.json"
    return next(c for c in json.loads(path.read_text(encoding="utf8")) if c["id"] == "NL03")


def test_mcp_sop_and_budget(run):
    row = run.run(case())
    assert row["correct"]["all"] and row["toolCalls"] == 4
    assert row["turns"][-1]["plan"]["skillKey"] == "NETWORK"
    assert any(t.get("selected") == loader.VIDEO for t in row["turns"][-1]["trace"])


def test_missing_sop_stops(run):
    with run.db.engine.begin() as conn:
        conn.execute(update(skills).values(published=False))
    assert run.run(case())["status"] != "COMPLETED"


def test_budget_stops(run):
    run.settings.max_tool_calls = 2
    row = run.run(case())
    assert row["status"] != "COMPLETED" and row["toolCalls"] == 2


def test_bad_result_stops(run, monkeypatch):
    original = tools.read

    async def bad(session, name):
        return {} if name == "get_diagnostic_sop" else await original(session, name)

    monkeypatch.setattr(tools, "read", bad)
    assert run.run(case())["status"] != "COMPLETED"


def test_timeout():
    server = tools.build_server({name: lambda: time.sleep(.5) for name in tools.TOOLS})
    budget = SimpleNamespace(charge=lambda *a, **kw: None, check=lambda: None)
    with pytest.raises(TimeoutError):
        asyncio.run(tools.collect(server, budget, .1))

def test_history_filters_owner_and_review(run):
    with run.db.engine.begin() as conn:
        conn.execute(knowledge.delete())
        for owner, status in [(1, "APPROVED"), (2, "APPROVED"), (1, "PENDING")]:
            conn.execute(knowledge.insert().values(owner_id=owner, title="课程网络", version=1,
                         content="观察播放缓冲范围", status=status))
    row = run.run(case())
    assert row["correct"]["all"]
    assert row["turns"][-1]["plan"]["evidenceIds"] == [1]


def test_missing_tool(run, monkeypatch):
    original = tools.build_server

    def incomplete(actions):
        server = original(actions)

        @server.list_tools()
        async def empty():
            return []

        return server

    monkeypatch.setattr(tools, "build_server", incomplete)
    assert run.run(case())["status"] != "COMPLETED"
