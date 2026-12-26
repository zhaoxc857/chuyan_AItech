#!/usr/bin/env sh
# 一条命令把空库带到可服务状态：迁移（可重复执行）+ 载入 C01 发布包。
# 用法（在 services/platform 下）：
#   ./scripts/bootstrap.sh [发布包 JSON 路径]
# 不带参数时使用 contracts/fixtures/c01-release-pack.json。
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$HERE/.." && pwd)
cd "$ROOT"

PYTHON=${PYTHON:-python}
PACK=${1:-}

echo "==> alembic upgrade head（重复执行为 no-op）"
"$PYTHON" -m alembic upgrade head

echo "==> 载入发布包"
if [ -n "$PACK" ]; then
    "$PYTHON" -m career_sim.content.seed --pack "$PACK"
else
    "$PYTHON" -m career_sim.content.seed --default
fi

echo "==> 完成。启动："
echo "    API    : python -m career_sim.api"
echo "    Worker : python -m career_sim.worker"
