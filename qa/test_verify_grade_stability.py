"""离线验证报告中的分母、复评触发条件与弃评分支。"""
import copy
import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


def archived():
    levels = dict.fromkeys("D1.1 D1.2 D2.2 D3.1 D3.2 D4.2 D4.3 D5.1 D6.1 D6.2 D6.3".split())
    return {
        "version": "0.5.4", "model": "qwen3.5:4b", "mode": "direct",
        "scenario": "C01", "requestHash": "f" * 64, "temperature": 0.2,
        "synthetic": True, "localOnly": True, "sameWireRequest": True,
        "singleSamples": [
            dict(sample=n, observed=1, rejected=0, findingAvailable=1, copiedFindings=0,
                 levels={**levels, "D3.1": level})
            for n, level in enumerate([1, 1, 1, 1, 5, 5], start=1)
        ],
    }


class GradeStabilityReplay(unittest.TestCase):
    def run_record(self, record, expected_exit=0):
        if __package__:
            from . import verify_grade_stability as replay
        else:
            import verify_grade_stability as replay
        raw = record if isinstance(record, bytes) else json.dumps(record).encode()
        output = io.StringIO()
        with patch.object(Path, "read_bytes", return_value=raw), redirect_stdout(output), \
                patch("socket.socket.connect", side_effect=AssertionError("offline replay only")):
            status = replay.main(["--input", "private-name.json"])
        self.assertNotIn("private-", output.getvalue())
        self.assertEqual(status, expected_exit, output.getvalue()[:200])
        return json.loads(output.getvalue())

    def test_extra_review_triggered_elsewhere_can_change_an_initially_agreeing_pair(self):
        command = [sys.executable, "-B", "-X", "utf8", str(Path(__file__).with_name("verify_grade_stability.py"))]
        result = subprocess.run(command, capture_output=True, encoding="utf8")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["source"], "synthetic_stress")
        self.assertEqual(data["modelCalls"], 0)
        self.assertFalse(data["expertValidated"] or data["quotesVerified"])
        old, new = data["legacy"]["onDemand"], data["guarded"]["onDemand"]
        self.assertEqual((old["orders"], new["orders"]), (120, 120))
        # D3.1 的 4 个低等级与 2 个高等级产生 64 组首两次极端冲突。
        # 其余 56 组中 8 组为高高，D2.2 分歧使这些组也看到第三次的低等级。
        self.assertEqual((old["withThird"], new["withThird"]), (72, 40))
        self.assertEqual(old["criteria"]["D3.1"]["extremeScored"], 72)
        self.assertEqual(old["criteria"]["D3.1"]["levels"], {"1": 96, "5": 24})
        self.assertEqual(old["dimensions"]["D3"], {"scored": 120, "min": 0, "max": 100})
        focus = new["criteria"]["D3.1"]
        self.assertEqual((focus["extremeSeen"], focus["extremeScored"], focus["disagreements"]), (72, 0, 72))
        self.assertEqual((focus["extremeAbstained"], focus["extremeOnlyIfThirdUsed"]), (72, 24))
        self.assertEqual(focus["levels"], {"1": 48})
        self.assertEqual(new["overall"]["scored"], 48)
        self.assertEqual(new["dimensions"]["D3"], {"scored": 48, "min": 0, "max": 0})
        all_three = data["guarded"]["allThree"]
        self.assertEqual(all_three["withThird"], 120)
        self.assertEqual(all_three["criteria"]["D3.1"]["extremeSeen"], 96)
        self.assertEqual(all_three["criteria"]["D3.1"]["extremeOnlyIfThirdUsed"], 0)
        self.assertEqual(all_three["criteria"]["D3.1"]["disagreements"], 96)
        self.assertEqual(all_three["overall"]["scored"], 24)
        self.assertEqual(data["legacy"]["allThree"]["criteria"]["D3.1"]["extremeScored"], 96)

    def test_unrequested_third_is_not_observed_and_missing_is_not_agreement(self):
        data = self.run_record(archived())
        self.assertEqual(data["source"], "synthetic_repetition")
        self.assertEqual(data["pairwise"]["bothMissing"], 150)
        self.assertEqual(data["pairwise"]["bothObserved"], 15)
        self.assertEqual(data["pairwise"]["observedEqual"], 7)
        self.assertEqual(data["pairwise"]["extremes"], 8)
        result = data["guarded"]["onDemand"]
        self.assertEqual(result["withThird"], 0)
        self.assertEqual(result["criteria"]["D3.1"]["levels"], {"1": 48, "5": 8})
        self.assertEqual(result["criteria"]["D3.1"]["extremeSeen"], 64)
        self.assertEqual(result["criteria"]["D3.1"]["extremeOnlyIfThirdUsed"], 32)
        self.assertEqual(result["criteria"]["D3.1"]["disagreements"], 64)
        self.assertEqual(result["dimensions"]["D3"], {"scored": 56, "min": 0, "max": 100})
        self.assertEqual(result["overall"], {"scored": 0, "min": None, "max": None})
        self.assertEqual(result["criteria"]["D3.2"]["disagreements"], 0)
        self.assertEqual(result["criteria"]["D3.2"]["withoutEvidence"], 120)

    def test_intermediate_disagreements_are_not_extreme_and_can_receive_review(self):
        record = archived()
        for row in record["singleSamples"]:
            row["levels"]["D3.1"] = 2 if row["sample"] < 5 else 4
        data = self.run_record(record)
        self.assertFalse(data["guardExercised"])
        self.assertEqual(data["legacy"], data["guarded"])
        result = data["guarded"]["onDemand"]
        self.assertEqual(result["withThird"], 64)
        self.assertEqual(result["criteria"]["D3.1"]["levels"], {"2": 96, "4": 24})

    def test_other_disagreements_do_not_count_as_abstaining_on_an_extreme(self):
        record = archived()
        for n, row in enumerate(record["singleSamples"]):
            row["levels"]["D3.1"] = (1, 1, 3, 3, 5, None)[n]
        record["singleSamples"][-1].update(observed=0, findingAvailable=0)
        data = self.run_record(record)
        focus = data["guarded"]["allThree"]["criteria"]["D3.1"]
        # 42 组两端共现，另 24 组仅有 1/3 或 3/5 的分歧且主采样可见。
        self.assertEqual((focus["extremeAbstained"], focus["disagreements"]), (42, 66))
        old = data["legacy"]["allThree"]["criteria"]["D3.1"]
        self.assertEqual((old["extremeAbstained"], old["extremeScored"]), (32, 6))

    def test_mixed_availability_is_separate_from_both_observed(self):
        record = archived()
        row = record["singleSamples"][0]
        row["levels"]["D3.1"] = None
        row.update(observed=0, findingAvailable=0)
        pairs = self.run_record(record)["pairwise"]
        self.assertEqual((pairs["bothObserved"], pairs["availabilityChanged"]), (10, 5))
        self.assertEqual((pairs["bothMissing"], pairs["observedEqual"]), (150, 4))

    def test_invalid_or_non_synthetic_records_cannot_enter_the_replay_or_leak(self):
        record = archived()
        for key, value in [
            ("synthetic", 1), ("localOnly", False), ("sameWireRequest", False),
            ("scenario", "C02"), ("mode", "frozen"), ("model", "private-model"),
            ("version", "private-name"), ("requestHash", "short"),
            ("temperature", False), ("transcript", "private-student"),
            ("singleSamples", record["singleSamples"][:5]),
        ]:
            with self.subTest(field=key):
                self.run_record({**record, key: value}, 1)
        for key, value in [
            ("sample", 2), ("sample", True), ("observed", 3), ("observed", True),
            ("rejected", 1), ("rejected", False), ("findingAvailable", 2), ("copiedFindings", -1),
            ("levels", {}), ("note", "private-note"),
        ]:
            invalid = copy.deepcopy(record)
            invalid["singleSamples"][0][key] = value
            with self.subTest(row=key):
                self.run_record(invalid, 1)
        for level in (False, 1.0, 0, 6, "5", None):
            invalid = copy.deepcopy(record)
            invalid["singleSamples"][0]["levels"]["D3.1"] = level
            with self.subTest(level=level):
                self.run_record(invalid, 1)
        duplicate = json.dumps(record).replace('"synthetic": true', '"synthetic": false, "synthetic": true')
        for raw in (duplicate.encode(), b'{"private-text":', b'null', b'[]'):
            self.run_record(raw, 1)


if __name__ == "__main__":
    unittest.main()
