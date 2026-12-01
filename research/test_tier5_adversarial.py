"""Tier 5 白盒对抗性回归测试（research 工具链：JCS RFC 8785、盲评必需指标、统计边界与 Zip 安全）。"""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

import blind_packet
import metrics
import receipt_importer


class Tier5AdversarialResearchTests(unittest.TestCase):
    def test_jcs_neg_zero_and_integer_float_rfc8785_parity(self) -> None:
        self.assertEqual("0", receipt_importer.canonical_jcs(-0.0))
        self.assertEqual("0", receipt_importer.canonical_jcs(0.0))
        self.assertEqual("75", receipt_importer.canonical_jcs(75.0))
        self.assertEqual("0.00001", receipt_importer.canonical_jcs(1e-5))
        self.assertEqual("100000000000000000000", receipt_importer.canonical_jcs(1e20))

        payload = {"negZero": -0.0, "score": 75.0, "tiny": 1e-5, "big": 1e20}
        actual = receipt_importer.canonical_jcs(payload)
        self.assertEqual('{"big":100000000000000000000,"negZero":0,"score":75,"tiny":0.00001}', actual)

        node_bin = shutil.which("node")
        if node_bin:
            js_out = subprocess.check_output(
                [node_bin, "-e", "console.log(JSON.stringify({big:1e20,negZero:-0,score:75.0,tiny:1e-5}))"],
                text=True,
                encoding="utf-8",
                timeout=10,
            ).strip()
            self.assertEqual(actual, js_out)

    def test_blind_packet_required_not_observed_yields_null_dimension_and_overall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s_dig = hashlib.sha256(b"tier5-blind-required").hexdigest()
            payload = {
                "packageId": "11111111-1111-4111-8111-111111111111",
                "studyPseudonym": "P-TIER5-BLIND",
                "studyArm": "intervention",
                "timepoint": "T0",
                "formId": "form_a",
                "controlledMode": True,
                "sessions": [
                    {
                        "sessionDigest": s_dig,
                        "scenarioStableKey": "c01",
                        "taskCode": "C01-v4",
                        "releaseVersion": 4,
                        "roleStableKey": "customer-liaison",
                        "completedAt": "2026-12-01T08:00:00Z",
                        "providerProfileId": "mock-poc-01",
                        "quality": "complete",
                        "overallScore": 75.0,
                        "dimensions": {"D1": 75.0, "D2": 75.0},
                        "criteria": [
                            {"code": "D1.1", "status": "observed", "level": 4, "weight": 1.0, "required": True, "evidenceQuotes": ["q1"]},
                            {"code": "D1.2", "status": "observed", "level": 4, "weight": 1.0, "required": True, "evidenceQuotes": ["q2"]},
                            {"code": "D1.3", "status": "observed", "level": 4, "weight": 1.0, "required": False, "evidenceQuotes": ["q3"]},
                            {"code": "D2.1", "status": "observed", "level": 4, "weight": 1.0, "required": True, "evidenceQuotes": ["q4"]},
                            {"code": "D2.2", "status": "observed", "level": 4, "weight": 1.0, "required": False, "evidenceQuotes": ["q5"]},
                        ],
                        "transcriptTurns": [{"turnIndex": 1, "rolePrompt": "请说明情况", "userConfirmedText": "周五前交付"}],
                    }
                ],
            }
            receipt = {
                "schemaVersion": "research-receipt.v1",
                "exportedAt": "2026-12-01T08:01:00Z",
                "integrity": {"algorithm": "sha256-jcs", "payloadDigest": receipt_importer.compute_jcs_sha256(payload)},
                "payload": payload,
            }
            receipt_path = root / "receipt.career-sim-receipt.json"
            receipt_path.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
            imported = receipt_importer.import_receipts([receipt_path])
            out_dir = root / "pkt"
            key_map_path = root / "key_map.json"
            paths = blind_packet.generate_blind_packets(imported, out_dir=out_dir, key_map_path=key_map_path, seed=1)

            with paths["rater_sheet_template_csv"].open(encoding="utf-8", newline="") as handle:
                template_rows = list(csv.DictReader(handle))
                fieldnames = list(template_rows[0].keys())

            # 情况 A：必需指标 D1.2 为 not_observed，非必需指标 D2.2 为 not_observed -> D1=None, D2=75.0, overall=None
            s1 = root / "r1.csv"
            s2 = root / "r2.csv"
            for sp, rid in ((s1, "RA"), (s2, "RB")):
                with sp.open("w", encoding="utf-8", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=fieldnames)
                    writer.writeheader()
                    for row in template_rows:
                        filled = dict(row)
                        filled["raterId"] = rid
                        filled["D1.1"] = "4"
                        filled["D1.2"] = "not_observed"
                        filled["D1.3"] = "4"
                        filled["D2.1"] = "4"
                        filled["D2.2"] = "not_observed"
                        writer.writerow(filled)

            reconciled = blind_packet.collect_rater_sheets([s1, s2], key_map_path, allow_not_observed=True)
            item = reconciled.reconciled_sessions[0]
            self.assertIsNone(item["humanDimensions"]["D1"])
            self.assertAlmostEqual(75.0, item["humanDimensions"]["D2"], places=9)
            self.assertIsNone(item["humanOverallScore"])

    def test_metrics_boundary_zero_and_negative_icc_ci_and_holm_edges(self) -> None:
        # rho == 0.0 (ms_rows == ms_error == 4/3 > 0)
        zero_rho = metrics.icc_a1_ci([[0.0, 2.0], [2.0, 0.0], [2.0, 2.0], [0.0, 0.0]])
        self.assertAlmostEqual(0.0, zero_rho["icc_a1"], places=12)
        self.assertTrue(zero_rho["ci_low"] < 0.0 < zero_rho["ci_high"])

        # negative rho with ms_rows > 0
        neg_rho = metrics.icc_a1_ci([[1.0, 4.0], [4.0, 1.0], [2.0, 4.0]])
        self.assertLess(neg_rho["icc_a1"], 0.0)
        self.assertLess(neg_rho["ci_low"], neg_rho["ci_high"])

        # ms_error == 0 with ms_cols > 0 and n=2, k=2
        zero_err = metrics.icc_a1_ci([[1.0, 3.0], [2.0, 4.0]])
        self.assertGreater(zero_err["icc_a1"], 0.0)
        self.assertLess(zero_err["icc_a1"], 1.0)
        self.assertEqual(2.0, zero_err["n"])
        self.assertEqual(2.0, zero_err["k"])

        # Holm-Bonferroni boundary p-values
        holm = metrics.holm_bonferroni([0.0, 0.05, 1.0], alpha=0.05)
        self.assertEqual([0.0, 0.1, 1.0], holm["adjusted_p_values"])
        self.assertEqual([True, False, False], holm["rejected"])

    def test_zip_slip_symlink_and_bomb_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Zip-Slip (../, drive letter, NUL byte)
            for bad_name in ("../evil.json", "C:\\evil.json", "ok\x00evil.json"):
                zp = root / "slip.zip"
                with zipfile.ZipFile(zp, "w") as zf:
                    zf.writestr(bad_name, "{}")
                with self.assertRaises(receipt_importer.ReceiptVerificationError):
                    receipt_importer.import_receipts(zp)

            # 2. Symlink entry (0o120000 << 16)
            sym_zip = root / "symlink.zip"
            with zipfile.ZipFile(sym_zip, "w") as zf:
                info = zipfile.ZipInfo("link.json")
                info.external_attr = (0o120777 << 16)
                zf.writestr(info, "{}")
            with self.assertRaises(receipt_importer.ReceiptVerificationError):
                receipt_importer.import_receipts(sym_zip)

            # 3. Encrypted flag bit (flag_bits |= 0x1)
            enc_zip = root / "encrypted.zip"
            with zipfile.ZipFile(enc_zip, "w") as zf:
                zf.writestr("a.json", "{}")
            raw_zip = bytearray(enc_zip.read_bytes())
            # Local header general purpose bit flag (offset 6) & central dir (find PK\x01\x02)
            raw_zip[6] |= 0x01
            cd_idx = raw_zip.index(b"PK\x01\x02")
            raw_zip[cd_idx + 8] |= 0x01
            enc_zip.write_bytes(bytes(raw_zip))
            with self.assertRaises(receipt_importer.ReceiptVerificationError):
                receipt_importer.import_receipts(enc_zip)

            # 4. Bomb entry exceeding _MAX_ZIP_ENTRY_BYTES via declared uncompressed size
            bomb_zip = root / "bomb.zip"
            with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("big.json", "{}")
            raw_bomb = bytearray(bomb_zip.read_bytes())
            cd_idx = raw_bomb.index(b"PK\x01\x02")
            oversized = (receipt_importer._MAX_ZIP_ENTRY_BYTES + 1).to_bytes(4, "little")
            # Central directory uncompressed size is at offset +24..+28
            raw_bomb[cd_idx + 24 : cd_idx + 28] = oversized
            bomb_zip.write_bytes(bytes(raw_bomb))
            with self.assertRaises(receipt_importer.ReceiptVerificationError):
                receipt_importer.import_receipts(bomb_zip)


if __name__ == "__main__":
    unittest.main()
