#!/usr/bin/env sh
# lint：ruff check（含 import 排序）。退出码非 0 表示存在违规。
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
exec ruff check src tests "$@"
