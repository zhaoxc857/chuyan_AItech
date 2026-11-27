"""当前文字闭环的隔离预览，非生产启动入口。

真实静态 UI + FastAPI + 租约队列/Worker；仅供应商为离线 mock。
每次用全新临时 SQLite 迁移/seed，不读取应用数据库、系统凭据或外部服务。
BYOK 只接受下方合成 Key，连接测试固定返回超时。退出即清理测试数据。
"""

from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "services/platform/src", ROOT / "services/platform/.deps"):
    sys.path.append(str(extra))

import uvicorn  # noqa: E402
from fastapi import Response  # noqa: E402

from career_sim.api.app import NextExportStaticFiles, create_app  # noqa: E402
from career_sim.cli import run_migrations  # noqa: E402
from career_sim.config import Settings  # noqa: E402
from career_sim.content.loader import load_contracts  # noqa: E402
from career_sim.content.pack import load_pack  # noqa: E402
from career_sim.content.seed import seed_release_pack  # noqa: E402
from career_sim.db import make_engine, make_session_factory, sqlite_url_for  # noqa: E402
from career_sim.jobs.queue import JobQueue  # noqa: E402
from career_sim.jobs.worker import Worker  # noqa: E402
from career_sim.providers.base import JudgeOutput, JudgeRequest, ProviderInvalidOutput  # noqa: E402
from career_sim.providers.credentials import CredentialError  # noqa: E402
from career_sim.providers.mock import MockJudgeProvider  # noqa: E402
from career_sim.providers.openai_compatible import ProviderTestError  # noqa: E402
from career_sim.providers.registry import build_providers  # noqa: E402
from career_sim.worker.handlers import build_default_handlers  # noqa: E402

SYNTHETIC_KEY = "qa-not-a-real-provider-key-20261125"


class SyntheticCredentials:
    available = True

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def write(self, reference: str, secret: str) -> None:
        if secret != SYNTHETIC_KEY:
            raise CredentialError()
        self.values[reference] = secret

    def read(self, reference: str) -> str | None:
        return self.values.get(reference)

    def delete(self, reference: str) -> None:
        self.values.pop(reference, None)


class OfflineConnectionTester:
    def __init__(self) -> None:
        self.calls = 0

    def test(self, **_kwargs):
        self.calls += 1
        raise ProviderTestError("timeout")


class SwitchableJudge:
    """只控制本临时进程的失败场景，不向生产接口增加调试开关。"""

    def __init__(self) -> None:
        self.failed = threading.Event()
        self.delegate = MockJudgeProvider()

    def review(self, request: JudgeRequest) -> JudgeOutput:
        if self.failed.is_set():
            raise ProviderInvalidOutput("合成验收：不可重试评审输出错误")
        return self.delegate.review(request)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="career-sim-stabilization-") as directory:
        database_url = sqlite_url_for(Path(directory) / "preview.sqlite")
        if run_migrations(database_url) != 0:
            raise RuntimeError("临时库迁移失败")
        engine = make_engine(database_url)
        factory = make_session_factory(engine)
        contracts = load_contracts(ROOT / "contracts")
        pack = load_pack(str(contracts.fixtures_dir / "c01-release-pack.json"), from_path=True)
        with factory() as session:
            seed_release_pack(session, pack, contracts)
            session.commit()
        settings = Settings(
            database_url=database_url,
            contracts_dir=ROOT / "contracts",
            provider_mode="mock",
            worker_poll_interval_seconds=0.1,
        )
        store, tester, judge = SyntheticCredentials(), OfflineConnectionTester(), SwitchableJudge()
        providers = build_providers(settings, overrides={"judge": judge})
        queue = JobQueue(factory)
        stop = threading.Event()
        worker = Worker(
            settings, queue=queue, stop_event=stop,
            handlers=build_default_handlers(factory, providers, include_demo=False),
        )
        app = create_app(
            settings, engine=engine, session_factory=factory,
            credential_store=store, connection_tester=tester,
        )

        @app.post("/__qa__/judge/{mode}", status_code=204)
        def judge_mode(mode: Literal["healthy", "failed"]):
            if mode == "failed":
                judge.failed.set()
            else:
                judge.failed.clear()
            return Response(status_code=204)

        @app.get("/__qa__/metrics")
        def metrics():
            return {
                "providerMode": "mock",
                "externalCalls": 0,
                "connectionTestAttempts": tester.calls,
                "credentialCount": len(store.values),
                "workerSucceeded": worker.succeeded,
                "workerFailed": worker.failed,
                "judgeFailed": judge.failed.is_set(),
            }

        # 静态根必须最后挂载，否则会吞掉本预览的 /__qa__ 路由。
        app.mount(
            "/", NextExportStaticFiles(directory=str(ROOT / "apps/desktop/out"), html=True),
            name="ui",
        )
        app.state.ui_mounted = True
        thread = threading.Thread(target=worker.run_forever, name="qa-worker")
        thread.start()
        try:
            uvicorn.run(app, host="127.0.0.1", port=3033, proxy_headers=False)
        finally:
            stop.set()
            thread.join(timeout=10)
            store.values.clear()
            engine.dispose()
            if thread.is_alive():
                raise RuntimeError("隔离 Worker 未正常停止")


if __name__ == "__main__":
    main()
