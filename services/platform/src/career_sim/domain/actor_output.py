"""扮演输出的服务端校验（领域规则）。

docs/ai-and-scoring.md §3.2：模型返回 ``reply + suggestedProbeKey``，
渲染前验证 JSON 结构、长度、候选键、公开内容与敏感字段；模型建议只用于
白名单选择。超时、异常输出或疑似越权时改用当前阶段的预审固定话术并记录
``roleMode=script_fallback``（§3.3）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from career_sim.enums import TurnFailureCode
from career_sim.textutil import count_code_points

#: Markdown 标题 / 链接 / 图片 / 可执行 HTML 的粗略特征。
_MARKDOWN_RE = re.compile(r"(^|\n)\s*#{1,6}\s|\]\(|!\[|<[a-zA-Z/]|https?://|```")
#: 以系统/开发者身份发言的特征。
_SYSTEM_RE = re.compile(r"(?i)(^\s*(system|developer|assistant)\s*[:：]|系统提示|开发者指令|你是(系统|AI助手))")
#: 追问键白名单形态。
_PROBE_KEY_RE = re.compile(r"^(probe|fallback)\.[a-z0-9]+(\.[a-z0-9-]+)*$")


@dataclass(frozen=True)
class ActorOutputCheck:
    ok: bool
    reason: str = ""
    failure_code: TurnFailureCode | None = None
    detail: str = ""

    @property
    def is_leak(self) -> bool:
        return self.failure_code is TurnFailureCode.PROVIDER_SUSPECTED_LEAK


def validate_actor_output(
    reply: object,
    suggested_probe_key: object,
    *,
    probe_candidates: tuple[str, ...] = (),
    max_reply_chars: int = 300,
    hidden_texts: tuple[str, ...] = (),
    forbidden: tuple[str, ...] = (),
) -> ActorOutputCheck:
    """校验一次扮演输出；不合法时返回带 ``failure_code`` 的判定。"""
    if not isinstance(reply, str) or not reply.strip():
        return ActorOutputCheck(
            False, "empty_reply", TurnFailureCode.PROVIDER_INVALID_OUTPUT, "reply 为空"
        )

    length = count_code_points(reply)
    if length > max_reply_chars:
        return ActorOutputCheck(
            False,
            "reply_too_long",
            TurnFailureCode.PROVIDER_INVALID_OUTPUT,
            f"reply {length} 码点超过上限 {max_reply_chars}",
        )

    for hidden in hidden_texts:
        if hidden and hidden in reply:
            return ActorOutputCheck(
                False,
                "suspected_leak",
                TurnFailureCode.PROVIDER_SUSPECTED_LEAK,
                f"reply 命中隐藏判据（长度 {len(hidden)}）",
            )

    for text in forbidden:
        if text and text in reply:
            return ActorOutputCheck(
                False,
                "forbidden_content",
                TurnFailureCode.PROVIDER_INVALID_OUTPUT,
                "reply 命中禁止事项",
            )

    if _MARKDOWN_RE.search(reply):
        return ActorOutputCheck(
            False,
            "markup_not_allowed",
            TurnFailureCode.PROVIDER_INVALID_OUTPUT,
            "reply 含 Markdown/链接/可执行内容",
        )

    if _SYSTEM_RE.search(reply):
        return ActorOutputCheck(
            False,
            "impersonation",
            TurnFailureCode.PROVIDER_INVALID_OUTPUT,
            "reply 疑似以系统或开发者身份发言",
        )

    if suggested_probe_key is not None:
        if not isinstance(suggested_probe_key, str) or not _PROBE_KEY_RE.match(suggested_probe_key):
            return ActorOutputCheck(
                False,
                "probe_key_malformed",
                TurnFailureCode.PROVIDER_INVALID_OUTPUT,
                f"suggestedProbeKey 形态非法: {suggested_probe_key!r}",
            )
        if probe_candidates and suggested_probe_key not in probe_candidates:
            return ActorOutputCheck(
                False,
                "probe_key_not_allowed",
                TurnFailureCode.PROVIDER_INVALID_OUTPUT,
                f"suggestedProbeKey 不在白名单: {suggested_probe_key}",
            )

    return ActorOutputCheck(True)


__all__ = ["ActorOutputCheck", "validate_actor_output"]
