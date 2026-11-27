"""Offline regression tests: no Claude, Magpie, account or network calls."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import continuity as c

FAKE = r'''
import json, pathlib, sys, time
args = sys.argv[1:]
session = args[args.index('--session-id') + 1]
prompt = sys.stdin.read()
if 'SIMULATE_PARALLEL' in prompt:
    started = time.monotonic()
    time.sleep(0.6)
    pathlib.Path('fake-timing.json').write_text(json.dumps({'start': started, 'end': time.monotonic()}))
if 'SIMULATE_TIMEOUT' in prompt:
    time.sleep(20)
if 'SIMULATE_MAX_TURNS' in prompt:
    print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'partial evidence'}]}}))
    print(json.dumps({'type': 'result', 'subtype': 'error_max_turns', 'is_error': True, 'session_id': session}))
    sys.exit(1)
if 'SIMULATE_RATE_LIMIT' in prompt:
    print(json.dumps({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True,
                      'errors': ['rate_limit 429'], 'session_id': session}))
    sys.exit(1)
if 'SIMULATE_BAD_SCHEMA' in prompt:
    cp = {'status': 'done'}
else:
    more = 'TWO_SLICES' in prompt and 'FAKE_STEP_1' not in prompt
    cp = {'status': 'continue' if more else 'done', 'summary': 'offline verified step',
          'plan': '# Plan\n- [x] fake completed', 'progress': '# Progress\nFAKE_STEP_1',
          'handoff': '# Handoff\nFAKE_STEP_1 next inspect test fixture'}
result = {'type': 'result', 'subtype': 'success', 'is_error': False,
          'session_id': session, 'structured_output': cp}
if 'SIMULATE_PERMISSION_DENIAL' in prompt:
    result['permission_denials'] = [{'tool_name': 'Bash'}]
print(json.dumps(result))
'''


class Tests(unittest.TestCase):
    def setUp(self):
        # Stay inside the workspace on restrictive Windows environments.
        scratch = Path(__file__).resolve().parents[2] / ".local" / "continuity-tests"
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="case-", dir=scratch)
        self.root = Path(self.temp.name)
        self.fake = self.root / "fake_claude.py"
        self.fake.write_text(FAKE, encoding="utf-8")
        self.real_popen = subprocess.Popen

    def tearDown(self):
        self.temp.cleanup()

    def args(self, **changes):
        values = dict(config=None, goal="TWO_SLICES", task="main", workers=1, max_turns=30,
                      max_sessions=4, timeout=10, dry_run=False, claude=sys.executable,
                      model=None, retry_failed=False, resume=False)
        return argparse.Namespace(**{**values, **changes})

    @contextlib.contextmanager
    def fake_claude(self):
        commands = []
        def launch(command, **kwargs):
            if command[0] != sys.executable:
                return self.real_popen(command, **kwargs)
            commands.append(command)
            return self.real_popen([sys.executable, str(self.fake), *command[1:]], **kwargs)
        with mock.patch.object(c.subprocess, "Popen", side_effect=launch), \
             contextlib.redirect_stdout(io.StringIO()):
            yield commands

    def task(self, goal="test"):
        return {"id": "main", "goal": goal, "cwd": str(self.root),
                "allowed_tools": list(c.DEFAULT_TOOLS), "read_only": False}

    def test_two_fresh_sessions_resume_documents_and_skip_done(self):
        with self.fake_claude() as commands:
            self.assertEqual(c.run(self.root, self.args()), 0)
            self.assertEqual(c.run(self.root, self.args()), 0)
        self.assertEqual(len(commands), 2)
        ids = [cmd[cmd.index("--session-id") + 1] for cmd in commands]
        self.assertNotEqual(ids[0], ids[1])
        folder = c.runtime(self.root) / "tasks" / "main"
        state = c.read_json(folder / "state.json")
        self.assertEqual((state["attempts"], state["checkpoints"], state["status"]), (2, 2, "done"))
        prompts = sorted(folder.glob("sessions/*/prompt.md"))
        self.assertNotIn("FAKE_STEP_1", prompts[0].read_text(encoding="utf-8"))
        self.assertIn("FAKE_STEP_1", prompts[1].read_text(encoding="utf-8"))
        for name in c.DOCS:
            self.assertTrue((folder / name).exists())
        self.assertTrue(all("--continue" not in cmd and "--resume" not in cmd for cmd in commands))

    def test_cap_then_next_invocation_continues(self):
        with self.fake_claude() as commands:
            self.assertEqual(c.run(self.root, self.args(max_sessions=1)), 2)
            self.assertEqual(c.run(self.root, self.args()), 0)
        self.assertEqual(len(commands), 2)

    def test_error_schema_not_marked_done(self):
        with self.fake_claude():
            self.assertEqual(c.run(self.root, self.args(goal="SIMULATE_BAD_SCHEMA")), 2)
        state = c.read_json(c.runtime(self.root) / "tasks/main/state.json")
        self.assertEqual(state["status"], "error")

    def test_429_stops_without_new_session_retry(self):
        with self.fake_claude() as commands:
            self.assertEqual(c.run(self.root, self.args(goal="SIMULATE_RATE_LIMIT")), 2)
        self.assertEqual(len(commands), 1)
        self.assertTrue((c.runtime(self.root) / "tasks/main/RECOVERY.md").exists())

    def test_turn_cap_rolls_over_but_unverified_loops_are_bounded(self):
        with self.fake_claude() as commands:
            self.assertEqual(c.run(self.root, self.args(goal="SIMULATE_MAX_TURNS", max_sessions=8)), 2)
        self.assertEqual(len(commands), 3)
        folder = c.runtime(self.root) / "tasks/main"
        self.assertEqual(c.read_json(folder / "state.json")["status"], "error")
        self.assertIn("partial evidence", (folder / "RECOVERY.md").read_text(encoding="utf-8"))

    def test_permission_denied_overrides_claim_of_completion(self):
        with self.fake_claude():
            self.assertEqual(c.run(self.root, self.args(goal="SIMULATE_PERMISSION_DENIAL")), 2)
        self.assertEqual(c.read_json(c.runtime(self.root) / "tasks/main/state.json")["status"], "blocked")

    def test_non_blocking_skill_websearch_denials_do_not_block_completion(self):
        old_fake = self.fake.read_text(encoding="utf-8")
        patched = old_fake.replace(
            "[{'tool_name': 'Bash'}]",
            "[{'tool_name': 'Skill'}, {'tool_name': 'WebSearch'}]",
        )
        self.fake.write_text(patched, encoding="utf-8")
        with self.fake_claude():
            self.assertEqual(c.run(self.root, self.args(goal="SIMULATE_PERMISSION_DENIAL")), 0)
        self.assertEqual(c.read_json(c.runtime(self.root) / "tasks/main/state.json")["status"], "done")

    def test_timeout_terminates_child_and_records_evidence(self):
        with self.fake_claude() as commands:
            self.assertEqual(c.run(self.root, self.args(goal="SIMULATE_TIMEOUT", timeout=1)), 2)
        self.assertEqual(len(commands), 1)
        self.assertIn("超时", c.read_text(c.runtime(self.root) / "tasks/main/RECOVERY.md"))

    def test_parallel_isolation_and_dependency(self):
        config = self.root / "tasks.json"
        tasks = []
        for tid in ("a", "b", "review"):
            (self.root / tid).mkdir()
            tasks.append({"id": tid, "goal": "SIMULATE_PARALLEL", "cwd": tid,
                          "depends_on": ["a", "b"] if tid == "review" else []})
        c.write_json(config, {"tasks": tasks})
        with self.fake_claude() as commands:
            self.assertEqual(c.run(self.root, self.args(config=str(config), goal=None, workers=2)), 0)
        self.assertEqual(len(commands), 3)
        self.assertTrue(all(c.read_json(c.runtime(self.root) / "tasks" / tid / "state.json")["status"] == "done"
                            for tid in ("a", "b", "review")))
        review = c.read_json(c.runtime(self.root) / "tasks/review/state.json")
        self.assertIn("review", review["cwd"])
        timing = {tid: c.read_json(self.root / tid / "fake-timing.json") for tid in ("a", "b", "review")}
        self.assertLess(max(timing["a"]["start"], timing["b"]["start"]),
                        min(timing["a"]["end"], timing["b"]["end"]))
        self.assertGreaterEqual(timing["review"]["start"], max(timing["a"]["end"], timing["b"]["end"]))
        prompt = next((c.runtime(self.root) / "tasks/review/sessions").glob("*/prompt.md"))
        self.assertIn("已完成的依赖任务 a", c.read_text(prompt, 100000))
        self.assertIn("已完成的依赖任务 b", c.read_text(prompt, 100000))

    def test_overlapping_parallel_directories_rejected(self):
        (self.root / "sub").mkdir()
        with self.assertRaisesRegex(ValueError, "重叠"):
            c.check_directories([{"id": "a", "cwd": str(self.root)},
                                 {"id": "b", "cwd": str(self.root / "sub")}], 2)

    def test_cycles_unknown_dependencies_and_traversal_rejected(self):
        config = self.root / "tasks.json"
        for tasks in ([{"id": "../a", "goal": "g"}],
                      [{"id": "a", "goal": "g", "depends_on": ["missing"]}],
                      [{"id": "a", "goal": "g", "depends_on": ["b"]},
                       {"id": "b", "goal": "g", "depends_on": ["a"]}]):
            c.write_json(config, {"tasks": tasks})
            with self.assertRaises(ValueError):
                c.load_tasks(self.root, self.args(config=str(config), goal=None))

    def test_install_preserves_settings_is_idempotent_and_backed_up(self):
        path = self.root / ".claude/settings.local.json"
        prior = {"env": {"TEST": "preserve"}, "permissions": {"allow": ["Read"]},
                 "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "old-hook"}]}]}}
        c.write_json(path, prior)
        with contextlib.redirect_stdout(io.StringIO()):
            c.install(self.root)
            c.install(self.root)
        saved = c.read_json(path)
        self.assertEqual(saved["env"], prior["env"])
        self.assertEqual(saved["permissions"], prior["permissions"])
        self.assertEqual(len(saved["hooks"]["Stop"]), 2)
        self.assertEqual(len(list((c.runtime(self.root) / "backups").glob("*.json"))), 1)

    def test_stop_hook_checks_each_turn_and_avoids_infinite_block(self):
        data = {"session_id": "test-session", "hook_event_name": "SessionStart"}
        result = c.handle_hook(data, self.root)
        self.assertIn("additionalContext", result["hookSpecificOutput"])
        c.handle_hook({**data, "hook_event_name": "UserPromptSubmit"}, self.root)
        stop = {**data, "hook_event_name": "Stop", "stop_hook_active": False}
        self.assertEqual(c.handle_hook(stop, self.root)["decision"], "block")
        self.assertNotIn("decision", c.handle_hook({**stop, "stop_hook_active": True}, self.root))
        folder = c.runtime(self.root) / "desktop/test-session"
        self.assertFalse(c.read_json(folder / "session.json")["checkpoint_ok"])
        for name in c.DOCS:
            c.atomic(folder / name, f"# {name}\n\nupdated and tested content with evidence")
        c.handle_hook(stop, self.root)
        self.assertTrue(c.read_json(folder / "session.json")["checkpoint_ok"])
        self.assertEqual(c.read_json(folder.parent / "latest.json")["session_id"], "test-session")
        c.handle_hook({**data, "session_id": "fresh-session"}, self.root)
        self.assertIn("updated and tested", c.read_text(folder.parent / "fresh-session/PLAN.md"))

    def test_atomic_snapshot_repairs_interrupted_document_projection(self):
        folder = c.runtime(self.root) / "tasks/main"
        task = self.task()
        state = c.initialize_task(folder, task)
        checkpoint = {"status": "continue", "summary": "s", "plan": "p", "progress": "r", "handoff": "h"}
        state = c.save_checkpoint(folder, state, checkpoint, "unique")
        c.atomic(folder / "PLAN.md", "corrupted projection")
        c.initialize_task(folder, task)
        self.assertEqual(c.read_text(folder / "PLAN.md"), c.read_text(folder / state["current_snapshot"] / "PLAN.md"))

    def test_stop_marker_requires_explicit_resume(self):
        c.atomic(c.runtime(self.root) / "STOP", "stop")
        with self.fake_claude():
            with self.assertRaisesRegex(ValueError, "停止标记"):
                c.run(self.root, self.args())
            self.assertEqual(c.run(self.root, self.args(resume=True)), 0)

    def test_kernel_lock_prevents_duplicate_controller(self):
        path = self.root / "runner.lock"
        with c.lock(path):
            with self.assertRaises(RuntimeError):
                with c.lock(path):
                    self.fail("duplicate lock")
        with c.lock(path):
            pass

    def test_dry_run_does_not_launch_or_write_state(self):
        with mock.patch.object(c.subprocess, "Popen", side_effect=AssertionError("must not launch")), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(c.run(self.root, self.args(dry_run=True)), 0)
        self.assertFalse(c.runtime(self.root).exists())

    def test_changed_goal_cannot_reuse_another_task_handoff(self):
        folder = c.runtime(self.root) / "tasks/main"
        c.initialize_task(folder, self.task("old goal"))
        with self.assertRaisesRegex(ValueError, "新的任务 ID"):
            c.initialize_task(folder, self.task("new goal"))


if __name__ == "__main__":
    unittest.main()
