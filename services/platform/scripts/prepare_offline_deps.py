#!/usr/bin/env python3
"""离线准备测试依赖：从 PyPI 下载固定版本 wheel 并解包到 services/platform/.deps。

本会话的 pwsh 沙箱不允许 pip 使用临时目录（mkdtemp 创建的目录不可写），
因此用「下载 + 解包」代替 ``pip install --target``。产物只在本地用于跑测试，
不进 Git（.gitignore 已忽略 .deps / .wheels）。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WHEELS = ROOT / ".wheels"
DEPS = ROOT / ".deps"

PACKAGES = [
    ("fastapi", "0.115.6"),
    ("starlette", "0.41.3"),
    ("pydantic", "2.9.2"),
    ("pydantic-core", "2.23.4"),
    ("annotated-types", "0.7.0"),
    ("typing-extensions", "4.12.2"),
    ("sqlalchemy", "2.0.36"),
    ("alembic", "1.14.0"),
    ("mako", "1.3.6"),
    ("markupsafe", "3.0.2"),
    ("uvicorn", "0.32.1"),
    ("click", "8.1.7"),
    ("h11", "0.14.0"),
    ("anyio", "4.6.2.post1"),
    ("idna", "3.10"),
    ("sniffio", "1.3.1"),
    ("httpx", "0.28.1"),
    ("httpcore", "1.0.7"),
    ("certifi", "2024.12.14"),
    ("pytest", "8.3.4"),
    ("pluggy", "1.5.0"),
    ("iniconfig", "2.0.0"),
    ("packaging", "24.2"),
    ("psycopg", "3.2.3"),
    ("psycopg-binary", "3.2.3"),
    ("ruff", "0.8.6"),
    ("mypy", "1.14.1"),
    ("mypy_extensions", "1.0.0"),
    ("pathspec", "0.12.1"),
    ("tomli", "2.2.1"),
    ("python-multipart", "0.0.34"),
    ("argon2-cffi", "25.1.0"),
    ("argon2-cffi-bindings", "26.2.0"),
    ("cffi", "2.1.1"),
    ("pycparser", "3.12"),
    ("pyjwt", "2.15.1"),
    ("cryptography", "51.0.1"),
    ("filelock", "4.7.0"),
    ("jsonschema", "4.26.0"),
    ("jsonschema-specifications", "2025.9.1"),
    ("referencing", "0.37.0"),
    ("rpds-py", "2026.9.1"),
    ("attrs", "26.1.0"),
    ("sherpa-onnx", "2.0.3"),
    ("sherpa-onnx-core", "2.0.3"),
    ("av", "19.0.2"),
    ("pywin32", "312"),
]


def pick_wheel(urls: list[dict]) -> dict | None:
    """优先 Windows + 当前解释器标签，再 abi3，最后纯 Python。"""
    wheels = [item for item in urls if item["filename"].endswith(".whl")]
    for platform in ("win_amd64", "win32"):
        for tag in ("cp312", "abi3", "py3-none"):
            for wheel in wheels:
                if platform in wheel["filename"] and tag in wheel["filename"]:
                    return wheel
    for pattern in ("py3-none-any", "py2.py3-none-any"):
        for wheel in wheels:
            if pattern in wheel["filename"]:
                return wheel
    return wheels[0] if wheels else None


def fetch(url: str, dest: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "career-sim-dev/1.0"})
    with urllib.request.urlopen(request, timeout=300) as response, open(dest, "wb") as handle:
        while True:
            chunk = response.read(1 << 20)
            if not chunk:
                break
            handle.write(chunk)


def main() -> int:
    os.makedirs(WHEELS, exist_ok=True)
    os.makedirs(DEPS, exist_ok=True)
    failures: list[str] = []
    for name, version in PACKAGES:
        try:
            api = f"https://pypi.org/pypi/{name}/{version}/json"
            request = urllib.request.Request(api, headers={"User-Agent": "career-sim-dev/1.0"})
            with urllib.request.urlopen(request, timeout=120) as response:
                data = json.load(response)
            wheel = pick_wheel(data["urls"])
            if wheel is None:
                failures.append(f"{name} {version}: 没有可用 wheel")
                continue
            target = WHEELS / wheel["filename"]
            if not target.is_file():
                fetch(wheel["url"], target)
            print(f"OK   {name} {version} -> {wheel['filename']}")
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{name} {version}: {type(exc).__name__}: {exc}")
            print(f"FAIL {name} {version}: {exc}")

    print("\n--- 解包到 .deps ---")
    for wheel in sorted(WHEELS.glob("*.whl")):
        try:
            with zipfile.ZipFile(wheel) as archive:
                archive.extractall(DEPS)
            print(f"unpacked {wheel.name}")
        except Exception as exc:  # noqa: BLE001
            failures.append(f"unpack {wheel.name}: {exc}")

    bin_dir = DEPS / "bin"
    os.makedirs(bin_dir, exist_ok=True)
    for scripts_dir in sorted(DEPS.glob("*.data/scripts")):
        for entry in scripts_dir.iterdir():
            if entry.is_file():
                shutil.copy2(entry, bin_dir / entry.name)

    print("\n--- 校验导入 ---")
    sys.path.insert(0, str(DEPS))
    if sys.platform == "win32":
        for sub in ("win32", "win32/lib", "Pythonwin"):
            candidate = DEPS / sub
            if candidate.is_dir() and str(candidate) not in sys.path:
                sys.path.insert(0, str(candidate))
        dll_dir = DEPS / "pywin32_system32"
        if dll_dir.is_dir() and hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(dll_dir))
    for module in (
        "sqlalchemy",
        "alembic",
        "fastapi",
        "pydantic",
        "starlette",
        "uvicorn",
        "httpx",
        "pytest",
        "psycopg",
        "mypy",
        "ruff",
        "python_multipart",
        "argon2",
        "jsonschema",
        "sherpa_onnx",
        "av",
        *(("win32com.client",) if sys.platform == "win32" else ()),
    ):
        try:
            __import__(module)
            print(f"import ok: {module}")
        except Exception as exc:  # noqa: BLE001
            failures.append(f"import {module}: {exc}")
            print(f"import FAIL: {module}: {exc}")

    if failures:
        print("\n失败项:")
        for item in failures:
            print("  -", item)
        return 1
    print("\n全部就绪。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
