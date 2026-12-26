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
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
SRC = ROOT / "src"
CONTRACTS = ROOT.parents[1] / "contracts"
CONTENT = ROOT.parents[1] / "content"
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
    (CONTENT / "catalog.json", "content"),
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
    "jwt",
    "filelock",
    "cryptography.hazmat.bindings._rust",
    "win32crypt",
    "starlette.staticfiles",
    "sherpa_onnx",
    "av",
    "win32com",
    "pythoncom",
    "pywintypes",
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


def _published_pack_dirs() -> tuple[dict, list[str]]:
    catalog_path = CONTENT / "catalog.json"
    if not catalog_path.is_file():
        raise SystemExit(f"找不到内容发布目录：{catalog_path}")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    packs = catalog.get("packs") or []
    expected = {"interviewer": 9, "customer-liaison": 7, "project-manager": 6}
    published = [p for p in packs if p.get("stableKey") and p.get("status") == "published"]
    if (
        catalog.get("expectedTotalTasks") != 22 or len(packs) != 22
        or len({p["stableKey"] for p in published}) != 22
        or catalog.get("expectedRoleCounts") != expected
        or Counter(p.get("roleStableKey") for p in published) != expected
    ):
        raise SystemExit(f"content/catalog.json 应含 22 个唯一发布包，角色分布应为 {expected}")
    pack_dirs = sorted({Path(str(pack["path"])).parts[0] for pack in packs})
    return catalog, pack_dirs


def _published_files(catalog: dict) -> list[Path]:
    """按源发布清单枚举运行时文件，防止随包清单漏掉部件而蒙混过关。"""
    files = [CONTENT / "catalog.json"]
    for pack in catalog["packs"]:
        source = CONTENT / pack["path"]
        if not source.is_file():
            raise SystemExit(f"缺少发布清单：{source}")
        manifest = json.loads(source.read_text(encoding="utf-8"))
        parts = manifest.get("parts") or {}
        if (
            manifest.get("stableKey") != pack["stableKey"] or manifest.get("releaseStatus") != "published"
            or set(parts) != {"role", "scenario", "rubric", "prompt", "scorerPolicy"}
            or len(set(parts.values())) != 5
        ):
            raise SystemExit(f"发布清单标识、状态或部件不完整：{source}")
        files.append(source)
        files.extend(source.parent / name for name in parts.values())
    return files


def _check_datas() -> None:
    missing = [str(source) for source, _ in DATAS if not source.exists()]
    catalog, _ = _published_pack_dirs()
    missing.extend(str(item) for item in _published_files(catalog) if not item.is_file())
    if missing:
        raise SystemExit(f"数据源不存在：{missing}")


def _ignore_python_cache(_directory: str, names: list[str]) -> set[str]:
    return {name for name in names if name == "__pycache__" or name.endswith((".pyc", ".pyo"))}


def _sync_runtime_assets(target_root: Path) -> None:
    """将 alembic/migrations/contracts/content 同步到 dist/career-sim/ 顶层目录。"""
    shutil.copy2(ROOT / "alembic.ini", target_root / "alembic.ini")
    for name, src_dir in (("migrations", ROOT / "migrations"), ("contracts", CONTRACTS)):
        dst_dir = target_root / name
        if dst_dir.exists():
            shutil.rmtree(dst_dir)
        shutil.copytree(src_dir, dst_dir, ignore=_ignore_python_cache)

    _, pack_dirs = _published_pack_dirs()
    dst_content = target_root / "content"
    if dst_content.exists():
        shutil.rmtree(dst_content)
    dst_content.mkdir(parents=True, exist_ok=True)
    shutil.copy2(CONTENT / "catalog.json", dst_content / "catalog.json")
    for pack_dir in pack_dirs:
        shutil.copytree(
            CONTENT / pack_dir,
            dst_content / pack_dir,
            ignore=_ignore_python_cache,
        )

    optional_asr_model = ROOT / "models" / "sensevoice-small-int8"
    if (optional_asr_model / "model.int8.onnx").is_file():
        dst_model = target_root / "models" / "sensevoice-small-int8"
        if dst_model.exists():
            shutil.rmtree(dst_model)
        dst_model.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(optional_asr_model, dst_model, ignore=_ignore_python_cache)

    # 清理 PyInstaller _internal 下可能混入的 __pycache__/*.pyc
    internal_dir = target_root / "_internal"
    if internal_dir.is_dir():
        for name in ("migrations", "contracts", "content"):
            sub = internal_dir / name
            if sub.is_dir():
                for pyc_dir in sub.rglob("__pycache__"):
                    shutil.rmtree(pyc_dir, ignore_errors=True)
                for pyc_file in sub.rglob("*.pyc"):
                    pyc_file.unlink(missing_ok=True)


def _latest_source_mtime() -> tuple[float, Path]:
    _, pack_dirs = _published_pack_dirs()
    watch_paths: list[Path] = [
        ROOT / "alembic.ini",
        ROOT / "pyproject.toml",
        ROOT / "scripts" / "prepare_offline_deps.py",
        PACKAGING / "build.py",
        PACKAGING / "career-sim.spec",
        CONTENT / "catalog.json",
    ]
    watch_dirs: list[Path] = [
        SRC,
        ROOT / "migrations",
        CONTRACTS,
        *[CONTENT / pack_dir for pack_dir in pack_dirs],
    ]
    newest_mtime = 0.0
    newest_path = PACKAGING / "build.py"
    for item in watch_paths:
        if item.is_file():
            mtime = item.stat().st_mtime
            if mtime > newest_mtime:
                newest_mtime = mtime
                newest_path = item
    for root_dir in watch_dirs:
        if not root_dir.is_dir():
            continue
        for item in root_dir.rglob("*"):
            if not item.is_file():
                continue
            parts = set(item.parts)
            if "__pycache__" in parts or any(p.endswith(".egg-info") for p in parts):
                continue
            if item.suffix in {".pyc", ".pyo"}:
                continue
            mtime = item.stat().st_mtime
            if mtime > newest_mtime:
                newest_mtime = mtime
                newest_path = item
    return newest_mtime, newest_path


def check_freshness(dist_dir: Path = DIST / ENTRY_NAME) -> tuple[bool, list[str]]:
    issues: list[str] = []
    exe = dist_dir / f"{ENTRY_NAME}.exe"
    if not exe.is_file():
        issues.append(f"stale: missing frozen executable {exe}")
    for rel in (
        "alembic.ini",
        "contracts/enums.json",
        "postgres/bin/initdb.exe",
    ):
        if not (dist_dir / rel).is_file():
            issues.append(f"stale: missing bundled file {dist_dir / rel}")

    catalog, _ = _published_pack_dirs()
    for source in _published_files(catalog):
        rel = Path("content") / source.relative_to(CONTENT)
        bundled = dist_dir / rel
        if not source.is_file():
            issues.append(f"stale: missing source file {source}")
        elif not bundled.is_file():
            issues.append(f"stale: missing bundled file {rel}")
        elif bundled.read_bytes() != source.read_bytes():
            issues.append(f"stale: bundled file {rel} differs from source")

    src_migs = sorted(p.name for p in (ROOT / "migrations" / "versions").glob("*.py"))
    dst_mig_dir = dist_dir / "migrations" / "versions"
    dst_migs = sorted(p.name for p in dst_mig_dir.glob("*.py")) if dst_mig_dir.is_dir() else []
    if src_migs != dst_migs:
        issues.append(f"stale: migrations mismatch src={src_migs} dist={dst_migs}")

    internal_dir = dist_dir / "_internal"
    if not internal_dir.is_dir():
        issues.append(f"stale: missing PyInstaller runtime directory {internal_dir}")
    else:
        for rel in (
            "sherpa_onnx/lib/onnxruntime.dll",
            "sherpa_onnx/lib/sherpa-onnx-c-api.dll",
            "sherpa_onnx/lib/sherpa-onnx-cxx-api.dll",
        ):
            if not (internal_dir / rel).is_file():
                issues.append(f"stale: missing bundled native ASR runtime {internal_dir / rel}")
        native_globs = [
            ("sherpa_onnx/lib", "_sherpa_onnx*.pyd", "sherpa_onnx native extension"),
            ("av", "_core*.pyd", "PyAV _core native extension"),
            ("av.libs", "avcodec-*.dll", "FFmpeg avcodec DLL"),
            ("av.libs", "avformat-*.dll", "FFmpeg avformat DLL"),
            ("av.libs", "avutil-*.dll", "FFmpeg avutil DLL"),
            ("pywin32_system32", "pythoncom*.dll", "pywin32 pythoncom DLL"),
            ("pywin32_system32", "pywintypes*.dll", "pywin32 pywintypes DLL"),
            ("win32", "win32api*.pyd", "pywin32 win32api extension"),
            ("win32", "win32crypt*.pyd", "ChatGPT DPAPI win32crypt extension"),
            ("cryptography/hazmat/bindings", "_rust*.pyd", "ChatGPT cryptography _rust extension"),
        ]
        for rel_dir, pattern, desc in native_globs:
            target_sub = internal_dir / rel_dir
            # .pyd 可附加解释器或 ABI 标签，但导入的模块名必须完全一致。
            if not target_sub.is_dir() or not any(
                p.is_file() and (
                    not pattern.endswith("*.pyd")
                    or p.name.partition(".")[0] == pattern.removesuffix("*.pyd")
                )
                for p in target_sub.glob(pattern)
            ):
                issues.append(f"stale: missing bundled {desc} ({target_sub / pattern})")

    if exe.is_file():
        newest_mtime, newest_path = _latest_source_mtime()
        exe_mtime = exe.stat().st_mtime
        if newest_mtime > exe_mtime:
            issues.append(
                f"stale: source {newest_path} (mtime={newest_mtime:.3f}) is newer than {exe} (mtime={exe_mtime:.3f})"
            )
    return not issues, issues


def main() -> int:
    parser = argparse.ArgumentParser(description="冻结 career-sim 桌面随附可执行")
    parser.add_argument("--onefile", action="store_true", help="打成一个 exe（默认 onedir）")
    parser.add_argument("--no-postgres", action="store_true", help="不在产物里带 PostgreSQL 二进制")
    parser.add_argument("--clean", action="store_true", help="先清 dist/career-sim 与 build")
    parser.add_argument("--check-freshness", action="store_true", help="校验 dist/career-sim 是否最新（否则输出 stale 并退出 1）")
    args = parser.parse_args()

    if args.check_freshness:
        fresh, issues = check_freshness()
        if fresh:
            print(f"fresh: {DIST / ENTRY_NAME} is up-to-date")
            return 0
        for issue in issues:
            print(issue, file=sys.stderr)
        return 1

    _check_deps()
    _check_datas()
    import PyInstaller

    print(f"PyInstaller {PyInstaller.__version__}")
    print(f"Python {sys.version.split()[0]} ({sys.platform})")

    if args.clean:
        for path in (DIST / ENTRY_NAME, DIST / f"{ENTRY_NAME}.exe", WORK):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif path.is_file():
                path.unlink(missing_ok=True)

    DIST.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="cs-pkg-") as stage_tmp:
        stage_root = Path(stage_tmp)
        stage_dist = stage_root / "dist"
        stage_work = stage_root / "work" if args.clean else WORK
        stage_dist.mkdir(parents=True, exist_ok=True)
        stage_work.mkdir(parents=True, exist_ok=True)

        # 只传「运行期」选项；datas / hiddenimports / excludes / console=False 都在 .spec 里
        # （makespec 选项与 .spec 同传会被 PyInstaller 拒绝）。
        command = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(stage_dist),
            "--workpath",
            str(stage_work),
        ]
        if args.onefile:
            command.append("--onefile")

        command.append(SPEC)

        print("build:", " ".join(str(item) for item in command))
        completed = subprocess.run(command, check=False)
        if completed.returncode != 0:
            print(f"PyInstaller 退出码 {completed.returncode}")
            return completed.returncode

        stage_exe = (
            stage_dist / ENTRY_NAME / f"{ENTRY_NAME}.exe"
            if not args.onefile
            else stage_dist / f"{ENTRY_NAME}.exe"
        )
        if not stage_exe.is_file():
            print(f"找不到产物 {stage_exe}")
            return 1

        if not args.onefile:
            _sync_runtime_assets(stage_exe.parent)

        # PostgreSQL 二进制：产物里放 postgres/（onedir 布局下与 exe 同级）。
        pg_source = PACKAGING / "dist" / "postgres" / "pgsql"
        if not args.no_postgres:
            if not pg_source.is_dir():
                print("dist/postgres/pgsql 缺失，尝试从 cache 恢复或下载")
                cache_zip = PACKAGING / "cache" / "postgresql-16.4-1-windows-x64-binaries.zip"
                fetch_cmd = [sys.executable, str(PACKAGING / "fetch-postgres.py")]
                if cache_zip.is_file():
                    fetch_cmd.append("--extract")
                fetch = subprocess.run(fetch_cmd, check=False)
                if fetch.returncode != 0 or not pg_source.is_dir():
                    print("PostgreSQL 二进制准备失败；用 --no-postgres 可只打后端 exe")
                    return 1
            pg_target = stage_exe.parent / "postgres"
            if pg_target.exists():
                shutil.rmtree(pg_target)
            shutil.copytree(pg_source, pg_target)
            print(f"已收编 PostgreSQL 二进制 -> {pg_target}")

        # 在 Windows 上确保可执行文件与 DLL 不继承工作区可能存在的 Low Mandatory Level
        # （Low IL 会导致 Medium 进程加载 DLL 时触发 0xC0000142）。
        if sys.platform == "win32":
            acl_target = stage_exe if args.onefile else stage_exe.parent
            subprocess.run(
                ["icacls", str(acl_target), "/setintegritylevel", "(OI)(CI)M", "/T", "/Q"]
                if not args.onefile
                else ["icacls", str(acl_target), "/setintegritylevel", "M", "/Q"],
                check=False,
                capture_output=True,
            )

        exe = DIST / ENTRY_NAME / f"{ENTRY_NAME}.exe" if not args.onefile else DIST / f"{ENTRY_NAME}.exe"
        target_artifact = exe if args.onefile else exe.parent
        staged_artifact = stage_exe if args.onefile else stage_exe.parent
        # 用重试后的 os.rename 原子迁移，避免 Windows Defender 短暂占用时 shutil.move
        # 退化为 copytree 导致重新继承工作区目录的 Low Mandatory Level。
        last_err: OSError | None = None
        for _attempt in range(12):
            try:
                if target_artifact.is_dir():
                    shutil.rmtree(target_artifact)
                elif target_artifact.is_file():
                    target_artifact.unlink()
                os.rename(staged_artifact, target_artifact)
                last_err = None
                break
            except OSError as exc:
                last_err = exc
                time.sleep(0.5)
        if last_err is not None:
            raise RuntimeError(f"无法将冻结产物迁移至 {target_artifact}（可能被进程占用）：{last_err}")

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
