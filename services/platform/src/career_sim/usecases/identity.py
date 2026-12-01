"""身份与隐私用例：注册、登录、访客、注销、本人信息、同意、账号级删除。

对应 contracts/openapi/v1.json 的 auth(5) 与 me(4) 操作。
客户端不传 ``ownerId`` 或角色——主体一律由服务端会话解析
（docs/domain-and-api.md §1 不变量 2）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from career_sim.domain.models import (
    Account,
    AuditEvent,
    ConsentEvent,
    Job,
    JobState,
    LoginSession,
    Principal,
    PrincipalKind,
    PrivacyRequest,
    PrivacyRequestKind,
    PrivacyRequestStatus,
    TrainingSession,
)
from career_sim.enums import ConsentPurpose, SessionState
from career_sim.errors import ApiError
from career_sim.errors import ErrorCode as E
from career_sim.security.passwords import hash_password, verify_password
from career_sim.security.sessions import (
    CookieBundle,
    absolute_expiry,
    guest_alias,
    hash_token,
    idle_expiry,
    issue_csrf_token,
    new_session_token,
)

#: 留存默认值（docs/domain-and-api.md §5，校方确认后生效）。
PROFILE_RETENTION_DAYS = 180
GUEST_RETENTION_HOURS = 24
NOTICE_VERSION = "1.0.0"

#: 作业 target_kind：训练/评分作业都挂在训练会话上，删除时按它批量取消。
TARGET_KIND = "training_session"

#: 口令哈希算法标识；与 accounts.password_algo 默认值一致。
PASSWORD_ALGO = "argon2id"

CONSENT_PURPOSES: tuple[str, ...] = tuple(item.value for item in ConsentPurpose)


class IdentityError(ApiError):
    """身份用例错误；直接带契约错误码。"""


@dataclass(frozen=True)
class AuthOutcome:
    """一次认证的结果：主体 + 新会话 + 要下发的 cookie。"""

    principal: Principal
    login_session: LoginSession
    session_token: str
    csrf_token: str
    expires_at: datetime

    @property
    def cookie_bundle(self) -> CookieBundle:
        return CookieBundle(
            session_token=self.session_token,
            csrf_token=self.csrf_token,
            expires_at=self.expires_at,
        )


def handle_for(principal: Principal) -> str:
    if principal.kind == PrincipalKind.ACCOUNT.value and principal.account is not None:
        return principal.account.handle_display
    return principal.display_alias or guest_alias()


def _audit(session: Session, action: str, principal_id, *, now: datetime) -> None:
    session.add(
        AuditEvent(
            occurred_at=now,
            actor_principal_id=principal_id,
            action=action,
            resource_kind="principal",
            resource_id=principal_id,
            severity="info",
            metadata={},
        )
    )


def _issue_session(session: Session, principal: Principal, *, now: datetime) -> AuthOutcome:
    token = new_session_token()
    csrf = issue_csrf_token(token)
    expires_at = absolute_expiry(principal.kind, now)
    login_session = LoginSession(
        principal_id=principal.id,
        token_hash=hash_token(token),
        csrf_token_hash=hash_token(csrf),
        issued_at=now,
        last_seen_at=now,
        idle_expires_at=idle_expiry(now),
        absolute_expires_at=expires_at,
    )
    session.add(login_session)
    session.flush()
    principal.revision = int(principal.revision) + 1
    return AuthOutcome(
        principal=principal,
        login_session=login_session,
        session_token=token,
        csrf_token=csrf,
        expires_at=expires_at,
    )


def register(
    session: Session,
    *,
    handle: str,
    password: str,
    now: datetime,
) -> AuthOutcome:
    """开放注册：自选账号名 + 口令；账号名唯一约束即全部准入控制。"""
    handle_norm = handle.strip().lower()
    taken = session.execute(
        select(Account.id).where(Account.handle_norm == handle_norm)
    ).scalar_one_or_none()
    if taken is not None:
        # 不泄露账号是否已注册之外的细节，但契约有专用码。
        raise IdentityError(E.HANDLE_TAKEN, "该账号名已被使用，请换一个")

    principal = Principal(kind=PrincipalKind.ACCOUNT.value, revision=1, last_seen_at=now)
    try:
        session.add(principal)
        session.flush()
        session.add(
            Account(
                principal_id=principal.id,
                handle_norm=handle_norm,
                handle_display=handle_norm,
                password_hash=hash_password(password),
                password_algo=PASSWORD_ALGO,
                password_updated_at=now,
            )
        )
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        msg = str(getattr(exc, "orig", exc)).lower()
        if (
            "handle" in msg
            or session.execute(
                select(Account.id).where(Account.handle_norm == handle_norm)
            ).scalar_one_or_none()
            is not None
        ):
            raise IdentityError(E.HANDLE_TAKEN, "该账号名已被使用，请换一个") from None
        raise
    _audit(session, "principal.registered", principal.id, now=now)
    return _issue_session(session, principal, now=now)


def login(session: Session, *, handle: str, password: str, now: datetime) -> AuthOutcome:
    """登录：账号名 + 口令；失败统一 401，不区分账号是否存在。"""
    handle_norm = handle.strip().lower()
    account = session.execute(
        select(Account).where(Account.handle_norm == handle_norm)
    ).scalar_one_or_none()
    invalid = IdentityError(E.INVALID_CREDENTIALS, "账号名或口令不正确")
    if account is None or account.deleted_at is not None:
        raise invalid
    principal = session.get(
        Principal, account.principal_id, with_for_update=True, populate_existing=True
    )
    if principal is None or principal.disabled_at is not None:
        raise invalid
    if not verify_password(password, account.password_hash):
        raise invalid

    # 登录时轮换会话令牌：撤销该主体此前的活跃会话。
    session.execute(
        update(LoginSession)
        .where(
            LoginSession.principal_id == principal.id,
            LoginSession.revoked_at.is_(None),
        )
        .values(revoked_at=now, updated_at=now)
    )
    principal.last_seen_at = now
    _audit(session, "principal.login", principal.id, now=now)
    return _issue_session(session, principal, now=now)


def guest(session: Session, *, display_alias: str | None, now: datetime) -> AuthOutcome:
    """访客会话：24 小时短期主体，无跨设备历史。"""
    alias = (display_alias or "").strip() or guest_alias()
    principal = Principal(
        kind=PrincipalKind.GUEST.value,
        display_alias=alias,
        revision=1,
        last_seen_at=now,
    )
    session.add(principal)
    session.flush()
    _audit(session, "principal.guest", principal.id, now=now)
    return _issue_session(session, principal, now=now)


def resolve_session(session: Session, token: str | None, *, now: datetime):
    """按令牌解析活跃会话；过期/撤销返回 None。"""
    if not token:
        return None
    login_session = session.execute(
        select(LoginSession).where(LoginSession.token_hash == hash_token(token))
    ).scalar_one_or_none()
    if login_session is None or login_session.revoked_at is not None:
        return None
    if login_session.absolute_expires_at <= now or login_session.idle_expires_at <= now:
        return None
    principal = session.get(Principal, login_session.principal_id)
    if principal is None or principal.disabled_at is not None:
        return None
    login_session.last_seen_at = now
    login_session.idle_expires_at = idle_expiry(now)
    principal.last_seen_at = now
    return login_session


def logout(session: Session, login_session: LoginSession, *, now: datetime) -> None:
    login_session.revoked_at = now
    login_session.updated_at = now
    _audit(session, "principal.logout", login_session.principal_id, now=now)


# ---------------------------------------------------------------------------
# 本人信息 / 同意 / 删除
# ---------------------------------------------------------------------------


def _latest_consent(session: Session, principal_id, purpose: str) -> ConsentEvent | None:
    return session.execute(
        select(ConsentEvent)
        .where(ConsentEvent.principal_id == principal_id, ConsentEvent.purpose == purpose)
        .order_by(ConsentEvent.event_seq.desc())
        .limit(1)
    ).scalar_one_or_none()


def consent_states(session: Session, principal_id) -> list[dict]:
    """四项同意的当前状态（含从未授权过的 purpose）。"""
    rows = session.execute(
        select(ConsentEvent).where(ConsentEvent.principal_id == principal_id)
    ).scalars()
    latest: dict[str, ConsentEvent] = {}
    for row in rows:
        current = latest.get(row.purpose)
        if current is None or int(row.event_seq) > int(current.event_seq):
            latest[row.purpose] = row

    granted_at: dict[str, datetime] = {}
    revoked_at: dict[str, datetime] = {}
    for row in sorted(latest.values(), key=lambda item: int(item.event_seq)):
        if row.granted:
            granted_at[row.purpose] = row.occurred_at
            revoked_at.pop(row.purpose, None)
        else:
            revoked_at[row.purpose] = row.occurred_at
            granted_at.pop(row.purpose, None)

    result: list[dict] = []
    for purpose in CONSENT_PURPOSES:
        current_event: ConsentEvent | None = latest.get(purpose)
        result.append(
            {
                "purpose": purpose,
                "noticeVersion": current_event.notice_version
                if current_event
                else NOTICE_VERSION,
                "granted": bool(current_event.granted) if current_event else False,
                "grantedAt": _iso(granted_at.get(purpose)),
                "revokedAt": _iso(revoked_at.get(purpose)),
            }
        )
    return result


def granted_purposes(session: Session, principal_id) -> set[str]:
    return {
        item["purpose"] for item in consent_states(session, principal_id) if item["granted"]
    }


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def me_payload(session: Session, principal: Principal) -> dict:
    consents = consent_states(session, principal.id)
    for item in consents:
        item["revision"] = int(principal.revision)
        item["statusUrl"] = "/api/v1/me"
    deletion_request = session.execute(
        select(PrivacyRequest)
        .where(
            PrivacyRequest.principal_id == principal.id,
            PrivacyRequest.kind == PrivacyRequestKind.ACCOUNT_DELETION.value,
        )
        .order_by(PrivacyRequest.requested_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if deletion_request is None:
        deletion: dict = {"requested": False, "state": None, "requestedAt": None}
    else:
        pending_states = {
            PrivacyRequestStatus.PENDING.value,
            PrivacyRequestStatus.IN_PROGRESS.value,
        }
        deletion = {
            "requested": True,
            "state": SessionState.DELETING.value
            if deletion_request.status in pending_states
            else "COMPLETED",
            "requestedAt": _iso(deletion_request.requested_at),
        }
    return {
        "id": str(principal.id),
        "kind": principal.kind,
        "handle": handle_for(principal),
        "state": "active",
        "revision": int(principal.revision),
        "statusUrl": "/api/v1/me",
        "consents": consents,
        "retention": {
            "profileDays": PROFILE_RETENTION_DAYS,
            "guestHours": GUEST_RETENTION_HOURS,
            "noticeVersion": NOTICE_VERSION,
        },
        "deletion": deletion,
    }


def update_consent(
    session: Session,
    principal: Principal,
    *,
    purpose: str,
    granted: bool,
    notice_version: str,
    now: datetime,
) -> dict:
    """登记一条同意事件（授予或撤回），event_seq 按主体递增。"""
    if purpose not in CONSENT_PURPOSES:
        raise IdentityError(E.VALIDATION_FAILED, f"不支持的同意事项: {purpose}")
    latest = session.execute(
        select(ConsentEvent.event_seq)
        .where(ConsentEvent.principal_id == principal.id)
        .order_by(ConsentEvent.event_seq.desc())
        .limit(1)
    ).scalar_one_or_none()
    event = ConsentEvent(
        principal_id=principal.id,
        purpose=purpose,
        event_seq=int(latest or 0) + 1,
        granted=bool(granted),
        notice_version=notice_version,
        source="api",
        occurred_at=now,
    )
    session.add(event)
    principal.revision = int(principal.revision) + 1
    _audit(
        session,
        "consent.granted" if granted else "consent.revoked",
        principal.id,
        now=now,
    )
    session.flush()
    states = {item["purpose"]: item for item in consent_states(session, principal.id)}
    state = states[purpose]
    return {
        "purpose": purpose,
        "noticeVersion": notice_version,
        "granted": bool(granted),
        "grantedAt": state["grantedAt"],
        "revokedAt": state["revokedAt"],
        "revision": int(principal.revision),
        "statusUrl": "/api/v1/me",
    }


def request_account_deletion(
    session: Session, principal: Principal, *, now: datetime
) -> dict:
    """账号级异步删除：立即隐藏、撤销令牌、取消未发布作业。"""
    if principal.disabled_at is not None:
        raise IdentityError(E.INVALID_CREDENTIALS, "账号已不可用")

    from career_sim.usecases.privacy import enqueue_privacy_request

    enqueue_privacy_request(
        session, principal_id=principal.id, kind=PrivacyRequestKind.ACCOUNT_DELETION.value,
        now=now, scope={"sessions": True, "reports": True, "consents": True},
    )
    principal.disabled_at = now
    principal.revision = int(principal.revision) + 1
    # 撤销全部会话令牌并取消未发布作业。
    session.execute(
        update(LoginSession)
        .where(LoginSession.principal_id == principal.id, LoginSession.revoked_at.is_(None))
        .values(revoked_at=now, updated_at=now)
    )
    _cancel_principal_jobs(session, principal.id, now=now)
    _audit(session, "principal.deletion_requested", principal.id, now=now)
    return {
        "id": str(principal.id),
        "state": SessionState.DELETING.value,
        "revision": int(principal.revision),
        "statusUrl": "/api/v1/me",
    }


def cancel_session_jobs(session: Session, training_session_id, *, now: datetime) -> int:
    """取消某个训练会话的未发布作业并吊销租约。

    删除/撤回时调用：晚到的结果不得发布（docs/domain-and-api.md §3）。
    ``target_kind`` 由训练用例在入队时统一写成 ``training_session``，
    因此这里按 target 维度取消，而不是猜 logical_key 的拼法。
    """
    result = cast(
        CursorResult[Any],
        session.execute(
            update(Job)
            .where(
                Job.state.in_((JobState.PENDING.value, JobState.LEASED.value)),
                Job.target_kind == TARGET_KIND,
                Job.target_id == training_session_id,
            )
            .values(
                state=JobState.CANCELLED.value,
                lease_token=None,
                lease_until=None,
                last_error_code="session_deleted",
                finished_at=now,
                updated_at=now,
            )
        ),
    )
    return int(result.rowcount or 0)


def _cancel_principal_jobs(session: Session, principal_id, *, now: datetime) -> int:
    """取消该主体全部训练会话的未发布作业。"""
    session_ids = [
        row[0]
        for row in session.execute(
            select(TrainingSession.id).where(TrainingSession.principal_id == principal_id)
        )
    ]
    if not session_ids:
        return 0
    result = cast(
        CursorResult[Any],
        session.execute(
            update(Job)
            .where(
                Job.state.in_((JobState.PENDING.value, JobState.LEASED.value)),
                Job.target_kind == TARGET_KIND,
                Job.target_id.in_(session_ids),
            )
            .values(
                state=JobState.CANCELLED.value,
                lease_token=None,
                lease_until=None,
                last_error_code="principal_deleted",
                finished_at=now,
                updated_at=now,
            )
        ),
    )
    return int(result.rowcount or 0)


__all__ = [
    "AuthOutcome",
    "CONSENT_PURPOSES",
    "GUEST_RETENTION_HOURS",
    "IdentityError",
    "NOTICE_VERSION",
    "PROFILE_RETENTION_DAYS",
    "TARGET_KIND",
    "cancel_session_jobs",
    "consent_states",
    "granted_purposes",
    "guest",
    "handle_for",
    "login",
    "logout",
    "me_payload",
    "register",
    "request_account_deletion",
    "resolve_session",
    "update_consent",
]
