"""Owner-scoped operational view. Raw prompts and responses are not exported."""
from fastapi import APIRouter, Depends, Request
from ..auth.router import current_user

router = APIRouter(prefix='/api/tickets', tags=['observability'])


@router.get('/{ticket_id}/trace')
def trace(ticket_id: int, request: Request, user=Depends(current_user)):
    detail = request.app.state.tickets.detail(ticket_id, user['id'])
    analysis = detail.get('analysis') or {}
    public_keys = {'type', 'agent', 'status', 'elapsedMs', 'promptTokens', 'outputTokens',
                   'tool', 'reason', 'sourceIds', 'before', 'after'}
    return {
        'ticketId': ticket_id, 'eventId': analysis.get('id'),
        'ticketVersion': detail['ticket']['version'],
        'status': analysis.get('status'), 'workflowVariant': analysis.get('workflowVariant'),
        'modelMode': analysis.get('modelMode'), 'budget': analysis.get('budget'),
        'steps': [{k: v for k, v in row.items() if k in public_keys}
                  for row in analysis.get('trace', [])],
        'sourceRefs': analysis.get('sourceRefs', []),
        'errorCode': (analysis.get('error') or {}).get('code') if isinstance(analysis.get('error'), dict) else None,
        'diagnosticChecks': detail['ticket'].get('diagnosticChecks', {}),
        'note': 'Operational trace is not a quality score. Raw prompts and provider output are intentionally omitted.',
    }
