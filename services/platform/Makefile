# services/platform 开发命令
# 一键从空库起服务：make bootstrap && make api && make worker（api / worker 各占一个终端）。

SHELL := /bin/sh
PY ?= python
PACKAGE := career_sim

.PHONY: help install lint format typecheck test test-postgres smoke offline-deps migrate seed bootstrap api worker clean

help:
	@echo "targets:"
	@echo "  install       pip install -e '.[dev]'"
	@echo "  lint          ruff check"
	@echo "  format        ruff format"
	@echo "  typecheck     mypy"
	@echo "  test          单元测试（不需要数据库）"
	@echo "  test-postgres 集成测试（需要 PLATFORM_TEST_DATABASE_URL 指向的 PostgreSQL）"
	@echo "  smoke         冒烟：迁移 + seed + 队列 + Worker + API（SQLite 也能跑）"
	@echo "  offline-deps  在不能 pip install 的环境里准备本地依赖（.deps）"
	@echo "  migrate       alembic upgrade head（可重复执行）"
	@echo "  seed          从 contracts fixtures 载入 C01 发布包"
	@echo "  bootstrap     migrate + seed（本地开发 / 部署前一次性执行）"
	@echo "  api           启动 API 进程"
	@echo "  worker        启动 Worker 进程"

install:
	$(PY) -m pip install -e ".[dev]"

lint:
	ruff check src tests

format:
	ruff format src tests

typecheck:
	mypy

test:
	$(PY) scripts/run-tests.py -m "not postgres"

test-postgres:
	$(PY) scripts/run-tests.py -m postgres

smoke:
	$(PY) scripts/smoke.py --migrate --seed

offline-deps:
	$(PY) scripts/prepare_offline_deps.py

migrate:
	$(PY) -m alembic upgrade head

seed:
	$(PY) -m $(PACKAGE).content.seed --default

bootstrap:
	$(PY) -m $(PACKAGE).cli bootstrap

api:
	$(PY) -m $(PACKAGE).api

worker:
	$(PY) -m $(PACKAGE).worker

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage dist build *.egg-info
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
