"""Exercise the per-reviewer material generator with disposable synthetic review batches."""
import csv
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import expert_review as er
import expert_forms as forms


def write_votes(batch, root):
    received = []
    for index in range(1, 4):
        target = root / f"synthetic-E{index:02}.csv"
        with (batch / f"E{index:02}.csv").open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        rows[1][-4:] = [str(index), "4", "修订", "不得带入材料的合成原始意见"]
        er._write_csv(target, rows[0], rows[1:])
        received.append(target)
    return received


class FormsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.first = self.base / "一轮"
        self.out = self.base / "分发"

    def test_blank_protocol_preview_only(self):
        er.prepare(self.first, experts=3)
        forms.generate(self.first, self.out)
        self.assertEqual(sorted(f.name for f in self.out.iterdir()), ["E01.html","E02.html","E03.html"])
        for file in self.out.iterdir():
            html=file.read_text("utf8")
            self.assertIn("演练专用",html)
            self.assertIn("C01.D1.1",html)
            self.assertEqual(html.count("<section id="),18)
            self.assertEqual(html.count("<article id="),204)
            self.assertNotIn("permissions.csv",html)
            for seat in ["E01","E02","E03"]:
                self.assertEqual(seat in html,seat==file.stem)
            self.assertNotIn('src="http',html)
        with self.assertRaises(FileExistsError):
            forms.generate(self.first,self.out)

    def test_cli_handles_damaged_blank_without_writing_forms(self):
        er.prepare(self.first, experts=3)
        (self.first / "E02.csv").write_text('"missing end', "utf8")
        with patch("sys.argv", ["expert_forms", "--kit", str(self.first), "--out", str(self.out)]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as problem:
                forms.main()
        self.assertEqual(problem.exception.code, 2)
        self.assertFalse(self.out.exists())

    def test_roundtrip_and_second_round(self):
        er.prepare(self.first, experts=3, protocol="演练判据 <题库> & 阅读")
        forms.generate(self.first,self.out)
        summary=self.base / "汇总"
        er.collect(self.first,summary,write_votes(self.first,self.base))
        changes=list(er._read_csv(summary / "changes.csv", er.CHANGE))
        for row in changes:
            row[-1]='保持，继续核对 <对照>'
        er._write_csv(self.base / "修订.csv",er.CHANGE,changes)
        second=self.base / "二轮"
        er.prepare(second,previous=summary/"summary.json", changes=self.base/"修订.csv")
        out2=self.base/"复审"
        with self.assertRaises(ValueError):
            forms.generate(second,out2)
        forms.generate(second,out2,summary/"summary.json")
        html=(out2/"E01.html").read_text("utf8")
        self.assertNotIn("不得带入材料的合成原始意见",html)
        self.assertNotIn("E02",html)
        self.assertIn("保持，继续核对 &lt;对照&gt;",html)
        self.assertIn("1 | 1 | 1 | 0",html)
        self.assertIn("演练判据 &lt;题库&gt; &amp; 阅读",html)
        self.assertNotIn("演练专用",html)
        other=self.base/"其他"
        er.prepare(other, experts=3, protocol="同一条目范围的另一次审阅")
        dest=self.base/"另一轮"
        er.collect(other,dest,write_votes(other,other))
        with self.assertRaises(ValueError):
            forms.generate(second,self.base/"混号",dest/"summary.json")

    def test_reject_partial_or_changed_input_before_materializing(self):
        er.prepare(self.first, experts=5)
        html=self.first/"review.html"
        form=self.first/"E05.csv"
        for path in (html,form,self.first/"kit.json"):
            original=path.read_bytes()
            path.write_bytes(original+b"wrong")
            with self.assertRaises(ValueError):
                forms.generate(self.first,self.out)
            self.assertFalse(self.out.exists())
            path.write_bytes(original)
        with patch.object(er,"_catalog",return_value=({}, {}, [])):
            with self.assertRaises(ValueError):
                forms.generate(self.first,self.out)
        self.assertFalse(self.out.exists())
        lines=list(er._read_csv(form,er.FORM))
        lines[4][-2]="保留"
        form.unlink()
        er._write_csv(form,er.FORM,lines)
        with self.assertRaises(ValueError):
            forms.generate(self.first,self.out)
        self.assertFalse(self.out.exists())


if __name__=="__main__":
    unittest.main()
