"""纯标准库回归测试：research-receipt.v1 JCS 完整性校验、PII 扫描、ZIP 安全护栏与 CSV 导出。"""
from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

import receipt_importer


def _make_receipt(
    *,
    package_id: str = "pkg-001",
    pseudonym: str = "STU-001",
    arm: str = "intervention",
    timepoint: str = "T0",
    form_id: str | None = "form_a",
    controlled: bool = True,
    session_digest: str | None = None,
    task_code: str = "I01",
    scenario_key: str = "i01",
    role_key: str = "interviewer",
    overall_score: float | None = 75.0,
    quality: str = "complete",
    user_text: str = "我们先对齐接口限制与交付时间点。",
) -> dict:
    s_dig = session_digest or hashlib.sha256(f"{package_id}:{task_code}".encode("utf-8")).hexdigest()
    criteria = [
        {"code": "D1.1", "status": "observed", "level": 4, "weight": 1.0, "evidenceQuotes": [user_text]},
        {"code": "D1.2", "status": "observed", "level": 4, "weight": 1.0, "evidenceQuotes": [user_text]},
        {"code": "D2.1", "status": "observed", "level": 3, "weight": 1.0, "evidenceQuotes": [user_text]},
        {"code": "D3.1", "status": "observed", "level": 5, "weight": 1.0, "evidenceQuotes": [user_text]},
    ]
    if quality != "complete":
        criteria[1] = {"code": "D1.2", "status": "not_observed", "level": None, "weight": 1.0, "evidenceQuotes": []}
    payload = {
        "packageId": package_id,
        "studyPseudonym": pseudonym,
        "studyArm": arm,
        "timepoint": timepoint,
        "formId": form_id,
        "controlledMode": controlled,
        "sessions": [
            {
                "sessionDigest": s_dig,
                "scenarioStableKey": scenario_key,
                "taskCode": task_code,
                "releaseVersion": 1,
                "roleStableKey": role_key,
                "completedAt": "2026-11-27T10:00:00Z",
                "providerProfileId": "openai-compatible-v1",
                "quality": quality,
                "overallScore": overall_score,
                "dimensions": {
                    "D1": 75.0 if quality == "complete" else None,
                    "D2": 50.0,
                    "D3": 100.0,
                    "D4": 75.0,
                    "D5": 75.0,
                    "D6": 75.0,
                },
                "criteria": criteria,
                "auxiliaryAcoustic": {
                    "speechRateCharsPerMin": 210.5,
                    "pauseCount": 3,
                    "totalPauseSec": 1.8,
                    "meanPauseSec": 0.6,
                    "fillerWordCount": 2,
                    "fillerRate": 0.02,
                    "effectiveSpeechSec": 45.2,
                },
                "transcriptTurns": [
                    {"turnIndex": 1, "rolePrompt": "请先说明你的核心结论。", "userConfirmedText": user_text}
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


class ReceiptImporterTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(
            prefix=".receipt-test-", dir=Path(__file__).resolve().parent,
        )
        self.addCleanup(self.tmpdir.cleanup)
        self.root = Path(self.tmpdir.name)

    def test_jcs_canonicalization_matches_rfc8785_and_pack_digest_parity(self):
        sample = {
            "z": 1,
            "a": 75.0,
            "c": "中文\n\t\"\\",
            "d": [True, False, None, 0, -0.0, 1e-5],
            "e": "😀",
        }
        expected = '{"a":75,"c":"中文\\n\\t\\"\\\\","d":[true,false,null,0,0,0.00001],"e":"😀","z":1}'
        self.assertEqual(expected, receipt_importer.canonical_jcs(sample))

        # Verify direct parity with contracts/tools/pack_digest.py on shared subset (non-scientific floats)
        pack_digest_path = Path(__file__).resolve().parent.parent / "contracts" / "tools" / "pack_digest.py"
        if pack_digest_path.is_file():
            import importlib.util
            spec = importlib.util.spec_from_file_location("pack_digest_ref", pack_digest_path)
            mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
            assert spec and spec.loader
            spec.loader.exec_module(mod)
            shared_subset = {"a": 75, "b": 0.25, "c": "中文", "d": [True, False, None, 0, -0.0]}
            self.assertEqual(
                mod.digest_of({"content": shared_subset}).removeprefix("sha256:"),
                receipt_importer.compute_jcs_sha256(shared_subset),
            )

    def test_strict_json_rejects_nan_infinity_and_duplicate_keys(self):
        for raw in ('{"a": NaN}', '{"a": Infinity}', '{"a": -Infinity}', '{"a": 1, "a": 2}'):
            with self.assertRaises(receipt_importer.ReceiptVerificationError):
                receipt_importer.parse_strict_json(raw)

    def test_tamper_detection_rejects_1_byte_payload_or_digest_mutation(self):
        valid = _make_receipt()
        ok, errs = receipt_importer.verify_receipt(valid)
        self.assertTrue(ok, errs)

        tampered_score = copy.deepcopy(valid)
        tampered_score["payload"]["sessions"][0]["overallScore"] = 75.1
        ok, errs = receipt_importer.verify_receipt(tampered_score)
        self.assertFalse(ok)
        self.assertTrue(any("payloadDigest mismatch" in e for e in errs))

        tampered_text = copy.deepcopy(valid)
        tampered_text["payload"]["sessions"][0]["transcriptTurns"][0]["userConfirmedText"] += "。"
        with self.assertRaises(receipt_importer.ReceiptVerificationError):
            receipt_importer.verify_receipt_dict(tampered_text)

        tampered_digest = copy.deepcopy(valid)
        dig = tampered_digest["integrity"]["payloadDigest"]
        tampered_digest["integrity"]["payloadDigest"] = ("1" if dig[0] == "0" else "0") + dig[1:]
        with self.assertRaises(receipt_importer.ReceiptVerificationError):
            receipt_importer.verify_receipt_dict(tampered_digest)

    def test_pii_scanner_catches_leaks_without_false_positives_on_digests_or_uuids(self):
        # 64-hex SHA-256 with digits like 138... inside, UUID, and ISO date must NOT trigger phone false positives
        clean = _make_receipt(
            package_id="550e8400-e29b-41d4-a716-446655440000",
            session_digest="1381234567890abcdef1234567890abcdef1234567890abcdef1234567890abc",
            user_text="我们在2026-11-27完成接口联调，预算为123456元。",
        )
        self.assertEqual([], receipt_importer.scan_pii(clean))

        leak_cases = [
            ("email_text", lambda r: r["payload"]["sessions"][0]["transcriptTurns"][0].__setitem__("userConfirmedText", "联系 alice@stu.edu.cn")),
            ("mobile_text", lambda r: r["payload"]["sessions"][0]["transcriptTurns"][0].__setitem__("userConfirmedText", "电话 13812345678")),
            ("win_path", lambda r: r["payload"]["sessions"][0]["transcriptTurns"][0].__setitem__("userConfirmedText", r"见 C:\Users\张三\secret.wav")),
            ("posix_path", lambda r: r["payload"]["sessions"][0]["transcriptTurns"][0].__setitem__("userConfirmedText", "路径 /home/alice/a.wav")),
            ("audio_uri", lambda r: r["payload"]["sessions"][0]["transcriptTurns"][0].__setitem__("userConfirmedText", "data:audio/wav;base64,UklGR")),
            ("wav_header", lambda r: r["payload"]["sessions"][0]["transcriptTurns"][0].__setitem__("userConfirmedText", "RIFF1234WAVEfmt")),
            ("forbidden_key_snapshot", lambda r: r["payload"]["sessions"][0].__setitem__("snapshotId", "snap-1")),
            ("forbidden_key_raw_audio", lambda r: r["payload"].__setitem__("rawAudio", "abc")),
            ("dict_key_email", lambda r: r["payload"]["sessions"][0].__setitem__("alice@example.com", "val")),
            ("dict_key_mobile", lambda r: r["payload"]["sessions"][0].__setitem__("13812345678", "val")),
            ("dict_key_win_path", lambda r: r["payload"]["sessions"][0].__setitem__(r"C:\Users\Alice\a.wav", "val")),
            ("dict_key_posix_path", lambda r: r["payload"]["sessions"][0].__setitem__("/home/alice/a.wav", "val")),
            ("dict_key_file_uri", lambda r: r["payload"]["sessions"][0].__setitem__("file:///tmp/a.wav", "val")),
            ("dict_key_audio_uri", lambda r: r["payload"]["sessions"][0].__setitem__("data:audio/wav;base64,abc", "val")),
        ]
        for label, mutator in leak_cases:
            with self.subTest(label=label):
                rec = copy.deepcopy(clean)
                mutator(rec)
                rec["integrity"]["payloadDigest"] = receipt_importer.compute_jcs_sha256(rec["payload"])
                findings = receipt_importer.scan_pii(rec)
                self.assertTrue(findings, f"expected PII finding for {label}")
                for finding in findings:
                    self.assertNotIn("alice@example.com", finding)
                    self.assertNotIn("13812345678", finding)
                with self.assertRaises(receipt_importer.ReceiptVerificationError):
                    receipt_importer.verify_receipt_dict(rec)

        # Caller-supplied forbidden value (in value and in dict key)
        self.assertTrue(receipt_importer.scan_pii(clean, forbidden_values=["接口联调"]))
        key_forbidden = receipt_importer.scan_pii({"secret-needle": "ok"}, forbidden_values=["secret-needle"])
        self.assertTrue(key_forbidden)
        self.assertNotIn("secret-needle", key_forbidden[0])

    def test_partial_quality_preserves_null_never_coerced_to_zero_and_rejects_bad_levels(self):
        partial = _make_receipt(quality="partial", overall_score=None)
        imported_file = self.root / "partial.career-sim-receipt.json"
        imported_file.write_text(json.dumps(partial, ensure_ascii=False), encoding="utf-8")

        imported = receipt_importer.import_receipts(imported_file)
        out_dir = self.root / "csv_out"
        csvs = receipt_importer.export_tabular_csvs(imported, out_dir)
        with csvs["sessions_csv"].open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(1, len(rows))
        self.assertEqual("", rows[0]["overallScore"])
        self.assertEqual("", rows[0]["D1"])

        # Observed criterion level 0 or 6 must be rejected
        for bad_level in (0, 6, True, 3.5):
            bad = _make_receipt()
            bad["payload"]["sessions"][0]["criteria"][0]["level"] = bad_level
            bad["integrity"]["payloadDigest"] = receipt_importer.compute_jcs_sha256(bad["payload"])
            with self.assertRaises(receipt_importer.ReceiptVerificationError):
                receipt_importer.verify_receipt_dict(bad)

    def test_zip_split_multi_and_security_guards(self):
        r1 = _make_receipt(package_id="pkg-1", pseudonym="S1", arm="control", timepoint="T0", overall_score=60.0)
        r2 = _make_receipt(package_id="pkg-2", pseudonym="S1", arm="control", timepoint="T4", form_id="form_b", task_code="I02", scenario_key="i02", overall_score=65.0)

        # 1. Split manifest.json + payload.json zip
        split_zip = self.root / "split.zip"
        with zipfile.ZipFile(split_zip, "w") as zf:
            manifest = {k: v for k, v in r1.items() if k != "payload"}
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            zf.writestr("payload.json", json.dumps(r1["payload"], ensure_ascii=False))
        imp_split = receipt_importer.import_receipts(split_zip)
        self.assertEqual(1, len(imp_split.packages))

        # 2. Multi-receipt zip + paired export
        multi_zip = self.root / "multi.zip"
        with zipfile.ZipFile(multi_zip, "w") as zf:
            zf.writestr("r1.career-sim-receipt.json", json.dumps(r1, ensure_ascii=False))
            zf.writestr("nested/r2.career-sim-receipt.json", json.dumps(r2, ensure_ascii=False))
        self.assertFalse(receipt_importer.import_receipts(multi_zip).paired_rows)
        imp_multi = receipt_importer.import_receipts(multi_zip, demo=True)
        self.assertEqual(2, len(imp_multi.packages))
        self.assertEqual(1, len(imp_multi.paired_rows))
        self.assertEqual(0, imp_multi.paired_rows[0]["groupCode"])

        # 3. Duplicate packageId rejected
        dup_file = self.root / "dup.json"
        dup_file.write_text(json.dumps(r1, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(receipt_importer.ReceiptVerificationError):
            receipt_importer.import_receipts([multi_zip, dup_file])

        # 4. Path traversal, absolute path, symlink rejected
        for bad_name in ("../evil.json", "/etc/evil.json", "C:\\evil.json", "a\\..\\evil.json"):
            bad_zip = self.root / "bad_path.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr(bad_name, json.dumps(r1, ensure_ascii=False))
            with self.assertRaises(receipt_importer.ReceiptVerificationError):
                receipt_importer.import_receipts(bad_zip)

        sym_zip = self.root / "symlink.zip"
        with zipfile.ZipFile(sym_zip, "w") as zf:
            info = zipfile.ZipInfo("link.json")
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "target.json")
        with self.assertRaises(receipt_importer.ReceiptVerificationError):
            receipt_importer.import_receipts(sym_zip)

        # 5. Invalid UTF-8 in split manifest/payload zip raises ReceiptVerificationError (not UnicodeDecodeError)
        bad_utf8_zip = self.root / "bad_utf8_split.zip"
        with zipfile.ZipFile(bad_utf8_zip, "w") as zf:
            zf.writestr("manifest.json", b"\xff\xfe{}")
            zf.writestr("payload.json", b"{}")
        with self.assertRaises(receipt_importer.ReceiptVerificationError):
            receipt_importer.import_receipts(bad_utf8_zip)

        # 6. Multi-session Form A / Form B consolidation preserves acoustic separation
        form_a_payload = {
            "packageId": "pkg-multi-a",
            "studyPseudonym": "S2",
            "studyArm": "intervention",
            "timepoint": "T0",
            "formId": "form_a",
            "controlledMode": True,
            "sessions": [
                _make_receipt(package_id="pkg-a1", task_code="I01", scenario_key="i01", overall_score=60.0)["payload"]["sessions"][0],
                _make_receipt(package_id="pkg-a2", task_code="C01-v4", scenario_key="c01", role_key="customer-liaison", overall_score=70.0)["payload"]["sessions"][0],
            ],
        }
        form_a_env = {
            "schemaVersion": "research-receipt.v1",
            "exportedAt": "2026-11-27T12:00:00Z",
            "integrity": {"algorithm": "sha256-jcs", "payloadDigest": receipt_importer.compute_jcs_sha256(form_a_payload)},
            "payload": form_a_payload,
        }
        post_b = _make_receipt(package_id="pkg-multi-b", pseudonym="S2", arm="intervention", timepoint="T4", form_id="form_b", task_code="I02", scenario_key="i02", overall_score=80.0)
        fa_path = self.root / "fa.json"
        pb_path = self.root / "pb.json"
        fa_path.write_text(json.dumps(form_a_env, ensure_ascii=False), encoding="utf-8")
        pb_path.write_text(json.dumps(post_b, ensure_ascii=False), encoding="utf-8")
        imp_ab = receipt_importer.import_receipts([fa_path, pb_path], demo=True)
        self.assertEqual(1, len(imp_ab.paired_rows))
        self.assertEqual("form_a", imp_ab.paired_rows[0]["preFormId"])
        self.assertEqual("form_b", imp_ab.paired_rows[0]["postFormId"])
        self.assertAlmostEqual(65.0, imp_ab.paired_rows[0]["pre_overallScore"], places=9)
        self.assertAlmostEqual(80.0, imp_ab.paired_rows[0]["post_overallScore"], places=9)

    def test_cli_verify_import_and_sanitized_pii_error_isolated(self):
        r1 = _make_receipt(package_id="pkg-cli-1", pseudonym="P1", arm="control", timepoint="T0", overall_score=62.0)
        r2 = _make_receipt(package_id="pkg-cli-2", pseudonym="P1", arm="control", timepoint="T4", form_id="form_b", task_code="I02", scenario_key="i02", overall_score=66.0)
        in_dir = self.root / "cli_in"
        in_dir.mkdir()
        (in_dir / "r1.json").write_text(json.dumps(r1, ensure_ascii=False), encoding="utf-8")
        (in_dir / "r2.json").write_text(json.dumps(r2, ensure_ascii=False), encoding="utf-8")
        out_dir = self.root / "cli_out"

        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        script = str(Path(receipt_importer.__file__))

        ver = subprocess.run(
            [sys.executable, "-B", "-I", "-S", "-X", "utf8", script, "verify", "--input", str(in_dir)],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
        )
        self.assertEqual(0, ver.returncode, ver.stderr)
        self.assertIn("verified packages=2", ver.stdout)

        imp = subprocess.run(
            [sys.executable, "-B", "-I", "-S", "-X", "utf8", script, "import", "--input", str(in_dir), "--out-dir", str(out_dir)],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
        )
        self.assertEqual(0, imp.returncode, imp.stderr)
        self.assertIn("paired=0 mode=formal excluded=2", imp.stdout)
        self.assertTrue((out_dir / "sessions.csv").is_file())
        self.assertTrue((out_dir / "criteria.csv").is_file())
        self.assertTrue((out_dir / "paired_study.csv").is_file())

        # PII leak in CLI must exit 2 and NOT echo secret email or local path
        leaky = _make_receipt(user_text="请联系 secret-leak-alice@example.edu")
        leaky_path = self.root / "secret-leak-path.json"
        leaky_path.write_text(json.dumps(leaky, ensure_ascii=False), encoding="utf-8")
        bad = subprocess.run(
            [sys.executable, "-B", "-I", "-S", "-X", "utf8", script, "verify", "--input", str(leaky_path)],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
        )
        self.assertEqual(2, bad.returncode)
        self.assertEqual("", bad.stdout)
        self.assertIn("错误", bad.stderr)
        self.assertNotIn("secret-leak-alice@example.edu", bad.stderr)
        self.assertNotIn("secret-leak-path.json", bad.stderr)


if __name__ == "__main__":
    unittest.main()
