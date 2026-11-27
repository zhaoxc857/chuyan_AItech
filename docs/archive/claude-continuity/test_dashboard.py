"""Offline tests for the localhost real-time web monitoring & control workbench."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

import autopilot as a
import continuity as c
import dashboard as db
import launcher


class DashboardTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[2] / ".local/dashboard-tests"
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="dash-", dir=scratch)
        self.root = Path(self.temp.name)
        (self.root / "docs").mkdir()
        (self.root / "docs/AUTOPILOT_PLAN.md").write_text("# Plan\n- [x] step 1\n", encoding="utf-8")
        (self.root / "docs/AUTOPILOT_PROGRESS.md").write_text("# Progress\nDone step 1\n", encoding="utf-8")
        (self.root / "docs/AUTOPILOT_HANDOFF.md").write_text("# Handoff\nNext step 2\n", encoding="utf-8")

        ap = a.base(self.root)
        rdir = ap / "rounds/00001-abcd1234"
        sess = rdir / "planner/sessions/0001-11111111-1111-1111-1111-111111111111"
        sess.mkdir(parents=True)
        c.write_json(ap / "state.json", {"rounds": 1, "active_round": "rounds/00001-abcd1234", "status": "running", "transport": "cli", "effective_workers": 2})
        c.write_json(rdir / "round.json", {"phase": "working", "round": "00001-abcd1234", "tasks": [{"id": "w1", "goal": "Fix API", "scopes": ["services/api.py"], "acceptance": "tests pass"}]})
        c.write_json(rdir / "planner/state.json", {"status": "done", "session_id": "11111111-1111-1111-1111-111111111111", "attempts": 1, "checkpoints": 1})
        (sess / "stream.jsonl").write_text(
            "\n".join([
                json.dumps({"type": "system", "subtype": "init", "session_id": "11111111-1111-1111-1111-111111111111", "model": "stepfun-cn/step-5-preview[1m]"}),
                json.dumps({"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 42}),
                json.dumps({"type": "assistant", "message": {"id": "m1", "content": [{"type": "thinking", "thinking": "checking files"}], "usage": {"input_tokens": 100, "cache_read_input_tokens": 200, "output_tokens": 15}}}),
                json.dumps({"type": "assistant", "message": {"id": "m1", "content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "README.md"}}]}}),
                json.dumps({"type": "assistant", "message": {"id": "m2", "content": [{"type": "text", "text": "Planned 1 task."}]}}),
                "{partial trailing line while writing",
            ]),
            encoding="utf-8",
        )
        wdir = rdir / "worker-state/w1/sessions/0001-22222222-2222-2222-2222-222222222222"
        wdir.mkdir(parents=True)
        c.write_json(rdir / "worker-state/w1/state.json", {"status": "running", "session_id": "22222222-2222-2222-2222-222222222222", "attempts": 1, "checkpoints": 0})
        (wdir / "stream.jsonl").write_text(
            json.dumps({"type": "assistant", "message": {"id": "w_m1", "content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": "services/api.py"}}]}}),
            encoding="utf-8",
        )

        self.server, self.manager, self.token = db.create_server(self.root, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.manager.shutdown()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def test_index_serves_html_with_injected_token(self):
        with urllib.request.urlopen(self.url("/"), timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
        self.assertIn(self.token, html)
        self.assertNotIn("__DASHBOARD_TOKEN__", html)
        self.assertIn("Claude Code CLI + Magpie 实时监测工作台", html)

    def test_overview_and_trace_parse_streams_and_reject_traversal(self):
        with mock.patch.object(db, "get_environment_health", return_value={"python": "3.12", "claude_found": True, "git_found": True, "base_url": "http://127.0.0.1:3425", "model": "step-5", "proxy_kind": "local", "proxy_online": True}):
            with urllib.request.urlopen(self.url("/api/overview"), timeout=5) as resp:
                ov = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(ov["active_round"]["name"], "00001-abcd1234")
        roles = {r["role_key"]: r for r in ov["active_round"]["roles"]}
        # Same message id 'm1' across two lines should count as 1 turn + 'm2' = 2 turns total.
        self.assertEqual(roles["planner"]["stream"]["turns"], 2)
        self.assertEqual(roles["planner"]["stream"]["tool_calls"], 1)
        self.assertEqual(roles["planner"]["stream"]["thinking_tokens"], 42)
        self.assertEqual(roles["worker:w1"]["stream"]["latest_tool"], "Edit: services/api.py")
        self.assertIn("Next step 2", ov["docs"]["handoff"])

        with urllib.request.urlopen(self.url("/api/trace?round=00001-abcd1234&role=planner"), timeout=5) as resp:
            tr = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(any(ev["kind"] == "tool" and "Read" in ev["title"] for ev in tr["events"]))

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self.url("/api/trace?round=../secret&role=planner"), timeout=5)
        self.assertEqual(ctx.exception.code, 400)

    def test_control_endpoints_require_token_and_validate_inputs(self):
        req = urllib.request.Request(self.url("/api/control/stop"), data=b"{}", method="POST", headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)

        req_ok = urllib.request.Request(
            self.url("/api/control/stop"),
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json", "X-Dashboard-Token": self.token},
        )
        with urllib.request.urlopen(req_ok, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertTrue((c.runtime(self.root) / "STOP").is_file())

        bad_start = urllib.request.Request(
            self.url("/api/control/start"),
            data=json.dumps({"workers": 9, "max_turns": 25}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "X-Dashboard-Token": self.token},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(bad_start, timeout=5)
        self.assertEqual(ctx2.exception.code, 400)

    def test_launcher_dashboard_flag_routes_to_dashboard(self):
        with mock.patch.object(db, "main", return_value=0) as mocked:
            self.assertEqual(launcher.main(["--dashboard", "--no-open", "--no-pause"], root=self.root), 0)
        mocked.assert_called_once_with(["--no-open"], root=self.root)

    def test_port_collision_skips_occupied_port_even_on_windows(self):
        import socket
        occupied = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        busy_port = occupied.getsockname()[1]
        try:
            srv, mgr, _ = db.create_server(self.root, "127.0.0.1", busy_port)
            try:
                self.assertNotEqual(srv.server_address[1], busy_port)
            finally:
                mgr.shutdown()
                srv.server_close()
        finally:
            occupied.close()

    def test_recommended_model_prefers_xingchiapi_from_picker(self):
        fake_settings = {
            "env": {"ANTHROPIC_DEFAULT_SONNET_MODEL": "stepfun-cn/step-5-preview[1m]"},
            "modelPicker": {"options": [
                {"label": "Step 5", "model": "stepfun-cn/step-5-preview[1m]"},
                {"label": "GPT-6.1 Sol · 星驰公益站", "model": "xingchiapi/gpt-6.1-sol[1m]"},
            ]},
        }
        with mock.patch.object(c, "read_json", side_effect=lambda p, default=None: fake_settings if p.name == "settings.json" else default):
            env = db.get_environment_health(self.root)
            self.assertEqual(env["recommended_model"], "xingchiapi/gpt-6.1-sol[1m]")
            self.assertEqual(env["recommended_effort"], "max")
            self.assertEqual(len(env["model_options"]), 2)
            self.assertEqual(a.resolve_default_model(self.root), "xingchiapi/gpt-6.1-sol[1m]")

    def test_invalid_effort_rejected_by_control_start(self):
        bad = urllib.request.Request(
            self.url("/api/control/start"),
            data=json.dumps({"workers": 2, "max_turns": 25, "effort": "ultra"}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "X-Dashboard-Token": self.token},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(bad, timeout=5)
        self.assertEqual(ctx.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
