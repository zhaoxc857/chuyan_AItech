"""API 路由注册。契约端点（/api/v1/**）由本模块统一挂载。

前缀 ``/api/v1`` 与 ``app.py`` 里的常量保持一致
（contracts/openapi/v1.json 的 servers[0].url 即 ``/api/v1``）；
这里**不** import ``app.py``——那会形成 app → routes → app 的循环。

挂载顺序有意为之：``/me/*`` 先于 ``/sessions/*``，避免
``/me/progress`` 被 ``/sessions/{sessionId}`` 之类的通配抢匹配；
``reports`` 挂在 ``sessions`` 之后，让 ``/sessions/{id}/report``
这个更深的前缀先注册。
"""

from __future__ import annotations

from career_sim.api.routes import (
    auth,
    byok,
    career_followup,
    catalog,
    chatgpt,
    growth,
    health,
    me,
    practice_notes,
    reports,
    research,
    sessions,
    turns,
)

#: 契约统一前缀；与 career_sim.api.app.API_PREFIX 相同。
API_PREFIX = "/api/v1"


def register_routers(app) -> None:
    for router in (
        auth.router,
        me.router,
        byok.router,
        chatgpt.router,
        growth.router,
        career_followup.router,
        practice_notes.router,
        catalog.router,
        reports.router,
        research.router,
        sessions.router,
        turns.router,
    ):
        app.include_router(router, prefix=API_PREFIX)
    # 健康探测挂根路径，不带 /api/v1 前缀（非契约端点）。
    app.include_router(health.router)


__all__ = ["API_PREFIX", "register_routers"]
