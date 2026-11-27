#!/usr/bin/env sh
# 单元测试：不需要数据库，可在任意 Python 3.11+ 环境运行。
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
exec python -m pytest -m "not postgres" "$@"
