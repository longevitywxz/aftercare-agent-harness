from fastapi import APIRouter, Depends, Request
from ..auth.router import current_user
from ..contracts import CreateTicket, Supplement, Mutation, Retry, Adopt, Resolve
from ..contracts import CheckUpdate
from ..knowledge import checks

router = APIRouter(prefix="/api/tickets", tags=["tickets"])


@router.get("")
def list_tickets(request: Request, user=Depends(current_user)):
    return request.app.state.tickets.list(user["id"])


@router.post("", status_code=202)
def create_ticket(body: CreateTicket, request: Request, user=Depends(current_user)):
    return request.app.state.tickets.create(user["id"], body)


@router.get("/{ticket_id}")
def detail(ticket_id: int, request: Request, user=Depends(current_user)):
    return request.app.state.tickets.detail(ticket_id, user["id"])


@router.post('/{ticket_id}/checks', status_code=202)
def update_checks(ticket_id: int, body: CheckUpdate, request: Request, user=Depends(current_user)):
    return checks.save(request.app.state.tickets, ticket_id, user['id'], body)


@router.post("/{ticket_id}/supplements", status_code=202)
def supplement(
    ticket_id: int, body: Supplement, request: Request, user=Depends(current_user)
):
    return request.app.state.tickets.supplement(ticket_id, user["id"], body)


@router.post("/{ticket_id}/analysis/retry", status_code=202)
def retry(ticket_id: int, body: Retry, request: Request, user=Depends(current_user)):
    return request.app.state.tickets.retry(ticket_id, user["id"], body)


@router.post("/{ticket_id}/adopt")
def adopt(ticket_id: int, body: Adopt, request: Request, user=Depends(current_user)):
    return request.app.state.tickets.adopt(ticket_id, user["id"], body)


@router.post("/{ticket_id}/resolve")
def resolve(
    ticket_id: int, body: Resolve, request: Request, user=Depends(current_user)
):
    return request.app.state.tickets.resolve(ticket_id, user["id"], body)
