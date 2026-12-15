"""Four read-only tools bound to a single immutable analysis snapshot."""
import asyncio
import hashlib
import json
from tempfile import TemporaryDirectory
from pathlib import Path

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.memory import create_connected_server_and_client_session
from sqlalchemy import select

from ..contracts import Problem
from ..db import skills
from .devices import TOPIC_CATEGORY, rank_references

TOOLS = {
    "get_ticket_snapshot": "Read this event's device facts and previous checks.",
    "find_approved_sources": "Read manual excerpts for this device and intake topic.",
    "get_diagnostic_sop": "Read the latest published SOP for this diagnosis.",
    "search_approved_history": "Read approved experience within the current owner's device scope.",
}


def current_sop(db, topic):
    with db.engine.connect() as conn:
        row = conn.execute(select(skills).where(
            skills.c.key == TOPIC_CATEGORY[topic], skills.c.published.is_(True)
        ).order_by(skills.c.version.desc()).limit(1)).mappings().first()
    if not row:
        raise Problem("MissingSOP", "未找到当前有效的 SOP，请人工核对。", 409)
    result = {key: row[key] for key in ("key", "version", "title", "content")}
    result["hash"] = hashlib.sha256(row["content"].encode()).hexdigest()
    return result


def build_server(actions):
    server = Server("aftercare")

    @server.list_tools()
    async def discover():
        return [types.Tool(name=name, description=desc,
                           inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
                           annotations=types.ToolAnnotations(readOnlyHint=True))
                for name, desc in TOOLS.items()]

    @server.call_tool()
    async def execute(name, arguments):
        if arguments or name not in TOOLS:
            raise ValueError("Use a listed tool without arguments")
        value = await anyio.to_thread.run_sync(actions[name], abandon_on_cancel=True)
        return [types.TextContent(type="text", text=json.dumps(value, ensure_ascii=False))]

    return server


async def read(session, name):
    result = await session.call_tool(name, {})
    if result.isError or len(result.content) != 1:
        raise ValueError("Tool failed: " + name)
    return json.loads(result.content[0].text)


async def collect(server, budget, timeout):
    results = {}
    async with asyncio.timeout(timeout):
        async with create_connected_server_and_client_session(server) as session:
            if {item.name for item in (await session.list_tools()).tools} != set(TOOLS):
                raise ValueError("Incomplete tool catalog")
            for name in TOOLS:
                budget.charge("tool", "diagnostician", tool=name)
                results[name] = await read(session, name)
                budget.check()
    return results


def packet(flow, ticket, topic):
    # No user IDs, paths or topic overrides are accepted from the client.
    snapshot = {**flow.model_ticket(ticket), "version": ticket["version"]}
    readers = {
        "get_ticket_snapshot": lambda: snapshot,
        "find_approved_sources": lambda: [r.public() for r in rank_references(ticket, topic)],
        "get_diagnostic_sop": lambda: current_sop(flow.db, topic),
        "search_approved_history": lambda: flow.gathered_history(ticket, charged=True),
    }
    # Keep a request-local record of what the bound readers actually returned.
    observed = {}

    def invoke(name):
        value = readers[name]()
        observed[name] = value
        return value

    actions = {name: lambda key=name: invoke(key) for name in readers}
    try:
        if flow.settings.tool_transport == "direct":
            results = {}
            for name, action in actions.items():
                flow.budget.charge("tool", "diagnostician", tool=name)
                results[name] = action()
                flow.budget.check()
        else:
            results = asyncio.run(collect(build_server(actions), flow.budget,
                                          flow.settings.mcp_timeout_seconds))
        sop = results["get_diagnostic_sop"]
        history = results["search_approved_history"]
        if (results != observed
                or not isinstance(history, list)
                or any(not isinstance(h, dict) or not {"id", "title"} <= h.keys() for h in history)
                or not isinstance(sop, dict) or sop.get("key") != TOPIC_CATEGORY[topic]
                or not {"version", "title", "content", "hash"} <= sop.keys()
                or hashlib.sha256(sop["content"].encode()).hexdigest() != sop["hash"]):
            raise ValueError("Malformed tool result")
        return results
    except Exception as exc:
        # AnyIO task groups may wrap the original Harness failure.
        def original(err):
            if isinstance(err, Problem):
                return err
            for child in getattr(err, "exceptions", ()):
                if found := original(child):
                    return found
        if problem := original(exc):
            raise problem from None
        raise Problem("MCPReadFailed", "资料读取失败或超时，停止自动研判。", 503) from exc


async def demo():
    """Independent stdio client demo. No connection to user data or providers."""
    from ..config import Settings
    from ..db import Database
    with TemporaryDirectory() as tmp:
        db = Database("sqlite:///" + (Path(tmp) / "demo.sqlite").as_posix())
        try:
            db.init(Settings())
            ticket = dict(deviceFamily="printer", deviceModel="HL-L2460DW", connectionType="wifi",
                          errorCode="TS-02", title="无线连接失败", description="WLAN 提示 TS-02")
            server = build_server({
                "get_ticket_snapshot": lambda: ticket,
                "find_approved_sources": lambda: [r.public() for r in rank_references(ticket, "wireless")],
                "get_diagnostic_sop": lambda: current_sop(db, "wireless"),
                "search_approved_history": lambda: [],
            })
            async with stdio_server() as streams:
                await server.run(*streams, server.create_initialization_options())
        finally:
            db.engine.dispose()


if __name__ == "__main__":
    asyncio.run(demo())
