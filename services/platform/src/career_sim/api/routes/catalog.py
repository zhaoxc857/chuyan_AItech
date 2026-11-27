"""目录路由：GET /scenarios、GET /scenarios/{id}。

只返回可见字段；不暴露隐藏条件、参考答案与 ``hiddenReferences``。
下架任务不返回。发布/下架走受控命令，首期无公网写接口。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from career_sim.api.deps import get_session_factory
from career_sim.errors import not_found
from career_sim.usecases import catalog
from career_sim.usecases.catalog import DEFAULT_LIMIT, MAX_LIMIT

router = APIRouter(prefix="/scenarios", tags=["catalog"])


@router.get("", operation_id="getScenarios")
def get_scenarios(
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    factory=Depends(get_session_factory),
) -> dict:
    with factory() as session:
        return catalog.list_scenarios(session, cursor=cursor, limit=limit)


@router.get("/{id}", operation_id="getScenarioById")
def get_scenario_by_id(id: str, factory=Depends(get_session_factory)) -> dict:
    with factory() as session:
        detail = catalog.get_scenario(session, id)
    if detail is None:
        raise not_found()
    return detail


__all__ = ["router"]
