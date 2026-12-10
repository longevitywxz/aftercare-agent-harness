from fastapi import APIRouter, Depends, Request
from ..auth.router import current_user
from ..contracts import ReviewKnowledge

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])


@router.post("/{knowledge_id}/review")
def review(
    knowledge_id: int,
    body: ReviewKnowledge,
    request: Request,
    user=Depends(current_user),
):
    return request.app.state.knowledge.review(knowledge_id, user["id"], body)
