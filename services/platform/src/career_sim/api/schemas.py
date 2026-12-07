"""HTTP 请求体（Pydantic v2）。

字段与 ``contracts/openapi/v1.json`` 的 ``components/schemas`` 逐一对应，
``extra="forbid"`` 对应契约里的 ``additionalProperties: false``。
**不**在这里造新 DTO：响应体直接由用例层按契约字典构造，
``tests/test_api_contract.py`` 会把响应体对照 JSON Schema 校验。
"""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

HANDLE_RE = re.compile(r"^[a-z][a-z0-9_-]{2,31}$")
NOTICE_VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
STABLE_KEY_RE = re.compile(r"^[a-z][a-z0-9-]{1,47}$")
PURPOSE_VALUES = ("training_notice", "text_egress", "voice_asr_egress", "research_participation")

#: 学生作答上限：1,500 Unicode 码点（docs/domain-and-api.md §4）。
MAX_ANSWER_CODE_POINTS = 1500

_STRICT = ConfigDict(extra="forbid", str_strip_whitespace=False)


class RegisterRequest(BaseModel):
    """POST /auth/register。"""

    model_config = _STRICT

    handle: str = Field(pattern=HANDLE_RE)
    password: str = Field(min_length=12, max_length=128)


class LoginRequest(BaseModel):
    """POST /auth/login。"""

    model_config = _STRICT

    handle: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=12, max_length=128)


class GuestRequest(BaseModel):
    """POST /auth/guest（整体可选）。"""

    model_config = _STRICT

    displayAlias: str | None = Field(default=None, min_length=2, max_length=32)


class ConsentUpdateRequest(BaseModel):
    """PUT /me/consents/{purpose}。"""

    model_config = _STRICT

    granted: bool
    noticeVersion: str = Field(pattern=NOTICE_VERSION_RE)


class SessionCreateRequest(BaseModel):
    """POST /sessions。"""

    model_config = _STRICT

    scenarioId: str = Field(pattern=STABLE_KEY_RE)
    releaseId: str
    modality: Literal["text", "voice"]
    controlledMode: bool = False
    studyArm: Literal["intervention", "control", "unspecified"] | None = None
    timepoint: Literal["T0", "T4", "practice"] | None = None
    formId: Literal["form_a", "form_b"] | None = None


class ResearchReceiptBatchRequest(BaseModel):
    """POST /research-receipts。"""

    model_config = _STRICT

    sessionIds: list[str] = Field(min_length=1, max_length=20)
    studyPseudonym: str | None = Field(default=None, min_length=1, max_length=64)
    studyArm: Literal["intervention", "control", "unspecified"] | None = None
    timepoint: Literal["T0", "T4", "practice"] | None = None
    formId: Literal["form_a", "form_b"] | None = None


class TurnCreateTextRequest(BaseModel):
    """POST /sessions/{id}/turns（application/json，文字通道）。"""

    model_config = _STRICT

    modality: Literal["text"]
    text: str = Field(min_length=1, max_length=MAX_ANSWER_CODE_POINTS)


class TurnCreateVoiceInitRequest(BaseModel):
    """POST /sessions/{id}/turns（application/json，语音轮次初始化）。"""

    model_config = _STRICT

    modality: Literal["voice"]


TurnCreateRequest = Annotated[
    TurnCreateTextRequest | TurnCreateVoiceInitRequest,
    Field(discriminator="modality"),
]


class TurnConfirmRequest(BaseModel):
    """PUT /sessions/{id}/turns/{turnId}/confirm。"""

    model_config = _STRICT

    text: str = Field(min_length=1, max_length=MAX_ANSWER_CODE_POINTS)
    source: Literal["corrected_asr", "typed_recovery"]


class TtsSynthesizeRequest(BaseModel):
    """POST /sessions/{id}/tts。"""

    model_config = _STRICT

    source: Literal["opening", "turn"]
    turn_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _require_turn_id_for_turn(self) -> TtsSynthesizeRequest:
        if self.source == "turn" and self.turn_id is None:
            raise ValueError("source 为 turn 时必须提供 turn_id")
        return self


__all__ = [
    "ConsentUpdateRequest",
    "GuestRequest",
    "LoginRequest",
    "MAX_ANSWER_CODE_POINTS",
    "RegisterRequest",
    "ResearchReceiptBatchRequest",
    "SessionCreateRequest",
    "TtsSynthesizeRequest",
    "TurnConfirmRequest",
    "TurnCreateRequest",
    "TurnCreateTextRequest",
    "TurnCreateVoiceInitRequest",
]
