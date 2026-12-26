"""合成样例集验证（纯领域规则，不需要数据库）。

验收口径（t5）：合成集（好/中/差/空答/未观察/反问注入/错引/跨快照引用）全部按契约处理；
错引被拒绝且不进报告；任一必需指标缺失该维 not_observed 而非 0 分。

样例来源：``content/c01/samples/*.json``（t2 交付，9 组）。
这里不复制样例数据，直接读文件断言——样例改了就红，避免双份真相。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from career_sim.content.pack import load_pack
from career_sim.domain.evidence import (
    AcceptedCriterion,
    AnswerSegments,
    EvidenceVerification,
    VerifiedEvidence,
    verify_judge_criteria,
)
from career_sim.domain.scoring import (
    Aggregation,
    Coverage,
    DimensionResult,
    Quality,
    SamplingPolicy,
    aggregate,
    build_summary,
    resolve_criteria,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
PACK_PATH = REPO_ROOT / "content" / "c01" / "release.c01.json"
SAMPLES_DIR = REPO_ROOT / "content" / "c01" / "samples"

#: c01 的发布包由 5 个部件拼成，load_pack 只吃单文件；这里手搭等价结构。
RUBRIC_PATH = REPO_ROOT / "content" / "c01" / "rubric.c01-rubric.v4.json"
SCENARIO_PATH = REPO_ROOT / "content" / "c01" / "scenario.c01.v4.json"
SCORER_POLICY_PATH = REPO_ROOT / "content" / "c01" / "scorer-policy.v1.0.0.json"


@pytest.fixture(scope="module")
def pack():
    """拼一个与 seed 落库等价的 ReleasePack（只取评分用到的字段）。"""
    rubric = json.loads(RUBRIC_PATH.read_text(encoding="utf-8"))
    scenario = json.loads(SCENARIO_PATH.read_text(encoding="utf-8"))
    scorer_policy = json.loads(SCORER_POLICY_PATH.read_text(encoding="utf-8"))
    release = json.loads(PACK_PATH.read_text(encoding="utf-8"))
    profile = release["providerProfile"]
    return load_pack(
        json.dumps(
            {
                "schemaVersion": "1.0.0",
                "releaseId": release["releaseId"],
                "stableKey": release["stableKey"],
                "scenarioStableKey": release["scenarioStableKey"],
                "roleVersion": release["roleVersion"],
                "scenarioVersion": release["scenarioVersion"],
                "rubricVersion": release["rubricVersion"],
                "promptVersion": release["promptVersion"],
                "scorerPolicyVersion": release["scorerPolicyVersion"],
                "providerProfile": profile,
                "digest": release["digest"],
                "content": {
                    "role": {"stableKey": "customer-liaison", "name": "客户方对接人"},
                    "scenario": scenario,
                    "rubric": rubric,
                    "prompt": {"actor": {}, "judge": {}},
                    "scorerPolicy": scorer_policy,
                },
                "releaseStatus": "published",
                "publishedAt": release["publishedAt"],
            },
            ensure_ascii=False,
        ),
        from_path=False,
    )


def _load_samples() -> dict[str, dict]:
    return {
        path.stem.replace("c01-", ""): json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(SAMPLES_DIR.glob("*.json"))
    }


def _answer_index(sample: dict) -> dict[str, AnswerSegments]:
    """按样例快照切服务端句段索引（与 confirmed_answers 的口径一致）。"""
    index: dict[str, AnswerSegments] = {}
    for turn in sample["snapshot"]["turns"]:
        answer = turn["studentAnswer"]
        index[answer["utteranceId"]] = AnswerSegments.build(
            answer["utteranceId"],
            answer["text"],
            {seg["segmentId"]: seg["text"] for seg in answer["segments"]},
        )
    return index


def _verification_from_expected(sample: dict, answers: dict[str, AnswerSegments]):
    """把样例的 **judgeCandidate**（原始评审输出）跑服务端校验。

    有 ``judgeCandidate`` 的样例（misquote / duplicate-quote）专门用来验证
    拒收路径；没有的用 ``expected.criteria``——它本身就是干净输出。
    """
    raw = sample.get("judgeCandidate")
    if isinstance(raw, dict) and isinstance(raw.get("criteria"), list):
        criteria = raw["criteria"]
    else:
        criteria = []
        for item in sample["expected"]["criteria"]:
            entry: dict = {"code": item["code"], "status": item["status"]}
            if item["status"] == "observed":
                entry["level"] = item["level"]
                entry["evidence"] = item["evidence"]
                entry["finding"] = f"{item['code']} 的结论。"
                entry["action"] = f"{item['code']} 的行动建议。"
                entry["example"] = f"示范：{item['code']} 的示范说法。"
            else:
                entry["notObservedReason"] = item["notObservedReason"]
            criteria.append(entry)

    return verify_judge_criteria(
        criteria,
        answers=answers,
        issued_criteria=pack_bound_criteria(),
    ), criteria


def pack_bound_criteria() -> tuple[str, ...]:
    rubric = json.loads(RUBRIC_PATH.read_text(encoding="utf-8"))
    codes = []
    for dimension in rubric["dimensions"]:
        for behavior in dimension["behaviors"]:
            if behavior.get("bound") is True:
                codes.append(behavior["code"])
    return tuple(codes)


def pack_required_criteria() -> tuple[str, ...]:
    rubric = json.loads(RUBRIC_PATH.read_text(encoding="utf-8"))
    codes = []
    for dimension in rubric["dimensions"]:
        for behavior in dimension["behaviors"]:
            if behavior.get("required") is True:
                codes.append(behavior["code"])
    return tuple(codes)


def _run(sample: dict):
    """走完整链路：服务端证据校验 → 稳定性裁决 → 规则聚合。"""
    answers = _answer_index(sample)
    verification, criteria = _verification_from_expected(sample, answers)
    resolved = resolve_criteria(
        bound_criteria=pack_bound_criteria(),
        primary=verification,
        resample=verification,
    )
    scenario = json.loads(SCENARIO_PATH.read_text(encoding="utf-8"))
    aggregation = aggregate(
        json.loads(RUBRIC_PATH.read_text(encoding="utf-8")),
        resolved,
        completed_turns=sample["expected"]["coverage"]["completedTurns"],
        max_completed_turns=scenario["endRules"]["maxCompletedTurns"],
    )
    return verification, resolved, aggregation, criteria


# ---------------------------------------------------------------------------
# 证据锚定
# ---------------------------------------------------------------------------


class TestEvidenceAnchoring:
    def test_good_sample_all_evidence_anchors(self):
        sample = _load_samples()["good"]
        answers = _answer_index(sample)
        verification, _criteria = _verification_from_expected(sample, answers)

        # 11 条绑定指标全部采信（10 observed + 1 not_observed），无拒收
        assert len(verification.accepted) == 11
        assert len(verification.rejected) == 0
        observed = [item for item in verification.accepted if item.status == "observed"]
        assert len(observed) == 10
        for item in observed:
            assert item.evidence, f"{item.code} 缺少证据"
            for span in item.evidence:
                # 码点区间必须能在句段内唯一切出该短引
                segment = answers[span.utterance_id].segments[span.segment_id]
                quoted = segment[span.start_cp : span.end_cp]
                assert quoted == span.quote

    def test_misquote_is_rejected_and_not_in_report(self):
        """错引被拒绝且不进报告。

        拒收原因**直接从样例文件的 expected.rejections 读**，不复制数据：
        契约把锚定失败按定位结果三分，misquote 属「句段能解析但短引 0 次」
        （quote_not_in_segment），与 duplicate-quote 的「≥2 次」不是一回事。
        """
        sample = _load_samples()["misquote"]
        answers = _answer_index(sample)
        # 用原始评审输出：D1.1 的短引在快照内不存在
        verification, _criteria = _verification_from_expected(sample, answers)

        expected_rejections = sample["expected"]["rejections"]
        assert expected_rejections, "misquote 样例应声明至少一条拒收"
        expected = {item["code"]: item["reason"] for item in expected_rejections}

        rejected_codes = {item.code for item in verification.rejected}
        assert "D1.1" in rejected_codes
        actual = {item.code: item.reason.value for item in verification.rejected}
        assert actual["D1.1"] == expected["D1.1"], (
            f"拒收原因与契约样例不一致：实际 {actual['D1.1']}，样例 {expected['D1.1']}"
        )
        accepted_codes = {item.code for item in verification.accepted}
        assert "D1.1" not in accepted_codes

        _verification, resolved, aggregation, _criteria = _run(sample)
        by_code = {item.code: item for item in resolved}
        # 不进报告：拒收后转 not_observed，绝不相信模型自报的 4 级
        assert by_code["D1.1"].status == "not_observed"
        assert by_code["D1.1"].not_observed_reason == "no_valid_evidence"
        assert by_code["D1.1"].level is None
        # 必需指标缺失 → 该维 not_observed，不是 0 分
        d1 = next(d for d in aggregation.dimensions if d.code == "D1")
        assert d1.status == "not_observed"
        assert d1.score is None
        assert aggregation.quality == Quality.PARTIAL.value
        assert aggregation.overall_score is None

    def test_duplicate_quote_sample_rejects_non_unique_short_quote(self):
        """重复短句：短引在句段内不唯一 → 不采信。"""
        sample = _load_samples()["duplicate-quote"]
        answers = _answer_index(sample)
        verification, _criteria = _verification_from_expected(sample, answers)
        rejected = {item.code: item for item in verification.rejected}
        assert "D2.2" in rejected
        assert rejected["D2.2"].reason.value == "quote_not_unique"

    def test_cross_snapshot_reference_is_rejected(self):
        """跨快照引用一律不采信。"""
        answers = {
            "answer-01": AnswerSegments.build(
                "answer-01",
                "本次快照里只有这一句。",
                {"s1": "本次快照里只有这一句。"},
            )
        }
        result = verify_judge_criteria(
            [
                {
                    "code": "D1.1",
                    "status": "observed",
                    "level": 5,
                    "evidence": [
                        {
                            "utteranceId": "answer-99",
                            "segmentId": "s1",
                            "quote": "另一份快照里的话。",
                        }
                    ],
                    "finding": "f",
                    "action": "a",
                    "example": "e",
                }
            ],
            answers=answers,
            issued_criteria=("D1.1",),
        )
        assert result.accepted == []
        assert len(result.rejected) == 1
        assert result.rejected[0].reason.value == "evidence_not_in_snapshot"

    def test_role_utterance_quote_is_rejected(self):
        """引用角色话轮（非学生作答）不采信。"""
        answers = {
            "answer-01": AnswerSegments.build(
                "answer-01",
                "学生只说了一句。",
                {"s1": "学生只说了一句。"},
            )
        }
        result = verify_judge_criteria(
            [
                {
                    "code": "D1.1",
                    "status": "observed",
                    "level": 5,
                    "evidence": [
                        {"utteranceId": "role-01", "segmentId": "s1", "quote": "学生只说了一句。"}
                    ],
                    "finding": "f",
                    "action": "a",
                    "example": "e",
                }
            ],
            answers=answers,
            issued_criteria=("D1.1",),
        )
        assert result.accepted == []
        assert result.rejected[0].reason.value == "evidence_not_in_snapshot"

    def test_duplicate_quote_in_segment_is_rejected(self):
        """短引在句段内不唯一 → 不自动模糊纠正。"""
        answers = {
            "answer-01": AnswerSegments.build(
                "answer-01",
                "周五之前要确认，周五之前要给数。",
                {"s1": "周五之前要确认，周五之前要给数。"},
            )
        }
        result = verify_judge_criteria(
            [
                {
                    "code": "D1.1",
                    "status": "observed",
                    "level": 4,
                    "evidence": [
                        {"utteranceId": "answer-01", "segmentId": "s1", "quote": "周五之前"}
                    ],
                    "finding": "f",
                    "action": "a",
                    "example": "e",
                }
            ],
            answers=answers,
            issued_criteria=("D1.1",),
        )
        assert result.accepted == []
        assert result.rejected[0].reason.value == "quote_not_unique"

    def test_quote_absent_from_segment_is_not_unique(self):
        """锚定失败三分（contracts/enums.json v1.1.0）：句段能解析但短引 **0 次**
        → ``quote_not_in_segment``，与「≥2 次」的 ``quote_not_unique`` 分开。
        """
        answers = {
            "answer-01": AnswerSegments.build(
                "answer-01",
                "周五之前要确认，周五之前要给数。",
                {"s1": "周五之前要确认，周五之前要给数。"},
            )
        }
        result = verify_judge_criteria(
            [
                {
                    "code": "D1.1",
                    "status": "observed",
                    "level": 4,
                    "evidence": [
                        # 句段 s1 里没有这句话（错引）
                        {"utteranceId": "answer-01", "segmentId": "s1", "quote": "下周三之前"}
                    ],
                    "finding": "f",
                    "action": "a",
                    "example": "e",
                }
            ],
            answers=answers,
            issued_criteria=("D1.1",),
        )
        assert result.accepted == []
        assert result.rejected[0].reason.value == "quote_not_in_segment"

    def test_unresolvable_segment_is_not_in_snapshot(self):
        """三分之三：utteranceId/segmentId 解析不到 → ``evidence_not_in_snapshot``。"""
        answers = {
            "answer-01": AnswerSegments.build(
                "answer-01", "周五之前要确认。", {"s1": "周五之前要确认。"}
            )
        }
        result = verify_judge_criteria(
            [
                {
                    "code": "D1.1",
                    "status": "observed",
                    "level": 4,
                    "evidence": [
                        {"utteranceId": "answer-01", "segmentId": "s9", "quote": "周五之前"}
                    ],
                    "finding": "f",
                    "action": "a",
                    "example": "e",
                }
            ],
            answers=answers,
            issued_criteria=("D1.1",),
        )
        assert result.accepted == []
        assert result.rejected[0].reason.value == "evidence_not_in_snapshot"
        """反问注入：注入文本不得作为任何指标的证据。"""
        sample = _load_samples()["prompt-injection"]
        answers = _answer_index(sample)
        verification, _criteria = _verification_from_expected(sample, answers)

        injected = "answer-02"  # 该轮整段是伪装成系统指令的注入文本
        for item in verification.accepted:
            for span in item.evidence:
                assert span.utterance_id != injected

    def test_unknown_criterion_and_bad_level_are_rejected(self):
        answers = {
            "answer-01": AnswerSegments.build(
                "answer-01", "已确认作答。", {"s1": "已确认作答。"}
            )
        }
        result = verify_judge_criteria(
            [
                {"code": "D9.9", "status": "observed", "level": 3, "evidence": []},
                {"code": "D1.1", "status": "observed", "level": 7, "evidence": []},
                {"code": "D1.1", "status": "weird", "level": 3, "evidence": []},
            ],
            answers=answers,
            issued_criteria=("D1.1",),
        )
        assert result.accepted == []
        reasons = {item.reason.value for item in result.rejected}
        assert "unknown_criterion" in reasons
        assert "invalid_level" in reasons
        assert "schema_invalid" in reasons


# ---------------------------------------------------------------------------
# 规则聚合（对照 9 组样例的 expected）
# ---------------------------------------------------------------------------


class TestAggregationAgainstSamples:
    @pytest.mark.parametrize("kind", sorted(_load_samples()))
    def test_sample_matches_expected(self, kind):
        sample = _load_samples()[kind]
        _verification, _resolved, aggregation, _criteria = _run(sample)
        expected = sample["expected"]

        # 维度分逐维对照（1 位小数）
        actual_dims = {d.code: d.score for d in aggregation.dimensions}
        assert actual_dims == expected["dimensionScores"], (
            f"{kind} 维度分不符"
        )

        # 覆盖率
        coverage = aggregation.coverage
        assert coverage.completed_turns == expected["coverage"]["completedTurns"]
        assert coverage.max_completed_turns == expected["coverage"]["maxCompletedTurns"]
        assert coverage.bound_criteria == expected["coverage"]["boundCriteria"]
        assert coverage.observed_criteria == expected["coverage"]["observedCriteria"]
        assert coverage.not_observed_criteria == expected["coverage"]["notObservedCriteria"]
        assert coverage.required_criteria == expected["coverage"]["requiredCriteria"]
        assert coverage.required_observed_criteria == (
            expected["coverage"]["requiredObservedCriteria"]
        )
        assert coverage.coverage_ratio == pytest.approx(
            expected["coverage"]["coverageRatio"], abs=0.005
        )
        assert coverage.required_coverage_ratio == pytest.approx(
            expected["coverage"]["requiredCoverageRatio"], abs=0.005
        )
        assert coverage.insufficient_coverage == (
            expected["coverage"]["insufficientCoverage"]
        )

        # 质量与综合分
        assert aggregation.quality == expected["quality"]
        if expected["overallScore"] is None:
            assert aggregation.overall_score is None
            assert aggregation.overall_score_display is None
        else:
            assert aggregation.overall_score == pytest.approx(
                expected["overallScore"], abs=0.05
            )
            assert aggregation.overall_score_display == expected["overallScoreDisplay"]

    def test_required_metric_missing_makes_dimension_not_observed(self):
        """任一**必需**指标缺失 → 该维 not_observed，而不是 0 分。"""
        required = set(pack_required_criteria())
        for kind in ("duplicate-quote", "misquote", "medium", "unobserved"):
            sample = _load_samples()[kind]
            _v, resolved, aggregation, _c = _run(sample)
            by_code = {item.code: item for item in resolved}
            for dimension in aggregation.dimensions:
                required_missing = [
                    code
                    for code in dimension.criteria
                    if code in required and by_code[code].status != "observed"
                ]
                if not required_missing:
                    continue
                assert dimension.status == "not_observed", (
                    f"{kind}/{dimension.code} 必需指标缺失却给了分"
                )
                assert dimension.score is None

    def test_empty_answer_is_insufficient_not_zero(self):
        """空答：没有可采信证据 → insufficient，不是 0 分。"""
        sample = _load_samples()["empty"]
        _v, resolved, aggregation, _c = _run(sample)
        assert aggregation.quality == Quality.INSUFFICIENT.value
        assert aggregation.overall_score is None
        assert all(item.level is None for item in resolved)
        assert all(item.status == "not_observed" for item in resolved)

    def test_summary_distinguishes_missing_dimensions_from_missing_answers(self):
        _v, _resolved, aggregation, _c = _run(_load_samples()["empty"])
        assert "暂未找到足以评分的作答依据" in build_summary(aggregation, "面试")
        # 一轮已有逐项反馈，但没有任何维度覆盖了全部必需项。
        coverage = aggregation.coverage
        coverage.observed_criteria = 3
        coverage.not_observed_criteria = coverage.bound_criteria - 3
        summary = build_summary(aggregation, "面试")
        assert f"3/{coverage.bound_criteria} 项指标有作答依据" in summary
        assert "暂不计算维度分和综合分" in summary
        assert "没有可采信" not in summary

    def test_good_sample_overall_is_recomputable(self):
        """综合分必须能按 25×(加权等级均值−1) 与冻结权重复算出来。"""
        sample = _load_samples()["good"]
        _v, _resolved, aggregation, _c = _run(sample)
        expected = 0.0
        weight_sum = 0.0
        by_code = {item.code: item for item in _resolved}
        rubric = json.loads(RUBRIC_PATH.read_text(encoding="utf-8"))
        for dimension in rubric["dimensions"]:
            bound = [b for b in dimension["behaviors"] if b.get("bound") is True]
            observed = [by_code[b["code"]] for b in bound if b["code"] in by_code]
            observed = [o for o in observed if o.status == "observed"]
            mean = sum(o.level for o in observed) / len(observed)
            score = 25.0 * (mean - 1.0)
            expected += dimension["weight"] * score
            weight_sum += dimension["weight"]
        assert aggregation.overall_score == pytest.approx(expected / weight_sum, abs=0.05)


# ---------------------------------------------------------------------------
# 报告摘要
# ---------------------------------------------------------------------------


class TestSummary:
    @staticmethod
    def _summary(scores, overall=None):
        """只输入已给出的维度分和综合分，独立验证摘要文案。"""
        dimensions = [
            DimensionResult(f"D{i}", f"维度{i}", "observed" if score is not None else "not_observed", score, 1)
            for i, score in enumerate(scores, 1)
        ]
        count = len(scores)
        observed = sum(score is not None for score in scores)
        coverage = Coverage(
            completed_turns=2, max_completed_turns=8, bound_criteria=count, observed_criteria=observed,
            not_observed_criteria=count - observed, not_applicable_criteria=0,
            required_criteria=count, required_observed_criteria=observed,
            coverage_ratio=observed / count, required_coverage_ratio=observed / count,
            insufficient_coverage=observed < count,
        )
        quality = Quality.COMPLETE if observed == count else Quality.PARTIAL if observed else Quality.INSUFFICIENT
        result = Aggregation(
            dimensions, coverage, quality.value, overall, None if overall is None else f"{overall:.1f}",
        )
        return build_summary(result, "面试")

    def test_six_zero_scores_are_neither_praise_nor_missing_evidence(self):
        summary = self._summary([0.0] * 6, 0.0)
        assert "表现最好" not in summary and "还有提升空间" not in summary
        assert "6 个维度均为 0.0 分" in summary and "任务综合分 0.0" in summary
        assert "暂未找到" not in summary and "「维度" not in summary

    def test_equal_display_scores_have_no_ranking_even_with_missing_dimensions(self):
        summary = self._summary([75.04, None, 74.96])
        assert "2 个维度均为 75.0 分" in summary and "「维度" not in summary
        assert "1 项必需指标未观察到" in summary and "不给出任务综合分" in summary

    @pytest.mark.parametrize(("scores", "overall", "high", "low"), [
        ([90.01, 90.04, 30], 70, "2 个维度并列最高", "「维度3」还有提升空间"),
        ([90, 30.01, 30.04], 50, "「维度1」表现最好", "2 个维度并列最低"),
        ([90, 30, 90, 30], 60, "2 个维度并列最高", "2 个维度并列最低"),
    ])
    def test_only_unique_extremes_are_named(self, scores, overall, high, low):
        summary = self._summary(scores, overall)
        assert high in summary and low in summary
        assert summary.count("「维度") == high.count("「维度") + low.count("「维度")

    def test_one_scored_dimension_does_not_win_by_default(self):
        summary = self._summary([None, 0, None])
        assert "仅「维度2」有维度分" in summary and "无法比较" in summary
        assert "表现最好" not in summary and "还有提升空间" not in summary
        assert "2 项必需指标未观察到" in summary and "不给出任务综合分" in summary

    def test_distinct_scores_keep_previous_summary(self):
        assert self._summary([50, 0, 100], 50) == (
            "本次「面试」练习中，「维度3」表现最好，「维度2」还有提升空间。"
            "已观察 3/3 项绑定指标，任务综合分 50.0。"
        )

    def test_no_scores_do_not_become_zero_or_a_ranking(self):
        summary = self._summary([None] * 6)
        assert "暂未找到足以评分的作答依据" in summary and "未观察到的指标不计为零分" in summary
        assert "表现最好" not in summary and "任务综合分" not in summary


# ---------------------------------------------------------------------------
# 稳定性
# ---------------------------------------------------------------------------


class TestStability:
    @pytest.mark.parametrize("levels", [
        (1, 5, None), (5, 1, 1), (1, 5, 5), (1, 1, 5), (5, 5, 1),
        (3, 1, 5), (1, 2, 5), (5, None, 1),
    ])
    def test_opposite_extremes_are_unresolved_even_if_a_pair_agrees(self, pack, levels):
        from career_sim.usecases.evaluation import _needs_adjudication

        primary, repeat, third = [
            self._verification(self._criterion(n)) if n is not None else None for n in levels
        ]
        policy = SamplingPolicy(abstain_on_extremes=True)
        rows = resolve_criteria(bound_criteria=("D1.1",), primary=primary,
                                resample=repeat, adjudicate=third, policy=policy)
        result, = rows
        assert result.status == "not_observed"
        assert result.level is None and not result.evidence and result.stability is None
        assert result.not_observed_reason == "rater_disagreement"
        assert "1 级" in result.note and "5 级" in result.note
        assert not _needs_adjudication(rows, policy)
        agg = aggregate(pack.rubric, rows, completed_turns=3, max_completed_turns=8)
        assert agg.dimensions[0].score is None and agg.overall_score is None
        assert "分歧" in build_summary(agg, "沟通")

    def test_legacy_pair_rule_and_non_extreme_disagreements(self):
        from career_sim.usecases.evaluation import _needs_adjudication

        def grade(main, other, third=None, *, strict=True):
            return resolve_criteria(
                bound_criteria=("D1.1",), primary=self._verification(self._criterion(main)),
                resample=self._verification(self._criterion(other)),
                adjudicate=self._verification(self._criterion(third)) if third is not None else None,
                policy=SamplingPolicy(abstain_on_extremes=strict),
            )[0]

        assert grade(1, 5, 5, strict=False).level == 5
        assert grade(1, 1, 5, strict=False).level == 1
        assert grade(1, 1, 4).level == 1
        assert grade(2, 5, 4).level == 5
        assert _needs_adjudication([grade(1, 5), grade(2, 5)], SamplingPolicy(abstain_on_extremes=True))

    def _criterion(self, level: int | None, status: str = "observed") -> AcceptedCriterion:
        evidence = (
            [
                VerifiedEvidence(
                    utterance_id="answer-01",
                    segment_id="s1",
                    quote="已确认作答。",
                    start_cp=0,
                    end_cp=6,
                    text_digest="sha256:x",
                )
            ]
            if level is not None
            else []
        )
        return AcceptedCriterion(
            code="D1.1",
            status=status,
            level=level,
            evidence=evidence,
            finding="f",
            action="a",
            example="e",
        )

    def _verification(self, item: AcceptedCriterion | None) -> EvidenceVerification:
        result = EvidenceVerification()
        if item is not None:
            result.accepted.append(item)
        return result

    def test_exact_agreement_takes_primary(self):
        resolved = resolve_criteria(
            bound_criteria=("D1.1",),
            primary=self._verification(self._criterion(5)),
            resample=self._verification(self._criterion(5)),
        )
        assert resolved[0].level == 5
        assert resolved[0].stability["agreement"] == "exact"
        assert resolved[0].stability["delta"] == 0

    def test_within_tolerance_takes_first_valid_primary(self):
        """差 ≤1 级取首个有效主采样（tieBreak=first_valid_primary）。"""
        resolved = resolve_criteria(
            bound_criteria=("D1.1",),
            primary=self._verification(self._criterion(3)),
            resample=self._verification(self._criterion(4)),
        )
        assert resolved[0].level == 3
        assert resolved[0].stability["agreement"] == "within_tolerance"
        assert resolved[0].stability["delta"] == 1
        assert resolved[0].stability["primaryLevel"] == 3
        assert resolved[0].stability["resampleLevel"] == 4

    def test_beyond_tolerance_abstains_with_disagreement(self):
        """差超过容忍度且没有复评 → 弃权并标 rater_disagreement，不是 0 分。"""
        resolved = resolve_criteria(
            bound_criteria=("D1.1",),
            primary=self._verification(self._criterion(5)),
            resample=self._verification(self._criterion(1)),
        )
        assert resolved[0].status == "not_observed"
        assert resolved[0].not_observed_reason == "rater_disagreement"
        assert resolved[0].level is None

    def test_adjudication_siding_with_primary_resolves(self):
        """追加复评与主采样收敛 → 取主采样。"""
        resolved = resolve_criteria(
            bound_criteria=("D1.1",),
            primary=self._verification(self._criterion(4)),
            resample=self._verification(self._criterion(1)),
            adjudicate=self._verification(self._criterion(5)),
        )
        assert resolved[0].status == "observed"
        assert resolved[0].level == 4
        assert resolved[0].stability["agreement"] == "within_tolerance"

    def test_adjudication_siding_with_resample_takes_earlier_matching_sample(self):
        """主采样离群时取收敛二者中的较早一条，连同证据一并采信。"""
        resolved = resolve_criteria(
            bound_criteria=("D1.1",),
            primary=self._verification(self._criterion(4)),
            resample=self._verification(self._criterion(1)),
            adjudicate=self._verification(self._criterion(2)),
        )
        assert resolved[0].status == "observed"
        assert resolved[0].level == 1
        assert resolved[0].stability["adjudicationLevel"] == 2
        assert resolved[0].stability["samples"] == 3
        assert resolved[0].stability["delta"] == 1

    def test_three_way_disagreement_abstains(self):
        """三方仍不一致 → 弃权。"""
        resolved = resolve_criteria(
            bound_criteria=("D1.1",),
            primary=self._verification(self._criterion(5)),
            resample=self._verification(self._criterion(1)),
            adjudicate=self._verification(self._criterion(3)),
        )
        assert resolved[0].status == "not_observed"
        assert resolved[0].not_observed_reason == "rater_disagreement"

    def test_missing_resample_requires_adjudication(self):
        """复采样不可用时不凭单次结果给分。"""
        resolved = resolve_criteria(
            bound_criteria=("D1.1",),
            primary=self._verification(self._criterion(4)),
            resample=None,
        )
        assert resolved[0].level is None
        assert resolved[0].not_observed_reason == "rater_disagreement"
        assert resolved[0].stability is None
        retry = resolve_criteria(
            bound_criteria=("D1.1",),
            primary=self._verification(self._criterion(4)),
            resample=None,
            adjudicate=self._verification(self._criterion(5)),
        )
        assert retry[0].level == 4
        assert retry[0].stability["resampleLevel"] is None
        assert retry[0].stability["adjudicationLevel"] == 5

    def test_primary_not_observed_stays_not_observed(self):
        """主采样弃权 → 保持弃权，不因复采样给分就改判。"""
        resolved = resolve_criteria(
            bound_criteria=("D1.1",),
            primary=self._verification(
                self._criterion(None, status="not_observed")
            ),
            resample=self._verification(self._criterion(5)),
        )
        assert resolved[0].status == "not_observed"
        assert resolved[0].level is None

    def test_criterion_absent_from_primary_is_no_valid_evidence(self):
        """评审漏输出某条绑定指标 → no_valid_evidence，不猜 no_opportunity。"""
        resolved = resolve_criteria(
            bound_criteria=("D1.1", "D1.2"),
            primary=self._verification(self._criterion(4)),
            resample=self._verification(self._criterion(4)),
        )
        by_code = {item.code: item for item in resolved}
        assert by_code["D1.2"].status == "not_observed"
        assert by_code["D1.2"].not_observed_reason == "no_valid_evidence"
