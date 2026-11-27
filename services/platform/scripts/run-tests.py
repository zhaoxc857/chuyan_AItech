#!/usr/bin/env python3
"""离线跑测试：把 ``src`` 与本地解包的依赖目录**追加**到 sys.path 末尾再调 pytest。

为什么需要它：本仓库的 Python 包名叫 ``platform``，与标准库 ``platform`` 同名。
用 ``PYTHONPATH=src`` 启动时 PYTHONPATH 位于标准库**之前**，会遮蔽标准库，
导致 SQLAlchemy（``import platform``）崩溃。正常安装（``pip install`` /
桌面冻结产物）走 site-packages / PyInstaller 的私有目录，位于标准库之后，
没有这个问题。

用法（在仓库根或 services/platform 下）::

    python services/platform/scripts/run-tests.py -m "not postgres"
    python services/platform/scripts/run-tests.py -m postgres
    python services/platform/scripts/run-tests.py services/platform/tests/test_jobs_rules.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str]) -> int:
    for extra in (ROOT / "src", ROOT / ".deps"):
        if extra.is_dir():
            path = str(extra)
            if path not in sys.path:
                sys.path.append(path)
    # 不注入 --basetemp：本沙箱里进程自建的目录无法被同一进程枚举，
    # pytest 收尾时会崩。测试因此不使用 tmp_path。
    # 关闭 cacheprovider：缓存目录在本沙箱里同样不可写（只产生警告）。
    if "-p" not in argv and not any(arg.startswith("-p") for arg in argv):
        argv = ["-p", "no:cacheprovider", *argv]
    import pytest

    return int(pytest.main(argv))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
