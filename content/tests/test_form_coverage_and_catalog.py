"""Form A / Form B 18-indicator coverage and 22-pack catalog unit tests."""

from __future__ import annotations

import copy
import io
import json
import shutil
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

CONTENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = CONTENT_ROOT.parent
sys.path.insert(0, str(CONTENT_ROOT / "tools"))
sys.path.insert(0, str(REPO_ROOT / "contracts" / "tools"))

import pack_digest as pd  # noqa: E402
import validate_content as validator  # noqa: E402


ALL_18_INDICATORS = frozenset(f"D{dim}.{idx}" for dim in range(1, 7) for idx in range(1, 4))


def _unbind_criterion(bundle: dict, criterion_code: str) -> None:
    scenario = bundle["parts"]["scenario"]
    rubric = bundle["parts"]["rubric"]
    scenario["criterionCandidates"] = [
        c for c in scenario.get("criterionCandidates") or [] if c != criterion_code
    ]
    for phase in scenario.get("phases") or []:
        for probe in phase.get("probes") or []:
            probe["expects"] = [c for c in probe.get("expects") or [] if c != criterion_code]
    for dim in rubric.get("dimensions") or []:
        dim["requiredMetrics"] = [c for c in dim.get("requiredMetrics") or [] if c != criterion_code]
        for behavior in dim.get("behaviors") or []:
            if behavior.get("code") == criterion_code:
                behavior["bound"] = False
                behavior["required"] = False


def _cleanup_temp_dir(tmp: tempfile.TemporaryDirectory[str]) -> None:
    path = Path(tmp.name)
    for attempt in range(5):
        try:
            tmp.cleanup()
            return
        except PermissionError:
            if not path.exists():
                return
            if attempt < 4:
                time.sleep(0.05 * (attempt + 1))
    shutil.rmtree(path, ignore_errors=True)


class FormCoverageAndCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = json.loads((CONTENT_ROOT / "catalog.json").read_text(encoding="utf-8"))
        cls.bundles = [validator.load_bundle(entry) for entry in cls.catalog["packs"]]
        cls.by_key = {b["entry"]["stableKey"]: b for b in cls.bundles}

    def setUp(self) -> None:
        validator.ERRORS.clear()
        validator.NOTES.clear()

    def tearDown(self) -> None:
        validator.ERRORS.clear()
        validator.NOTES.clear()

    def test_catalog_22_packs_and_role_versions(self) -> None:
        self.assertEqual(self.catalog["expectedTotalTasks"], 22)
        self.assertEqual(
            self.catalog["expectedRoleCounts"],
            {"interviewer": 9, "customer-liaison": 7, "project-manager": 6},
        )
        packs = self.catalog["packs"]
        self.assertEqual(len(packs), 22)
        self.assertEqual(packs[0]["stableKey"], "c01")
        expected_keys = (
            {f"i0{n}" for n in range(1, 10)}
            | {f"c0{n}" for n in range(1, 8)}
            | {f"p0{n}" for n in range(1, 7)}
        )
        self.assertEqual({p["stableKey"] for p in packs}, expected_keys)
        self.assertTrue(all(p.get("status") == "published" for p in packs))

        role_versions: set[tuple[str, int]] = set()
        for bundle in self.bundles:
            role = bundle["parts"]["role"]
            pair = (str(role["stableKey"]), int(role["version"]))
            self.assertNotIn(pair, role_versions, f"Duplicate (roleStableKey, roleVersion): {pair}")
            role_versions.add(pair)
        self.assertEqual(len(role_versions), 22)

    def test_live_form_a_and_form_b_coverage_pass(self) -> None:
        validator.check_form_coverage(self.catalog, self.bundles)
        self.assertEqual(validator.ERRORS, [])
        form_a = validator._reachable_bound_indicators(self.by_key["i01"]) | validator._reachable_bound_indicators(
            self.by_key["c01"]
        )
        form_b = validator._reachable_bound_indicators(self.by_key["i02"]) | validator._reachable_bound_indicators(
            self.by_key["p01"]
        )
        self.assertEqual(form_a, ALL_18_INDICATORS)
        self.assertEqual(form_b, ALL_18_INDICATORS)

    def test_form_a_missing_bound_indicator_fails(self) -> None:
        bundles = copy.deepcopy(self.bundles)
        by_key = {b["entry"]["stableKey"]: b for b in bundles}
        _unbind_criterion(by_key["i01"], "D3.2")
        _unbind_criterion(by_key["c01"], "D3.2")

        validator.check_form_coverage(self.catalog, bundles)
        self.assertTrue(
            any("Form A" in err and "D3.2" in err for err in validator.ERRORS),
            validator.ERRORS,
        )

    def test_form_b_missing_bound_indicator_fails(self) -> None:
        bundles = copy.deepcopy(self.bundles)
        by_key = {b["entry"]["stableKey"]: b for b in bundles}
        _unbind_criterion(by_key["i02"], "D5.3")
        _unbind_criterion(by_key["p01"], "D5.3")

        validator.check_form_coverage(self.catalog, bundles)
        self.assertTrue(
            any("Form B" in err and "D5.3" in err for err in validator.ERRORS),
            validator.ERRORS,
        )

    def test_form_a_bound_but_unreachable_indicator_fails(self) -> None:
        bundles = copy.deepcopy(self.bundles)
        by_key = {b["entry"]["stableKey"]: b for b in bundles}
        # D2.1 is bound only in i01 (unbound in c01); remove D2.1 from i01 probe.expects while keeping bound=True
        for phase in by_key["i01"]["parts"]["scenario"]["phases"]:
            for probe in phase["probes"]:
                probe["expects"] = [c for c in probe["expects"] if c != "D2.1"]

        validator.check_form_coverage(self.catalog, bundles)
        self.assertTrue(
            any("Form A" in err and "D2.1" in err for err in validator.ERRORS),
            validator.ERRORS,
        )

    def test_22_pack_catalog_missing_form_pack_fails(self) -> None:
        bundles_without_i01 = [b for b in self.bundles if b["entry"]["stableKey"] != "i01"]
        validator.check_form_coverage({"expectedTotalTasks": 22}, bundles_without_i01)
        self.assertTrue(
            any("Form A" in err and "i01" in err for err in validator.ERRORS),
            validator.ERRORS,
        )

    def test_synthetic_two_pack_catalog_skips_form_gate(self) -> None:
        c01 = copy.deepcopy(self.by_key["c01"])
        c01_b = copy.deepcopy(self.by_key["c01"])
        c01_b["entry"]["stableKey"] = "c01-b"
        c01_b["manifest"]["stableKey"] = "c01-b"
        validator.check_form_coverage({"expectedTotalTasks": 2}, [c01, c01_b])
        self.assertEqual(validator.ERRORS, [])
        self.assertEqual(validator.NOTES, [])

    def test_cli_returns_1_on_form_a_missing_indicator(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="career_sim_form_cov_")
        self.addCleanup(_cleanup_temp_dir, tmp)
        tmp_content = Path(tmp.name) / "content"
        shutil.copytree(
            CONTENT_ROOT,
            tmp_content,
            ignore=shutil.ignore_patterns(
                "__pycache__",
                "*.pyc",
                "_tmp_form_cov_*",
                ".test-targets-*",
                ".pytest_cache",
                "tests",
            ),
        )
        for key in ("i01", "c01"):
            manifest_path = next((tmp_content / key).glob("release.*.json"))
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            scen_path = tmp_content / key / manifest["parts"]["scenario"]
            rubric_path = tmp_content / key / manifest["parts"]["rubric"]
            scen = json.loads(scen_path.read_text(encoding="utf-8"))
            rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
            role = json.loads((tmp_content / key / manifest["parts"]["role"]).read_text(encoding="utf-8"))
            prompt = json.loads((tmp_content / key / manifest["parts"]["prompt"]).read_text(encoding="utf-8"))
            policy = json.loads((tmp_content / key / manifest["parts"]["scorerPolicy"]).read_text(encoding="utf-8"))

            scen["criterionCandidates"] = [c for c in scen["criterionCandidates"] if c != "D3.2"]
            for phase in scen["phases"]:
                for probe in phase["probes"]:
                    probe["expects"] = [c for c in probe["expects"] if c != "D3.2"]
            for dim in rubric["dimensions"]:
                dim["requiredMetrics"] = [c for c in dim["requiredMetrics"] if c != "D3.2"]
                for beh in dim["behaviors"]:
                    if beh["code"] == "D3.2":
                        beh["bound"] = False
                        beh["required"] = False

            scen_path.write_text(json.dumps(scen, ensure_ascii=False, indent=2), encoding="utf-8")
            rubric_path.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
            assembled = {k: v for k, v in manifest.items() if k != "parts"}
            assembled["content"] = {
                "role": role,
                "scenario": scen,
                "rubric": rubric,
                "prompt": prompt,
                "scorerPolicy": policy,
            }
            manifest["digest"] = pd.digest_of(assembled)
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        buf = io.StringIO()
        with patch.multiple(
            validator,
            ROOT=tmp_content,
            CATALOG_PATH=tmp_content / "catalog.json",
            NEGATIVE_PATH=tmp_content / "negative" / "cases.json",
        ), redirect_stdout(buf):
            rc = validator.main(["validate_content.py"])
        self.assertEqual(rc, 1)
        out = buf.getvalue()
        self.assertIn("Form A", out)
        self.assertIn("D3.2", out)


if __name__ == "__main__":
    unittest.main()
