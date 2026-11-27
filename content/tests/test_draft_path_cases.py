"""合成路径夹具的标准库门禁；变异只在内存，不连接数据库或供应商。"""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import validate_content as validator  # noqa: E402


def _load_v3_base_bundle() -> dict:
    catalog = validator._load_json_strict(validator.CATALOG_PATH)
    entry = next(item for item in catalog["packs"] if item["stableKey"] == "c01")
    bundle = copy.deepcopy(validator.load_bundle(entry))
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


class DraftPathCaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bundle = _load_v3_base_bundle()
        directory = validator.ROOT / "drafts" / "c01-v4"
        loaded = validator.load_draft(directory / "draft.c01.v4.json", bundle)
        cls.frozen = bundle["parts"]["scenario"]
        cls.draft = loaded["parts"]["scenario"]
        cls.path = directory / "paths.c01.v4.json"
        cls.cases = validator._load_json_strict(cls.path)

    def assert_rejected(self, cases, message, *, frozen=None, draft=None):
        original = validator._load_json_strict

        def load(path):
            return cases if Path(path) == self.path else original(path)

        with patch.object(validator, "_load_json_strict", side_effect=load) as reader:
            with self.assertRaisesRegex(ValueError, message):
                validator.load_draft_paths(
                    self.path, self.frozen if frozen is None else frozen,
                    self.draft if draft is None else draft,
                )
        self.assertEqual([call.args[0] for call in reader.call_args_list], [self.path])

    def test_loads_valid_fixture_through_real_json_entry(self):
        with patch.object(validator, "_load_json_strict", wraps=validator._load_json_strict) as reader:
            loaded = validator.load_draft_paths(self.path, self.frozen, self.draft)
        self.assertEqual(loaded, self.cases)
        self.assertEqual([call.args[0] for call in reader.call_args_list], [self.path])
        self.assertEqual(validator.ERRORS, [])

    def test_rejects_missing_required_fields(self):
        for field in self.cases:
            with self.subTest(field=field):
                cases = copy.deepcopy(self.cases)
                del cases[field]
                self.assert_rejected(cases, "draft:paths")
        for field in self.cases["earlySubmit"][0]:
            with self.subTest(early_field=field):
                cases = copy.deepcopy(self.cases)
                del cases["earlySubmit"][0][field]
                self.assert_rejected(cases, "draft:paths/earlySubmit/0")

    def test_rejects_unknown_or_inherited_release_fields(self):
        for field in ("unknown", "releaseId", "publishedAt", "review", "digest"):
            with self.subTest(field=field):
                cases = copy.deepcopy(self.cases)
                cases[field] = "not-a-release"
                self.assert_rejected(cases, "draft:paths")
        cases = copy.deepcopy(self.cases)
        cases["earlySubmit"][0]["unknown"] = True
        self.assert_rejected(cases, "draft:paths/earlySubmit/0")

    def test_rejects_invalid_types_or_values(self):
        for field, values in (
            ("kind", (None, True, "published_research_cases")),
            ("notice", (None, "", " \t\n")),
            ("studentAnswer", ([], "", " \t\n")),
            ("earlySubmit", (None, {}, [], [None])),
        ):
            for value in values:
                with self.subTest(field=field, value=value):
                    cases = copy.deepcopy(self.cases)
                    cases[field] = value
                    self.assert_rejected(cases, "draft:paths")
        for field, values in (
            ("completedTurns", (True, False, "1", 1.5, 0, -1, 9, None)),
            ("insufficientCoverage", (0, 1, "true", None)),
        ):
            for value in values:
                with self.subTest(early_field=field, value=value):
                    cases = copy.deepcopy(self.cases)
                    cases["earlySubmit"][0][field] = value
                    self.assert_rejected(cases, "draft:paths/earlySubmit/0")

    def test_rejects_invalid_main_path_shapes(self):
        for field in ("frozenMain", "draftMain"):
            for value in (
                None, {}, [], ["opening"], ["probe.impact.scope", "opening"],
                ["opening", "opening"], ["opening", True], ["opening", ""],
                ["opening", "probe.impact.scope", "probe.impact.scope"],
                ["opening"] + [f"probe.synthetic.{index}" for index in range(8)],
            ):
                with self.subTest(field=field, value=value):
                    cases = copy.deepcopy(self.cases)
                    cases[field] = value
                    self.assert_rejected(cases, f"draft:paths/{field}")

    def test_rejects_unknown_other_scenario_and_fallback_references(self):
        for field in ("frozenMain", "draftMain"):
            for key in ("probe.missing", "fallback.impact.scope"):
                with self.subTest(field=field, key=key):
                    cases = copy.deepcopy(self.cases)
                    cases[field][1] = key
                    self.assert_rejected(cases, f"{field} 引用不属于对应脚本")
            # 两份真实脚本共用键；用内存改名模拟只属于另一脚本的新探针，防止合并键集合。
            other = copy.deepcopy(self.draft if field == "frozenMain" else self.frozen)
            probe = copy.deepcopy(other["phases"][0]["probes"][0])
            probe["probeKey"] = "probe.other.only"
            other["phases"][0]["probes"].append(probe)
            cases = copy.deepcopy(self.cases)
            cases[field][1] = "probe.other.only"
            with self.subTest(field=field, other_scenario=True):
                self.assert_rejected(
                    cases, f"{field} 引用不属于对应脚本",
                    **({"draft": other} if field == "frozenMain" else {"frozen": other}),
                )

    def test_rejects_main_length_and_turn_budget_drift(self):
        for field in ("frozenMain", "draftMain"):
            with self.subTest(field=field, defect="length"):
                cases = copy.deepcopy(self.cases)
                cases[field].pop()
                self.assert_rejected(cases, f"{field} 长度与对应脚本 expectedMainTurns 不一致")
            scenario = copy.deepcopy(self.frozen if field == "frozenMain" else self.draft)
            scenario["endRules"]["maxCompletedTurns"] = len(self.cases[field]) - 1
            with self.subTest(field=field, defect="turn_budget"):
                self.assert_rejected(
                    copy.deepcopy(self.cases), f"{field} 长度超过对应脚本轮次上限",
                    **({"frozen": scenario} if field == "frozenMain" else {"draft": scenario}),
                )

    def test_rejects_duplicate_or_unsorted_early_counts(self):
        cases = copy.deepcopy(self.cases)
        cases["earlySubmit"] = [cases["earlySubmit"][0]] * 3
        self.assert_rejected(cases, "draft:paths/earlySubmit")
        cases = copy.deepcopy(self.cases)
        duplicate = copy.deepcopy(cases["earlySubmit"][0])
        duplicate["insufficientCoverage"] = not duplicate["insufficientCoverage"]
        cases["earlySubmit"].append(duplicate)
        self.assert_rejected(cases, "earlySubmit.completedTurns 必须唯一且递增")
        cases = copy.deepcopy(self.cases)
        cases["earlySubmit"].reverse()
        self.assert_rejected(cases, "earlySubmit.completedTurns 必须唯一且递增")

    def test_rejects_early_counts_outside_submittable_prefix(self):
        cases = copy.deepcopy(self.cases)
        cases["earlySubmit"].append({"completedTurns": len(cases["draftMain"]), "insufficientCoverage": False})
        self.assert_rejected(cases, "earlySubmit.completedTurns 必须是可提交的主路径真前缀")
        draft = copy.deepcopy(self.draft)
        draft["endRules"]["minCompletedTurns"] = 2
        self.assert_rejected(
            copy.deepcopy(self.cases), "earlySubmit.completedTurns 必须是可提交的主路径真前缀", draft=draft,
        )

    def test_requires_each_early_submit_boundary(self):
        for index, case in enumerate(self.cases["earlySubmit"]):
            with self.subTest(completed=case["completedTurns"]):
                cases = copy.deepcopy(self.cases)
                del cases["earlySubmit"][index]
                self.assert_rejected(cases, "earlySubmit 缺少最低提交或半程覆盖阈值边界案例")
        # 上限变化时必须随之覆盖阈值，而不是把 1/3/4 写死在校验器中。
        draft = copy.deepcopy(self.draft)
        draft["endRules"]["maxCompletedTurns"] = 6
        draft["expectedMainTurns"] = 6
        cases = copy.deepcopy(self.cases)
        cases["draftMain"] = cases["draftMain"][:6]
        self.assert_rejected(
            cases, "earlySubmit 缺少最低提交或半程覆盖阈值边界案例", draft=draft,
        )
        cases["earlySubmit"].insert(1, {"completedTurns": 2, "insufficientCoverage": True})
        with patch.object(validator, "_load_json_strict", return_value=cases):
            self.assertEqual(validator.load_draft_paths(self.path, self.frozen, draft), cases)

    def test_accepts_additional_distinct_submittable_prefix(self):
        cases = copy.deepcopy(self.cases)
        cases["earlySubmit"].insert(1, {"completedTurns": 2, "insufficientCoverage": True})
        original = validator._load_json_strict
        with patch.object(
            validator, "_load_json_strict", side_effect=lambda path: cases if Path(path) == self.path else original(path),
        ):
            self.assertEqual(validator.load_draft_paths(self.path, self.frozen, self.draft), cases)

    def test_rejects_source_outside_drafts_before_reading(self):
        for path in (validator.ROOT / "catalog.json", validator.ROOT / "drafts" / ".." / "catalog.json"):
            with self.subTest(path=str(path)):
                with patch.object(validator, "_load_json_strict") as reader:
                    with self.assertRaisesRegex(ValueError, "draft:paths 来源必须位于 content/drafts 内"):
                        validator.load_draft_paths(path, self.frozen, self.draft)
                reader.assert_not_called()


if __name__ == "__main__":
    unittest.main()
