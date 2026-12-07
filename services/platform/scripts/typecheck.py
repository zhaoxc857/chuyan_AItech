#!/usr/bin/env python3
"""离线跑 mypy：把本地解包的依赖目录追加到 sys.path 末尾后调用 mypy。

与 scripts/run-tests.py 同样的理由：本沙箱里 pip 的临时目录不可写，
依赖以「下载 + 解包」方式放在 services/platform/.deps。
``src`` 目录用追加（不是插入）的方式入 path，避免名为 ``career_sim`` 之外的
遮蔽问题，同时不影响 mypy 的 ``mypy_path`` 配置。

用法：python services/platform/scripts/typecheck.py [额外 mypy 参数]
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str]) -> int:
    deps = ROOT / ".deps"
    if deps.is_dir():
        sys.path.append(str(deps))
    os.chdir(ROOT)
    args = list(argv)
    venv_python = ROOT / ".venv" / "Scripts" / "python.exe"
    if (
        venv_python.is_file()
        and "--python-executable" not in args
        and "--no-site-packages" not in args
    ):
        args = ["--python-executable", str(venv_python), *args]
    if args:
        sys.argv = [sys.argv[0], *args]
    from mypy.main import main as mypy_main

    return int(mypy_main())


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
