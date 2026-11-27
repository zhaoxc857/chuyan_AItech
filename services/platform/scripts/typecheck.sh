#!/usr/bin/env sh
# typecheck：mypy（src 布局，见 pyproject [tool.mypy]）。
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
exec mypy "$@"
