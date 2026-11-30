"""内容发布目录定位。

仓库布局：``content/`` 与 ``services/platform/`` 同级。
桌面端优先使用 ``PLATFORM_CONTENT_DIR`` 或 PyInstaller ``_MEIPASS/content``，
开发期按逐级向上与工作目录自动发现 ``content/catalog.json``。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_ENV_VAR = "PLATFORM_CONTENT_DIR"
_REQUIRED_MARKERS = ("catalog.json",)


def _upward_candidates() -> list[Path]:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(str(meipass)) / "content")
    candidates.append(Path("/content"))
    for directory in Path(__file__).resolve().parents:
        candidates.append(directory / "content")
        if directory.parent == directory:
            break
    candidates.extend([Path.cwd() / "content", Path.cwd().parent / "content"])
    return candidates


def is_content_dir(path: Path) -> bool:
    return all((path / marker).is_file() for marker in _REQUIRED_MARKERS)


def default_content_dir() -> Path | None:
    """按优先级返回可用的 content/ 目录；找不到返回 None。"""
    candidates: list[Path] = []
    env = os.environ.get(_ENV_VAR)
    if env:
        candidates.append(Path(env).expanduser())
    candidates.extend(_upward_candidates())
    for candidate in candidates:
        try:
            if is_content_dir(candidate):
                return candidate.resolve()
        except OSError:
            continue
    return None


def require_content_dir() -> Path:
    found = default_content_dir()
    if found is None:
        searched = [
            os.environ.get(_ENV_VAR) or f"${_ENV_VAR}",
            *[str(path) for path in _upward_candidates()],
        ]
        raise RuntimeError(
            "找不到内容发布目录 content/（需要 catalog.json）。"
            f"已搜索: {searched}"
        )
    return found


__all__ = ["default_content_dir", "is_content_dir", "require_content_dir"]
