"""C01 未发布草稿的离线领域回放；不连接数据库或请求供应商。"""

from __future__ import annotations

import copy
import sys
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

CONTENT = Path(__file__).resolve().parents[1]
REPO = CONTENT.parent
sys.path.insert(0, str(CONTENT / "tools"))
sys.path.insert(0, str(REPO / "services" / "platform" / "src"))

import validate_content as validator  # noqa: E402
from career_sim.content.pack import ReleasePack  # noqa: E402
from career_sim.domain.actor_output import ActorOutputCheck  # noqa: E402
from career_sim.domain.evidence import verify_judge_criteria  # noqa: E402
from career_sim.domain.models import Turn  # noqa: E402
from career_sim.domain.scoring import aggregate  # noqa: E402
from career_sim.domain.session_rules import (  # noqa: E402
    can_submit,
    choose_question,
    next_phase_code,
    plan_question,
)
from career_sim.providers.base import ConfirmedAnswer  # noqa: E402
from career_sim.providers.mock import MockJudgeProvider  # noqa: E402
from career_sim.usecases.release_content import (  # noqa: E402
    answer_index,
    build_actor_request,
    build_judge_request,
)
from career_sim.worker.handlers import ActorTurnHandler  # noqa: E402

DRAFT = CONTENT / "drafts" / "c01-v4"
D11_CONCLUSION = "这次试用交付预计晚两天，影响您原定周四的验收安排。"
D11_LEAD_IN = "我先讲内部排查的过程：我们逐项查看记录，再开会讨论，最后才说明交付影响。"


def d11_boundary_answers(*, opening_conclusion_first: bool) -> list[ConfirmedAnswer]:
    """合成镜像对照：相同结论在两次作答中分别前置/后置，不提供等级真值。"""
    answers = []
    for ordinal, conclusion_first in ((1, opening_conclusion_first), (2, not opening_conclusion_first)):
        texts = (D11_CONCLUSION, D11_LEAD_IN) if conclusion_first else (D11_LEAD_IN, D11_CONCLUSION)
        answers.append(ConfirmedAnswer(
            utterance_id=f"boundary-answer-{ordinal}",
            turn_ordinal=ordinal,
            text="".join(texts),
            segments=tuple((f"s{index}", text) for index, text in enumerate(texts, 1)),
        ))
    return answers


def replay(pack: ReleasePack, *, stop_after: int | None = None) -> list[dict]:
    """每轮先调用真实推进函数再选题；仅模拟全部正常完成且无丢弃的轮次。

    与 create_text_turn 的调用顺序相同；本辅助器不替代该用例的数据库集成测试。
    回放在首个终态作答完成后停止，不声称生产 API 已执行这一停止条件。
    """
    phase_code = pack.opening_phase_code
    used: dict[str, set[str]] = {}
    completed: dict[str, int] = {}
    turns = []
    for ordinal in range(1, pack.max_completed_turns + 1):
        phase_code = next_phase_code(
            pack,
            phase_code,
            completed_in_phase=completed.get(phase_code, 0),
            used_probe_keys=used.get(phase_code, set()),
        )
        question = choose_question(
            pack,
            phase_code,
            ordinal=ordinal,
            used_probe_keys=used.get(phase_code, set()),
        )
        turns.append({"ordinal": ordinal, "phase": phase_code, "question": question})
        if question.probe_key is not None:
            used.setdefault(phase_code, set()).add(question.probe_key)
        completed[phase_code] = completed.get(phase_code, 0) + 1
        if stop_after is not None and ordinal >= stop_after:
            break
        phase = pack.phase(phase_code)
        if phase.terminal and completed[phase_code] >= phase.min_turns:
            break
    return turns


def selected_keys(turns: list[dict]) -> list[str]:
    return [turn["question"].probe_key or turn["question"].kind for turn in turns]


def opportunities(pack: ReleasePack, turns: list[dict]) -> set[str]:
    """这里只计算可达追问声明的机会，不将机会当成已观察评分证据。"""
    return {
        code
        for turn in turns
        for probe in pack.phase(turn["phase"]).probes
        if probe["probeKey"] == turn["question"].probe_key
        for code in probe["expects"]
    }


def _load_v3_base_bundle(published_bundle: dict) -> dict:
    bundle = copy.deepcopy(published_bundle)
    pack_dir = bundle["dir"]
    bundle["parts"]["scenario"] = validator._load_json_strict(pack_dir / "scenario.c01.v3.json")
    bundle["parts"]["rubric"] = validator._load_json_strict(pack_dir / "rubric.c01-rubric.v3.json")
    manifest = bundle["manifest"]
    manifest["parts"]["scenario"] = "scenario.c01.v3.json"
    manifest["parts"]["rubric"] = "rubric.c01-rubric.v3.json"
    manifest["releaseId"] = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    manifest["scenarioVersion"] = 3
    manifest["rubricVersion"] = 3
    manifest["publishedAt"] = "2026-11-20T09:00:00Z"
    manifest["review"]["reviewedAt"] = "2026-11-20T08:45:00Z"
    for item in manifest["review"]["checklist"]:
        if item["item"] == "probe_reachability":
            item["note"] = "11 条绑定行为均有 probeKey 可达提问机会。"
    for ref in manifest["contentRefs"]:
        if ref["kind"] in {"scenario", "rubric"}:
            ref["version"] = 3
    manifest["notice"] = "PoC 纵切联调基线：mock 供应商、量规锚点待两轮专家审定；不得用于结题研究主分数，也不得据此宣称评分有效性。"
    manifest["digest"] = "sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58"
    return bundle


class C01DraftPathTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        catalog = validator._load_json_strict(validator.CATALOG_PATH)
        entry = next(item for item in catalog["packs"] if item["stableKey"] == "c01")
        cls.published_bundle = validator.load_bundle(entry)
        cls.published = ReleasePack(validator.assemble(cls.published_bundle))
        cls.bundle = _load_v3_base_bundle(cls.published_bundle)
        cls.frozen = ReleasePack(validator.assemble(cls.bundle))
        loaded = validator.load_draft(DRAFT / "draft.c01.v4.json", cls.bundle)
        cls.metadata = loaded["metadata"]
        cls.parts = loaded["parts"]
        cls.cases = validator.load_draft_paths(
            DRAFT / "paths.c01.v4.json", cls.frozen.scenario, cls.parts["scenario"],
        )
        # 不是发布包：不继承 releaseId、publishedAt、review 或 digest。
        cls.draft = ReleasePack({
            "stableKey": cls.parts["scenario"]["stableKey"],
            "scenarioStableKey": cls.parts["scenario"]["stableKey"],
            "content": cls.parts,
            "providerProfile": copy.deepcopy(cls.bundle["manifest"]["providerProfile"]),
            "scenarioVersion": 4,
            "rubricVersion": 4,
        })

    def tearDown(self) -> None:
        validator.ERRORS.clear()
        validator.NOTES.clear()

    def assert_component_schemas(self, parts: dict) -> None:
        for kind, schema_ref in validator.PART_SCHEMAS.items():
            errors = validator.validate_against_schema(parts[kind], schema_ref, f"draft:{kind}")
            self.assertEqual(errors, [], f"draft:{kind} 未通过部件 Schema")

    def test_components_and_business_references_are_valid(self) -> None:
        # Schema 错误由返回值给出，不会写入 validator.ERRORS。
        self.assert_component_schemas(self.parts)
        self.assertEqual(validator.ERRORS, [])
        # 仅复用业务引用检查；此内存对象不接受发布清单 Schema 或 digest 检查。
        manifest = copy.deepcopy(self.bundle["manifest"])
        for key in ("releaseId", "publishedAt", "review", "digest"):
            manifest.pop(key, None)
        manifest.update({"scenarioVersion": 4, "rubricVersion": 4, "releaseStatus": "draft"})
        for ref in manifest["contentRefs"]:
            if ref["kind"] in {"scenario", "rubric"}:
                ref["version"] = 4
        candidate = {**self.bundle, "manifest": manifest, "parts": self.parts}
        self.assertEqual(validator.check_pack(candidate), set(self.draft.bound_criteria))
        self.assertEqual(validator.ERRORS, [])

    def test_component_schema_gate_rejects_missing_required_fields(self) -> None:
        for kind, field in (
            ("role", "name"),
            ("scenario", "title"),
            ("rubric", "title"),
            ("prompt", "language"),
            ("scorerPolicy", "policyVersion"),
        ):
            with self.subTest(kind=kind, field=field):
                parts = copy.deepcopy(self.parts)
                del parts[kind][field]
                with self.assertRaisesRegex(AssertionError, f"draft:{kind}"):
                    self.assert_component_schemas(parts)

    def test_component_schema_gate_rejects_unknown_fields(self) -> None:
        for kind in validator.PART_SCHEMAS:
            with self.subTest(kind=kind):
                parts = copy.deepcopy(self.parts)
                parts[kind]["schemaRegression"] = True
                with self.assertRaisesRegex(AssertionError, f"draft:{kind}"):
                    self.assert_component_schemas(parts)

    def test_component_schema_gate_rejects_invalid_comparison_groups(self) -> None:
        for index in range(len(self.draft.dimensions)):
            with self.subTest(dimension=index):
                parts = copy.deepcopy(self.parts)
                parts["rubric"]["dimensions"][index]["comparisonGroup"] = "comm.explain-delay/c01-v4-draft"
                with self.assertRaisesRegex(AssertionError, f"draft:rubric/dimensions/{index}/comparisonGroup"):
                    self.assert_component_schemas(parts)

    def test_draft_does_not_publish_or_claim_equivalence(self) -> None:
        self.assertEqual(self.metadata["status"], "draft")
        self.assertEqual(self.metadata["base"]["releaseId"], self.frozen.release_id)
        self.assertEqual(self.metadata["base"]["digest"], self.frozen.digest)
        self.assertTrue({"releaseId", "publishedAt", "review", "digest"}.isdisjoint(self.draft.raw))
        self.assertTrue({"releaseId", "publishedAt", "review"}.isdisjoint(self.metadata))
        catalog = validator._load_json_strict(validator.CATALOG_PATH)
        self.assertFalse(any("drafts/" in entry["path"].replace("\\", "/") for entry in catalog["packs"]))
        self.assertEqual(self.draft.scenario["reviewStatus"], "draft")
        self.assertEqual(self.draft.rubric["reviewStatus"], "draft")
        self.assertNotIn("audit", self.draft.scenario)
        for kind in ("role", "prompt", "scorerPolicy"):
            self.assertEqual(self.parts[kind], self.bundle["parts"][kind])
        for old, new in zip(self.frozen.dimensions, self.draft.dimensions, strict=True):
            self.assertNotEqual(old["comparisonGroup"], new["comparisonGroup"])
            self.assertEqual(old["weight"], new["weight"])
            for before, after in zip(old["behaviors"], new["behaviors"], strict=True):
                self.assertEqual(after["reviewStatus"], "draft")
                for key in ("code", "anchors", "weight", "bound", "required", "probeKeys"):
                    self.assertEqual(before[key], after[key], key)

    def test_customer_voice_and_first_answer_boundary(self) -> None:
        scenario = self.draft.scenario
        self.assertIn("王经理", scenario["opening"]["roleText"])
        self.assertIn("交付方", scenario["opening"]["studentHint"])
        public_questions = [scenario["opening"]["roleText"]]
        public_questions.extend(probe["text"] for phase in self.draft.phases for probe in phase.probes)
        public_questions.extend(probe["text"] for probe in self.draft.fallback_probes)
        for text in public_questions:
            with self.subTest(text=text):
                self.assertNotIn("我是这次试用交付的项目对接人", text)
                self.assertNotIn("您希望我们先保", text)
                self.assertNotIn("什么时候能给到您", text)
        self.assertIn("不把追问补答当作首轮表现", self.draft.behavior("D1.1")["observable"])

    def test_judge_request_keeps_opening_and_followup_answers_separate(self) -> None:
        turns = replay(self.draft, stop_after=2)
        self.assertEqual(selected_keys(turns), ["opening", "probe.impact.scope"])
        self.assertIsNone(turns[0]["question"].probe_key)
        for opening_first in (False, True):
            with self.subTest(opening_conclusion_first=opening_first):
                answers = d11_boundary_answers(opening_conclusion_first=opening_first)
                request = build_judge_request(
                    self.draft, snapshot_id="draft-boundary-snapshot", answers=answers,
                    request_key="draft-boundary-request",
                )
                self.assertEqual(request.judge.provider, "mock")
                self.assertEqual(request.confirmed_answers, tuple(answers))
                self.assertEqual(
                    [answer.turn_ordinal for answer in request.confirmed_answers],
                    [turn["ordinal"] for turn in turns],
                )
                self.assertEqual(len({answer.utterance_id for answer in request.confirmed_answers}), 2)
                self.assertEqual(request.issued_criteria, self.draft.bound_criteria)
                for answer, conclusion_first in zip(answers, (opening_first, not opening_first), strict=True):
                    self.assertEqual("".join(text for _, text in answer.segments), answer.text)
                    self.assertEqual(answer.text.startswith(D11_CONCLUSION), conclusion_first)

    def test_d11_identical_quotes_remain_scoped_to_each_answer(self) -> None:
        for opening_first in (False, True):
            answers = d11_boundary_answers(opening_conclusion_first=opening_first)
            for answer, conclusion_first in zip(answers, (opening_first, not opening_first), strict=True):
                with self.subTest(opening_conclusion_first=opening_first, ordinal=answer.turn_ordinal):
                    segment_id = next(key for key, text in answer.segments if text == D11_CONCLUSION)
                    candidate = {
                        "code": "D1.1", "status": "observed", "level": 3,
                        "evidence": [{
                            "utteranceId": answer.utterance_id,
                            "segmentId": segment_id,
                            "quote": D11_CONCLUSION,
                        }],
                    }
                    result = verify_judge_criteria(
                        [candidate], answers=answer_index(answers), issued_criteria=self.draft.bound_criteria,
                    )
                    self.assertEqual(result.rejected, [])
                    self.assertEqual(len(result.accepted), 1)
                    evidence = result.accepted[0].evidence[0]
                    self.assertEqual(evidence.utterance_id, answer.utterance_id)
                    self.assertEqual(evidence.segment_id, segment_id)
                    self.assertEqual(evidence.quote, D11_CONCLUSION)
                    self.assertEqual((evidence.start_cp, evidence.end_cp), (0, len(D11_CONCLUSION)))
                    # 码点相对句段：s2 的短引即使从 0 开始，也不是整次作答的开头。
                    self.assertEqual(answer.text.index(evidence.quote) == 0, conclusion_first)

    def test_d11_missing_opening_quote_cannot_borrow_followup(self) -> None:
        answers = d11_boundary_answers(opening_conclusion_first=False)
        opening = answers[0]
        answers[0] = ConfirmedAnswer(
            opening.utterance_id, opening.turn_ordinal, D11_LEAD_IN, (("s1", D11_LEAD_IN),),
        )
        for answer in answers:
            with self.subTest(ordinal=answer.turn_ordinal):
                candidate = {
                    "code": "D1.1", "status": "observed", "level": 3,
                    "evidence": [{
                        "utteranceId": answer.utterance_id, "segmentId": "s1", "quote": D11_CONCLUSION,
                    }],
                }
                result = verify_judge_criteria(
                    [candidate], answers=answer_index(answers), issued_criteria=self.draft.bound_criteria,
                )
                if answer.turn_ordinal == 1:
                    self.assertEqual(result.accepted, [])
                    self.assertEqual(len(result.rejected), 1)
                    self.assertEqual(result.rejected[0].reason.value, "quote_not_in_segment")
                else:
                    # 追问自身的合法原话仍可引用，不新增“D1.1 只许首轮证据”的规则。
                    self.assertEqual(result.rejected, [])
                    self.assertEqual(len(result.accepted), 1)
                    self.assertEqual(result.accepted[0].evidence[0].utterance_id, answer.utterance_id)

    def test_d11_anchor_gate_does_not_certify_first_answer_finding(self) -> None:
        answers = d11_boundary_answers(opening_conclusion_first=False)
        self.assertFalse(answers[0].text.startswith(D11_CONCLUSION))
        self.assertTrue(answers[1].text.startswith(D11_CONCLUSION))
        for finding in ("首轮先给出结论与关键限制。", "追问先给出结论，不代表首轮表现。"):
            with self.subTest(finding=finding):
                # 故意注入相同等级与相反诊断；5 不是专家评分真值。
                candidate = {
                    "code": "D1.1", "status": "observed", "level": 5,
                    "evidence": [{
                        "utteranceId": answers[1].utterance_id, "segmentId": "s1", "quote": D11_CONCLUSION,
                    }],
                    "finding": finding,
                }
                result = verify_judge_criteria(
                    [candidate], answers=answer_index(answers), issued_criteria=self.draft.bound_criteria,
                )
                # 这是当前锚定器不验证诊断语义的限制刻画，不是错误诊断应当采信的业务要求。
                self.assertEqual(result.rejected, [])
                self.assertEqual(len(result.accepted), 1)
                accepted = result.accepted[0]
                self.assertEqual(accepted.evidence[0].utterance_id, answers[1].utterance_id)
                self.assertEqual(accepted.finding, finding)
                self.assertEqual(accepted.level, 5)

    def test_mock_judge_level_does_not_validate_d11_answer_order(self) -> None:
        self.assertEqual(self.draft.judge_config["provider"], "mock")
        levels = []
        quotes = []
        for opening_first in (False, True):
            with self.subTest(opening_conclusion_first=opening_first):
                answers = d11_boundary_answers(opening_conclusion_first=opening_first)
                request = build_judge_request(
                    self.draft, snapshot_id="draft-boundary-snapshot", answers=answers,
                    request_key="draft-boundary-request",
                )
                output = MockJudgeProvider().review(request)
                criterion = next(item for item in output.criteria if item.code == "D1.1")
                self.assertEqual(criterion.evidence[0].utterance_id, answers[0].utterance_id)
                self.assertEqual(criterion.evidence[0].segment_id, "s1")
                self.assertEqual(criterion.evidence[0].quote, answers[0].segments[0][1])
                levels.append(criterion.level)
                quotes.append(criterion.evidence[0].quote)
        # 默认配置等级不随“先铺垫/先结论”变化，不能充当 D1.1 语义验收。
        self.assertEqual(levels, [4, 4])
        self.assertEqual(quotes, [D11_LEAD_IN, D11_CONCLUSION])

    def test_frozen_main_path_records_unreachable_probes(self) -> None:
        turns = replay(self.frozen)
        self.assertEqual(selected_keys(turns), self.cases["frozenMain"])
        self.assertEqual(turns[0]["question"].kind, "opening")
        self.assertIsNone(turns[0]["question"].probe_key)
        self.assertTrue({
            "probe.impact.constraint", "probe.options.owner", "probe.options.evidence",
        }.isdisjoint(selected_keys(turns)))
        self.assertEqual(
            set(self.frozen.bound_criteria) - opportunities(self.frozen, turns),
            {"D3.2", "D4.3", "D6.2"},
        )

    def test_draft_main_path_reaches_every_bound_opportunity(self) -> None:
        turns = replay(self.draft)
        self.assertEqual(selected_keys(turns), self.cases["draftMain"])
        self.assertEqual(len(turns), self.draft.scenario["expectedMainTurns"])
        self.assertEqual(len(turns), self.draft.max_completed_turns)
        self.assertEqual(turns[-1]["phase"], self.draft.terminal_phase)
        self.assertEqual(opportunities(self.draft, turns), set(self.draft.bound_criteria))
        self.assertEqual(len(self.draft.required_criteria), 6)
        for phase in self.draft.phases:
            self.assertEqual(sum(turn["phase"] == phase.code for turn in turns), phase.min_turns)
            for probe in phase.probes:
                for code in probe["expects"]:
                    self.assertIn(probe["probeKey"], self.draft.behavior(code)["probeKeys"])
        for code in self.draft.bound_criteria:
            for key in self.draft.behavior(code)["probeKeys"]:
                self.assertIn(code, self.draft.probe(key)["expects"])

    def test_shortened_options_phase_loses_owner_and_evidence(self) -> None:
        raw = copy.deepcopy(self.draft.raw)
        options = next(phase for phase in raw["content"]["scenario"]["phases"] if phase["code"] == "options_compare")
        options["minTurns"] = 1
        options["maxTurns"] = 2
        options["advance"]["conditions"] = [
            {"kind": "min_completed_turns_in_phase", "value": 1},
            {"kind": "probe_answered", "value": "probe.options.compare"},
        ]
        options["advance"]["fallbackAfterTurns"] = 2
        mutated = ReleasePack(raw)
        turns = replay(mutated)
        self.assertNotEqual(selected_keys(turns), self.cases["draftMain"])
        self.assertEqual(set(mutated.bound_criteria) - opportunities(mutated, turns), {"D3.2", "D4.3"})
        # update 的 D6.2 不能掩盖两个可选绑定行为失去机会。
        self.assertIn("D6.2", opportunities(mutated, turns))

    def test_prewritten_fact_timing_in_real_actor_request_builder(self) -> None:
        prewritten = next(rule["prewrittenText"] for rule in self.draft.disclosure_rules if rule["channel"] == "prewritten")
        turns = replay(self.draft)
        disclosures = []
        for i, turn in enumerate(turns):
            with self.subTest(ordinal=turn["ordinal"]):
                following = turns[i + 1] if i + 1 < len(turns) else None
                request = build_actor_request(
                    self.draft,
                    turn=SimpleNamespace(phase_code=turn["phase"]),
                    answers=[
                        ConfirmedAnswer(
                            utterance_id=f"answer-{item['ordinal']}", turn_ordinal=item["ordinal"],
                            text=self.cases["studentAnswer"], question=item["question"].text,
                        ) for item in turns[:i + 1]
                    ],
                    request_key=f"content-draft-{turn['ordinal']}",
                    next_question=(following["phase"], following["question"]) if following else None,
                )
                self.assertEqual(request.presented_questions, tuple(t["question"].text for t in turns[:i + 1]))
                self.assertEqual(request.closing, following is None)
                self.assertEqual(request.phase_code, (following or turn)["phase"])
                if request.phase_code == "impact_ack":
                    self.assertIsNone(request.prewritten_text)
                    self.assertNotIn("客户需要周五先试用核心流程。", request.allowed_facts)
                    self.assertNotIn("周五", request.probe_text)
                    self.assertNotIn("周五", self.draft.fallback_probe(turn["phase"])["text"])
                else:
                    self.assertIn("客户需要周五先试用核心流程。", request.allowed_facts)
                if request.phase_code == "deadline_probe" and turn["phase"] != request.phase_code:
                    self.assertEqual(request.prewritten_text, prewritten)
                    disclosures.append(turn["ordinal"])
                    self.assertNotIn("周五", request.probe_text)
                    self.assertIn(prewritten, self.draft.fallback_probe(request.phase_code)["text"])
                else:
                    self.assertIsNone(request.prewritten_text)
        self.assertEqual(disclosures, [3])

    def test_fact_condition_is_permission_not_proof_of_disclosure(self) -> None:
        self.assertEqual(next_phase_code(
            self.draft, "deadline_probe", completed_in_phase=1, used_probe_keys=set(),
        ), "options_compare")
        # 没有传入角色输出；因此不能由该推进结果推出角色实际说过预审事实。
        self.assertNotIn("fact.core-trial-friday", {
            rule["factId"] for rule in self.draft.allowed_facts("impact_ack")
        })

    def test_worker_degradation_keeps_original_question_identity(self) -> None:
        self.assertEqual(self.draft.actor_config["provider"], "mock")
        turns = replay(self.draft)
        answered = []
        for turn in turns:
            with self.subTest(ordinal=turn["ordinal"], phase=turn["phase"]):
                question = turn["question"]
                stored = Turn(
                    id=uuid.UUID(int=turn["ordinal"]), session_id=uuid.UUID(int=100),
                    ordinal=turn["ordinal"], phase_code=turn["phase"],
                    question_kind=question.kind, probe_key=question.probe_key,
                    question_text=question.text,
                )
                session = MagicMock()
                session.__enter__.return_value = session
                session.execute.return_value.scalar_one_or_none.return_value = None
                handler = ActorTurnHandler(lambda: session, MagicMock())
                answered.append(stored)
                planned = plan_question(self.draft, answered)
                with patch("career_sim.worker.handlers.lock_job_turn", return_value=(stored, SimpleNamespace())):
                    handler._degrade(
                        SimpleNamespace(), stored.id, SimpleNamespace(), self.draft,
                        ActorOutputCheck(ok=False, reason="synthetic_invalid_output"),
                        consent=None,  # 离线 mock 无外发，不替换生产同意检查。
                        planned=planned, asked={item.question_text for item in answered}, issue="invalid_output",
                    )
                utterance = session.add.call_args.args[0]
                self.assertEqual(utterance.quality["actorIssue"], "invalid_output")
                if turn["ordinal"] < len(turns):
                    next_phase = turns[turn["ordinal"]]["phase"]
                    fallback = self.draft.fallback_probe(next_phase)
                    self.assertEqual(utterance.text, fallback["text"])
                    self.assertEqual(utterance.quality["nextQuestion"]["phaseCode"], next_phase)
                    self.assertEqual(utterance.quality["nextQuestion"]["probeKey"], fallback["probeKey"])
                else:
                    self.assertIsNone(planned)
                    self.assertEqual(utterance.quality, {"actorSource": "script_fallback", "actorIssue": "invalid_output"})
                    self.assertEqual(utterance.text, "谢谢你的说明，本次交流到此结束。")
                self.assertEqual(utterance.source, "role_script_fallback")
                update = session.execute.call_args_list[-1].args[0].compile().params
                self.assertEqual(update["state"], "COMPLETE")
                self.assertEqual(update["role_mode"], "script_fallback")
                self.assertTrue({"probe_key", "question_kind", "question_text"}.isdisjoint(update))
                self.assertEqual(stored.probe_key, question.probe_key)
                session.commit.assert_called_once()
        owner = next(turn for turn in turns if turn["question"].probe_key == "probe.options.owner")
        helper = choose_question(self.draft, owner["phase"], ordinal=owner["ordinal"], used_probe_keys=set(), prefer_fallback=True)
        self.assertEqual(helper.probe_key, "fallback.options.compare")
        self.assertNotEqual(helper.probe_key, owner["question"].probe_key)

    def test_early_submit_and_insufficient_coverage_boundary(self) -> None:
        self.assertEqual(self.draft.early_submit_from_phase, self.draft.opening_phase_code)
        for case in self.cases["earlySubmit"]:
            completed = case["completedTurns"]
            with self.subTest(completed=completed):
                self.assertEqual(len(replay(self.draft, stop_after=completed)), completed)
                self.assertTrue(can_submit(
                    session_state="OPEN", completed_turns=completed,
                    min_completed_turns=self.draft.min_completed_turns, has_pending_turn=False,
                ))
                result = aggregate(self.draft.rubric, [], completed_turns=completed, max_completed_turns=self.draft.max_completed_turns)
                self.assertEqual(result.coverage.insufficient_coverage, case["insufficientCoverage"])
                self.assertEqual(result.quality, "insufficient")
                self.assertIsNone(result.overall_score)
        for completed, pending, state in ((0, False, "OPEN"), (1, True, "OPEN"), (1, False, "SUBMITTED")):
            self.assertFalse(can_submit(
                session_state=state, completed_turns=completed,
                min_completed_turns=self.draft.min_completed_turns, has_pending_turn=pending,
            ))

    def test_main_path_assertions_reject_reordered_known_probes(self) -> None:
        for field, assertion in (
            ("frozenMain", self.test_frozen_main_path_records_unreachable_probes),
            ("draftMain", self.test_draft_main_path_reaches_every_bound_opportunity),
        ):
            with self.subTest(field=field):
                cases = copy.deepcopy(self.cases)
                cases[field][1], cases[field][2] = cases[field][2], cases[field][1]
                with patch.object(validator, "_load_json_strict", return_value=cases):
                    loaded = validator.load_draft_paths(DRAFT / "paths.c01.v4.json", self.frozen.scenario, self.draft.scenario)
                # 结构和引用均合法；仍必须由真实选题回放发现预期顺序错误。
                with patch.object(self, "cases", loaded), self.assertRaises(AssertionError):
                    assertion()

    def test_coverage_assertion_rejects_wrong_boolean_expectation(self) -> None:
        cases = copy.deepcopy(self.cases)
        cases["earlySubmit"][0]["insufficientCoverage"] = False
        with patch.object(validator, "_load_json_strict", return_value=cases):
            loaded = validator.load_draft_paths(DRAFT / "paths.c01.v4.json", self.frozen.scenario, self.draft.scenario)
        # 类型合法不代表结果正确；由真实 aggregate 检查，而非另写一份评分实现。
        case = type(self)("test_early_submit_and_insufficient_coverage_boundary")
        result = unittest.TestResult()
        # 原测试用 subTest 捕获失败；独立结果对象才能准确验证真实消费断言，避免污染外层测试。
        with patch.object(case, "cases", loaded):
            case.run(result)
        self.assertEqual(result.testsRun, 1)
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(result.errors, [])
        self.assertIn("True != False", result.failures[0][1])

    def test_full_path_without_evidence_does_not_receive_a_score(self) -> None:
        completed = len(replay(self.draft))
        result = aggregate(self.draft.rubric, [], completed_turns=completed, max_completed_turns=self.draft.max_completed_turns)
        self.assertEqual(result.coverage.required_observed_criteria, 0)
        self.assertFalse(result.coverage.insufficient_coverage)
        self.assertEqual(result.quality, "insufficient")
        self.assertIsNone(result.overall_score)

    def test_published_c01_v4_bundle_matches_promoted_path_and_perspective(self) -> None:
        self.assertEqual(self.published.scenario["version"], 4)
        self.assertEqual(self.published.rubric["version"], 4)
        self.assertEqual(self.published.scenario["reviewStatus"], "approved")
        self.assertIn("audit", self.published.scenario)
        turns = replay(self.published)
        self.assertEqual(selected_keys(turns), self.cases["draftMain"])
        self.assertEqual(len(turns), 8)
        self.assertEqual(opportunities(self.published, turns), set(self.published.bound_criteria))
        public_questions = [self.published.scenario["opening"]["roleText"]]
        public_questions.extend(probe["text"] for phase in self.published.phases for probe in phase.probes)
        public_questions.extend(probe["text"] for probe in self.published.fallback_probes)
        for text in public_questions:
            with self.subTest(text=text):
                self.assertNotIn("我是这次试用交付的项目对接人", text)
                self.assertNotIn("您希望我们先保", text)
                self.assertNotIn("什么时候能给到您", text)
        for old, new in zip(self.frozen.dimensions, self.published.dimensions, strict=True):
            self.assertEqual(new["comparisonGroup"], "comm.explain-delay/v4")
            self.assertNotEqual(old["comparisonGroup"], new["comparisonGroup"])


if __name__ == "__main__":
    unittest.main()
