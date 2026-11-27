"""请求事务内的幂等占位与回执。

先 INSERT 唯一作用域，再执行业务；PostgreSQL 的唯一索引会等待竞争事务
提交/回滚。冲突后重新 SELECT FOR UPDATE，重放胜者回执或接管过期记录。
占位、业务、副作用入队、最终回执始终使用调用方的同一个 Session；本模块
不提交事务。SQLite 使用同样的 ON CONFLICT 语义供非 PG 回归使用。
"""

from __future__ import annotations

import uuid
from datetime import UTC, timedelta

from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from career_sim.clock import utcnow
from career_sim.domain.models import IdempotencyRecord
from career_sim.errors import ApiError
from career_sim.errors import ErrorCode as E

IDEMPOTENCY_TTL = timedelta(hours=24)
_SCOPE_COLUMNS = ("principal_id", "method", "path", "idempotency_key")


def claim_receipt(
    session: Session,
    *,
    principal_id: uuid.UUID,
    method: str,
    path: str,
    key: str,
    digest: str,
) -> tuple[IdempotencyRecord, Response | None]:
    """占住作用域直到调用方 commit；业务只能在返回 replay=None 后执行。

    response_status=0 仅是未提交占位，绝不作为回执提交。唯一冲突只针对
    uq_idempotency_scope 处理，其他约束错误仍然抛出，不吞掉业务错误。
    """
    dialect = session.get_bind().dialect.name
    if dialect not in {"postgresql", "sqlite"}:
        raise RuntimeError(f"Unsupported idempotency dialect: {dialect}")
    insert = pg_insert(IdempotencyRecord) if dialect == "postgresql" else sqlite_insert(IdempotencyRecord)

    scope = {
        "principal_id": principal_id,
        "method": method,
        "path": path,
        "idempotency_key": key,
    }
    while True:
        reservation_id = uuid.uuid4()
        session.execute(
            insert.values(
                id=reservation_id,
                **scope,
                request_digest=digest,
                response_status=0,
                response_body={},
                expires_at=None,
            )
            .on_conflict_do_nothing(index_elements=list(_SCOPE_COLUMNS))
        )
        record = session.execute(
            select(IdempotencyRecord)
            .filter_by(**scope)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if record is not None:
            break
        # TTL 清扫可能恰在 INSERT 冲突和 SELECT 之间删除旧记录，重新抢占。

    if record.id == reservation_id:
        return record, None

    # 必须在等待唯一冲突/行锁之后读时钟，不能拿等待前的时间判断 TTL。
    now = utcnow()
    expires = record.expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)  # SQLite 不保留 timezone。
    if expires is not None and expires > now and record.response_status > 0:
        if record.request_digest != digest:
            raise ApiError(
                E.IDEMPOTENCY_CONFLICT,
                "同一 Idempotency-Key 已用于不同内容的请求。",
            )
        if record.response_status == 204:
            return record, Response(status_code=204)
        return record, JSONResponse(
            status_code=int(record.response_status), content=record.response_body
        )

    # 原位续用唯一作用域并换代，行锁不释放。UUID 供创建会话作为 creation_key，
    # 避免原始 key 在业务表中的永久唯一约束突破 API 的 24h TTL。
    record.id = reservation_id
    record.request_digest = digest
    record.response_status = 0
    record.response_body = {}
    record.expires_at = None
    record.created_at = now
    record.updated_at = now
    session.flush()
    return record, None
