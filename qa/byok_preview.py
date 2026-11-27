"""隔离 BYOK 页面验收：内存库，不读取或迁移应用数据库。

从仓库根经 .claude/launch.json 启动；退出时只清理本预览创建的凭据引用。
不提供合成供应商成功结果，真实供应商测试仅由页面显式确认触发。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "services/platform/src", ROOT / "services/platform/.deps"):
    sys.path.append(str(extra))

import uvicorn  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from career_sim.api.app import create_app  # noqa: E402
from career_sim.config import Settings  # noqa: E402
from career_sim.domain.models import Base, ModelConnection  # noqa: E402
from career_sim.providers.credentials import WindowsCredentialStore  # noqa: E402


def main() -> None:
    engine = create_engine("sqlite+pysqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, autoflush=False, expire_on_commit=False)
    store = WindowsCredentialStore()
    app = create_app(
        Settings(ui_dir=str(ROOT / "apps/desktop/out")),
        session_factory=factory,
        credential_store=store,
    )
    try:
        uvicorn.run(app, host="127.0.0.1", port=3031, proxy_headers=False)
    finally:
        with factory() as session:
            for connection in session.execute(select(ModelConnection)).scalars():
                for reference in [connection.credential_ref, *connection.retired_refs]:
                    store.delete(reference)
        engine.dispose()


if __name__ == "__main__":
    main()
