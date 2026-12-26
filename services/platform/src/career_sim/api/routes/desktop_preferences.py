"""桌面档案的非敏感界面偏好。启动时尚未决定使用模拟数据还是登录会话。"""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, ValidationError

from career_sim.config import Settings


class DesktopPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[2]
    theme: Literal["system", "light", "dark"]
    mode: Literal["mock", "live"]
    apiBaseUrl: Literal["", "/api/v1"]
    ttsAutoPlay: bool


def desktop_preferences_router(settings: Settings) -> APIRouter:
    router = APIRouter(include_in_schema=False)
    instance = os.environ.get("CAREER_SIM_INSTANCE")
    directory = os.environ.get("CAREER_SIM_DATA_DIR")
    if not instance or not directory or not settings.ui_dir or settings.api_host != "127.0.0.1":
        return router

    path = Path(directory) / "desktop-preferences.json"
    origin = f"http://127.0.0.1:{settings.api_port}"

    def check_desktop(request: Request, response: Response) -> None:
        # 实例号用于识别同端口重启，不作为账号凭据。只允许当前 WebView 同源请求。
        if (
            str(request.base_url) != origin + "/"
            or request.headers.get("sec-fetch-site") != "same-origin"
            or request.headers.get("x-career-instance") != instance
            or request.headers.get("origin", origin if request.method == "GET" else "") != origin
        ):
            raise HTTPException(403, "当前桌面实例或请求来源不匹配。")
        response.headers["X-Career-Instance"] = instance

    @router.get("/desktop/preferences", dependencies=[Depends(check_desktop)])
    def read_preferences() -> DesktopPreferences | None:
        try:
            if path.is_symlink() or path.stat().st_size > 1024:
                raise HTTPException(503, "无法读取桌面偏好。")
            return DesktopPreferences.model_validate_json(path.read_bytes())
        except FileNotFoundError:
            return None
        except (OSError, ValidationError) as error:
            raise HTTPException(503, "无法读取桌面偏好。") from error

    @router.put(
        "/desktop/preferences", dependencies=[Depends(check_desktop)],
        status_code=204, response_model=None,
    )
    def save_preferences(preferences: DesktopPreferences) -> None:
        # 同一档案由 supervisor 独占。同目录原子替换，写入中断保留上一份完整设置。
        temporary = None
        try:
            with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(preferences.model_dump_json().encode("utf-8"))
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    return router
