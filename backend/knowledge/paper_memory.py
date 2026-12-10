"""An extractive memory card for HL-L2460DW Wi-Fi paper-size mismatch."""

import re
from .checks import allowed_action

from sqlalchemy import insert, select, update

from ..agents.devices import model_key
from ..db import knowledge, paper_memory_cards, tickets


def in_scope(ticket):
    text = (ticket.get("description") or "").rsplit("更正：", 1)[-1]
    code = (ticket.get("errorCode") or "").strip().upper()
    return (
        ticket.get("deviceFamily") == "printer"
        and model_key(ticket.get("deviceModel")) == "HLL2460DW"
        and ticket.get("connectionType") == "wifi"
        and (
            code == "SIZE ERROR"
            or re.search(r"(?:显示|提示|报错)[：:\s]*纸张尺寸不匹配", text) is not None
        )
    )


def approved_notes(conn, owner):
    rows = conn.execute(
        select(
            knowledge.c.id, knowledge.c.title, knowledge.c.version,
            knowledge.c.resolution_text, knowledge.c.problem_context,
            tickets.c.device_model, tickets.c.device_family, tickets.c.connection_type,
            tickets.c.client_platform, tickets.c.error_code,
        )
        .join(tickets, knowledge.c.ticket_id == tickets.c.id)
        .where(
            knowledge.c.status == "APPROVED",
            knowledge.c.owner_id == owner,
            tickets.c.owner_id == owner,
            tickets.c.status == "RESOLVED",
            tickets.c.device_family == "printer",
            tickets.c.connection_type == "wifi",
        )
        .order_by(knowledge.c.id)
    ).mappings()
    notes = {}
    for row in rows:
        detail = {
            "deviceFamily": row["device_family"], "deviceModel": row["device_model"],
            "connectionType": row["connection_type"], "errorCode": row["error_code"],
            "description": row["problem_context"],
        }
        action = (row["resolution_text"] or "").strip()
        if in_scope(detail) and 0 < len(action) <= 160:
            notes[row["id"]] = {
                "id": row["id"], "title": row["title"], "version": row["version"],
                "excerpt": action, "platform": row["client_platform"] or "",
                "symptom": (row["problem_context"] or "")[:100],
            }
    return notes


def refresh(conn, owner):
    """Materialize distinct approved actions, each retaining all its source IDs."""
    grouped = {}
    for note in approved_notes(conn, owner).values():
        key = (note["platform"], note["excerpt"])
        grouped.setdefault(key, []).append(note)
    existing = conn.execute(
        select(paper_memory_cards.c.owner_id).where(paper_memory_cards.c.owner_id == owner)
    ).first()
    if not grouped and not existing:
        return
    entries = list(grouped.values())
    if existing:
        conn.execute(update(paper_memory_cards).where(paper_memory_cards.c.owner_id == owner)
                     .values(entries=entries))
    else:
        conn.execute(insert(paper_memory_cards).values(owner_id=owner, entries=entries))


def options(conn, ticket, mode):
    owner = ticket["ownerId"]
    platform = ticket.get("clientPlatform") or ""
    approved = approved_notes(conn, owner)
    if mode == "wiki":
        groups = conn.execute(
            select(paper_memory_cards.c.entries).where(paper_memory_cards.c.owner_id == owner)
        ).scalar_one_or_none()
        if groups is None:
            groups = [[note] for note in approved.values()]
    else:
        groups = [[note] for note in approved.values()]
    query = ticket["description"].rsplit("更正：", 1)[-1]
    grams = {query[i:i+2] for i in range(len(query)-1)}

    def relevance(note):
        text = note["symptom"] + note["excerpt"]
        return sum(gram in text for gram in grams)

    relevant = []
    for group in groups:
        sources = [
            note for note in group
            if approved.get(note["id"]) == note and note["platform"] in ("", platform)
            and allowed_action(note['excerpt'], ticket.get('diagnosticChecks', {}))
        ]
        if sources:
            best = max(sources, key=relevance)
            relevant.append((relevance(best), best, sources))
    relevant.sort(key=lambda row: (-row[0], row[1]["id"]))
    return {
        f"H{i}": {
            "condition": best["symptom"], "action": best["excerpt"], "evidence": sources,
        }
        for i, (_, best, sources) in enumerate(relevant[:3], start=1)
    }


def validate(conn, ticket, checks):
    if not checks:
        return True
    if not in_scope(ticket) or len(checks) > 2:
        return False
    notes = approved_notes(conn, ticket["ownerId"])
    platform = ticket.get("clientPlatform") or ""
    return all(
        allowed_action(check.get('action'), ticket.get('diagnosticChecks', {}))
        and
        check.get("sourceIds")
        and all(
            (note := notes.get(key)) is not None
            and note["excerpt"] == check.get("action")
            and note["platform"] in ("", platform)
            for key in check["sourceIds"]
        )
        for check in checks
    )
