"""内容契约目录定位。

仓库布局（docs/architecture.md §4）：``contracts/`` 与 ``services/platform/`` 同级。
桌面打包时 contracts/ 由 PyInstaller 的 datas 随 exe 分发，``PLATFORM_CONTRACTS_DIR``
显式指向它（见 ``packaging/career-sim.spec`` 与 ``desktop/supervisor.py``）。
"""

from __future__ import annotations

import os
from pathlib import Path

_ENV_VAR = "PLATFORM_CONTRACTS_DIR"

#: 契约真源文件：缺任何一个都不视为有效契约目录。
_REQUIRED_MARKERS = (
    "schemas/release-pack.schema.json",
    "enums.json",
    "fixtures/c01-release-pack.json",
)


def _upward_candidates() -> list[Path]:
    """从本文件所在目录**逐级向上**找 ``contracts/``。

    为什么不能写死 ``parents[N]``：源码树里本文件位于
    ``services/platform/src/career_sim/contracts_path.py``（仓库根 = parents[4]），
    而历史上曾按 ``src/platform/contracts_path.py`` 推断成 parents[3]——包改名后
    深度没变但目录层数变了，写死下标会在「从 services/platform 目录运行」
    （make test / make api / make worker / scripts/smoke.py）时静默失效，
    只有 cwd 恰好是仓库根时才碰巧能跑通（QA 联调实测复现）。
     逐级向上同时对安装布局（site-packages）与桌面冻结布局都成立
    """
    candidates: list[Path] = []
    for directory in Path(__file__).resolve().parents:
        candidates.append(directory / "contracts")
        if directory.parent == directory:  # 到达文件系统根
            break
    return candidates


def is_contracts_dir(path: Path) -> bool:
    return all((path / marker).is_file() for marker in _REQUIRED_MARKERS)


def default_contracts_dir() -> Path | None:
    """按优先级返回可用的 contracts/ 目录；找不到返回 None。"""
    candidates: list[Path] = []
    env = os.environ.get(_ENV_VAR)
    if env:
        candidates.append(Path(env).expanduser())
    candidates.append(Path("/contracts"))
    candidates.extend(_upward_candidates())
    candidates.extend([Path.cwd() / "contracts", Path.cwd().parent / "contracts"])
    for candidate in candidates:
        try:
            if is_contracts_dir(candidate):
                return candidate.resolve()
        except OSError:  # pragma: no cover - 权限异常时跳过
            continue
    return None


def require_contracts_dir() -> Path:
    found = default_contracts_dir()
    if found is None:
        searched = [
            os.environ.get(_ENV_VAR) or f"${_ENV_VAR}",
            "/contracts",
            *[str(path) for path in _upward_candidates()],
            str(Path.cwd() / "contracts"),
        ]
        raise RuntimeError(
            "找不到内容契约目录 contracts/（需要 schemas/release-pack.schema.json、"
            f"enums.json、fixtures/c01-release-pack.json）。已搜索: {searched}"
        )
    return found


__all__ = ["default_contracts_dir", "is_contracts_dir", "require_contracts_dir"]
