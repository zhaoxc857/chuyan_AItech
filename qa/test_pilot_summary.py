"""Only synthetic, temporary pilot records. Run with python -B -m unittest qa.test_pilot_summary."""
import copy
import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest
from uuid import uuid4

if __package__:
    from . import pilot_summary as pilot
else:
    import pilot_summary as pilot


def encode(record):
    body = json.dumps(record, sort_keys=True, separators=(",", ":")).encode("ascii")
    return json.dumps({**record, "sha256": hashlib.sha256(body).hexdigest()})


def example(purpose="rehearsal"):
    tasks = {key: {"status": "untested", "problem": None, "retry": None} for key in pilot.TASKS}
    tasks["first"] = {"status": "issue", "problem": "exit1", "retry": "recovered"}
    tasks["reopen"]["status"] = "pass"
    tasks["captions"] = {"status": "blocked", "problem": "unavailable", "retry": "not-retried"}
    return {"schema": "pilot-feedback/1", "build": "0.4.0", "record": str(uuid4()),
            "purpose": purpose, "install": "msi-clean", "ease": None, "tasks": tasks}


def revised(purpose="trial"):
    form = example(purpose)
    form.update(schema="pilot-feedback/2", evidence=pilot.empty_evidence())
    form["evidence"]["date"] = "2026-12-26"
    return form


def current(purpose="trial"):
    form = revised(purpose)
    form.update(schema="pilot-feedback/3", build="0.5.0")
    form["evidence"]["rewriteSource"] = "untested"
    form["evidence"]["checks"].update(dict.fromkeys((
        "rewriteLocal", "rewriteConsent", "rewriteEvidence", "rewriteMissing",
        "rewriteUnscored", "weakEvidence", "weakCorrection", "rotation",
    ), "untested"))
    return form


def paired(purpose="trial"):
    form = revised(purpose)
    ev = pilot.empty_evidence("0.5.2")
    form.update(schema="pilot-feedback/5", build="0.5.2", evidence=ev)
    ev.update(date="2026-12-26", judgeSource="mock", rewriteSource="openai-compatible",
              quoteRelation="changed", fallbackAt="none", judgeConflict="none")
    ev["checks"].update(rewriteConsent="pass", rewriteEvidence="pass", rewriteUnscored="pass",
                        pairedQuotes="pass", vagueContrast="pass")
    return form


class PilotTests(unittest.TestCase):
    def collect(self, *contents):
        with tempfile.TemporaryDirectory() as folder:
            for i, text in enumerate(contents):
                (Path(folder) / f"{i:03}.json").write_text(text, encoding="utf-8")
            return pilot.summarize([Path(folder)])

    def test_rehearsal_cannot_increase_trial_count(self):
        trial = example("trial")
        trial["ease"] = 2
        sample = encode(example())
        result = self.collect(sample, sample, encode(trial))
        self.assertEqual(result["inputs"], 3)
        self.assertEqual(len(result["duplicates"]), 1)
        self.assertEqual(result["rehearsal"]["records"], 1)
        self.assertEqual(result["rehearsal"]["ease"]["unrated"], 1)
        self.assertEqual(result["trial"]["records"], 1)
        self.assertEqual(result["trial"]["ease"]["2"], 1)
        self.assertEqual(result["trial"]["install"]["msi-clean"], 1)
        rows = result["trial"]["tasks"]
        self.assertEqual(rows["first"]["issue"], 1)
        self.assertEqual(rows["first"]["problems"]["exit1"]["recovered"], 1)
        self.assertEqual(rows["reopen"]["pass"], 1)
        self.assertEqual(rows["captions"]["blocked"], 1)
        self.assertEqual(rows["captions"]["pass"], 0)
        self.assertEqual(rows["draft"]["untested"], 1)
        self.assertEqual(rows["draft"]["pass"], 0)

    def test_conflict_excludes_every_copy_independent_of_order(self):
        before = example()
        after = {**before, "purpose": "trial"}
        for contents in [[before, before, after], [after, before, before]]:
            result = self.collect(*map(encode, contents))
            self.assertEqual(result["conflicts"], [[1, 2, 3]])
            self.assertEqual(result["duplicates"], [])
            self.assertEqual(result["trial"]["records"] + result["rehearsal"]["records"], 0)

    def test_corruption_and_unknown_data_never_echoed(self):
        ok = encode(example())
        malformed = [ok.replace("recovered", "repeated"), "{", "[]", "NaN",
                     '{"schema":"bad",' + ok[1:], '"private-sentinel"', "a" * 70_000]
        result = self.collect(*malformed, ok)
        self.assertEqual(len(result["errors"]), len(malformed))
        self.assertNotIn("private-sentinel", json.dumps(result))
        self.assertEqual(result["rehearsal"]["records"], 1)
        self.assertEqual(result["trial"]["records"], 0)

    def test_invalid_even_with_recalculated_checksum(self):
        base = example()
        bad = [{**base, **patch} for patch in [
            {"ease": True}, {"ease": 0}, {"ease": 1.0}, {"ease": 6},
            {"purpose": "research"}, {"build": "1.0.0"}, {"record": "test"},
            {"account": "private-sentinel"}, {"install": "x"}, {"schema": "legacy"},
            {"tasks": {}}, {"tasks": None}, {"tasks": {**base["tasks"], "future": {}}},
        ]]
        for patch in [{"status": "pass"}, {"status": "unknown"}, {"problem": None},
                      {"problem": "private-sentinel"}, {"problem": "no-caption"},
                      {"retry": None}, {"note": "private-sentinel"}, {"status": []}]:
            value = copy.deepcopy(base)
            value["tasks"]["first"].update(patch)
            bad.append(value)
        empty = example()
        for key in empty["tasks"]:
            empty["tasks"][key] = {"status": "untested", "problem": None, "retry": None}
        bad.append(empty)
        result = self.collect(*map(encode, bad))
        self.assertEqual(len(result["errors"]), len(bad))
        self.assertNotIn("private-sentinel", json.dumps(result))
        self.assertEqual(result["rehearsal"]["records"], 0)

    def test_equal_answers_independent_ids_and_no_input(self):
        result = self.collect(encode(example()), encode(example()))
        self.assertEqual(result["rehearsal"]["records"], 2)
        self.assertTrue(self.collect()["errors"])

    def test_old_first_pass_is_not_catalog_evidence(self):
        old = example("trial")
        old["tasks"]["first"] = {"status": "pass", "problem": None, "retry": None}
        out = self.collect(encode(old))
        self.assertEqual(out["trial"]["legacyFirstPass"], 1)
        self.assertEqual(out["trial"]["tasks"]["first"]["pass"], 0)
        self.assertEqual(out["trial"]["checks"]["login"]["untested"], 1)
        self.assertEqual(pilot.exit_code(out), 3)
        new = revised()
        new["tasks"]["first"] = old["tasks"]["first"]
        self.assertEqual(pilot.exit_code(self.collect(encode(new))), 2)
        new["evidence"]["catalogConfirmed"] = True
        valid = self.collect(encode(new))
        self.assertEqual(valid["trial"]["tasks"]["first"]["pass"], 1)
        self.assertEqual(valid["coverage"]["latin"], 0)
        new["install"] = "existing"
        self.assertEqual(pilot.exit_code(self.collect(encode(new))), 2)

    def test_invalid_detail_fields_never_echoed(self):
        bad = []
        for patch in ({"date": "2026-02-30"}, {"date": "2026-12-26T13:00"}, {"username": "private-sentinel"},
                      {"notes": "private-sentinel"}, {"actorModel": "personal-name"}, {"actorSource": []},
                      {"actorSource": "mock", "actorModel": "gpt-4o"}, {"checks": {}}, {"catalogConfirmed": 0}):
            form = revised()
            form["evidence"].update(patch)
            bad.append(encode(form))
        form = revised()
        form["evidence"]["checks"]["txt"] = "good"
        out = self.collect(*bad, encode(form))
        self.assertEqual(len(out["errors"]), len(bad) + 1)
        self.assertNotIn("private-sentinel", json.dumps(out))

    def test_no_fictitious_subscription_from_mock_mixed_or_separate_runs(self):
        a = revised()
        ev = a["evidence"]
        ev.update(selectedModel="gpt-4o", actorSource="chatgpt-plan", actorModel="gpt-4o",
                  judgeSource="chatgpt-plan", judgeModel="gpt-4o")
        ev["checks"].update(dict.fromkeys(pilot.MODEL_CHECKS, "pass"))
        trial = self.collect(encode(a))
        self.assertEqual(trial["coverage"]["subscription"], 1)
        self.assertFalse(trial["releaseAuthorized"])
        self.assertEqual(pilot.exit_code(trial), 3)
        self.assertEqual(self.collect(encode({**a, "purpose": "rehearsal"}))["coverage"]["subscription"], 0)
        ev["judgeSource"] = "openai-compatible"
        self.assertEqual(self.collect(encode(a))["coverage"]["subscription"], 0)
        ev.update(judgeSource="mock", judgeModel="untested")
        self.assertEqual(pilot.exit_code(self.collect(encode(a))), 2)
        ev["checks"]["judge"] = "untested"
        other = copy.deepcopy(a)
        other["record"] = str(uuid4())
        other["evidence"].update(actorSource="script", actorModel="untested", judgeSource="chatgpt-plan", judgeModel="gpt-4o")
        other["evidence"]["checks"].update(actor="untested", judge="pass")
        self.assertEqual(self.collect(encode(a), encode(other))["coverage"]["subscription"], 0)

    def test_deepseek_pair_is_separate_from_subscription_and_rehearsal(self):
        form = {**paired(), "build": "0.5.7"}
        evidence = form["evidence"]
        evidence.update(actorSource="openai-compatible", actorModel="deepseek-flash",
                        judgeSource="openai-compatible", judgeModel="deepseek-v4-pro")
        evidence["checks"].update(actor="pass", judge="pass")
        result = self.collect(encode(form))
        self.assertEqual(result["deepseekApiReports"], 1)
        self.assertEqual(result["coverage"]["subscription"], 0)
        form["purpose"] = "rehearsal"
        self.assertEqual(self.collect(encode(form))["deepseekApiReports"], 0)
        form["purpose"] = "trial"
        evidence.update(actorSource="chatgpt-plan", judgeSource="chatgpt-plan",
                        selectedModel="deepseek-flash", judgeModel="deepseek-flash")
        evidence["checks"].update(dict.fromkeys(pilot.MODEL_CHECKS, "pass"))
        result = self.collect(encode(form))
        self.assertEqual(result["deepseekApiReports"], 0)
        self.assertEqual(result["coverage"]["subscription"], 0)

    def test_real_hardware_and_profile_are_not_inferred(self):
        form = revised()
        form["tasks"]["first"] = {"status": "pass", "problem": None, "retry": None}
        ev = form["evidence"]
        ev.update(catalogConfirmed=True, windows="win11-24h2", username="han", path="spaced",
                  machine="independent", mic="synthetic")
        ev["checks"].update(dict.fromkeys(pilot.START_CHECKS, "pass"))
        ev["checks"].update(quiet="pass", txt="pass", sent="pass")
        out = self.collect(encode(form))
        self.assertEqual(out["coverage"]["han"], 1)
        self.assertEqual(out["coverage"]["spaced"], 1)
        self.assertEqual(out["coverage"]["latin"], 0)
        self.assertIn("quiet", out["missingChecks"])
        self.assertIn("sent", out["missingChecks"])
        self.assertNotIn("txt", out["missingChecks"])
        self.assertIn("pdf", out["missingChecks"])
        ev["mic"] = "real"
        self.assertNotIn("quiet", self.collect(encode(form))["missingChecks"])
        ev["date"] = None
        self.assertEqual(self.collect(encode(form))["coverage"]["han"], 0)
        self.assertEqual(pilot.exit_code(self.collect(encode(revised("rehearsal")))), 3)

    def test_windows_msi_reopen_uses_one_attempt_without_a_designated_device(self):
        form = revised()
        form.update(build="0.6.2", schema=pilot.BUILD_SCHEMA["0.6.2"], evidence=pilot.empty_evidence("0.6.2"))
        ev = form["evidence"]
        ev.update(date="2026-12-26", windows="win11-24h2", username="han", path="spaced",
                  machine="independent", catalogConfirmed=True)
        ev["checks"].update(dict.fromkeys(pilot.START_CHECKS, "pass"))
        form["tasks"]["first"].update(status="pass", problem=None, retry=None)

        self.assertNotIn("original", pilot.OPTIONS["machine"])
        for machine in ("independent", "other", "original"):  # Older forms can still be verified.
            with self.subTest(machine=machine):
                ev["machine"] = machine
                out = self.collect(encode(form))
                self.assertFalse(out["errors"])
                self.assertEqual(out["coverage"]["msiReopen"], 1)
                self.assertNotIn("original", out["coverage"])
                self.assertNotIn("original", out["missingContexts"])
                self.assertNotIn("original", out["trial"]["profiles"]["machine"])
                self.assertEqual(out["coverage"]["han"], int(machine == "independent"))
                self.assertFalse(out["releaseAuthorized"])
        ev["machine"] = "independent"
        first_only = copy.deepcopy(form)
        first_only["tasks"]["reopen"]["status"] = "untested"
        recovered = copy.deepcopy(form)
        recovered["record"] = str(uuid4())
        recovered["tasks"]["first"] = example()["tasks"]["first"]
        recovered["evidence"]["catalogConfirmed"] = False
        out = self.collect(encode(first_only), encode(recovered))
        self.assertEqual(out["coverage"]["msiReopen"], 0)
        self.assertIn("msiReopen", out["missingContexts"])
        self.assertIn("first", out["flagged"])
        self.assertEqual(out["missingFaultLogs"], 1)
        for patch in ({"purpose": "rehearsal"}, {"install": "exe-clean"}, {"install": "msi-upgrade"},
                      {"evidence": {**ev, "date": None}}, {"evidence": {**ev, "windows": "untested"}},
                      {"evidence": {**ev, "checks": {**ev["checks"], "wizard": "untested"}}}):
            with self.subTest(fields=tuple(patch)):
                self.assertEqual(self.collect(encode({**form, **patch}))["coverage"]["msiReopen"], 0)

    def test_patch_results_never_borrow_older_passes(self):
        old = example("trial")
        patch = revised()
        patch["build"] = "0.4.1"
        patch["tasks"]["reopen"]["status"] = "untested"
        patch["evidence"]["checks"]["pdf"] = "pass"
        out = self.collect(encode(old), encode(patch))
        self.assertNotIn("trial", out)
        self.assertEqual(pilot.exit_code(out), 3)
        self.assertEqual(out["versions"]["0.4.0"]["trial"]["tasks"]["reopen"]["pass"], 1)
        self.assertEqual(out["versions"]["0.4.1"]["trial"]["tasks"]["reopen"]["pass"], 0)
        self.assertIn("pdf", out["versions"]["0.4.0"]["missingChecks"])
        self.assertNotIn("pdf", out["versions"]["0.4.1"]["missingChecks"])
        self.assertEqual(pilot.exit_code(self.collect(encode({**old, "build": "0.4.1"}))), 2)
        self.assertEqual(pilot.exit_code(self.collect(encode({**patch, "build": "9.9.9"}))), 2)
        self.assertEqual(self.collect(encode(patch))["build"], "0.4.1")
        update = {**patch, "build": "0.4.2", "record": str(uuid4())}
        versions = self.collect(encode(old), encode(patch), encode(update))["versions"]
        self.assertEqual(set(versions), {"0.4.0", "0.4.1", "0.4.2"})
        self.assertEqual(versions["0.4.2"]["trial"]["tasks"]["reopen"]["pass"], 0)
        current = {**revised(), "build": "0.4.3"}
        result = self.collect(encode(update), encode(current))
        self.assertIn("versions", result)
        separate = result["versions"]
        self.assertEqual(separate["0.4.3"]["trial"]["tasks"]["reopen"]["pass"], 1)
        self.assertEqual(separate["0.4.2"]["trial"]["tasks"]["reopen"]["pass"], 0)

    def test_complete_synthetic_fixture_can_only_request_manual_review(self):
        # Exercise completeness logic with temporary examples, never save or submit trial evidence.
        records = []
        for machine, user, install in [
            ("independent", "latin", "msi-clean"), ("independent", "han", "exe-clean"),
            ("independent", "latin", "msi-upgrade"),
        ]:
            item = revised()
            item["install"] = install
            ev = item["evidence"]
            for row in item["tasks"].values():
                row.update(status="pass", problem=None, retry=None)
            ev.update(catalogConfirmed=True, windows="win11-24h2", username=user, path="spaced",
                      machine=machine, mic="real", selectedModel="gpt-4o",
                      actorSource="chatgpt-plan", actorModel="gpt-4o",
                      judgeSource="chatgpt-plan", judgeModel="gpt-4o")
            ev["checks"].update(dict.fromkeys(pilot.CHECKS, "pass"))
            records.append(item)
        out = self.collect(*map(encode, records))
        self.assertEqual(pilot.exit_code(out), 0)
        self.assertFalse(out["releaseAuthorized"])
        records[-1]["evidence"]["checks"]["history"] = "untested"
        out = self.collect(*map(encode, records))
        self.assertEqual(out["coverage"]["upgrade"], 0)
        self.assertEqual(pilot.exit_code(out), 3)

    def test_050_is_separate_and_does_not_change_old_receipts(self):
        older = [{**revised(), "build": f"0.4.{n}"} for n in range(4)]
        older[3]["evidence"]["checks"]["pdf"] = "pass"
        latest = current()
        mixed = self.collect(*map(encode, [*older, latest]))
        self.assertFalse(mixed["errors"])
        self.assertEqual(set(mixed["versions"]), {"0.4.0", "0.4.1", "0.4.2", "0.4.3", "0.5.0"})
        previous, new = (mixed["versions"][v] for v in ("0.4.3", "0.5.0"))
        self.assertNotIn("rewrite", previous["coverage"])
        self.assertNotIn("weakEvidence", previous["trial"]["checks"])
        self.assertIn("rewrite", new["missingContexts"])
        self.assertIn("weakEvidence", new["missingChecks"])
        self.assertIn("rotation", new["missingChecks"])
        self.assertIn("pdf", new["missingChecks"])
        self.assertNotIn("pdf", previous["missingChecks"])

    def test_rewrite_needs_one_real_confirmed_and_cited_review(self):
        form = current()
        ev = form["evidence"]
        ev.update(rewriteSource="chatgpt-plan", judgeSource="mock")
        ev["checks"].update(rewriteLocal="pass", rewriteConsent="pass", rewriteEvidence="pass",
                            rewriteUnscored="pass", rewriteMissing="pass", weakEvidence="pass",
                            weakCorrection="pass", rotation="pass")
        for source in ("chatgpt-plan", "openai-compatible"):
            ev["rewriteSource"] = source
            out = self.collect(encode(form))
            self.assertFalse(out["errors"])
            self.assertEqual(out["coverage"]["rewrite"], 1)
            self.assertEqual(out["coverage"]["subscription"], 0)
            self.assertEqual(out["trial"]["profiles"]["rewriteSource"], {source: 1})
            self.assertNotIn("weakCorrection", out["missingChecks"])
            self.assertNotIn("rotation", out["missingChecks"])
            self.assertFalse(out["releaseAuthorized"])
        for patch in ({"purpose": "rehearsal"}, {"evidence": {**ev, "date": None}}):
            self.assertEqual(self.collect(encode({**form, **patch}))["coverage"]["rewrite"], 0)
        for missing in ("rewriteConsent", "rewriteEvidence", "rewriteUnscored"):
            ev["checks"][missing] = "untested"
            self.assertEqual(self.collect(encode(form))["coverage"]["rewrite"], 0)
            ev["checks"][missing] = "pass"
        second = copy.deepcopy(form)
        second["record"] = str(uuid4())
        second["evidence"]["checks"]["rewriteConsent"] = "untested"
        ev["checks"]["rewriteEvidence"] = "untested"
        self.assertEqual(self.collect(encode(form), encode(second))["coverage"]["rewrite"], 0)

    def test_only_local_judge_can_verify_offline_weak_behavior(self):
        form = current()
        ev = form["evidence"]
        ev.update(judgeSource="chatgpt-plan", judgeModel="gpt-4o")
        ev["checks"].update(judge="pass", weakEvidence="pass", weakCorrection="pass",
                            rewriteConsent="pass", rewriteEvidence="pass", rewriteUnscored="pass")
        for source in ("mock", "unknown", "local", "untested"):
            ev["rewriteSource"] = source
            out = self.collect(encode(form))
            self.assertFalse(out["errors"])
            self.assertEqual(out["coverage"]["rewrite"], 0)
            for name in ("rewriteConsent", "rewriteEvidence", "weakEvidence", "weakCorrection"):
                self.assertIn(name, out["missingChecks"])
        ev["checks"]["rotation"] = "issue"
        self.assertIn("rotation", self.collect(encode(form))["flagged"])

    def test_050_rejects_unsolicited_content_and_incompatible_formats(self):
        new, old = current(), revised()
        bad = [{**new, "build": "0.4.3"}, {**new, "schema": "pilot-feedback/2"},
               {**old, "build": "0.5.0"}, {**new, "evidence": old["evidence"]}]
        for key in ("draft", "screenshot", "account", "rewriteSource", "serviceOrigin", "planId"):
            bad.append({**new, "evidence": {**new["evidence"], key: "private-sentinel"}})
        out = self.collect(*map(encode, bad))
        self.assertEqual(len(out["errors"]), len(bad))
        self.assertNotIn("private-sentinel", json.dumps(out))

    def test_051_patch_evidence_is_versioned_and_cannot_promote_a_rehearsal(self):
        patch = current("rehearsal")
        patch.update(build="0.5.1", schema="pilot-feedback/4")
        names = ["summaryPrivacy", "openingEvidence", "personalAction", "teamAttribution"]
        patch["evidence"]["checks"].update(dict.fromkeys(names, "pass"))
        patch["evidence"]["judgeSource"] = "mock"
        old = current()
        both = self.collect(encode(old), encode(patch))
        self.assertFalse(both["errors"])
        previous, latest = (both["versions"][b] for b in ("0.5.0", "0.5.1"))
        self.assertEqual(len(previous["qualifyingChecks"]), 44)
        self.assertEqual(len(latest["qualifyingChecks"]), 48)
        self.assertEqual(latest["trial"]["records"], 0)
        self.assertEqual(latest["coverage"]["rewrite"], 0)
        self.assertIn("personalAction", latest["missingChecks"])
        self.assertNotIn("summaryPrivacy", latest["missingChecks"])
        patch["purpose"] = "trial"
        valid = self.collect(encode(patch))
        self.assertEqual(valid["qualifyingChecks"]["openingEvidence"], 1)
        self.assertNotIn("teamAttribution", valid["missingChecks"])
        self.assertFalse(valid["releaseAuthorized"])
        patch["evidence"]["judgeSource"] = "unknown"
        self.assertIn("openingEvidence", self.collect(encode(patch))["missingChecks"])
        for bad in ({**old, "build": "0.5.1"}, {**patch, "build": "0.5.0"},
                    {**patch, "evidence": old["evidence"]}, {**patch, "build": []}):
            self.assertTrue(self.collect(encode(bad))["errors"])

    def test_052_version_isolation_and_closed_fields(self):
        old = revised()
        old.update(schema="pilot-feedback/4", build="0.5.1", evidence=pilot.empty_evidence("0.5.1"))
        new = paired("rehearsal")
        combined = self.collect(encode(old), encode(new))
        self.assertFalse(combined["errors"])
        before, after = (combined["versions"][v] for v in ("0.5.1", "0.5.2"))
        self.assertEqual([len(g["qualifyingChecks"]) for g in (before, after)], [48, 52])
        self.assertNotIn("quoteRelation", before["trial"]["profiles"])
        self.assertNotIn("pairedQuotes", before["missingChecks"])
        self.assertEqual(after["rehearsal"]["profiles"]["quoteRelation"], {"changed": 1})
        self.assertEqual(after["qualifyingChecks"]["pairedQuotes"], 0)
        self.assertFalse(after["releaseAuthorized"])
        invalid = [{**new, "schema": old["schema"]}, {**new, "build": old["build"]},
                   {**new, "evidence": old["evidence"]}, {**old, "evidence": new["evidence"]}]
        for field in ("quoteRelation", "fallbackAt", "judgeConflict", "quote", "reply", "modelOutput"):
            invalid.append({**new, "evidence": {**new["evidence"], field: "private-sentinel"}})
        out = self.collect(*(encode(record) for record in invalid))
        self.assertEqual(len(out["errors"]), len(invalid))
        self.assertNotIn("private-sentinel", json.dumps(out))

    def test_052_pair_requires_real_consent_both_quotes_and_same_record(self):
        form = paired()
        ev = form["evidence"]
        for relation in ("same", "changed"):
            ev["quoteRelation"] = relation
            out = self.collect(encode(form))
            self.assertEqual(out["qualifyingChecks"]["pairedQuotes"], 1)
            self.assertEqual(out["qualifyingChecks"]["vagueContrast"], 1)
        for patch in ({"quoteRelation": "missing"}, {"rewriteSource": "mock"}, {"date": None},
                      {"judgeSource": "unknown"}):
            out = self.collect(encode({**form, "evidence": {**ev, **patch}}))
            self.assertEqual(out["qualifyingChecks"]["pairedQuotes"], 0)
        second = paired()
        second["evidence"]["checks"]["pairedQuotes"] = "untested"
        ev["checks"]["rewriteConsent"] = "untested"
        self.assertEqual(self.collect(encode(form), encode(second))["qualifyingChecks"]["pairedQuotes"], 0)
        ev["judgeSource"] = "unknown"
        self.assertEqual(self.collect(encode(form))["qualifyingChecks"]["vagueContrast"], 0)

    def test_052_conditional_events_are_separate_from_clean_model_coverage(self):
        form = paired()
        ev = form["evidence"]
        ev.update(actorSource="chatgpt-plan", judgeSource="chatgpt-plan",
                  actorModel="gpt-4o", judgeModel="gpt-4o", selectedModel="gpt-4o")
        ev["checks"].update(dict.fromkeys(pilot.MODEL_CHECKS, "pass"), sameGroup="pass")
        clean = self.collect(encode(form))
        self.assertEqual(clean["coverage"]["subscription"], 1)
        self.assertNotIn("fallbackIsolation", clean["missingChecks"])
        self.assertNotIn("disagreementAbstention", clean["missingChecks"])
        ev.update(fallbackAt="later", judgeConflict="seen")
        pending = self.collect(encode(form))
        self.assertIn("fallbackIsolation", pending["missingChecks"])
        self.assertIn("disagreementAbstention", pending["missingChecks"])
        self.assertEqual(pending["coverage"]["subscription"], 0)
        self.assertEqual(pending["coverage"]["growth"], 0)
        ev["checks"].update(fallbackIsolation="pass", disagreementAbstention="pass")
        done = self.collect(encode(form))
        for key in ("fallbackIsolation", "disagreementAbstention"):
            self.assertEqual(done["qualifyingChecks"][key], 1)
        ev.update(actorSource="script", actorModel="untested", fallbackAt="first",
                  judgeSource="mock", judgeModel="untested")
        ev["checks"].update(actor="untested", judge="untested")
        done = self.collect(encode(form))
        self.assertEqual(done["qualifyingChecks"]["fallbackIsolation"], 1)
        self.assertEqual(done["qualifyingChecks"]["disagreementAbstention"], 0)

    def test_053_reuses_052_contract_without_sharing_evidence(self):
        previous = paired()
        latest = paired("rehearsal")
        latest["build"] = "0.5.3"
        latest["evidence"]["quoteRelation"] = "same"
        result = self.collect(encode(previous), encode(latest))
        self.assertFalse(result["errors"])
        self.assertEqual(pilot.empty_evidence("0.5.2"), pilot.empty_evidence("0.5.3"))
        old, new = (result["versions"][v] for v in ("0.5.2", "0.5.3"))
        self.assertEqual(len(new["qualifyingChecks"]), 52)
        self.assertEqual(old["qualifyingChecks"]["pairedQuotes"], 1)
        self.assertEqual(new["rehearsal"]["profiles"]["quoteRelation"], {"same": 1})
        self.assertEqual(new["trial"]["records"], 0)
        self.assertFalse(any(new["qualifyingChecks"].values()))
        self.assertFalse(new["releaseAuthorized"])
        self.assertTrue(self.collect(encode({**latest, "schema": "pilot-feedback/4"}))["errors"])

    def test_054_hints_do_not_change_fields_or_borrow_prior_trial_coverage(self):
        older = paired()
        older["build"] = "0.5.3"
        latest = paired("rehearsal")
        latest["build"] = "0.5.4"
        latest["tasks"]["assessment"] = {"status": "issue", "problem": "no-evidence", "retry": "repeated"}
        self.assertEqual(pilot.empty_evidence("0.5.4"), pilot.empty_evidence("0.5.3"))
        result = self.collect(encode(older), encode(latest), encode(latest))
        self.assertFalse(result["errors"])
        self.assertEqual(len(result["duplicates"]), 1)
        before, after = (result["versions"][v] for v in ("0.5.3", "0.5.4"))
        self.assertEqual(before["qualifyingChecks"]["pairedQuotes"], 1)
        self.assertEqual(after["trial"]["records"], 0)
        self.assertEqual(after["rehearsal"]["tasks"]["assessment"]["problems"]["no-evidence"]["repeated"], 1)
        self.assertEqual(len(after["qualifyingChecks"]), 52)
        self.assertFalse(any(after["qualifyingChecks"].values()))
        self.assertFalse(after["releaseAuthorized"])
        self.assertEqual(pilot.exit_code(after), 3)
        self.assertEqual(pilot.exit_code(self.collect(encode({**latest, "schema": "pilot-feedback/4"}))), 2)
        latest["evidence"]["checks"]["earlySubmission"] = "pass"
        self.assertEqual(pilot.exit_code(self.collect(encode(latest))), 2)

    def test_055_separates_observed_conflicts_by_release_and_purpose(self):
        prior = {**paired(), "build": "0.5.4"}
        trial = {**paired(), "build": "0.5.5"}
        practice = {**paired("rehearsal"), "build": "0.5.5"}
        for record in (prior, practice):
            record["evidence"].update(judgeConflict="seen", judgeSource="openai-compatible", judgeModel="gpt-4o")
            record["evidence"]["checks"].update(judge="pass", disagreementAbstention="pass")
        result = self.collect(*map(encode, (prior, trial, practice, practice)))
        self.assertFalse(result["errors"])
        self.assertEqual(len(result["duplicates"]), 1)
        self.assertEqual(pilot.empty_evidence("0.5.5"), pilot.empty_evidence("0.5.4"))
        before, after = (result["versions"][v] for v in ("0.5.4", "0.5.5"))
        self.assertEqual(len(after["qualifyingChecks"]), 52)
        self.assertEqual(before["qualifyingChecks"]["disagreementAbstention"], 1)
        self.assertEqual(after["rehearsal"]["profiles"]["judgeConflict"], {"seen": 1})
        self.assertEqual(after["trial"]["profiles"]["judgeConflict"], {"none": 1})
        self.assertEqual(after["qualifyingChecks"]["disagreementAbstention"], 0)
        self.assertNotIn("disagreementAbstention", after["missingChecks"])
        self.assertFalse(after["releaseAuthorized"])
        trial["evidence"]["judgeConflict"] = "seen"
        self.assertIn("disagreementAbstention", self.collect(encode(trial))["missingChecks"])
        self.assertEqual(pilot.exit_code(self.collect(encode({**trial, "schema": "pilot-feedback/4"}))), 2)
        trial["evidence"]["levels"] = [1, 5]
        self.assertEqual(pilot.exit_code(self.collect(encode(trial))), 2)

    def test_056_preserves_fields_and_keeps_progress_and_source_issues_local_to_the_record(self):
        prior = {**paired(), "build": "0.5.5"}
        trial = {**paired(), "build": "0.5.6"}
        rehearsal = {**paired("rehearsal"), "build": "0.5.6"}
        trial["tasks"]["assessment"] = {"status": "issue", "problem": "stuck", "retry": "recovered"}
        trial["tasks"]["deep"] = {"status": "issue", "problem": "source", "retry": "not-retried"}
        rehearsal["tasks"]["assessment"] = {"status": "issue", "problem": "no-evidence", "retry": "repeated"}
        self.assertEqual(pilot.empty_evidence("0.5.6"), pilot.empty_evidence("0.5.5"))
        result = self.collect(*map(encode, (prior, trial, rehearsal, rehearsal)))
        self.assertFalse(result["errors"])
        self.assertEqual(len(result["duplicates"]), 1)
        before, after = (result["versions"][v] for v in ("0.5.5", "0.5.6"))
        self.assertEqual(len(after["qualifyingChecks"]), 52)
        self.assertEqual(before["trial"]["tasks"]["assessment"]["issue"], 0)
        self.assertEqual(after["trial"]["tasks"]["deep"]["problems"]["source"]["not-retried"], 1)
        observed = after["trial"]["tasks"]["assessment"]["problems"]
        self.assertEqual(set(observed), {"stuck"})
        self.assertEqual(observed["stuck"]["recovered"], 1)
        simulated = after["rehearsal"]["tasks"]["assessment"]["problems"]
        self.assertEqual(set(simulated), {"no-evidence"})
        self.assertEqual(simulated["no-evidence"]["repeated"], 1)
        self.assertFalse(after["releaseAuthorized"])
        for field in ("elapsedSeconds", "actorEndpointScope", "candidateRefs", "quote"):
            rec = {**trial, "evidence": {**trial["evidence"], field: "private-sentinel"}}
            self.assertEqual(pilot.exit_code(self.collect(encode(rec))), 2)

    def test_growth_checks_only_count_same_trial_with_external_judge_and_no_fallback(self):
        form = revised()
        ev = pilot.empty_evidence("0.6.0")
        form.update(build="0.6.0", schema="pilot-feedback/6", evidence=ev)
        ev.update(date="2026-12-26", judgeSource="openai-compatible", judgeModel="deepseek-v4-pro",
                  fallbackAt="none", actorSource="openai-compatible", actorModel="deepseek-flash")
        keys = {"pairedGrade", "pairedTurn", "pairedDraft", "pairedReset"}
        ev["checks"].update(dict.fromkeys(keys, "pass"), actor="pass", judge="pass", sameGroup="pass")
        out = self.collect(encode(form))
        self.assertFalse(out["errors"])
        self.assertFalse(out["releaseAuthorized"])
        for key in keys:
            self.assertEqual(out["qualifyingChecks"][key], 1)
        for patch in [{"fallbackAt": "later"}, {"fallbackAt": "untested"}, {"date": None},
                      {"checks": {**ev["checks"], "sameGroup": "untested"}},
                      {"judgeSource": "mock", "judgeModel": "untested", "checks": {**ev["checks"], "judge": "untested"}}]:
            record = {**form, "evidence": {**ev, **patch}}
            rejected = self.collect(encode(record))
            self.assertFalse(rejected["errors"])
            self.assertTrue(keys.issubset(rejected["missingChecks"]))
        self.assertTrue(keys.issubset(self.collect(encode({**form, "purpose": "rehearsal"}))["missingChecks"]))
        self.assertTrue(self.collect(encode({**form, "build": "0.5.9", "schema": "pilot-feedback/5"}))["errors"])
        earlier = paired()
        earlier["build"] = "0.5.9"
        multi = self.collect(encode(earlier), encode(form))
        self.assertFalse(multi["errors"])
        self.assertEqual(len(multi["versions"]["0.5.9"]["qualifyingChecks"]), 52)
        self.assertEqual(len(multi["versions"]["0.6.0"]["qualifyingChecks"]), 56)

    def test_service_label_patch_keeps_previous_trial_records_separate(self):
        forms = []
        for version in ("0.6.0", "0.6.1", "0.6.2", "0.6.3"):
            form = revised()
            form.update(build=version, schema="pilot-feedback/6", evidence=pilot.empty_evidence(version))
            form["evidence"]["checks"]["pairedTurn"] = "pass"
            forms.append(encode(form))
        report = self.collect(*forms)
        self.assertFalse(report["errors"])
        self.assertEqual(set(report["versions"]), {"0.6.0", "0.6.1", "0.6.2", "0.6.3"})
        for version in report["versions"].values():
            self.assertEqual(len(version["qualifyingChecks"]), 56)
            self.assertEqual(version["qualifyingChecks"]["pairedTurn"], 0)

    def test_direct_source_needs_one_dated_report_and_verified_replies(self):
        form = revised()
        form.update(build="0.6.4", schema="pilot-feedback/7", evidence=pilot.empty_evidence("0.6.4"))
        form["tasks"]["assessment"]["status"] = "pass"
        ev = form["evidence"]
        ev.update(date="2026-12-26", reportRoute="deepseek", fallbackAt="none",
                  actorSource="openai-compatible", judgeSource="openai-compatible",
                  actorModel="deepseek-flash", judgeModel="deepseek-v4-pro")
        ev["checks"].update(actor="pass", judge="pass", routeVerified="pass")
        result = self.collect(encode(form))
        self.assertFalse(result["errors"])
        self.assertEqual(result["coverage"]["deepseek"], 1)
        self.assertEqual(result["coverage"]["subscription"], 0)
        self.assertFalse(result["releaseAuthorized"])
        self.assertIn("readAloud", result["missingChecks"])
        self.assertEqual(len(result["qualifyingChecks"]), 58)
        for key, value in (("reportRoute", "compatible"), ("reportRoute", "mixed"), ("reportRoute", "unknown"),
                           ("reportRoute", "chatgpt"), ("reportRoute", "untested"), ("fallbackAt", "later"),
                           ("fallbackAt", "unknown"), ("fallbackAt", "untested"), ("date", None),
                           ("actorModel", "gpt-4o"), ("judgeModel", "gpt-4o")):
            with self.subTest(key=key, value=value):
                copy = json.loads(json.dumps(form))
                copy["evidence"][key] = value
                result = self.collect(encode(copy))
                self.assertIn("deepseek", result["missingContexts"])
                if value == "compatible":
                    self.assertEqual(result["deepseekApiReports"], 1)
        form["purpose"] = "rehearsal"
        self.assertEqual(self.collect(encode(form))["coverage"]["deepseek"], 0)
        form["purpose"] = "trial"
        ev["checks"]["routeVerified"] = "untested"
        incomplete = encode(form)
        form["record"] = str(uuid4())
        ev["checks"]["routeVerified"] = "pass"
        form["tasks"]["assessment"]["status"] = "untested"
        self.assertEqual(self.collect(incomplete, encode(form))["coverage"]["deepseek"], 0)
        ev["reportRoute"] = "private-sentinel"
        self.assertTrue(self.collect(encode(form))["errors"])

    def test_subscription_requires_report_label_only_in_new_form(self):
        form = revised()
        form["tasks"]["assessment"]["status"] = "pass"
        for build in ("0.6.3", "0.6.4", "0.6.5", "0.6.6", "0.6.7", "0.6.8", "0.6.9", "0.7.0", "0.7.1", "0.7.2"):
            form.update(build=build, schema=pilot.BUILD_SCHEMA[build], evidence=pilot.empty_evidence(build))
            ev = form["evidence"]
            ev.update(date="2026-12-26", fallbackAt="none", selectedModel="gpt-4o",
                      actorSource="chatgpt-plan", actorModel="gpt-4o", judgeSource="chatgpt-plan", judgeModel="gpt-4o")
            ev["checks"].update(dict.fromkeys(pilot.MODEL_CHECKS, "pass"))
            result = self.collect(encode(form))
            if build == "0.6.3":
                self.assertNotIn("reportRoute", ev)
                self.assertNotIn("deepseek", result["coverage"])
                self.assertEqual(result["coverage"]["subscription"], 1)
                continue
            self.assertEqual(result["coverage"]["subscription"], 0)
            ev.update(reportRoute="chatgpt")
            ev["checks"]["routeVerified"] = "pass"
            self.assertEqual(self.collect(encode(form))["coverage"]["subscription"], 1)
            ev["fallbackAt"] = "unknown"
            self.assertEqual(self.collect(encode(form))["coverage"]["subscription"], 0)

    def test_catalog_matches_offline_html_and_no_storage(self):
        html = Path(__file__).with_name("pilot-feedback.html").read_text(encoding="utf-8")
        raw = re.search(r'<script id="catalog" type="application/json">([\s\S]+?)</script>', html)
        self.assertIsNotNone(raw)
        catalog = json.loads(raw[1])
        self.assertEqual(set(catalog), set(pilot.TASKS))
        for key, spec in catalog.items():
            self.assertEqual(spec["name"], pilot.TASKS[key][0])
            self.assertEqual(spec["problems"], pilot.TASKS[key][1])
        self.assertNotRegex(html, r"localStorage|sessionStorage|indexedDB|fetch\(|sendBeacon|https?://")
        self.assertIn("connect-src 'none'", html)
        spec = json.loads(re.search(r'<script id="evidence-spec" type="application/json">([\s\S]+?)</script>', html)[1])
        for build in pilot.BUILDS:
            checks = {k: v for s in spec["sections"] if "builds" not in s or build in s["builds"]
                      for k, v in s["checks"].items()}
            self.assertEqual(pilot.empty_evidence(build)["checks"].keys(), checks.keys())
            self.assertEqual(checks, {k: pilot.ALL_CHECKS[k] for k in checks})
            fields = {k for s in spec["sections"] if "builds" not in s or build in s["builds"]
                      for k in s["fields"]}
            self.assertEqual(fields, set(pilot.empty_evidence(build)) - {"date", "catalogConfirmed", "checks"})
        self.assertEqual(re.findall(r'<option selected>([\d.]+)</option>', html), ["0.7.2"])
        self.assertEqual(re.findall(r'<option(?: selected)?>([\d.]+)</option>', html), list(reversed(pilot.BUILDS)))
        self.assertIn("评语待核对", html)
        self.assertIn("进度更新", html)
        self.assertEqual(set(spec["models"]), set(pilot.MODELS))
        for k, (_, values) in spec["fields"].items():
            if k in pilot.OBSERVATIONS:
                self.assertEqual(values, pilot.OBSERVATIONS[k][1])
            else:
                self.assertEqual(set(values), set(pilot.REWRITE_SOURCE if k == "rewriteSource" else pilot.OPTIONS[k]))


if __name__ == "__main__":
    unittest.main()
