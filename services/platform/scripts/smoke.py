#!/usr/bin/env python3
"""冒烟：一条命令验证「迁移 + seed + 队列 + Worker + API」在给定库上真的能跑。

不需要 PostgreSQL：用 SQLite 也能验证装配是否正确
（真实 PostgreSQL 的 SKIP LOCKED / jsonb 行为由 pytest 的 postgres 用例覆盖）。
要连本机 PostgreSQL 就跑 ``--database-url postgresql+psycopg://...``；
桌面端整套生命周期（内嵌 PG + supervisor）见 ``packaging/README.md``。

用法::

    python scripts/smoke.py                       # 用 PLATFORM_DATABASE_URL
    python scripts/smoke.py --migrate --seed      # 先迁移再灌 C01
    python scripts/smoke.py --database-url sqlite+pysqlite:///./smoke.db

退出码 0 = 全绿；非 0 = 哪一步挂了（逐条打印）。
"""

from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _extra in (ROOT / "src", ROOT / ".deps"):
    if _extra.is_dir():
        sys.path.append(str(_extra))

STEPS: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    STEPS.append((name, ok, detail))
    print(f"[{'OK  ' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="career-sim 平台冒烟")
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--migrate", action="store_true", help="先跑 alembic upgrade head")
    parser.add_argument("--seed", action="store_true", help="载入 C01 发布包")
    args = parser.parse_args(argv)

    from career_sim.config import Settings

    settings = Settings.from_env()
    if args.database_url:
        settings = Settings(**{**settings.__dict__, "database_url": args.database_url})
    print(f"database: {settings.database_url}")

    # 1. 迁移 -----------------------------------------------------------
    if args.migrate:
        from career_sim.cli import run_migrations

        try:
            run_migrations(settings.database_url)
            record("alembic upgrade head", True)
        except Exception as exc:  # noqa: BLE001
            record("alembic upgrade head", False, f"{type(exc).__name__}: {exc}")
            return summarize()

    # 2. seed -----------------------------------------------------------
    if args.seed:
        from career_sim.content.seed import main as seed_main

        code = seed_main(["--default", "--database-url", settings.database_url])
        record("seed C01 release pack", code == 0, f"exit={code}")

    # 3. 建表兜底（没跑迁移时至少能验证 ORM 可建表）--------------------
    from career_sim.db import create_schema, make_engine, make_session_factory

    engine = make_engine(settings.database_url)
    try:
        create_schema(engine)
        record("create schema from ORM metadata", True)
    except Exception as exc:  # noqa: BLE001
        record("create schema from ORM metadata", False, f"{type(exc).__name__}: {exc}")
        return summarize()

    factory = make_session_factory(engine)

    # 4. 队列 + Worker --------------------------------------------------
    try:
        from career_sim.jobs.queue import EnqueueRequest, JobQueue
        from career_sim.jobs.worker import JobResult, Worker

        queue = JobQueue(factory)
        logical_key = f"smoke-{uuid.uuid4().hex[:8]}"
        with factory() as session:
            _job, created = queue.enqueue(
                session, EnqueueRequest("demo.echo", logical_key, {"smoke": True})
            )
            session.commit()
        record("enqueue demo.echo", created)

        seen: list[str] = []

        class _Handler:
            def __call__(self, ctx):
                seen.append(ctx.job.logical_key)
                ctx.heartbeat()
                return JobResult.success({"echo": dict(ctx.job.payload)})

        worker = Worker(settings, queue=queue, handlers={"demo.echo": _Handler()})
        handled = worker.run_once()
        record("worker claims and runs job", handled == 1 and seen == [logical_key],
               f"handled={handled}")
        stats = queue.stats(["demo.echo"])
        record("job succeeded", stats.get("succeeded", 0) >= 1, str(stats))
    except Exception as exc:  # noqa: BLE001
        record("queue + worker", False, f"{type(exc).__name__}: {exc}")

    # 5. API ------------------------------------------------------------
    try:
        from fastapi.testclient import TestClient

        from career_sim.api.app import create_app

        app = create_app(settings)
        client = TestClient(app)
        health = client.get("/healthz")
        record("GET /healthz", health.status_code == 200, f"{health.status_code}")
        ready = client.get("/readyz")
        record("GET /readyz", ready.status_code == 200, f"{ready.status_code}")
        envelope = client.get("/api/v1/nope")
        body = envelope.json()
        record(
            "unknown path returns ErrorEnvelope",
            envelope.status_code == 404
            and {"code", "message", "requestId", "retryable"} <= set(body),
            f"{envelope.status_code} {body.get('code')}",
        )
    except Exception as exc:  # noqa: BLE001
        record("api app", False, f"{type(exc).__name__}: {exc}")

    engine.dispose()
    return summarize()


def summarize() -> int:
    failed = [name for name, ok, _detail in STEPS if not ok]
    print()
    print(f"==> {len(STEPS) - len(failed)}/{len(STEPS)} 步通过")
    if failed:
        print("==> 失败: " + ", ".join(failed))
        return 1
    print("==> 冒烟通过：迁移 / seed / 队列 / Worker / API 均可用")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
