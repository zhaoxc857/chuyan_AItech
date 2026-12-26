"""Check role separation and agreement with the installed version, using two fake installer files."""
from hashlib import sha256
import json
from pathlib import Path
import posixpath
import re
from urllib.parse import unquote, urlsplit
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

if __package__:
    from . import build_review_kits as kits
else:
    import build_review_kits as kits


class ReviewKitsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.release = Path(tmp.name)
        self.out = self.release / "materials"
        self.msi = self.release / "CareerSim-0.7.2-windows-x64-zh-CN.msi"
        self.exe = self.release / "CareerSim-0.7.2-windows-x64-setup.exe"
        self.sums = self.release / "SHA256SUMS.txt"
        for path in [self.msi, self.exe]:
            path.write_bytes(b"nonexecutable fixture " + path.name.encode())
        self.sums.write_text("".join(
            f"{sha256(path.read_bytes()).hexdigest()}  {path.name}\n" for path in (self.msi, self.exe)
        ), encoding="ascii")
        (self.release / "unrelated.json").write_text("not for distribution")

    def test_kit_for_each_role_with_original_installers_only(self):
        kits.build(self.release, self.out)
        for role in ("trial", "organizer"):
            archive = self.out / f"CareerSim-0.7.2-{role}.zip"
            with ZipFile(archive) as z:
                names = set(z.namelist())
                self.assertEqual(len(names), len(z.namelist()))
                self.assertIsNone(z.testzip())
                self.assertEqual(z.read("安装包-SHA256.txt"), self.sums.read_bytes())
                self.assertFalse(any(n.endswith(("unrelated.json", ".csv", ".exe", ".msi", ".log")) for n in names))
                if role == "trial":
                    self.assertEqual(names, {"安装包-SHA256.txt", "开始试用.html", "pilot-feedback.html", "cloud-review.html"})
                    for name in names:
                        self.assertNotRegex(z.read(name).decode("utf-8-sig"), r"\b(?:C01|I01|I02|P01)\b")
                    self.assertIn("0.7.2", z.read("cloud-review.html").decode())
                else:
                    self.assertIn("cloud-review-summary.html", names)
                    self.assertIn("盲评演练.html", names)
                    home = z.read("开始组织验收.html").decode()
                    self.assertIn("盲评演练.html", home)
                    self.assertIn("验收材料第 4 版", home)
                    self.assertIn("缺评", home)
                    self.assertIn("counts.humanPairs", z.read("增补源码/docs/releases/study-check.md").decode())
                    self.assertIn("participant_bootstrap", z.read("增补源码/research/metrics.py").decode())
                    self.assertIn("演练专用", z.read("盲评演练.html").decode())
                    self.assertFalse(any("blind_key_map" in n for n in names))
                    for required in ("blind_packet.py", "blind_rating.py", "blind_rating.html",
                                     "receipt_importer.py", "metrics.py", "study_summary.py"):
                        self.assertIn("增补源码/research/" + required, names)
                    forms = [n for n in names if n.startswith("专家演练/")]
                    self.assertEqual(len(forms), 5)
                    for name in forms:
                        self.assertIn("演练专用", z.read(name).decode())
                    self.assertIn("增补源码/research/expert_comparison.html", names)
                    self.assertIn("增补源码/docs/releases/chatgpt-windows-check.md", names)
                    # A reference to a local-only design aid should be plain text, never a broken link.
                    for doc in sorted(n for n in names if n.endswith(".md")):
                        for link in re.findall(r"\]\(([^ )]+)", z.read(doc).decode("utf-8-sig")):
                            url = urlsplit(link)
                            if url.scheme or url.netloc or not url.path:
                                continue
                            target = posixpath.normpath(posixpath.join(posixpath.dirname(doc), unquote(url.path)))
                            with self.subTest(doc=doc, link=link):
                                self.assertIn(target, names)
                    self.assertFalse(any({".local", ".archify"}.intersection(n.split("/")) for n in names))
                    self.assertIn("cloud-observation/2", z.read("cloud-review-summary.html").decode())
                    self.assertIn("同一指标的反馈对照", z.read("cloud-review.html").decode())
                    source = "增补源码/content/"
                    catalog = json.loads(z.read(source+"catalog.json"))
                    self.assertEqual(len(catalog["packs"]), 22)
                    for task in catalog["packs"]:
                        release = json.loads(z.read(source + task["path"]))
                        for part in release["parts"].values():
                            self.assertIn(source + task["stableKey"] + "/" + part, names)
                    self.assertFalse(any("/samples/" in n for n in names))
        with self.assertRaises(FileExistsError):
            kits.build(self.release, self.out)

    def test_msi_only_release_requires_exact_manifest(self):
        line = f"{sha256(self.msi.read_bytes()).hexdigest()}  {self.msi.name}\n"
        self.sums.write_text(line, encoding="ascii")
        with self.assertRaises(ValueError):
            kits.verified_manifest(self.release)
        self.exe.unlink()
        self.assertEqual(kits.verified_manifest(self.release), self.sums.read_bytes())
        self.sums.write_text(line * 2, encoding="ascii")
        with self.assertRaises(ValueError):
            kits.verified_manifest(self.release)

    def test_changed_file_or_wrong_version_rejected_before_publication(self):
        self.msi.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            kits.build(self.release, self.out)
        self.assertFalse(self.out.exists())
        self.sums.write_text(self.sums.read_text().replace("0.7.2", "0.6.0"))
        with self.assertRaises(ValueError):
            kits.build(self.release, self.out)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
