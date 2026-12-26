"""Offline blind rating page. Construct synthetic sessions against the released item catalog."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import tempfile
import unittest

import blind_packet as bp
import expert_review


def blind_sessions():
    _, _, materials = expert_review._catalog()
    sessions = []
    for prefix, role, scenario, rubric in materials:
        key = scenario["stableKey"]
        if key not in ("c01", "i01"):
            continue
        task = prefix[:-1] + (f"-v{scenario['version']}" if scenario["version"] != 1 else "")
        criteria = [
            {"code": b["code"], "status": "observed" if b["bound"] else "not_applicable",
             "level": 4 if b["bound"] else None, "weight": b["weight"], "required": b["required"]}
            for dim in rubric["dimensions"] for b in dim["behaviors"]
        ]
        sessions.append({
            "sessionDigest": "a" * 60 + f"{len(sessions):04}",
            "studyPseudonym": "DO-NOT-SHARE-STUDENT", "studyArm": "intervention",
            "taskCode": task, "scenarioStableKey": key, "roleStableKey": role["stableKey"],
            "releaseVersion": scenario["version"], "timepoint": "T4",
            "criteria": criteria, "overallScore": 68.25,
            "transcriptTurns": [
                {"turnIndex": 1, "rolePrompt": "请说出你的判断。",
                 "userConfirmedText": "已确认。<" + "/script><img src=x>"},
                {"turnIndex": 2, "rolePrompt": "方便解释一下原因吗？",
                 "userConfirmedText": "我会先核对负责人的确认记录。"},
            ],
        })
    return sessions


class BlindRatingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sessions = blind_sessions()

    def test_page_uses_exact_public_view_and_issued_rubric(self):
        paths = bp.generate_blind_packets(self.sessions, out_dir=self.root / "blind", rating_page=True)
        page = paths["rating_page"].read_text("utf-8")
        packet = json.loads(paths["blind_packet_json"].read_text("utf-8"))
        payload = re.search(r'<script type="application/json" id="dataset">(.*?)</script>', page, re.S)
        self.assertIsNotNone(payload)
        data = json.loads(payload[1])
        self.assertEqual(data["items"], packet["items"])
        self.assertEqual(set(data["rubrics"]), {"C01-v4", "I01"})
        self.assertEqual(data["rubrics"]["C01-v4"]["title"], "向客户解释项目延期")
        self.assertEqual(len(data["rubrics"]["C01-v4"]["criteria"]), 11)
        self.assertEqual(len(data["rubrics"]["I01"]["criteria"]), 12)
        for item in data["items"]:
            criteria = data["rubrics"][item["taskCode"]]["criteria"]
            self.assertEqual(set(criteria), set(item["criteriaCodes"]))
            for name, row in criteria.items():
                self.assertEqual(set(row["anchors"]), {"1", "3", "5"})
                self.assertTrue(row["observable"] and row["description"] and row["dimension"])
        for secret in ("DO-NOT-SHARE-STUDENT", "intervention", "sessionDigest", "68.25", "itemDigest",
                       "hiddenReferences", "aiCriteria", "overallScore", "</script><img", "localStorage",
                       "sessionStorage", "innerHTML", "fetch(", "XMLHttpRequest"):
            self.assertNotIn(secret, page)

    def test_no_partial_material_when_versions_turns_or_criteria_do_not_match(self):
        for field, value in (
            ("taskCode", "C01"), ("roleStableKey", "interviewer"), ("releaseVersion", 2),
            ("transcriptTurns", []), ("criteria", []), ("scenarioStableKey", "p01"),
        ):
            sessions = copy.deepcopy(self.sessions)
            next(s for s in sessions if s["taskCode"] == "C01-v4")[field] = value
            with self.subTest(field=field), self.assertRaises(bp.BlindPacketError):
                bp.generate_blind_packets(sessions, out_dir=self.root / field, rating_page=True)
            self.assertEqual(list(self.root.iterdir()), [])

    def test_old_packets_can_still_be_created_without_loading_local_rubrics(self):
        self.sessions[0]["taskCode"] = "C01-v3"
        paths = bp.generate_blind_packets(self.sessions, out_dir=self.root / "legacy")
        self.assertNotIn("rating_page", paths)
        self.assertTrue(paths["rater_sheet_template_csv"].is_file())


if __name__ == "__main__":
    unittest.main()
