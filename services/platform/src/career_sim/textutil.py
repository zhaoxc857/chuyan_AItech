"""文本规范化、句段切分与码点定位。

docs/ai-and-scoring.md §3.3：服务端在**已确认、换行统一、NFC** 的作答上切出稳定
``segmentId``；模型只返回该句段上的精确短引，服务端验证 ``utteranceId/segmentId/quote``
在句段中唯一匹配，计算 Unicode 码点 ``[startCp, endCp)`` 与作答摘要。
匹配失败不自动模糊纠正。
"""

from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass

#: 句段终止符：句号、问号、感叹号、换行。
#: 注意：分号「；」不作为终止符——contracts/fixtures/session-detail-sample.json 中
#: 分句内部的「；」保留在同一句段内（answer-02/s2、answer-04/s1）。
_SEGMENT_TERMINATORS = "。！？!?\n"


def normalize_text(text: str) -> str:
    """换行统一为 ``\\n`` + NFC 规范化；供存储与句段切分共用。"""
    if not text:
        return ""
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))


def text_digest(text: str) -> str:
    """作答摘要（sha256 前 16 位十六进制）；不暴露原文。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class Segment:
    """稳定句段：句段内唯一 ID + Unicode 码点区间。"""

    segment_id: str
    text: str
    start_cp: int
    end_cp: int

    def as_dict(self) -> dict[str, object]:
        return {
            "segmentId": self.segment_id,
            "text": self.text,
            "startCp": self.start_cp,
            "endCp": self.end_cp,
        }


def segment_text(text: str) -> list[Segment]:
    """按句末标点切分；空句段丢弃；句段 ID 为 ``s1``、``s2`` …（1 起）。

    句段边界以规范化后的文本为准，因此码点区间可直接用于前端转索引与高亮。
    """
    normalized = normalize_text(text)
    segments: list[Segment] = []
    start = 0
    for index, char in enumerate(normalized):
        # 契约至多八段，余文作为第八段保留，码点始终指向原文。
        if len(segments) == 7:
            break
        if char in _SEGMENT_TERMINATORS:
            raw = normalized[start : index + 1]
            trimmed = raw.strip()
            if trimmed:
                lead = len(raw) - len(raw.lstrip())
                start_cp = start + lead
                end_cp = start_cp + len(trimmed)
                segments.append(
                    Segment(
                        segment_id=f"s{len(segments) + 1}",
                        text=trimmed,
                        start_cp=start_cp,
                        end_cp=end_cp,
                    )
                )
            start = index + 1
    tail = normalized[start:].strip()
    if tail:
        lead = len(normalized[start:]) - len(normalized[start:].lstrip())
        start_cp = start + lead
        segments.append(
            Segment(
                segment_id=f"s{len(segments) + 1}",
                text=tail,
                start_cp=start_cp,
                end_cp=start_cp + len(tail),
            )
        )
    return segments


def count_code_points(text: str) -> int:
    """Unicode 码点数（不是 UTF-16 长度、不是字节数）。"""
    return len(text)


def find_unique_quote(segment_text_value: str, quote: str) -> tuple[int, int] | None:
    """在句段内唯一匹配短引，返回 ``[startCp, endCp)``；否则返回 None。

    不自动模糊纠正：0 次或多次匹配都视为失败（onMismatch=reject_criterion）。

    需要区分「0 次」与「≥2 次」时用 ``count_quote_occurrences``——契约
    （contracts/enums.json v1.1.0）把这两类分成 quote_not_in_segment 与
    quote_not_unique 两个原因，监测的缺陷完全不同。
    """
    if not quote:
        return None
    occurrences = _count_overlapping(segment_text_value, quote)
    if occurrences != 1:
        return None
    start = segment_text_value.find(quote)
    return start, start + len(quote)


def count_quote_occurrences(haystack: str, needle: str) -> int:
    """短引在文本内的出现次数（含重叠匹配）；``needle`` 为空返回 0。"""
    if not needle:
        return 0
    return _count_overlapping(haystack, needle)


def _count_overlapping(haystack: str, needle: str) -> int:
    count = 0
    offset = 0
    while True:
        found = haystack.find(needle, offset)
        if found < 0:
            return count
        count += 1
        offset = found + 1


__all__ = [
    "Segment",
    "count_code_points",
    "count_quote_occurrences",
    "find_unique_quote",
    "normalize_text",
    "segment_text",
    "text_digest",
]
