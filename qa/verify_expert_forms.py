"""Synthetic offline browser exercise of two separate content review rounds. No real replies."""
from pathlib import Path
import sys
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "research"))
import expert_review as er
import expert_forms

REVIEW_ITEMS = 22 + 248  # 题目和绑定行为分别评审。


def main():
    if not __debug__:
        raise RuntimeError("需要启用 Python 断言。")
    with tempfile.TemporaryDirectory(prefix="cloud-review-checks-") as folder:
        base = Path(folder) / "合成批次"
        previous = None
        changes = None
        for turn in (1, 2):
            batch = base / f"kit{turn}"
            if turn == 1:
                er.prepare(batch, experts=3)
            else:
                er.prepare(batch, previous=previous, changes=changes)
            out = base / f"forms{turn}"
            expert_forms.generate(batch, out, previous)
            replies = base / f"return{turn}"
            replies.mkdir()
            subprocess.run(
                ["node", str(ROOT / "qa" / "expert-form.browser.cjs"), str(out),
                 str(replies), str(turn), *sys.argv[1:]], check=True, timeout=180
            )
            summary = base / f"summary{turn}"
            er.collect(batch, summary, sorted(replies.glob("*.csv")))
            previous = summary / "summary.json"
            data = er._read_record(previous, "summary")
            assert data["returned"] == ["E01","E02","E03"]
            stats = data["stats"]
            assert len(stats) == REVIEW_ITEMS
            assert stats["C01.TASK"]["保留"] == 2 and stats["C01.TASK"]["修订"] == 1
            assert stats["C01.D1.1"]["暂缓"] == 3
            assert stats["P04.TASK"]["表决缺失"] == 3 and stats["P04.TASK"]["相关性有效"] == 3
            assert list(stats.values())[-1]["删除"] == 3
            assert sum(row["表决缺失"] for row in stats.values()) == (REVIEW_ITEMS - 3) * 3
            comments = list(er._read_csv(summary/"comments.csv", ["批次","条目","匿名编号","修改建议或理由"]))
            assert len(comments) == 6
            assert {row[-1] for row in comments} == {"'=1+2",'浏览器合成意见，"引文",不可发布\n第二行'}
            if turn == 1:
                changes = base / "changes.csv"
                rows = list(er._read_csv(summary/"changes.csv", er.CHANGE))
                for row in rows:
                    row[-1] = "合成修订说明，仅演练"
                er._write_csv(changes, er.CHANGE, rows)
        review = base / "对照"
        subprocess.run([
            sys.executable, "-B", str(ROOT / "research/expert_review.py"), "compare",
            "--first", str(base/"summary1/summary.json"), "--second", str(base/"summary2/summary.json"),
            "--first-files", *map(str, sorted((base/"return1").glob("*.csv"))),
            "--second-files", *map(str, sorted((base/"return2").glob("*.csv"))),
            "--out", str(review)
        ], check=True, timeout=30)
        data = er._read_record(review/"comparison.json", "comparison")
        assert data["rehearsal"] and not data["releaseAuthorized"]
        assert data["attendance"]["both"] == 3 and len(data["items"]) == REVIEW_ITEMS
        assert data["items"]["P04.TASK"]["pairs"]["表决"]["both"] == 0
        assert data["items"]["P04.TASK"]["pairs"]["相关性"]["both"] == 3
        subprocess.run(
            ["node", str(ROOT / "qa" / "expert-form.browser.cjs"), str(review), "-", "compare", *sys.argv[1:]],
            check=True, timeout=90
        )
        print("Both rounds ingested and compared. No real expert responses.")


if __name__ == "__main__":
    main()
