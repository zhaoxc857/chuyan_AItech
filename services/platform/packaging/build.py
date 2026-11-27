#!/usr/bin/env python3
"""t13 冻结构建：把 services/platform 打成单个桌面随附可执行。

用法::

    python packaging/build.py                 # onedir（默认）
    python packaging/build.py --onefile       # onefile
    python packaging/build.py --no-postgres   # 只打后端 exe（PG 二进制另行准备）

产物布局（onedir，**推荐**，理由见下）::

    packaging/dist/career-sim/
    ├── career-sim.exe            # argv 分派：api / worker / bootstrap / migrate / seed / supervisor
    ├── alembic.ini               # datas
    ├── migrations/               # datas（0001–0003 + script.py.mako + README）
    ├── contracts/                # datas（openapi / schemas / enums / fixtures / tools）
    ├── postgres/bin/             # fetch-postgres.ps1 抽取的 PG 16.4 二进制
    ├── ui/                       # Next.js 静态导出目录（由 tauri-shell 在打包期放入）
    └── _internal/                # PyInstaller 依赖树

**为什么默认 onedir 而不是 onefile**：

1. ``career_sim.cli`` 在**导入时**按「环境变量 > 源码树 > cwd」解析
   ``alembic.ini`` / ``migrations/``。onedir 下 ``__file__`` 是真实路径，
   ``parents[2]`` 正好落在 exe 同级目录，源码树推断成立；onefile 下
   ``sys._MEIPASS`` 是**每次进程都重新解压**的临时目录，子进程各自解压一份，
   既慢又可能拿到不同快照。
2. supervisor 的 ``child_env()`` 会显式设 ``PLATFORM_ALEMBIC_INI`` /
   ``PLATFORM_MIGRATIONS_DIR`` / ``PLATFORM_CONTRACTS_DIR``，onedir 下这三个
   路径与 exe 同级，稳定可预期；Tauri 打包时整目录收编即可。
3. onefile 首启要把整个 ``_internal``（含 psycopg 的二进制）解到 %TEMP%，
   在本机沙箱里 %TEMP% 的 chmod 会被拒（initdb 直接失败），不可验证。

hiddenimports 以**实跑**为准：先按 PyInstaller 的报错补，再跑
``scripts/verify_desktop_supervisor.py`` 兜底（它会真的 initdb + 迁移 + seed +
起 api/worker 并发 HTTP 请求）。
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
SRC = ROOT / "src"
CONTRACTS = ROOT.parents[1] / "contracts"
DIST = PACKAGING / "dist"
WORK = PACKAGING / "build"
SPEC = PACKAGING / "career-sim.spec"

#: PyInstaller 版本（构建时打印并记录到 packaging/BUILD-INFO.txt）。
PYINSTALLER_REQUIREMENT = "pyinstaller==6.22.3"

#: 冻结入口：统一进程调度（argv 分派 api/worker/bootstrap/migrate/seed/supervisor）。
ENTRY_MODULE = "career_sim.__main__:main"
ENTRY_NAME = "career-sim"

#: 运行时数据（跟着 exe 走，必须能在磁盘上找到）。实际声明在 .spec 的 DATAS，
#: 这里留一份供构建前自检。
DATAS = [
    (ROOT / "alembic.ini", "."),
    (ROOT / "migrations", "migrations"),
    (ROOT / "migrations" / "script.py.mako", "migrations"),
    (CONTRACTS, "contracts"),
]

#: 隐藏导入清单同样在 .spec 的 HIDDEN_IMPORTS；这里留一份供自检。
#: - uvicorn 的 ``uvloop``/``httptools``/``websockets`` 在 Windows 上通常不装，
#:   但 uvicorn 会 try-import，显式列出可避免「有条件导入被裁掉」的误判。
#: - psycopg / psycopg_binary：二进制 wheel，PyInstaller 有时漏掉 .libs。
#: - alembic 的 template 与 ``alembic.config`` 的动态导入。
#: - pydantic v2 的 ``pydantic_core`` 与 JSON Schema 生成路径。
#: - argon2：安全口令哈希（cffi 动态库）。
HIDDEN_IMPORTS = [
    "uvicorn",
    "sqlalchemy.dialects.postgresql",
    "alembic",
    "psycopg",
    "psycopg_binary",
    "pydantic",
    "pydantic_core",
    "argon2",
    "starlette.staticfiles",
]


def _check_deps() -> None:
    try:
        import PyInstaller  # noqa: F401
    except ImportError as exc:  # pragma: no cover - 环境提示
        raise SystemExit(
            "缺少 PyInstaller。装构建环境：\n"
            f"    python -m pip install {PYINSTALLER_REQUIREMENT}\n"
            "（本仓库的运行时依赖在 services/platform/.deps，用 "
            "scripts/prepare_offline_deps.py 准备；构建需要额外装 PyInstaller。）"
        ) from exc


def _check_datas() -> None:
    missing = [str(source) for source, _ in DATAS if not source.exists()]
    if missing:
        raise SystemExit(f"数据源不存在：{missing}")


def main() -> int:
    parser = argparse.ArgumentParser(description="冻结 career-sim 桌面随附可执行")
    parser.add_argument("--onefile", action="store_true", help="打成一个 exe（默认 onedir）")
    parser.add_argument("--no-postgres", action="store_true", help="不在产物里带 PostgreSQL 二进制")
    parser.add_argument("--clean", action="store_true", help="先清 dist/build")
    args = parser.parse_args()

    _check_deps()
    _check_datas()
    import PyInstaller

    print(f"PyInstaller {PyInstaller.__version__}")
    print(f"Python {sys.version.split()[0]} ({sys.platform})")

    if args.clean:
        for path in (DIST, WORK):
            shutil.rmtree(path, ignore_errors=True)

    DIST.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)

    # 只传「运行期」选项；datas / hiddenimports / excludes / console=False 都在 .spec 里
    # （makespec 选项与 .spec 同传会被 PyInstaller 拒绝）。
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(DIST),
        "--workpath",
        str(WORK),
    ]
    if args.onefile:
        command.append("--onefile")

    command.append(SPEC)

    print("build:", " ".join(str(item) for item in command))
    completed = subprocess.run(command, check=False)
    if completed.returncode != 0:
        print(f"PyInstaller 退出码 {completed.returncode}")
        return completed.returncode

    exe = DIST / ENTRY_NAME / f"{ENTRY_NAME}.exe" if not args.onefile else DIST / f"{ENTRY_NAME}.exe"
    if not exe.is_file():
        print(f"找不到产物 {exe}")
        return 1

    # PostgreSQL 二进制：产物里放 postgres/（onedir 布局下与 exe 同级）。
    # 注意 --clean 会把 dist/ 整个删掉，所以这里在**清理之后**兜底恢复 PG 树。
    pg_source = PACKAGING / "dist" / "postgres" / "pgsql"
    if not args.no_postgres:
        if not pg_source.is_dir():
            print("dist/postgres/pgsql 缺失，先跑 fetch-postgres.py 恢复")
            fetch = subprocess.run(
                [sys.executable, str(PACKAGING / "fetch-postgres.py")], check=False
            )
            if fetch.returncode != 0 or not pg_source.is_dir():
                print("PostgreSQL 二进制准备失败；用 --no-postgres 可只打后端 exe")
                return 1
        pg_target = exe.parent / "postgres"
        if pg_target.exists():
            shutil.rmtree(pg_target)
        shutil.copytree(pg_source, pg_target)
        print(f"已收编 PostgreSQL 二进制 -> {pg_target}")

    size_mb = sum(p.stat().st_size for p in exe.parent.rglob("*") if p.is_file()) / (1 << 20)
    info = PACKAGING / "BUILD-INFO.txt"
    info.write_text(
        "\n".join(
            [
                f"pyinstaller={PyInstaller.__version__}",
                f"python={sys.version.split()[0]}",
                f"platform={sys.platform}",
                f"mode={'onefile' if args.onefile else 'onedir'}",
                f"entry={ENTRY_MODULE}",
                f"exe={exe}",
                f"total_size_mb={size_mb:.1f}",
                f"postgres={'bundled' if not args.no_postgres else 'excluded'}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"产物：{exe}（整目录 {size_mb:.1f} MiB）")
    print(f"构建信息：{info}")
    print(
        "\n下一步：\n"
        "  python scripts/verify_desktop_supervisor.py    # 起 supervisor 并跑验收断言\n"
        "  （冻结产物验收把 --pg-bin/--data-dir 指到 dist/career-sim/ 下即可）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
