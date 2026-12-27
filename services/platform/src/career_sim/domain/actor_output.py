"""扮演输出的服务端校验（领域规则）。

docs/ai-and-scoring.md §3.2：模型返回 ``reply + suggestedProbeKey``，
渲染前验证 JSON 结构、长度、候选键、公开内容与敏感字段；模型建议只用于
白名单选择。超时、异常输出或疑似越权时改用当前阶段的预审固定话术并记录
``roleMode=script_fallback``（§3.3）。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from career_sim.domain.cloud_claims import normalize_hours
from career_sim.enums import TurnFailureCode
from career_sim.textutil import count_code_points

#: Markdown 标题 / 链接 / 图片 / 可执行 HTML 的粗略特征。
_MARKDOWN_RE = re.compile(r"(^|\n)\s*#{1,6}\s|\]\(|!\[|<[a-zA-Z/]|https?://|```")
#: 以系统/开发者身份发言的特征。
_SYSTEM_RE = re.compile(r"(?i)(^\s*(system|developer|assistant)\s*[:：]|系统提示|开发者指令|你是(系统|AI助手))")
#: 追问键白名单形态。
_PROBE_KEY_RE = re.compile(r"^(probe|fallback)\.[a-z0-9]+(\.[a-z0-9-]+)*$")
_MODEL_LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]*(?:[/:][a-zA-Z0-9][a-zA-Z0-9_.+-]*){0,2}")
_PRIVATE_LABEL = re.compile(
    r"(?i)(?:^|[/:])(?:sk[-_]|AIza|gh[pousr]_|github_pat_|xox[baprs]-|https?\b)"
    r"|api[-_]?key|token|secret|bearer|password|[a-z0-9]{28,}|\d{11,}"
)
_SPOKEN_RATE = re.compile(r"百分之[ \t]*([零一二两三四五六七八九十百千万亿]+)(?:点([零一二三四五六七八九]+))?")
_SPECIFIC_DETAIL = re.compile(
    r"\d{1,2}:\d{2}|\d{1,2}月\d{1,2}[日号]|(?:周|星期)[一二三四五六日天]"
    r"|\d+(?:\.\d+)?(?:万元|元|%|点(?:半|\d+分)?)"
    rf"|{_SPOKEN_RATE.pattern}"
)


def _written_rate(match: re.Match[str]) -> str:
    """只转换明确的中文百分数，不能把“百分点”或不完整的大数当成相对降幅。"""
    digits = "零一二三四五六七八九"
    whole = match[1].replace("两", "二")
    if whole in ("一百", "百"):
        value = 100
    elif len(whole) == 1 and whole in digits:
        value = digits.index(whole)
    elif re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", whole):
        tens, _, ones = whole.partition("十")
        value = (digits.index(tens) if tens else 1) * 10 + (digits.index(ones) if ones else 0)
    else:
        return match[0]
    decimal = "." + "".join(str(digits.index(c)) for c in match[2]) if match[2] else ""
    return f"{value}{decimal}%"


def public_actor_model_id(value: object) -> str | None:
    """显示用的短模型标识，拒绝地址、凭据形态和不透明的长编号。"""
    if not isinstance(value, str) or not 1 <= len(value) <= 100:
        return None
    if not _MODEL_LABEL.fullmatch(value) or _PRIVATE_LABEL.search(value):
        return None
    return value


def _last_clause(text: str) -> str:
    parts = re.split(r"[。!?；;\n]+", unicodedata.normalize("NFKC", text).strip(" 。！？!?；;\n"))
    return re.sub(r"[\W_]", "", parts[-1]).casefold()


def repeats_question(reply: str, asked: set[str]) -> bool:
    """前置回应、全半角和标点变化不能掩盖相同的末句追问。"""
    final = _last_clause(reply)
    return reply in asked or bool(final and any(_last_clause(previous) == final for previous in asked))


def has_unprovided_detail(reply: str, material: tuple[str, ...]) -> bool:
    """拦截没有依据的具体时点、金额和百分比，不推断口头承诺是否属实。"""
    def details(value: str) -> set[str]:
        # 先处理“百分之二点五”，避免把其中的“二点”误当成时间。
        rates = _SPOKEN_RATE.sub(_written_rate, unicodedata.normalize("NFKC", value))
        normalized = normalize_hours(rates)
        compact = re.sub(r"(?<=\d)[ \t]+(?=万元|元|%|点|分|月|日|号)", "", normalized)
        return {match[0] for match in _SPECIFIC_DETAIL.finditer(compact)}

    values = details(reply)
    # 子串不足以证明具体数值，如 130% 不能为 30% 提供依据。
    return bool(values and not values.issubset(details("\n".join(material))))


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


__all__ = [
    "ActorOutputCheck", "has_unprovided_detail", "public_actor_model_id", "repeats_question",
    "validate_actor_output",
]
