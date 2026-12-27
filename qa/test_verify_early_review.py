"""合成回执离线演练。禁用模型、平台、数据库与凭据写入。"""
import io
import json
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

if __package__:
    from . import verify_early_review as early
else:
    import verify_early_review as early

qa = early.qa


class EarlyReviewChecks(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(qa.sys, "platform", "win32"))
        self.enterContext(patch.object(qa.subprocess, "Popen", side_effect=AssertionError("no processes")))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("no connections")))
        for name in ("ApiClient", "isolated_platform", "register_account", "grant_consents",
                     "put_byok_slot", "create_session", "run_text_turn", "get_session", "published_report"):
            setattr(self, name, self.enterContext(patch.object(qa, name)))
        self.client = Mock()
        self.model = qa.MODEL
        self.models = [{"id": value} for value in early.MODELS]
        self.ApiClient.return_value.request.return_value = (200, {}, {"data": self.models})
        self.client.request.side_effect = self.read
        self.client.write.side_effect = self.delete
        self.slots = {"actor": None, "judge": None}
        self.inspect = Mock(return_value={"samples": [["primary", "succeeded", 11, 4, 0]], "fallbacks": []})
        self.isolated_platform.side_effect = self.isolated
        self.put_byok_slot.side_effect = self.put
        self.run_text_turn.side_effect = self.turn
        self.create_session.side_effect = self.create
        self.get_session.side_effect = lambda c, sid: self.state
        self.published_report.side_effect = self.publish
        self.reports = {}
        self.change_after = False
        self.fallback = False
        self.change = lambda report: None

    def isolated(self, frozen, result):
        result["freshIsolatedPlatform"] = True
        return nullcontext((self.client, self.inspect))

    def put(self, client, slot, *, model_id, base_url, **kwargs):
        self.assertEqual((model_id, base_url), (self.model, "http://127.0.0.1:11434/v1"))
        self.assertEqual(kwargs["api_key"], "local-only-placeholder")
        self.slots[slot] = dict(slot=slot, revision=1, baseUrl=base_url, modelId=model_id, hasKey=True)
        return self.slots[slot]

    def read(self, method, path):
        self.assertEqual(method, "GET")
        if path == qa.SLOTS:
            return 200, {}, {"slots": self.slots}
        if path.startswith("/api/v1/scenarios"):
            return 200, {}, {"items": [{"scenarioStableKey": t, "releaseId": "private-id"}
                                       for t, _ in early.CONTROLS]}
        report = self.reports[path]
        return 200, {}, {**report, "overallScore": 88} if self.change_after else report

    def delete(self, method, path, **kwargs):
        self.assertEqual(method, "DELETE")
        self.slots[path.rsplit("/", 1)[1]] = None
        return 204, {}, None

    def create(self, client, task, release, controlled_mode):
        self.assertFalse(controlled_mode)
        self.task = task
        self.row = dict(scenario=task, sample=dict(early.CONTROLS)[task])
        self.turns, self.codes = early.fixture(self.row)
        self.state = dict(sessionId="private-" + task, revision=0, nextQuestion={"text": "private-question"})
        return self.state

    def turn(self, client, sid, text, revision, timeout):
        self.assertEqual(text, self.turns[revision]["studentAnswer"]["text"])
        question = self.state["nextQuestion"]
        answer = dict(text=text, confirmedAt="now", source="typed", utteranceId=f"private-answer-{revision}",
                      segments=[dict(segmentId="private-segment", text=text)])
        turn = dict(ordinal=revision+1, studentAnswer=answer, question=question, actorModelId=self.model,
                    actorSource=qa.PROVIDER if not self.fallback else "script_fallback",
                    roleReply={"text": "private-reply", "source": "role_model"})
        self.state = dict(sessionId=sid, revision=revision+1, recentTurns=[turn],
                          nextQuestion={"text": self.turns[1]["question"]["text"]})
        return {"state": "COMPLETE", "question": question}, revision+1

    def publish(self, client, path, revision):
        self.assertEqual(revision, 2)
        by = {"providerProfileId": "byok-openai-compatible-ref-v7"}
        for role in self.slots:
            by[role + "Provider"] = qa.PROVIDER
            by[role + "ModelId"] = self.model
        self.ref = {"utteranceId": "private-answer-0", "segmentId": "private-segment",
                    "quote": self.turns[0]["studentAnswer"]["text"][:3], "startCp": 0, "endCp": 3}
        criteria = []
        for code in sorted(self.codes):
            level = self.row["expectedLevels"].get(code)
            criteria.append(dict(code=code, status="observed" if level else "not_observed",
                                 level=level, evidence=[self.ref] if level else []))
        report = dict(generatedBy=by, comparisonKey={"scriptFallbackUsed": False}, criteria=criteria,
                      quality=self.row["expectedQuality"], overallScore=None)
        if self.task == "c01":
            self.change(report)
        self.reports[path + "/report"] = report
        return report

    def invoke(self, code, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = early.main(args)
        raw = out.getvalue()
        self.assertFalse(err.getvalue())
        result = json.loads(raw)
        self.assertEqual(status, code, result)
        self.assertEqual(result["exitCode"], status)
        self.assertEqual(result["passed"], status == 0)
        for marker in ("private-", "忘了，好像", "晚两天主要", "local-only-placeholder", "C:\\", "Qa!"):
            self.assertNotIn(marker, raw)
        return result

    def test_frozen_control_is_only_a_comparison_and_reads_both_reports_again(self):
        result = self.invoke(0)
        self.assertTrue(self.isolated_platform.call_args.args[0])
        self.assertEqual(result["version"], qa.project_version())
        self.assertTrue(result["slotsRemoved"])
        self.assertFalse(any(self.slots.values()) or result["expertValidated"])
        self.assertEqual(self.run_text_turn.call_count, 4)
        self.assertEqual(self.published_report.call_count, 2)
        empty, early_case = result["cases"]
        self.assertEqual(empty["verifiedCitations"], 0)
        self.assertEqual(early_case["verifiedCitations"], 4)
        self.assertEqual(early_case["observedLevels"], {"D1.1": 3, "D2.2": 4, "D3.1": 3, "D5.1": 3})
        for row in result["cases"]:
            self.assertTrue(row["originalReportUnchanged"] and row["checked"])
            self.assertEqual(row["matchesFixtureQuestion"], [False, True])
            self.assertFalse(row["sameQuestions"])
            self.assertEqual(len(row["actualQuestionHashes"]), 2)
            self.assertEqual(row["samples"][0]["observed"], 4)

    def test_source_9b_level_difference_recorded_separately(self):
        self.model = "qwen3.5:9b"
        self.change = lambda r: r["criteria"][0].update(level=2)
        result = self.invoke(0, "--source", "--model", self.model)
        self.assertFalse(self.isolated_platform.call_args.args[0])
        self.assertEqual(result["cases"][1]["levelDifferences"], {"D1.1": {"fixture": 3, "actual": 2}})

    def test_over_scoring_and_wrong_quality_are_visible(self):
        def change(report):
            report.update(quality="complete", overallScore=15.0)
            for item in report["criteria"]:
                item.update(status="observed", level=1, evidence=[self.ref])
        self.change = change
        row = self.invoke(2)["cases"][1]
        self.assertEqual(len(row["extra"]), 7)
        self.assertEqual(row["verifiedCitations"], 11)
        self.assertFalse(row["noOverallScore"] or row["sameQuality"])

    def test_abstaining_everywhere_cannot_pass(self):
        def change(report):
            report["quality"] = "insufficient"
            for item in report["criteria"]:
                item.update(status="not_observed", level=None, evidence=[])
        self.change = change
        row = self.invoke(2)["cases"][1]
        self.assertEqual(row["missing"], ["D1.1", "D2.2", "D3.1", "D5.1"])
        self.assertEqual(row["verifiedCitations"], 0)

    def test_missing_or_invalid_level_is_integrity_failure(self):
        for level in (None, True, 0, 6):
            with self.subTest(level=level):
                self.change = lambda r: r["criteria"][0].update(level=level)
                row = self.invoke(1)["cases"][1]
                self.assertEqual(row["failure"], "observed_level_missing_or_invalid")

    def test_lost_and_wrong_quotes_are_integrity_failures(self):
        self.change = lambda r: r["criteria"][0].update(evidence=[])
        self.assertEqual(self.invoke(1)["cases"][1]["failure"], "missing_evidence")
        self.change = lambda r: r["criteria"][0]["evidence"][0].update(endCp=2)
        self.assertEqual(self.invoke(1)["cases"][1]["failure"], "unverified_quote")

    def test_unknown_codes_never_reach_output(self):
        self.change = lambda r: r["criteria"][0].update(code="private-code")
        self.assertEqual(self.invoke(1)["cases"][1]["failure"], "criteria_mismatch")

    def test_unobserved_must_have_neither_level_nor_quote(self):
        self.change = lambda r: r["criteria"][1].update(level=1)
        self.assertEqual(self.invoke(1)["cases"][1]["failure"], "unexpected_level_or_evidence")
        self.change = lambda r: r["criteria"][1].update(evidence=[self.ref])
        self.assertEqual(self.invoke(1)["cases"][1]["failure"], "unexpected_level_or_evidence")

    def test_fallback_or_earlier_judge_profile_prevents_pass(self):
        self.fallback = True
        self.assertEqual(self.invoke(1)["cases"][0]["failure"], "actor_fallback_or_mismatch")
        self.fallback = False
        self.change = lambda r: r["generatedBy"].update(providerProfileId="byok-openai-compatible-ref-v5")
        self.assertEqual(self.invoke(1)["cases"][1]["failure"], "review_profile_mismatch")

    def test_changed_report_and_diagnostic_outage_are_distinct(self):
        self.inspect.side_effect = TimeoutError("private-data")
        self.assertEqual(self.invoke(0)["cases"][0]["diagnostics"], "unavailable")
        self.change_after = True
        self.assertEqual(self.invoke(1)["cases"][0]["failure"], "report_changed")

    def test_private_failure_does_not_skip_other_case_or_cleanup(self):
        self.published_report.side_effect = [RuntimeError(r"C:\private-path"), RuntimeError("private-payload")]
        result = self.invoke(1)
        self.assertTrue(result["slotsRemoved"])
        self.assertEqual(self.inspect.call_count, 2)
        self.assertFalse(any(self.slots.values()))

    def test_partial_slot_write_is_cleaned_even_if_configuring_judge_fails(self):
        def put(client, slot, **kwargs):
            if slot == "judge":
                raise RuntimeError("private-setting")
            return self.put(client, slot, **kwargs)
        self.put_byok_slot.side_effect = put
        result = self.invoke(1)
        self.assertTrue(result["slotsRemoved"])
        self.assertFalse(any(self.slots.values()))
        self.create_session.assert_not_called()

    def test_preexisting_connection_untouched_and_cleanup_not_assumed(self):
        self.slots["actor"] = {"modelId": "private-model"}
        self.assertEqual(self.invoke(1)["failure"], "unexpected_existing_slot")
        self.client.write.assert_not_called()
        self.slots["actor"] = None
        self.client.write.side_effect = None
        with patch.object(qa.time, "sleep"):
            result = self.invoke(1)
        self.assertFalse(result["slotsRemoved"])
        self.assertEqual(result["failure"], "slot_cleanup")

    def test_wrong_address_unknown_model_and_private_cli_input_never_reach_service(self):
        with patch.object(qa, "BASE", "https://private-host/"):
            self.assertEqual(self.invoke(1)["failure"], "expected_loopback")
        self.assertEqual(self.invoke(1, "--model", "private-model")["failure"], "invalid_arguments")
        self.assertEqual(self.invoke(1, "--answers", "private-answer")["failure"], "invalid_arguments")
        self.ApiClient.assert_not_called()
        self.isolated_platform.assert_not_called()

    def test_model_not_installed_never_launches_platform(self):
        self.models.clear()
        self.assertEqual(self.invoke(1)["failure"], "model_not_installed")
        self.isolated_platform.assert_not_called()


if __name__ == "__main__":
    unittest.main()
