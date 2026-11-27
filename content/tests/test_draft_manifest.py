"""草稿来源清单的标准库回归；拒收前不读取部件，不连接数据库或供应商。"""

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


class DraftManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = _load_v3_base_bundle()
        cls.path = validator.ROOT / "drafts" / "c01-v4" / "draft.c01.v4.json"
        cls.metadata = validator._load_json_strict(cls.path)

    def assert_rejected_before_parts(self, metadata, message, *, bundle=None):
        original = validator._load_json_strict

        def load(path):
            if Path(path) == self.path:
                return metadata
            return original(path)

        with patch.object(validator, "_load_json_strict", side_effect=load) as reader:
            with self.assertRaisesRegex(ValueError, message):
                validator.load_draft(self.path, self.bundle if bundle is None else bundle)
        self.assertEqual([call.args[0] for call in reader.call_args_list], [self.path])

    def test_loads_valid_draft_with_relative_shared_sources(self):
        with patch.object(
            validator, "_load_json_strict", wraps=validator._load_json_strict,
        ) as reader:
            loaded = validator.load_draft(self.path, self.bundle)
        expected_paths = [self.path] + [
            (self.path.parent / filename).resolve()
            for filename in self.metadata["parts"].values()
        ]
        self.assertEqual([call.args[0] for call in reader.call_args_list], expected_paths)
        self.assertEqual(loaded["metadata"], self.metadata)
        self.assertEqual(set(loaded["parts"]), set(validator.PART_SCHEMAS))
        for kind in ("role", "prompt", "scorerPolicy"):
            self.assertEqual(loaded["parts"][kind], self.bundle["parts"][kind])
        self.assertEqual(loaded["parts"]["scenario"]["version"], 4)
        self.assertEqual(loaded["parts"]["rubric"]["version"], 4)

    def test_rejects_missing_required_fields(self):
        for parent, fields in (
            (None, tuple(self.metadata)),
            ("base", tuple(self.metadata["base"])),
            ("parts", tuple(validator.PART_SCHEMAS)),
        ):
            for field in fields:
                with self.subTest(parent=parent, field=field):
                    metadata = copy.deepcopy(self.metadata)
                    target = metadata if parent is None else metadata[parent]
                    del target[field]
                    self.assert_rejected_before_parts(metadata, "draft:manifest")

    def test_rejects_unknown_and_inherited_release_fields(self):
        for parent, field, value in (
            (None, "releaseId", self.bundle["manifest"]["releaseId"]),
            (None, "publishedAt", self.bundle["manifest"]["publishedAt"]),
            (None, "review", self.bundle["manifest"]["review"]),
            (None, "digest", self.bundle["manifest"]["digest"]),
            (None, "unknown", True),
            ("base", "unknown", True),
            ("parts", "unknown", "scenario.c01.v4.json"),
        ):
            with self.subTest(parent=parent, field=field):
                metadata = copy.deepcopy(self.metadata)
                target = metadata if parent is None else metadata[parent]
                target[field] = value
                self.assert_rejected_before_parts(metadata, "draft:manifest")

    def test_rejects_invalid_types_and_values(self):
        for field, value in (
            ("draftId", ""), ("draftId", "C01 v4"),
            ("status", "published"), ("authoredOn", "2026/11/26"),
            ("base", []), ("parts", []), ("notice", ""),
        ):
            with self.subTest(field=field, value=value):
                metadata = copy.deepcopy(self.metadata)
                metadata[field] = value
                self.assert_rejected_before_parts(metadata, "draft:manifest")
        for parent, field, values in (
            ("base", "scenarioVersion", (True, 0, "3")),
            ("base", "rubricVersion", (False, -1, "3")),
            ("parts", "scenario", (None, "", [])),
        ):
            for value in values:
                with self.subTest(parent=parent, field=field, value=value):
                    metadata = copy.deepcopy(self.metadata)
                    metadata[parent][field] = value
                    self.assert_rejected_before_parts(metadata, "draft:manifest")

    def test_rejects_each_drifted_base_identity_field(self):
        for field, value in (
            ("releaseId", "11111111-1111-4111-8111-111111111111"),
            ("digest", "sha256:" + "0" * 64),
            ("scenarioVersion", 999), ("rubricVersion", 999),
        ):
            with self.subTest(field=field):
                metadata = copy.deepcopy(self.metadata)
                metadata["base"][field] = value
                self.assert_rejected_before_parts(metadata, rf"base\.{field} 与来源发布清单不一致")

    def test_rejects_drifted_source_content_even_when_manifest_matches(self):
        bundle = copy.deepcopy(self.bundle)
        bundle["parts"]["role"]["name"] += "（仅内存变异）"
        self.assert_rejected_before_parts(
            copy.deepcopy(self.metadata), "base.digest 与来源部件实算摘要不一致", bundle=bundle,
        )

    def test_rejects_unsafe_paths_for_every_part_before_any_part_read(self):
        for kind in validator.PART_SCHEMAS:
            for filename in (
                "../../../README.md",
                str((validator.ROOT / "c01" / "release.c01.json").resolve()),
                "C:/outside/part.json", "C:part.json",
                "//server/share/part.json", "..\\..\\c01\\release.c01.json",
            ):
                with self.subTest(kind=kind, filename=filename):
                    metadata = copy.deepcopy(self.metadata)
                    metadata["parts"][kind] = filename
                    self.assert_rejected_before_parts(metadata, rf"parts\.{kind} ")

    def test_rejects_manifest_outside_drafts_before_reading_it(self):
        for path in (
            validator.ROOT / "c01" / "release.c01.json",
            validator.ROOT / "drafts" / ".." / "catalog.json",
        ):
            with self.subTest(path=str(path)):
                with patch.object(validator, "_load_json_strict") as reader:
                    with self.assertRaisesRegex(ValueError, "来源清单必须位于 content/drafts 内"):
                        validator.load_draft(path, self.bundle)
                reader.assert_not_called()


if __name__ == "__main__":
    unittest.main()
