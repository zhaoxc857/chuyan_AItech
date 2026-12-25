"""成长路由：GET /me/progress。

对应 contracts/openapi/v1.json 的 growth(1) 操作。
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query

from career_sim.api.deps import PrincipalContext, current_principal, get_session_factory
from career_sim.usecases import growth
from career_sim.usecases.catalog import DEFAULT_LIMIT, MAX_LIMIT

router = APIRouter(prefix="/me", tags=["growth"])


@router.get("/progress", operation_id="getMeProgress")
def get_progress(
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    session_id: UUID | None = Query(default=None, alias="sessionId"),
    principal: PrincipalContext = Depends(current_principal),
    factory=Depends(get_session_factory),
) -> dict:
    """个人进度与推荐：可比序列、不可比理由、专项推荐。"""
    with factory() as session:
        return growth.progress(
            session, principal.principal_id, cursor=cursor, limit=limit,
            session_id=str(session_id) if session_id else None,
        )


__all__ = ["router"]
