"""文本规范化、句段切分与码点定位。

句段切分必须与 contracts/fixtures/session-detail-sample.json 的
``studentAnswer.segments`` 完全一致（句段 ID、文本与顺序），否则前端高亮与
证据锚定会错位。
"""

from __future__ import annotations

import json

import pytest

from career_sim.textutil import (
    count_code_points,
    find_unique_quote,
    normalize_text,
    segment_text,
    text_digest,
)


def _load_fixture(name: str) -> dict:
    from career_sim.contracts_path import default_contracts_dir

    root = default_contracts_dir()
    if root is None:
        pytest.skip("找不到 contracts/ 目录")
    return json.loads((root / "fixtures" / name).read_text(encoding="utf-8"))


def test_normalize_newlines_and_nfc():
    raw = "第一行\r\n第二行\r第三行"
    assert normalize_text(raw) == "第一行\n第二行\n第三行"
    # NFC：组合字符归一化后长度可能变化，但切分仍稳定
    decomposed = "é"  # e +  combining acute
    assert normalize_text(decomposed) == "é"


def test_count_code_points_uses_codepoints_not_utf16():
    assert count_code_points("👋") == 1
    assert count_code_points("你好") == 2


def test_empty_and_whitespace():
    assert segment_text("") == []
    assert segment_text("   \n  ") == []


def test_semicolon_does_not_split_segments():
    """分句内的「；」保留在同一句段内（与 golden fixture 一致）。"""
    text = "有两个方案：方案A周五先开放；方案B整体延后。"
    segments = segment_text(text)
    assert len(segments) == 1
    assert segments[0].segment_id == "s1"


def test_segment_ids_are_sequential_and_offsets_continuous():
    text = "第一句。第二句！第三句？"
    segments = segment_text(text)
    assert [s.segment_id for s in segments] == ["s1", "s2", "s3"]
    cursor = 0
    for segment in segments:
        assert text[segment.start_cp : segment.end_cp] == segment.text
        assert segment.start_cp >= cursor
        cursor = segment.end_cp


def test_turn_segment_limit_preserves_tail_and_codepoint_offsets():
    text = "一。二。三。四。五。六。七。八。九。十。"
    segments = segment_text(text)
    assert len(segments) == 8
    assert segments[-1].text == "八。九。十。"
    assert "".join(text[s.start_cp:s.end_cp] for s in segments) == text


def test_golden_fixture_segments_match():
    fixture = _load_fixture("session-detail-sample.json")
    turns = fixture["recentTurns"]
    assert turns, "fixture 应包含最近轮次"
    for turn in turns:
        answer = turn["studentAnswer"]
        expected = [
            (item["segmentId"], item["text"]) for item in answer.get("segments", [])
        ]
        actual = [(s.segment_id, s.text) for s in segment_text(answer["text"])]
        assert actual == expected, (
            f"turn {turn['ordinal']} 句段不一致：{actual} != {expected}"
        )


def test_find_unique_quote():
    segment = "我会在周四16点前给出验收时间表，并把风险清单发给您。"
    span = find_unique_quote(segment, "周四16点前给出验收时间表")
    assert span is not None
    start, end = span
    assert segment[start:end] == "周四16点前给出验收时间表"
    assert end - start == count_code_points("周四16点前给出验收时间表")


def test_find_unique_quote_rejects_zero_and_multiple_matches():
    assert find_unique_quote("完整的一句话。", "不存在") is None
    assert find_unique_quote("点点点点。", "点") is None  # 多次匹配
    assert find_unique_quote("", "") is None


def test_text_digest_is_stable_and_short():
    assert text_digest("abc") == text_digest("abc")
    assert len(text_digest("abc")) == 16


def test_leading_whitespace_segment_offsets():
    text = "  开头有空格。第二句。"
    segments = segment_text(text)
    assert segments[0].text == "开头有空格。"
    assert text[segments[0].start_cp : segments[0].end_cp] == segments[0].text
