"""独立离线回归，不启动模型、平台、数据库或 Windows 凭据存储。"""
import io
import json
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import verify_local_model as verify


class LocalModelChecks(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(verify.sys, "platform", "win32"))
        for name in ("ApiClient", "isolated_platform", "register_account", "grant_consents",
                     "put_byok_slot", "create_session", "run_text_turn", "get_session", "published_report"):
            setattr(self, name, self.enterContext(patch.object(verify, name)))
        self.client = Mock()
        self.inspect = Mock(return_value={"samples": [], "fallbacks": []})
        self.isolated_platform.return_value = nullcontext((self.client, self.inspect))
        self.model = verify.MODEL
        self.ApiClient.return_value.request.return_value = (200, {}, {"data": [{"id": verify.MODEL}]})
        self.slots = {"actor": None, "judge": None}
        self.posts = []
        self.client.request.side_effect = self.read
        self.client.write.side_effect = self.write
        self.put_byok_slot.side_effect = self.put
        self.create_session.return_value = self.state(0)
        self.get_session.side_effect = [self.state(1), self.state(2)]
        self.run_text_turn.side_effect = [
            ({"state": "COMPLETE", "question": {"text": "question"}}, i) for i in (1, 2)
        ]
        self.report = {
            "generatedBy": {**{s + "Provider": verify.PROVIDER for s in self.slots},
                            **{s + "ModelId": verify.MODEL for s in self.slots}},
            "comparisonKey": {"scriptFallbackUsed": False}, "quality": "partial", "overallScore": 25,
            "criteria": [{"code": "D2.2", "status": "observed", "level": 2, "action": "action",
                          "evidence": [{"utteranceId": "answer-01", "segmentId": "s1",
                                        "quote": verify.SHORT[0][:5], "startCp": 0, "endCp": 5}]}],
        }
        self.published_report.return_value = self.report
        self.after = self.report

    @staticmethod
    def state(i):
        text = verify.SHORT[i - 1]
        return {"sessionId": "private-session", "revision": i, "nextQuestion": {"text": "question"},
                "recentTurns": [{"ordinal": i, "question": {"text": "question"},
                                 "studentAnswer": {"text": text, "source": "typed", "confirmedAt": "now",
                                                   "segments": [{"segmentId": "s1", "text": text}],
                                                   "utteranceId": f"answer-{i:02d}"},
                                 "actorSource": verify.PROVIDER, "actorModelId": verify.MODEL,
                                 "roleReply": {"text": "private-reply", "source": "role_model"}}]}

    def read(self, method, path):
        self.assertEqual(method, "GET")
        if path == verify.SLOTS:
            return 200, {}, {"slots": self.slots}
        if path.startswith("/api/v1/scenarios"):
            return 200, {}, {"items": [{"scenarioStableKey": "c01", "releaseId": "private-release"}]}
        if path.endswith("/rewrite-review"):
            return 200, {}, {"serviceOrigin": "http://127.0.0.1:11434", "provider": verify.PROVIDER,
                             "modelId": self.model, "planId": "a" * 64}
        self.assertTrue(path.endswith("/report"))
        return 200, {}, self.after

    def put(self, client, slot, *, base_url, model_id, **_):
        self.assertEqual((base_url, model_id), ("http://127.0.0.1:11434/v1", self.model))
        self.slots[slot] = dict(slot=slot, hasKey=True, modelId=model_id, baseUrl=base_url, revision=1)
        return self.slots[slot]

    def write(self, method, path, payload=None, **_):
        if method == "DELETE":
            self.slots[path.split("/")[-1]] = None
            return 204, {}, None
        self.assertEqual(method, "POST")
        self.assertTrue(path.endswith("/rewrite-review"))
        self.posts.append(payload)
        return 200, {}, {"criterionCode": "D2.2", "provider": verify.PROVIDER, "modelId": self.model,
                         "status": "observed", "finding": "private-text", "action": "action",
                         "quote": verify.DRAFT[:8]}

    def invoke(self, expected, *args):
        stream = io.StringIO()
        with redirect_stdout(stream):
            status = verify.main(["--turns", "2", *args])
        raw = stream.getvalue()
        result = json.loads(raw)
        self.assertEqual(status, expected, result)
        self.assertEqual(result["passed"], expected == 0)
        for forbidden in ["private-", "answer-01", verify.SHORT[0][:5], verify.DRAFT[:8],
                          "local-only-placeholder", "a" * 64, "C:\\"]:
            self.assertNotIn(forbidden, raw)
        self.assertFalse(any(self.slots.values()))
        return result

    def test_business_flow_confirms_once_and_rechecks_original(self):
        result = self.invoke(0)
        self.assertEqual(result["mode"], "frozen")
        self.assertTrue(result["originalReportUnchanged"] and result["slotsRemoved"])
        self.assertEqual([p["confirmCost"] for p in self.posts], [True])

    def test_missing_local_model_never_launches_platform(self):
        self.ApiClient.return_value.request.return_value = (200, {}, {"data": []})
        self.assertEqual(self.invoke(1)["failure"], "model_not_installed")
        self.isolated_platform.assert_not_called()

    def test_nine_billion_model_applies_to_both_roles_and_rewrite(self):
        self.model = "qwen3.5:9b"
        self.ApiClient.return_value.request.return_value = (200, {}, {"data": [{"id": self.model}]})
        for slot in self.slots:
            self.report["generatedBy"][slot + "ModelId"] = self.model
        states = [self.state(1), self.state(2)]
        for state in states:
            state["recentTurns"][0]["actorModelId"] = self.model
        self.get_session.side_effect = states
        self.assertEqual(self.invoke(0, "--model", self.model)["modelSize"], "9b")

    def test_no_dimensions_scored_keeps_verified_rewrite_and_per_sample_counts(self):
        self.report.update(
            quality="insufficient", overallScore=None,
            coverage={"requiredCriteria": 5, "requiredObservedCriteria": 2, "insufficientCoverage": True},
            dimensions=[{"status": "not_observed", "score": None, "notObservedReason": "rater_disagreement"}],
        )
        self.report["criteria"].append({"status": "not_observed", "notObservedReason": "rater_disagreement"})
        self.inspect.return_value = {
            "samples": [["primary", "succeeded", 6, 4, 2], ["resample", "succeeded", 7, 3, 1],
                        ["adjudicate", "succeeded", 8, 2, 0]],
            "fallbacks": [],
        }
        result = self.invoke(0)
        self.assertEqual(result["samples"][0], dict(slot="primary", status="succeeded", accepted=6,
                                                     observed=4, rejected=2))
        self.assertEqual(result["scoreReason"], "no_scored_dimensions")
        self.assertEqual(result["requiredMissing"], 3)
        self.assertEqual(result["unobservedReasons"], {"rater_disagreement": 1})
        self.assertTrue(result["earlyCoverageGap"])

    def test_failed_scoring_still_produces_scrubbed_fallback_diagnostics(self):
        self.published_report.side_effect = verify.CheckFailed("score_failed")
        self.inspect.return_value = {
            "samples": [["private-slot", "private-state", 0, 0, 0]],
            "fallbacks": [[1, "impact_ack", "missing_disclosure"], [2, "private-phase", "private-value"]],
        }
        result = self.invoke(1)
        self.assertEqual(result["scoreReason"], "score_failed")
        self.assertEqual(result["actorFallbacks"], [
            {"turn": 1, "phase": "impact_ack", "reason": "missing_disclosure"},
            {"turn": 2, "phase": "unknown", "reason": "other"},
        ])
        self.assertEqual(result["samples"][0]["slot"], "unknown")

    def test_diagnostic_outage_never_retries_or_changes_the_business_verdict(self):
        self.inspect.side_effect = TimeoutError("private-database")
        self.assertEqual(self.invoke(0)["diagnostics"], "unavailable")
        self.assertEqual(len(self.posts), 1)

    def test_diagnostics_query_is_read_only_scoped_and_never_uses_network_credentials(self):
        work = Path("cs-local-qa-test")
        session = "11111111-1111-1111-1111-111111111111"
        with patch.object(verify.subprocess, "run", return_value=Mock(
            returncode=0, stdout='{"samples":[],"fallbacks":[]}',
        )) as execute:
            verify.inspect_database(work, 51234, session, {})
        command = execute.call_args.args[0]
        opts = execute.call_args.kwargs
        self.assertIn("--no-password", command)
        self.assertIn("--no-psqlrc", command)
        self.assertIn("127.0.0.1", command)
        self.assertNotIn(session, str(command))
        self.assertIn("default_transaction_read_only=on", opts["env"]["PGOPTIONS"])
        sql = opts["input"]
        self.assertIn("current_setting('data_directory')", sql)
        self.assertIn("s.session_id = :'sid'::uuid", sql)
        self.assertIn("t.session_id = :'sid'::uuid", sql)
        self.assertIn("entry->>'status' = 'observed'", sql)
        self.assertNotIn("raw_output", sql)
        self.assertNotIn("error_detail", sql)

    def test_no_valid_target_is_not_a_completed_rewrite(self):
        self.report["criteria"][0]["level"] = 4
        result = self.invoke(2, "--source")
        self.assertEqual((result["mode"], result["rewrite"]), ("source", "no_eligible_target"))
        self.assertFalse(self.posts)

    def test_actor_fallback_cannot_pass(self):
        first = self.state(1)
        first["recentTurns"][0]["actorSource"] = "script_fallback"
        self.get_session.side_effect = [first, self.state(2)]
        self.assertIn("script_fallback", self.invoke(1)["actors"])

    def test_changed_score_fails(self):
        self.after = {**self.report, "overallScore": 100}
        self.assertFalse(self.invoke(1)["originalScoreUnchanged"])

    def test_judge_mismatch_prevents_rewrite(self):
        self.report["generatedBy"]["judgeProvider"] = "mock"
        self.assertEqual(self.invoke(1)["failure"], "judge_mismatch")
        self.assertFalse(self.posts)

    def test_cleanup_recovers_from_a_transient_disconnect_without_reposting_draft(self):
        interrupted = []

        def write(*args, **kwargs):
            if args[0] == "DELETE" and not interrupted:
                interrupted.append(True)
                raise ConnectionResetError()
            return self.write(*args, **kwargs)

        self.client.write.side_effect = write
        with patch.object(verify.time, "sleep"):
            self.assertTrue(self.invoke(0)["slotsRemoved"])
        self.assertEqual(len(self.posts), 1)

    def test_incorrect_citation_blocks_rewrite(self):
        self.report["criteria"][0]["evidence"][0]["endCp"] = 3
        self.assertEqual(self.invoke(1)["failure"], "unverified_quote")
        self.assertFalse(self.posts)

    def test_api_error_message_is_never_exported(self):
        self.run_text_turn.side_effect = RuntimeError(r"C:\private-user\secret")
        self.assertTrue(self.invoke(1)["slotsRemoved"])



class ActorRetryTests(unittest.TestCase):
    def test_pending_actor_retries_read_same_turn_without_reposting(self):
        transient = {"state": "FAILED", "failure": {"retryable": True},
                     "utterances": [{"role": "student", "confirmed": True}]}
        final = {"state": "FAILED", "failure": {"retryable": False}}
        for sequence in [
            [transient, {"state": "ROLE_PENDING"}, {"state": "COMPLETE"}],
            [transient, transient, final], [final], [{**transient, "utterances": []}],
            [{**transient, "utterances": [{"role": "role", "confirmed": True}]}],
            [{**transient, "utterances": [{"role": "student", "confirmed": False}]}],
        ]:
            with self.subTest(states=sequence):
                client = Mock()
                client.write.return_value = 202, {}, {"turnId": "turn-id"}
                client.request.side_effect = [(200, {}, r) for r in [*sequence, {"revision": 12}]]
                detail, revision = verify.run_text_turn(client, "session-id", "保留原答", revision=11, timeout=2)
                self.assertIs(detail, sequence[-1])
                self.assertEqual(revision, 12)
                client.write.assert_called_once()
                self.assertEqual([call.args for call in client.request.call_args_list],
                                 [("GET", "/api/v1/sessions/session-id/turns/turn-id")] * len(sequence)
                                 + [("GET", "/api/v1/sessions/session-id")])


if __name__ == "__main__":
    unittest.main()
