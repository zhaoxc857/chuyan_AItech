"""BYOK 恢复界面的离线验收夹具，不是应用启动入口。

仅使用内存 SQLite 与合成凭据；不读取应用库、系统凭据或调用外部供应商。
通过 /__qa__/state/{state} 设置测试状态，验收实际 UI 的只读恢复与表单保护。
仅监听 127.0.0.1:3032；退出即丢弃全部数据。
"""

from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "services/platform/src", ROOT / "services/platform/.deps"):
    sys.path.append(str(extra))

import uvicorn  # noqa: E402
from fastapi import HTTPException, Response  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from career_sim.api.app import NextExportStaticFiles, create_app  # noqa: E402
from career_sim.clock import utcnow  # noqa: E402
from career_sim.config import Settings  # noqa: E402
from career_sim.domain.models import Base, ModelConnection  # noqa: E402
from career_sim.providers.credentials import CredentialError  # noqa: E402
from career_sim.providers.openai_compatible import ProviderTestError  # noqa: E402

SYNTHETIC_KEY = "synthetic-byok-test-key-not-real"


class SyntheticCredentials:
    available = True

    def __init__(self):
        self.values = {}

    def write(self, reference, secret):
        if secret != SYNTHETIC_KEY:
            raise CredentialError()
        self.values[reference] = secret

    def read(self, reference):
        return self.values.get(reference)

    def delete(self, reference):
        self.values.pop(reference, None)


class OfflineTester:
    def __init__(self):
        self.calls = 0

    def test(self, **_kwargs):
        self.calls += 1
        raise ProviderTestError("timeout")


def main() -> None:
    engine = create_engine(
        "sqlite+pysqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, autoflush=False, expire_on_commit=False)
    store, tester = SyntheticCredentials(), OfflineTester()
    app = create_app(
        Settings(),
        session_factory=factory, credential_store=store, connection_tester=tester,
    )

    @app.post("/__qa__/state/{state}", status_code=204)
    def set_state(state: Literal["testing", "interrupted", "changed", "deleted"]):
        with factory() as session:
            row = session.execute(select(ModelConnection)).scalar_one_or_none()
            if row is None:
                raise HTTPException(409, "先创建合成账号并保存合成模型连接。")
            if state == "deleted":
                store.delete(row.credential_ref)
                session.delete(row)
            elif state == "changed":
                row.revision += 1
                row.model_id = "changed-synthetic-model"
                row.test_status = "untested"
            else:
                row.test_status = "testing"
                row.tested_at = None
                row.test_started_at = utcnow() - timedelta(seconds=30 if state == "interrupted" else 0)
            session.commit()
        return Response(status_code=204)

    @app.get("/__qa__/metrics")
    def metrics():
        return {"providerCalls": tester.calls, "credentialCount": len(store.values)}

    app.mount("/", NextExportStaticFiles(directory=str(ROOT / "apps/desktop/out"), html=True), name="ui")
    app.state.ui_mounted = True
    try:
        uvicorn.run(app, host="127.0.0.1", port=3032, proxy_headers=False)
    finally:
        store.values.clear()
        engine.dispose()


if __name__ == "__main__":
    main()
