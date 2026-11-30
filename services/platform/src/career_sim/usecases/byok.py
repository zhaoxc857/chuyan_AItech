"""BYOK 元数据与系统凭据操作；不接入训练或评分供应商注册表。"""

from __future__ import annotations

from datetime import UTC

from sqlalchemy import select
from sqlalchemy.orm import Session

from career_sim.clock import utcnow
from career_sim.domain.models import ModelConnection
from career_sim.errors import ApiError
from career_sim.errors import ErrorCode as E
from career_sim.providers.credentials import CredentialError, CredentialStore

# 供应商请求上限为 15 秒；预留写回时间后，与主动重试冷却共用 30 秒恢复窗口。
TEST_RETRY_SECONDS = 30
INTERRUPTED_TEST_MESSAGE = (
    "未取得连接测试的最终结果，可能因服务中断或写回失败。"
    "供应商可能已收取费用；不会自动重试，请先核对供应商用量，再决定是否重新测试。"
)


VALID_SLOTS: tuple[str, ...] = ("actor", "judge", "asr")
VALID_PROTOCOLS: tuple[str, ...] = ("chat_completions", "audio_transcriptions")
DEFAULT_PROTOCOL_BY_SLOT: dict[str, str] = {
    "actor": "chat_completions",
    "judge": "chat_completions",
    "asr": "audio_transcriptions",
}


def connection_test_status(row: ModelConnection) -> str:
    """只派生超时受理状态，不伪造供应商失败、完成时间或新的付费请求。"""
    if row.test_status != "testing":
        return row.test_status
    if row.test_started_at is not None:
        started = row.test_started_at
        started = started.replace(tzinfo=UTC) if started.tzinfo is None else started
        if (utcnow() - started).total_seconds() < TEST_RETRY_SECONDS:
            return "testing"
    return "interrupted"


def storage_error() -> ApiError:
    return ApiError(
        E.PROVIDER_UNAVAILABLE,
        "系统凭据存储不可用；未采用明文文件或浏览器存储兜底。请在 Windows 本机服务中重试。",
        retryable=False,
    )


def connection_for(
    session: Session, principal_id, slot: str = "actor"
) -> ModelConnection | None:
    return session.execute(
        select(ModelConnection).where(
            ModelConnection.principal_id == principal_id,
            ModelConnection.slot == slot,
        )
    ).scalar_one_or_none()


def connections_for(session: Session, principal_id) -> dict[str, ModelConnection | None]:
    rows = list(
        session.execute(
            select(ModelConnection).where(ModelConnection.principal_id == principal_id)
        )
        .scalars()
        .all()
    )
    by_slot = {row.slot: row for row in rows}
    return {slot: by_slot.get(slot) for slot in VALID_SLOTS}


def connection_payload(row: ModelConnection, store: CredentialStore) -> dict:
    try:
        configured = store.read(row.credential_ref) is not None
    except CredentialError:
        configured = False
    return {
        "id": str(row.id),
        "slot": row.slot,
        "protocol": row.protocol,
        "baseUrl": row.base_url,
        "modelId": row.model_id,
        "revision": row.revision,
        "hasKey": configured,
        "testStatus": connection_test_status(row),
        "testedAt": row.tested_at.isoformat() if row.tested_at else None,
        "cleanupPending": bool(row.retired_refs),
    }


def settings_payload(session: Session, principal_id, store: CredentialStore) -> dict:
    rows = connections_for(session, principal_id)
    slots = {
        slot: connection_payload(row, store) if row is not None else None
        for slot, row in rows.items()
    }
    return {
        "storageAvailable": bool(store.available),
        "slots": slots,
        "connection": slots["actor"],
    }


def clean_retired(session: Session, row: ModelConnection, store: CredentialStore) -> None:
    """失败的清理仍留引用，下次修改/删除时重试；不得丢掉待清理水位。"""
    remaining = []
    for reference in row.retired_refs:
        try:
            store.delete(reference)
        except CredentialError:
            remaining.append(reference)
    row.retired_refs = remaining
    session.commit()


def delete_connection(
    session: Session,
    principal_id,
    store: CredentialStore,
    *,
    slot: str | None = None,
) -> None:
    """删除凭据失败时保留引用并阻止宣称完成；账号删除时清除全部槽位。"""
    if slot is not None:
        row = connection_for(session, principal_id, slot=slot)
        rows = [row] if row is not None else []
    else:
        rows = list(
            session.execute(
                select(ModelConnection).where(ModelConnection.principal_id == principal_id)
            )
            .scalars()
            .all()
        )
    if not rows:
        return
    try:
        for row in rows:
            for reference in [row.credential_ref, *row.retired_refs]:
                store.delete(reference)
    except CredentialError:
        raise storage_error() from None
    for row in rows:
        session.delete(row)
