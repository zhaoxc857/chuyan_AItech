"""纯标准库回归测试：双盲评分包生成（防泄露验证）、1–5 级量表回收校验与一致性矩阵对账。"""
from __future__ import annotations

import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import blind_packet
import receipt_importer


def _make_full_receipt(
    *,
    package_id: str,
    pseudonym: str,
    arm: str,
    timepoint: str,
    form_id: str,
    task_code: str,
    scenario_key: str,
    role_key: str,
    ai_overall: float,
    ai_dims: dict[str, float],
    active_codes: tuple[str, ...],
) -> dict:
    s_dig = hashlib.sha256(f"{package_id}:{task_code}".encode("utf-8")).hexdigest()
    criteria = [
        {
            "code": code,
            "status": "observed",
            "level": 4,
            "weight": 1.0,
            "evidenceQuotes": [f"AI_SECRET_QUOTE_{pseudonym}_{code}"],
        }
        for code in active_codes
    ]
    payload = {
        "packageId": package_id,
        "studyPseudonym": pseudonym,
        "studyArm": arm,
        "timepoint": timepoint,
        "formId": form_id,
        "controlledMode": True,
        "sessions": [
            {
                "sessionDigest": s_dig,
                "scenarioStableKey": scenario_key,
                "taskCode": task_code,
                "releaseVersion": 1,
                "roleStableKey": role_key,
                "completedAt": "2026-11-27T10:00:00Z",
                "providerProfileId": "SECRET_PROVIDER_PROFILE_ID",
                "quality": "complete",
                "overallScore": ai_overall,
                "dimensions": ai_dims,
                "criteria": criteria,
                "auxiliaryAcoustic": {
                    "speechRateCharsPerMin": 234.5,
                    "pauseCount": 4,
                    "fillerWordCount": 1,
                },
                "transcriptTurns": [
                    {
                        "turnIndex": 1,
                        "rolePrompt": "请先说明核心方案。",
                        "userConfirmedText": f"针对{task_code}的受试者确认作答文本。",
                    }
                ],
            }
        ],
    }
    return {
        "schemaVersion": "research-receipt.v1",
        "exportedAt": "2026-11-27T12:00:00Z",
        "integrity": {
            "algorithm": "sha256-jcs",
            "payloadDigest": receipt_importer.compute_jcs_sha256(payload),
        },
        "payload": payload,
    }


class BlindPacketTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(
            prefix=".blind-test-", dir=Path(__file__).resolve().parent,
        )
        self.addCleanup(self.tmpdir.cleanup)
        self.root = Path(self.tmpdir.name)

        self.codes_i01 = ("D1.1", "D1.2", "D2.1", "D3.1", "D4.1", "D5.1", "D6.1")
        self.codes_c01 = ("D1.3", "D2.2", "D2.3", "D3.2", "D3.3", "D4.2", "D4.3", "D5.2", "D5.3", "D6.2", "D6.3")
        dims_a = {"D1": 75.0, "D2": 75.0, "D3": 75.0, "D4": 75.0, "D5": 75.0, "D6": 75.0}
        dims_b = {"D1": 50.0, "D2": 50.0, "D3": 50.0, "D4": 50.0, "D5": 50.0, "D6": 50.0}

        self.receipts = [
            _make_full_receipt(
                package_id="PKG-SECRET-001",
                pseudonym="PSEUDO-SECRET-ALPHA",
                arm="intervention",
                timepoint="T0",
                form_id="form_a",
                task_code="I01",
                scenario_key="i01",
                role_key="interviewer",
                ai_overall=75.0,
                ai_dims=dims_a,
                active_codes=self.codes_i01,
            ),
            _make_full_receipt(
                package_id="PKG-SECRET-002",
                pseudonym="PSEUDO-SECRET-ALPHA",
                arm="intervention",
                timepoint="T4",
                form_id="form_b",
                task_code="C01-v4",
                scenario_key="c01",
                role_key="customer-liaison",
                ai_overall=50.0,
                ai_dims=dims_b,
                active_codes=self.codes_c01,
            ),
        ]
        r_dir = self.root / "receipts"
        r_dir.mkdir()
        for idx, rec in enumerate(self.receipts):
            (r_dir / f"r{idx}.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        self.imported = receipt_importer.import_receipts(r_dir)

    def test_generate_strips_all_identifying_ai_and_acoustic_fields(self):
        out_dir = self.root / "packet"
        key_map_path = self.root / "private" / "blind_key_map.json"
        paths = blind_packet.generate_blind_packets(
            self.imported, out_dir=out_dir, key_map_path=key_map_path, seed=42
        )
        packet_text = paths["blind_packet_json"].read_text(encoding="utf-8")
        md_text = paths["blind_packet_md"].read_text(encoding="utf-8")
        csv_text = paths["rater_sheet_template_csv"].read_text(encoding="utf-8")

        forbidden_secrets = (
            "PSEUDO-SECRET-ALPHA",
            "PKG-SECRET-001",
            "PKG-SECRET-002",
            "intervention",
            "form_a",
            "form_b",
            "T0",
            "T4",
            "SECRET_PROVIDER_PROFILE_ID",
            "AI_SECRET_QUOTE",
            "234.5",
            "speechRateCharsPerMin",
            "overallScore",
            "sessionDigest",
        )
        for text in (packet_text, md_text, csv_text):
            for secret in forbidden_secrets:
                self.assertNotIn(secret, text)

        packet = json.loads(packet_text)
        self.assertEqual("blind-packet.v1", packet["schemaVersion"])
        self.assertEqual({"min": 1, "max": 5, "anchors": [1, 3, 5]}, packet["scale"])
        self.assertEqual(2, len(packet["items"]))
        self.assertEqual(["BLIND-0001", "BLIND-0002"], [i["blindId"] for i in packet["items"]])

        # Template CSV marks inactive criteria as not_applicable
        with paths["rater_sheet_template_csv"].open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(2, len(rows))
        for row in rows:
            if row["taskCode"] == "I01":
                self.assertEqual("", row["D1.1"])
                self.assertEqual("not_applicable", row["D1.3"])
            else:
                self.assertEqual("not_applicable", row["D1.1"])
                self.assertEqual("", row["D1.3"])

    def test_collect_rater_sheets_1_to_5_scoring_and_reconciliation(self):
        out_dir = self.root / "packet"
        key_map_path = self.root / "private" / "key_map.json"
        paths = blind_packet.generate_blind_packets(
            self.imported, out_dir=out_dir, key_map_path=key_map_path, seed=7
        )
        with paths["rater_sheet_template_csv"].open(encoding="utf-8", newline="") as handle:
            template_rows = list(csv.DictReader(handle))
            fieldnames = list(template_rows[0].keys())

        # Rater 1 assigns level 5 (must be accepted and map to 100.0!)
        # Rater 2 assigns level 3 (maps to 50.0) -> pre-arbitration human mean = 75.0
        sheet1 = self.root / "rater1.csv"
        sheet2 = self.root / "rater2.csv"
        for sheet_path, rater_id, lvl_str in ((sheet1, "RATER_A", "5"), (sheet2, "RATER_B", "3")):
            with sheet_path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=fieldnames)
                writer.writeheader()
                for row in template_rows:
                    filled = dict(row)
                    filled["raterId"] = rater_id
                    for code in blind_packet.STANDARD_CRITERIA:
                        if filled[code] == "":
                            filled[code] = lvl_str
                    writer.writerow(filled)

        rec = blind_packet.collect_rater_sheets([sheet1, sheet2], key_map_path)
        self.assertEqual(["RATER_A", "RATER_B"], rec.raters)
        self.assertEqual(2, len(rec.reconciled_sessions))
        for item in rec.reconciled_sessions:
            self.assertAlmostEqual(75.0, item["humanOverallScore"], places=9)
            for dim in receipt_importer.STANDARD_DIMENSIONS:
                self.assertAlmostEqual(75.0, item["humanDimensions"][dim], places=9)

        self.assertEqual([[100.0, 50.0], [100.0, 50.0]], rec.inter_rater_overall_matrix)
        self.assertEqual(2, len(rec.ai_vs_human_overall_matrix))
        self.assertEqual(1, len(rec.paired_rows))
        self.assertEqual(1, rec.paired_rows[0]["groupCode"])
        self.assertAlmostEqual(75.0, rec.paired_rows[0]["pre_overallScore"], places=9)
        self.assertAlmostEqual(75.0, rec.paired_rows[0]["post_overallScore"], places=9)

    def test_collect_rejects_invalid_levels_single_rater_duplicates_and_unknown_blind_ids(self):
        out_dir = self.root / "packet"
        key_map_path = self.root / "private" / "key_map.json"
        paths = blind_packet.generate_blind_packets(
            self.imported, out_dir=out_dir, key_map_path=key_map_path, seed=1
        )
        with paths["rater_sheet_template_csv"].open(encoding="utf-8", newline="") as handle:
            template_rows = list(csv.DictReader(handle))
            fieldnames = list(template_rows[0].keys())

        def _write_sheet(path: Path, rater_id: str, level_val: str, *, blind_override: str | None = None, fill_na: str | None = None):
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=fieldnames)
                writer.writeheader()
                for idx, row in enumerate(template_rows):
                    filled = dict(row)
                    filled["raterId"] = rater_id
                    if blind_override and idx == 0:
                        filled["blindId"] = blind_override
                    for code in blind_packet.STANDARD_CRITERIA:
                        if filled[code] == "":
                            filled[code] = level_val
                        elif fill_na is not None and filled[code] == "not_applicable":
                            filled[code] = fill_na
                    writer.writerow(filled)

        good1 = self.root / "good1.csv"
        _write_sheet(good1, "R1", "4")

        # Single rater only -> rejected
        with self.assertRaises(blind_packet.BlindPacketError):
            blind_packet.collect_rater_sheets([good1], key_map_path)

        # Invalid levels (0, 6, 3.5, True, NaN) -> rejected
        for bad_lvl in ("0", "6", "3.5", "True", "NaN", "-1"):
            bad_sheet = self.root / "bad_lvl.csv"
            _write_sheet(bad_sheet, "R2", bad_lvl)
            with self.assertRaises(blind_packet.BlindPacketError):
                blind_packet.collect_rater_sheets([good1, bad_sheet], key_map_path)

        # Unknown blindId -> rejected
        bad_id = self.root / "bad_id.csv"
        _write_sheet(bad_id, "R2", "4", blind_override="BLIND-9999")
        with self.assertRaises(blind_packet.BlindPacketError):
            blind_packet.collect_rater_sheets([good1, bad_id], key_map_path)

        # Rating an inapplicable cell -> rejected
        bad_na = self.root / "bad_na.csv"
        _write_sheet(bad_na, "R2", "4", fill_na="3")
        with self.assertRaises(blind_packet.BlindPacketError):
            blind_packet.collect_rater_sheets([good1, bad_na], key_map_path)

        # Duplicate (raterId, blindId) -> rejected
        dup_sheet = self.root / "dup.csv"
        _write_sheet(dup_sheet, "R1", "4")
        with self.assertRaises(blind_packet.BlindPacketError):
            blind_packet.collect_rater_sheets([good1, dup_sheet], key_map_path)

        # not_observed is preserved as None (never coerced to 0), or rejected when allow_not_observed=False
        obs_none = self.root / "obs_none.csv"
        _write_sheet(obs_none, "R2", "not_observed")
        rec_none = blind_packet.collect_rater_sheets([good1, obs_none], key_map_path, allow_not_observed=True)
        for sess in rec_none.reconciled_sessions:
            self.assertIsNone(sess["humanOverallScore"])
        with self.assertRaises(blind_packet.BlindPacketError):
            blind_packet.collect_rater_sheets([good1, obs_none], key_map_path, allow_not_observed=False)

        # 3 raters reconciliation works cleanly
        good3 = self.root / "good3.csv"
        _write_sheet(good3, "R3", "5")
        good2 = self.root / "good2.csv"
        _write_sheet(good2, "R2", "3")
        rec3 = blind_packet.collect_rater_sheets([good1, good2, good3], key_map_path)
        self.assertEqual(["R1", "R2", "R3"], rec3.raters)
        self.assertAlmostEqual(75.0, rec3.reconciled_sessions[0]["humanOverallScore"], places=9)

    def test_cli_generate_and_collect_isolated(self):
        r_dir = self.root / "receipts"
        out_dir = self.root / "cli_pkt"
        key_map_path = self.root / "cli_key_map.json"
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        script = str(Path(blind_packet.__file__))

        gen = subprocess.run(
            [sys.executable, "-B", "-I", "-S", "-X", "utf8", script,
             "generate", "--input", str(r_dir), "--out-dir", str(out_dir), "--key-map", str(key_map_path), "--seed", "11"],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
        )
        self.assertEqual(0, gen.returncode, gen.stderr)
        self.assertIn("generated blind_items=2", gen.stdout)

        with (out_dir / "rater_sheet_template.csv").open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
            fieldnames = list(rows[0].keys())
        s1 = self.root / "cli_r1.csv"
        s2 = self.root / "cli_r2.csv"
        for sp, rid, val in ((s1, "RA", "4"), (s2, "RB", "5")):
            with sp.open("w", encoding="utf-8", newline="") as handle:
                w = csv.DictWriter(handle, fieldnames=fieldnames)
                w.writeheader()
                for row in rows:
                    f = dict(row)
                    f["raterId"] = rid
                    for c in blind_packet.STANDARD_CRITERIA:
                        if f[c] == "":
                            f[c] = val
                    w.writerow(f)

        reconciled_out = self.root / "reconciled.json"
        col = subprocess.run(
            [sys.executable, "-B", "-I", "-S", "-X", "utf8", script,
             "collect", "--key-map", str(key_map_path), "--raters", str(s1), str(s2), "--out", str(reconciled_out)],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
        )
        self.assertEqual(0, col.returncode, col.stderr)
        self.assertIn("collected raters=2 items=2 paired=1", col.stdout)
        self.assertTrue(reconciled_out.is_file())


if __name__ == "__main__":
    unittest.main()
