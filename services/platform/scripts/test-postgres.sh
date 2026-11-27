#!/usr/bin/env sh
# 集成测试：需要 PostgreSQL。默认库由 PLATFORM_TEST_DATABASE_URL 决定，
# 未设置时使用 postgresql+psycopg://postgres:postgres@localhost:5432/career_sim_test。
# 库不存在时会用 CREATE DATABASE 尝试创建（需要相应权限）。
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
exec python -m pytest -m postgres "$@"
