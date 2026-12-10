"""Confirmed troubleshooting facts, independent of model summaries and memory rank."""
from sqlalchemy import Column, Integer, String, Table, select, delete, insert
from ..db import metadata, tickets, now
from ..contracts import Problem

CHECKS = {
    'tray_size': '核对打印机纸盒菜单中的纸张尺寸设置。',
    'actual_paper': '核对纸盒实际装入的纸张尺寸。',
    'job_size': '核对打印窗口里本次打印任务的纸张尺寸。',
}
check_facts = Table('ht_check_fact', metadata,
    Column('ticket_id', Integer, primary_key=True),
    Column('check_key', String(40), primary_key=True),
    Column('status', String(16), nullable=False),
    Column('confirmed_version', Integer, nullable=False),
)


def facts(conn, ticket_id):
    return {r.check_key: r.status for r in conn.execute(
        select(check_facts).where(check_facts.c.ticket_id == ticket_id))}


def allowed_action(action, confirmed):
    # Exact approved action identity only. Unknown prose is never guessed complete.
    key = next((key for key, text in CHECKS.items() if text == action), None)
    return key is None or confirmed.get(key) != 'confirmed'


def save(service, ticket_id, owner, payload):
    with service.db.engine.begin() as conn:
        request_key, digest, cached = service._idempotent(conn, owner, f'checks:{ticket_id}', payload)
        if cached:
            return cached
        row = service._ticket(conn, ticket_id, owner)
        service._check(row, payload, 'OPEN')
        for key, status in payload.checks.items():
            conn.execute(delete(check_facts).where(check_facts.c.ticket_id == ticket_id,
                                                  check_facts.c.check_key == key))
            conn.execute(insert(check_facts).values(ticket_id=ticket_id, check_key=key,
                status=status, confirmed_version=row['version']+1))
        service._cas(conn, row)
        row = service._ticket(conn, ticket_id, owner)
        service._enqueue(conn, row)
        service._log(conn, ticket_id, 'CHECKS_UPDATED', '已更新核对事实并重新分析；旧方案不可直接采纳。')
        return service._remember(conn, request_key, digest, service._detail(conn, ticket_id, owner))
