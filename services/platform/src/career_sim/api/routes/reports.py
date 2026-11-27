"""报告路由：GET /sessions/{id}/report、GET /sessions/{id}/report/export。

对应 contracts/openapi/v1.json 的 reports(2) 操作。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from career_sim.api.deps import (
    PrincipalContext,
    current_principal,
    get_session_factory,
)
from career_sim.clock import utcnow
from career_sim.domain.models import TrainingSession
from career_sim.errors import ApiError, FieldIssue
from career_sim.errors import ErrorCode as E
from career_sim.usecases import evaluation, training

router = APIRouter(prefix="/sessions/{sessionId}/report", tags=["reports"])


def _owned(session, principal: PrincipalContext, session_id: str) -> TrainingSession:
    row = training.get_owned_session(session, principal.principal_id, session_id)
    if row is None:
        from career_sim.errors import not_found

        raise not_found()
    return row


#: 未就绪时「等一等再试同一个请求」是否可能成功。
#: 只有评分仍在进行（SUBMITTED）或可授权重试（SCORE_FAILED）才算可重试；
#: OPEN 需要先提交、ABANDONED/DELETING 是终态，重试同一个 GET 永远不会成功。
_RETRYABLE_STATES = frozenset({"SUBMITTED", "SCORE_FAILED"})


def _not_ready(training: TrainingSession) -> ApiError:
    """未就绪 409，并按会话状态给出下一步该做什么。"""
    guidance = {
        "OPEN": "会话仍在进行中，请先提交作答。",
        "SUBMITTED": "评分仍在进行中，请稍后重试。",
        "ABANDONED": "会话已放弃，不会生成报告。",
        "DELETING": "会话正在删除，报告将不可用。",
        "SCORE_FAILED": "评分失败，可调用 retry-score 用同一快照重试。",
    }
    state = training.state if isinstance(training.state, str) else training.state.value
    return ApiError(
        E.REPORT_NOT_READY,
        guidance.get(state, "报告尚未就绪。"),
        retryable=state in _RETRYABLE_STATES,
        details=[FieldIssue(field="state", issue=state)],
    )


@router.get("", operation_id="getSessionReport")
def get_report(
    sessionId: str,
    principal: PrincipalContext = Depends(current_principal),
    factory=Depends(get_session_factory),
) -> JSONResponse:
    """读取诊断报告；未就绪 409 REPORT_NOT_READY，按会话状态决定后续操作。"""
    with factory() as session:
        training_session = _owned(session, principal, sessionId)
        report = evaluation.report_for_session(session, training_session)
        if report is None or report.status != "published":
            raise _not_ready(training_session)
        payload = evaluation.report_payload(session, report)
    return JSONResponse(status_code=200, content=payload)


@router.get("/export", operation_id="getSessionReportExport")
def get_report_export(
    sessionId: str,
    principal: PrincipalContext = Depends(current_principal),
    factory=Depends(get_session_factory),
) -> JSONResponse:
    """导出个人脱敏副本：不带系统内部标识与被其他方授权的数据；注明仅培训用途。"""
    with factory() as session:
        training_session = _owned(session, principal, sessionId)
        report = evaluation.report_for_session(session, training_session)
        if report is None or report.status != "published":
            raise _not_ready(training_session)
        payload = evaluation.export_payload(session, report, now=utcnow())
    return JSONResponse(status_code=200, content=payload)


__all__ = ["router"]
