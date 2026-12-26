# -*- mode: python -*-
"""PyInstaller spec：career-sim 桌面随附可执行（Tauri sidecar）。

用法::

    python packaging/build.py                    # onedir（默认，推荐）
    python packaging/build.py --onefile          # onefile
    pyinstaller --noconfirm --clean packaging/career-sim.spec   # 手工

取舍与背景见 ``packaging/README.md`` 与 ``packaging/build.py`` 的 docstring；
一句话：默认 onedir，因为 ``career_sim.cli`` 在导入时解析 alembic.ini/migrations，
onefile 的 ``sys._MEIPASS`` 每个子进程都会重新解压，既慢又可能拿到不同快照。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs, collect_submodules

# PyInstaller 执行 spec 时不注入 __file__，但会注入 SPECPATH（spec 所在目录）。
# 不在 PyInstaller 里跑（例如被 lint / 静态检查 import）时退到 cwd。
try:
    HERE = Path(SPECPATH).resolve()  # noqa: F821 - PyInstaller 注入
except NameError:  # pragma: no cover - 仅在非 PyInstaller 上下文发生
    HERE = Path.cwd()

PLATFORM = HERE.parent                          # services/platform
REPO = PLATFORM.parent.parent                   # 仓库根
SRC = PLATFORM / "src"
DEPS = PLATFORM / ".deps"                       # 离线依赖（scripts/prepare_offline_deps.py）
CONTRACTS = REPO / "contracts"
CONTENT = REPO / "content"

for _extra_path in (str(DEPS), str(SRC)):
    if _extra_path not in sys.path:
        sys.path.insert(0, _extra_path)

_CATALOG = json.loads((CONTENT / "catalog.json").read_text(encoding="utf-8"))
_PACK_DIRS = sorted({Path(str(pack["path"])).parts[0] for pack in _CATALOG["packs"]})

_SHERPA_DATAS, _SHERPA_BINARIES, _SHERPA_HIDDEN = collect_all("sherpa_onnx")
_AV_DATAS, _AV_BINARIES, _AV_HIDDEN = collect_all("av")
_WIN32COM_HIDDEN = collect_submodules("win32com")
_CAREER_SIM_HIDDEN = collect_submodules("career_sim")

block_cipher = None

#: (源路径, 目标相对目录)。目标目录相对 exe 同级根（onedir）或 _MEIPASS（onefile）。
DATAS = [
    (str(PLATFORM / "alembic.ini"), "."),
    (str(PLATFORM / "migrations"), "migrations"),
    (str(PLATFORM / "migrations" / "script.py.mako"), "migrations"),
    (str(CONTRACTS), "contracts"),
    (str(CONTENT / "catalog.json"), "content"),
    *[(str(CONTENT / pack_dir), f"content/{pack_dir}") for pack_dir in _PACK_DIRS],
    *_SHERPA_DATAS,
    *_AV_DATAS,
]
if (DEPS / "av.libs").is_dir():
    DATAS.append((str(DEPS / "av.libs"), "av.libs"))
if (PLATFORM / "models" / "sensevoice-small-int8").is_dir():
    DATAS.append((str(PLATFORM / "models" / "sensevoice-small-int8"), "models/sensevoice-small-int8"))

BINARIES = [
    *_SHERPA_BINARIES,
    *_AV_BINARIES,
    *collect_dynamic_libs("sherpa_onnx"),
]
_SHERPA_LIB_DIR = DEPS / "sherpa_onnx" / "lib"
if _SHERPA_LIB_DIR.is_dir():
    for _pyd in sorted(_SHERPA_LIB_DIR.glob("*.pyd")):
        BINARIES.append((str(_pyd), "sherpa_onnx/lib"))

#: 实跑补出来的隐藏导入。uvicorn 的条件导入、psycopg 的二进制 wheel、
#: alembic/pydantic 的动态导入路径，缺一个就是「本机能跑、冻完就崩」。
HIDDEN_IMPORTS = [
    # uvicorn：按可用后端条件导入，静态分析看不出来
    "uvicorn",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    # SQLAlchemy / Alembic
    "sqlalchemy.dialects.postgresql",
    "sqlalchemy.dialects.sqlite",
    "alembic",
    "alembic.command",
    "alembic.config",
    "alembic.operations",
    "alembic.runtime.environment",
    "alembic.runtime.migration",
    "alembic.script",
    "alembic.util",
    # psycopg3：二进制 wheel，PyInstaller 偶尔漏掉 .libs 与类型模块
    "psycopg",
    "psycopg_binary",
    "psycopg.types.datetime",
    "psycopg.types.string",
    # pydantic v2
    "pydantic",
    "pydantic_core",
    "pydantic.deprecated.decorator",
    # argon2-cffi：安全口令哈希（cffi 动态库）
    "argon2",
    "_argon2_cffi_bindings._ffi",
    "cffi",
    # ChatGPT 官方 OAuth 登录、ID Token 签名校验及本机凭据保护
    "jwt",
    "cryptography.hazmat.bindings._rust",
    *collect_submodules("filelock"),
    "win32crypt",
    # Starlette 静态挂载（桌面同源模式 PLATFORM_UI_DIR）与 multipart 上传
    "starlette.staticfiles",
    "python_multipart",
    "anyio",
    "anyio._backends._asyncio",
    # alembic 模板引擎
    "mako",
    "markupsafe",
    # 本机离线语音识别与解码（sherpa-onnx + PyAV）
    "sherpa_onnx",
    "sherpa_onnx.lib._sherpa_onnx",
    *_SHERPA_HIDDEN,
    "av",
    "fractions",
    "dataclasses",
    "uuid",
    *_AV_HIDDEN,
    # Windows 本机语音合成（pywin32 COM / SAPI5 / WinRT）
    "win32com",
    "win32com.client",
    "win32com.client.dynamic",
    "win32com.client.gencache",
    "win32com.client.genpy",
    "pythoncom",
    "pywintypes",
    "win32api",
    *_WIN32COM_HIDDEN,
    *_CAREER_SIM_HIDDEN,
]

#: 开发/测试依赖：裁掉以缩小包体。jsonschema 被裁后 seed 会自动降级到内置紧凑
#: 校验器（少一层权威交叉校验，其余行为不变）。
EXCLUDES = [
    "pytest",
    "pytest_cov",
    "_pytest",
    "mypy",
    "mypyc",
    "ruff",
    "jsonschema",
    "IPython",
    "tkinter",
    "setuptools",
    "pip",
]

#: 纯 Python 包在 onedir 下其实不需要 collect_all；但 career_sim 用了
#: ``importlib`` 之外的动态点（content 校验器、providers 注册表），
#: collect_submodules 比手列 hiddenimports 稳。
COLLECT_SUBMODULES = ["career_sim"]

a = Analysis(  # noqa: F821 - PyInstaller 注入
    [str(SRC / "career_sim" / "__main__.py")],
    pathex=[str(SRC), str(DEPS)],
    binaries=BINARIES,
    datas=DATAS,
    hiddenimports=HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="career-sim",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,          # windowed：不弹控制台窗口
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="career-sim",
)
