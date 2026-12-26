"""研究回执批量导出路由：POST /research-receipts。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from career_sim.api.deps import WriteContext, write_context
from career_sim.api.schemas import ResearchReceiptBatchRequest
from career_sim.clock import utcnow
from career_sim.usecases import research

router = APIRouter(prefix="/research-receipts", tags=["research"])


@router.post("", operation_id="postResearchReceipts", status_code=200)
def post_research_receipts(
    body: ResearchReceiptBatchRequest,
    ctx: WriteContext = Depends(write_context),
) -> JSONResponse:
    """将同一主体的多个已发布会话打包导出为单个 research-receipt.v1 回执包。"""
    if ctx.replay is not None:
        # 旧批次只保证内容一致，不能替代本次授权与会话状态检查。
        research.require_receipt_access(
            ctx.session, principal_id=ctx.principal.principal_id, session_ids=body.sessionIds
        )
        return ctx.replay
    payload = research.build_research_receipt(
        ctx.session,
        principal_id=ctx.principal.principal_id,
        session_ids=body.sessionIds,
        study_pseudonym=body.studyPseudonym,
        study_arm=body.studyArm,
        timepoint=body.timepoint,
        form_id=body.formId,
        now=utcnow(),
    )
    response = JSONResponse(status_code=200, content=payload)
    ctx.remember(response)
    return response


__all__ = ["router"]
