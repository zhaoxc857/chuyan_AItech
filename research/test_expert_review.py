"""双轮内容校准的临时合成回收测试，不生成真实评审记录。"""
from __future__ import annotations

import csv
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import expert_review as er


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.reader(stream))


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        csv.writer(stream).writerows(rows)


class ReviewTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.kit = self.root / "r1"
        self.results = self.root / "results"
        er.prepare(self.kit, experts=4)

    def synthesize(self, kit=None):
        # 整份数据只驻留在本测试自己的临时目录，模拟第四个编号未回收。
        result = []
        for n, vote in enumerate(["保留", "修订", "保留"], 1):
            path = (kit or self.kit) / f"E{n:02}.csv"
            rows = read_csv(path)
            rows[1][-4:] = [str(n), "4" if n != 3 else "", vote, "合成说明，不可发放"]
            rows[2][-4:] = ["3", "4", "暂缓", "=1+1"]
            dest = self.root / f"{path.parent.name}-reply{n}.csv"
            write_csv(dest, rows)
            result.append(dest)
        return result

    def test_release_only_current_c01_and_empty_forms(self):
        self.assertEqual(len(list(self.kit.glob("E*.csv"))), 4)
        self.assertTrue((self.kit / "E01.csv").read_bytes().startswith(b"\xef\xbb\xbf"))
        rows = read_csv(self.kit / "E01.csv")
        self.assertEqual(len(rows), 271)
        self.assertEqual(sum(row[3].endswith(".TASK") for row in rows[1:]), 22)
        items = {row[3] for row in rows[1:]}
        self.assertTrue({"I07.D6.2", "I08.D6.2", "I09.D5.1", "C07.D5.2"} <= items)
        self.assertEqual(rows[1][3:5], ["C01.TASK", "题v4/量规v4"])
        self.assertTrue(all(row[-4:] == [""] * 4 for row in rows[1:]))
        html = (self.kit / "review.html").read_text(encoding="utf-8")
        self.assertIn("向客户解释项目延期", html)
        self.assertIn("首轮与追问分别依据各自作答原话判断", html)
        self.assertIn("结论与关键限制先行", html)
        self.assertIn("这次延期具体影响我的哪些验收或上线安排", html)
        self.assertNotIn("hiddenReferences", html)
        self.assertNotIn("合成说明", html)
        self.assertIn("未登记", html)
        self.assertFalse((self.kit / "summary.csv").exists())

    def test_counts_missing_and_disagreement_no_default_consensus(self):
        er.collect(self.kit, self.results, self.synthesize())
        with (self.results / "summary.csv").open(encoding="utf-8-sig", newline="") as stream:
            first, second, third, *_ = csv.DictReader(stream)
        self.assertEqual(first["相关性均值"], "2.00")
        self.assertEqual(first["相关性极差"], "2")
        self.assertEqual(first["相关性缺失"], "1")
        self.assertEqual(first["可观察性缺失"], "2")
        self.assertEqual(first["保留"], "2")
        self.assertIn("表决", first["分歧"])
        self.assertEqual(second["暂缓"], "3")
        self.assertIn("未登记", second["判定"])
        self.assertEqual(third["整项缺失"], "4")
        self.assertEqual(third["相关性均值"], "")
        self.assertEqual(third["相关性极差"], "")
        self.assertIn("'=1+1", (self.results / "comments.csv").read_text(encoding="utf-8-sig"))

    def test_two_rounds_prior_aggregates_but_no_raw_comments_or_votes(self):
        er.collect(self.kit, self.results, self.synthesize())
        changes = self.results / "changes.csv"
        previous = self.results / "summary.json"
        second = self.root / "r2"
        with self.assertRaises(ValueError):
            er.prepare(second, previous=previous, changes=changes)
        revisions = read_csv(changes)
        for row in revisions[1:]:
            row[-1] = "维持题文，说明 <复核>"
        write_csv(changes, revisions)
        er.prepare(second, previous=previous, changes=changes)
        html = (second / "review.html").read_text(encoding="utf-8")
        self.assertIn("首轮分布", html)
        self.assertIn("维持题文，说明 &lt;复核&gt;", html)
        self.assertNotIn("合成说明", html)
        self.assertTrue(all(row[-4:] == [""] * 4 for row in read_csv(second / "E01.csv")[1:]))
        with self.assertRaises(ValueError):
            er.collect(second, self.root / "mix", self.synthesize())
        out = self.root / "results2"
        er.collect(second, out, self.synthesize(second))
        self.assertEqual(json.loads((out / "summary.json").read_text(encoding="utf-8"))["round"], 2)
        with self.assertRaises(ValueError):
            er.prepare(self.root / "r3", previous=out / "summary.json", changes=changes)

    def test_each_returned_sheet_needs_a_vote_in_both_rounds(self):
        er.collect(self.kit, self.results, self.synthesize())
        changes = self.results / "changes.csv"
        revisions = read_csv(changes)
        for row in revisions[1:]:
            row[-1] = "保留，指标与追问相符"
        write_csv(changes, revisions)
        second = self.root / "r2"
        er.prepare(second, previous=self.results / "summary.json", changes=changes)
        for kit in (self.kit, second):
            with self.subTest(kit=kit.name):
                files = self.synthesize(kit)
                rows = read_csv(files[0])
                for row in rows[1:]:
                    row[-4:] = ["4", "4", "", "仅有评分"]
                write_csv(files[0], rows)
                out = self.root / f"votes-{kit.name}"
                with self.assertRaisesRegex(ValueError, "表决"):
                    er.collect(kit, out, files)
                self.assertFalse(out.exists())
                rows[-1][-2] = "暂缓"
                write_csv(files[0], rows)
                er.collect(kit, out, files)
                stats = er._load(out / "summary.json")["stats"]["C01.TASK"]
                self.assertEqual(stats["相关性有效"], 3)
                self.assertEqual(stats["表决有效"], 2)
                self.assertEqual(stats["表决缺失"], 2)

    def test_round_two_loads_revised_release_but_requires_same_review_scope(self):
        protocol = "合成判据，示例仅供测试"
        first = self.root / "registered"
        er.prepare(first, experts=3, protocol=protocol)
        replies = self.synthesize(first)
        er.collect(first, self.results, replies)
        previous = self.results / "summary.json"
        changes = self.results / "changes.csv"
        revisions = read_csv(changes)
        for row in revisions[1:]:
            row[-1] = "澄清标题及结论锚点" if row[1].startswith("C01.") else "审阅后维持"
        for bad in (revisions[:-1], [*revisions, revisions[1]]):
            write_csv(changes, bad)
            with self.assertRaises(ValueError):
                er.prepare(self.root / "bad", previous=previous, changes=changes)
        write_csv(changes, revisions)

        # 在隔离副本发布合成的第 5 版，保留旧部件，验证工具按清单而非文件名猜测版本。
        content = self.root / "content"
        shutil.copytree(er.CONTENT, content)
        manifest = content / "c01" / "release.c01.json"
        release = er._load(manifest)
        parts = {k: er._load(manifest.parent / name) for k, name in release["parts"].items()}
        release["releaseId"] = "08889354-0655-4c30-9434-6b18823d29b6"
        for name in ("scenario", "rubric"):
            parts[name]["version"] = release[name + "Version"] = 5
            release["parts"][name] = release["parts"][name].replace(".v4.", ".v5.")
            next(ref for ref in release["contentRefs"] if ref["kind"] == name)["version"] = 5
        parts["scenario"]["title"] = "解释延期对客户验收的影响"
        behavior = parts["rubric"]["dimensions"][0]["behaviors"][0]
        behavior["description"] = "先交代验收影响"
        behavior["anchors"]["5"] = "说明影响后列出两条明确约束。"

        def publish():
            for kind in ("scenario", "rubric"):
                (manifest.parent / release["parts"][kind]).write_text(json.dumps(parts[kind]), encoding="utf-8")
            release["digest"] = er.digest_of({"content": parts})
            manifest.write_text(json.dumps(release), encoding="utf-8")

        publish()
        second, out = self.root / "r2", self.root / "s2"
        with patch.object(er, "CONTENT", content):
            with self.assertRaisesRegex(ValueError, "发放版本"):
                er.collect(first, out, replies)
            er.prepare(second, previous=previous, changes=changes)
            html = (second / "review.html").read_text(encoding="utf-8")
            self.assertIn(parts["scenario"]["title"], html)
            self.assertIn(behavior["anchors"]["5"], html)
            self.assertIn("首轮分布", html)
            self.assertIn("澄清标题及结论锚点", html)
            self.assertEqual(read_csv(second / "E01.csv")[2][4], "题v5/量规v5")
            with self.assertRaises(ValueError):
                er.collect(second, out, replies)
            er.collect(second, out, self.synthesize(second))
            result = er._load(out / "summary.json")
            self.assertEqual(result["protocol"], protocol)
            self.assertEqual(result["previous"], er._load(previous)["id"])
            self.assertEqual(result["sources"]["c01"], [release["releaseId"], release["digest"]])
            self.assertEqual(result["changes"]["C01.D1.1"], "澄清标题及结论锚点")
            comparison = self.root / "compare"
            er.compare(previous, out / "summary.json", comparison)
            report = er._load(comparison / "comparison.json")
            self.assertFalse(report["rehearsal"])
            self.assertFalse(report["releaseAuthorized"])
            self.assertTrue(report["items"]["C01.D1.1"]["releaseChanged"])
            self.assertFalse(report["items"]["I01.TASK"]["releaseChanged"])
            self.assertIn("题v5/量规v5", (comparison / "comparison.csv").read_text("utf-8-sig"))
            self.assertEqual(read_csv(out / "summary.csv")[1][-2], "按事前登记规则人工判定")
            optional = next(b for d in parts["rubric"]["dimensions"] for b in d["behaviors"]
                            if b["bound"] and not b["required"])
            optional.update(bound=False, probeKeys=[])
            publish()
            with self.assertRaisesRegex(ValueError, "审阅范围变化"):
                er.prepare(self.root / "scope", previous=previous, changes=changes)

    def test_rejects_stale_manifest_references_even_when_parts_are_unchanged(self):
        content = self.root / "content"
        shutil.copytree(er.CONTENT, content)
        manifest = content / "c01" / "release.c01.json"
        release = er._load(manifest)
        next(ref for ref in release["contentRefs"] if ref["kind"] == "rubric")["version"] = 3
        manifest.write_text(json.dumps(release), encoding="utf-8")
        with patch.object(er, "CONTENT", content), self.assertRaisesRegex(ValueError, "版本|引用"):
            er.collect(self.kit, self.results, self.synthesize())
        self.assertFalse(self.results.exists())

    def two_rounds(self):
        # Four planned seats. E01, E02, E03 return in round one and E02, E03, E04 in round two.
        first_files = self.synthesize()
        er.collect(self.kit, self.results, first_files)
        edits = self.results / "changes.csv"
        rows = read_csv(edits)
        for row in rows[1:]:
            row[-1] = "=合成说明 <仅供测试>"
        write_csv(edits, rows)
        first = self.results / "summary.json"
        next_kit = self.root / "second"
        er.prepare(next_kit, previous=first, changes=edits)
        second_files = self.synthesize(next_kit)
        fourth = read_csv(second_files[0])
        for row in fourth[1:]:
            row[2] = "E04"
        write_csv(second_files[0], fourth)
        response = read_csv(second_files[1])
        response[1][-4:] = ["4", "", "保留", "本轮私有意见"]
        response[2][-4:] = ["", "", "", ""]
        write_csv(second_files[1], response)
        out = self.root / "s2"
        er.collect(next_kit, out, second_files)
        return first, out / "summary.json", first_files, second_files

    def test_compare_seat_overlap_and_per_item_missing_not_invented_as_agreement(self):
        first, second, files1, files2 = self.two_rounds()
        target = self.root / "comparison"
        er.compare(first, second, target, first_files=files1, second_files=files2[::-1])
        data = er._load(target / "comparison.json")
        self.assertEqual(data["attendance"], {"planned": 4, "both": 2, "firstOnly": 1, "secondOnly": 1, "neither": 0})
        self.assertEqual(len(data["items"]), 270)
        self.assertTrue(data["rehearsal"])
        self.assertFalse(data["releaseAuthorized"])
        self.assertEqual(data["items"]["C01.TASK"]["pairs"]["相关性"], {"both": 2, "changed": 1})
        self.assertEqual(data["items"]["C01.TASK"]["pairs"]["可观察性"], {"both": 0, "changed": 0})
        self.assertEqual(data["items"]["C01.TASK"]["pairs"]["表决"], {"both": 2, "changed": 1})
        self.assertEqual(data["items"]["C01.D1.1"]["pairs"]["表决"], {"both": 1, "changed": 0})
        self.assertEqual(data["items"]["C01.TASK"]["first"]["表决缺失"], 1)
        self.assertEqual(data["items"]["C01.TASK"]["second"]["可观察性缺失"], 3)
        self.assertEqual(data["items"]["C01.TASK"]["second"]["表决分歧"], False)
        self.assertEqual(data["items"]["C01.TASK"]["first"]["表决分歧"], True)
        self.assertEqual(data["items"]["C01.D1.2"]["second"]["表决有效"], 0)
        table = read_csv(target / "comparison.csv")
        self.assertEqual(len(table), 271)
        self.assertIn("'=合成说明 <仅供测试>", table[1])
        for name in ("comparison.csv", "comparison.json", "comparison.html"):
            text = (target / name).read_text("utf-8-sig")
            for raw in ("E01", "E03", "本轮私有意见", "合成说明，不可发放"):
                self.assertNotIn(raw, text)
        page = (target / "comparison.html").read_text("utf8")
        self.assertIn("演练", page)
        self.assertNotIn("<仅供测试>", page)
        self.assertIn("&lt;仅供测试&gt;", page)
        with self.assertRaises(FileExistsError):
            er.compare(first, second, target)

    def test_compare_rejects_mixed_batches_missing_files_and_same_totals_with_swapped_votes(self):
        first, second, files1, files2 = self.two_rounds()
        dest = self.root / "rejected"
        for left, right in [(second,first),(first,first),(second,second)]:
            with self.assertRaises(ValueError):
                er.compare(left, right, dest)
        other = self.root / "other"
        er.prepare(other, experts=4)
        er.collect(other, self.root / "unrelated", self.synthesize(other))
        with self.assertRaises(ValueError):
            er.compare(self.root / "unrelated/summary.json", second, dest)
        for a,b in [(files1, None), (files1[:-1],files2), ([files1[0]]*3,files2), (files2,files1)]:
            with self.assertRaises(ValueError):
                er.compare(first, second, dest, first_files=a, second_files=b)
        x,y = [read_csv(f) for f in files1[:2]]
        x[1][-2],y[1][-2] = y[1][-2],x[1][-2]
        for path, rows in zip(files1, (x,y)):
            write_csv(path, rows)
        with self.assertRaisesRegex(ValueError,"摘要"):
            er.compare(first, second, dest, first_files=files1, second_files=files2)
        self.assertFalse(dest.exists())

    def test_compare_without_return_files_only_reports_distributions_and_no_pair_count(self):
        first,second,_,_ = self.two_rounds()
        out = self.root / "overall"
        er.compare(first, second, out)
        data = er._load(out / "comparison.json")
        self.assertIsNone(data["items"]["C01.TASK"]["pairs"])
        self.assertEqual(data["items"]["C01.TASK"]["first"]["相关性分布"], "1 | 1 | 1 | 0")
        table = read_csv(out / "comparison.csv")
        self.assertEqual(table[1][table[0].index("表决两轮均填")], "")
        self.assertIn("未核对逐份回收表", (out / "comparison.html").read_text("utf8"))
        obj = er._load(second)
        obj["stats"]["C01.TASK"]["修订"] += 1
        second.write_text(json.dumps(obj), encoding="utf8")
        with self.assertRaisesRegex(ValueError,"摘要"):
            er.compare(first, second, self.root / "corrupt")

    def test_missing_per_seat_digest_keeps_legacy_distributions_only(self):
        first, second, files1, files2 = self.two_rounds()
        # Recreate the exact original summary format, without a digest of the individual votes.
        old = er._load(second)
        old.pop("ratingsDigest", None)
        del old["id"]
        er._write_record(second, old)
        er.compare(first, second, self.root / "legacy")
        self.assertIsNone(er._load(self.root/"legacy/comparison.json")["items"]["C01.TASK"]["pairs"])
        with self.assertRaisesRegex(ValueError, "未记录"):
            er.compare(first, second, self.root/"mixed", first_files=files1, second_files=files2)
        self.assertFalse((self.root/"mixed").exists())

    def test_compare_rejects_ambiguous_record_fields_even_when_last_value_matches_original(self):
        first, second, _, _ = self.two_rounds()
        raw = second.read_text("utf8")
        second.write_text(raw.replace('"round": 2', '"round": 1, "round": 2', 1), "utf8")
        with self.assertRaisesRegex(ValueError, "重复字段"):
            er.compare(first, second, self.root/"conflicting")
        self.assertFalse((self.root/"conflicting").exists())

    def test_invalid_panel_and_replies(self):
        for n in (2, 6):
            with self.assertRaises(ValueError):
                er.prepare(self.root / "bad", experts=n)
        replies = self.synthesize()
        for group in [replies[:2], [*replies[:2], replies[0]], [*replies[:2], self.kit / "E04.csv"]]:
            with self.assertRaises(ValueError):
                er.collect(self.kit, self.results, group)
        for index, value in [(0, "wrong"), (1, "第三轮"), (2, "张某"), (3, "i99"), (4, "题v3/量规v3"),
                             (-4, "0"), (-4, "1.5"), (-3, "5"), (-3, "NaN"), (-2, "同意")]:
            with self.subTest(index=index, value=value):
                rows = read_csv(replies[0])
                rows[3][index] = value
                target = self.root / "invalid.csv"
                write_csv(target, rows)
                with self.assertRaises(ValueError):
                    er.collect(self.kit, self.results, [target, *replies[1:]])
        rows = read_csv(replies[0])
        for broken in [rows[:-1], rows + [rows[1]], [rows[0] + ["姓名"], *rows[1:]]]:
            write_csv(replies[0], broken)
            with self.assertRaises(ValueError):
                er.collect(self.kit, self.results, replies)
        self.assertFalse(self.results.exists())

    def test_stale_release_and_mixed_batches_rejected(self):
        other = self.root / "other"
        er.prepare(other, experts=3, protocol="预先登记的测试文本 <示例>")
        self.assertIn("&lt;示例&gt;", (other / "review.html").read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            er.collect(other, self.results, self.synthesize())
        archive = self.root / "content"
        shutil.copytree(er.CONTENT, archive)
        path = archive / "c01" / "scenario.c01.v4.json"
        path.write_text(path.read_text(encoding="utf-8").replace("向客户解释项目延期", "临时模拟变动"), encoding="utf-8")
        with patch.object(er, "CONTENT", archive), self.assertRaisesRegex(ValueError, "摘要"):
            er.prepare(self.root / "wrong", experts=3)
        self.assertFalse((self.root / "wrong").exists())


if __name__ == "__main__":
    unittest.main()
