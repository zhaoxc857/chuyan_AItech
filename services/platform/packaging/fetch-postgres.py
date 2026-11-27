#!/usr/bin/env python3
"""下载并校验 PostgreSQL 16 Windows 二进制（构建期一次性执行）。

用法::

    python packaging/fetch-postgres.py            # 下载 + 校验 + 抽取 bin/
    python packaging/fetch-postgres.py --verify   # 只校验已下载的 zip
    python packaging/fetch-postgres.py --extract  # 只抽取（zip 已在 cache/）

产物：``packaging/dist/postgres/pgsql/{bin,share,lib}``——只保留运行 PostgreSQL
服务端真正需要的部分（去掉 doc/include/pgAdmin 与 stackbuilder），缩小 Tauri 包体。

版本与 sha256 是**固定**的：PG 小版本升级要显式改这两个常量并重新记录，
不允许「永远取最新」——桌面安装包必须可复现。
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

PACKAGING = Path(__file__).resolve().parent
CACHE = PACKAGING / "cache"
DIST = PACKAGING / "dist" / "postgres"

#: 固定版本（EDB Windows binaries zip 命名：postgresql-<version>-<build>-windows-x64-binaries.zip）
PG_VERSION = "16.4"
PG_BUILD = "1"
URL = (
    "https://get.enterprisedb.com/postgresql/"
    f"postgresql-{PG_VERSION}-{PG_BUILD}-windows-x64-binaries.zip"
)
ARCHIVE = f"postgresql-{PG_VERSION}-{PG_BUILD}-windows-x64-binaries.zip"

#: 首见固化的 sha256（EDB 不为该 zip 发布独立摘要，故以首次下载为准并在仓库内固化；
#: 之后每次构建都比对，防止上游静默换包）。
SHA256 = "3508d8f085bc3980f38211a82e3f31e5fcae9952105d3dc2f8be67b64a822baa"

#: 抽取后保留的顶层目录。EDB 的 zip 里混着 pgAdmin 4（一套 Electron 应用，
#: 600+ MiB）、symbols（.pdb 调试符号）、doc / include / StackBuilder——
#: 跑 ``postgres.exe`` / ``initdb.exe`` 一个都不需要，全部删掉。
#: 实测：891 MiB → 120 MiB（bin 71 + lib 25 + share 23）。
KEEP_TOP_LEVEL = {"pgsql"}

#: 明确要删的顶层目录（注意 zip 里的真实名字是 ``pgAdmin 4``，不是 pgAdmin III）。
DROP_TOP_LEVEL = ("pgAdmin 4", "pgAdmin III", "symbols", "doc", "include", "StackBuilder")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(force: bool = False) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    target = CACHE / ARCHIVE
    if target.is_file() and not force:
        print(f"已缓存 {target}（{target.stat().st_size} 字节）")
        return target
    print(f"下载 {URL}")
    request = urllib.request.Request(URL, headers={"User-Agent": "career-sim-dev/1.0"})
    with urllib.request.urlopen(request, timeout=300) as response, target.open("wb") as handle:
        total = int(response.headers.get("Content-Length") or 0)
        written = 0
        while True:
            chunk = response.read(1 << 20)
            if not chunk:
                break
            handle.write(chunk)
            written += len(chunk)
            if total and written % (64 << 20) < (1 << 20):
                print(f"  {written / (1 << 20):.0f}/{total / (1 << 20):.0f} MiB")
    print(f"完成 {target}（{target.stat().st_size} 字节）")
    return target


def verify(archive: Path) -> bool:
    actual = _sha256(archive)
    if actual != SHA256:
        print(f"sha256 不匹配！\n  期望 {SHA256}\n  实际 {actual}")
        return False
    print(f"sha256 校验通过：{actual}")
    return True


def extract(archive: Path) -> Path:
    target = DIST / "pgsql"
    # 清整个 DIST 而不是只清 pgsql/：zip 顶层还有 pgAdmin 4 / symbols / doc 等，
    # 早先手工解压（或换过过滤规则）留下的东西必须一起干掉，否则包体虚胖。
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir(parents=True, exist_ok=True)
    print(f"抽取 {archive.name} -> {target}")
    with zipfile.ZipFile(archive) as bundle:
        members = [
            name
            for name in bundle.namelist()
            if name.split("/")[0] in KEEP_TOP_LEVEL
        ]
        bundle.extractall(DIST, members=members)
    # 兜底：即使成员过滤漏了，也按名字删一遍。
    # 注意 zip 的真实布局：顶层只有 ``pgsql/``，pgAdmin 4 / symbols / doc 等都在
    # ``pgsql/`` **里面**（EDB 的 installer zip 结构），所以两级都要清。
    for base in (DIST, target):
        for junk in DROP_TOP_LEVEL:
            path = base / junk
            if path.exists():
                shutil.rmtree(path, ignore_errors=True)
    for path in target.iterdir():
        if path.is_dir() and path.name not in {"bin", "share", "lib"}:
            shutil.rmtree(path, ignore_errors=True)
    binaries = sorted(p.name for p in (target / "bin").glob("*.exe"))
    print(f"bin/ 下 {len(binaries)} 个可执行：{', '.join(binaries[:6])} …")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="下载/校验/抽取 PostgreSQL Windows 二进制")
    parser.add_argument("--force", action="store_true", help="强制重新下载")
    parser.add_argument("--verify", action="store_true", help="只校验缓存里的 zip")
    parser.add_argument("--extract", action="store_true", help="只抽取（不下载）")
    args = parser.parse_args()

    archive = CACHE / ARCHIVE
    if not args.extract:
        archive = download(force=args.force)
    if not archive.is_file():
        print(f"找不到 {archive}；先不带 --extract 跑一次以下载")
        return 2
    if not verify(archive):
        return 1
    if args.verify:
        return 0
    tree = extract(archive)
    print(f"\nPostgreSQL {PG_VERSION} 就绪：{tree}")
    print("supervisor 默认会找 <exe 同级>/postgres/bin；可用 --pg-bin / CAREER_SIM_PG_BIN 覆盖。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
