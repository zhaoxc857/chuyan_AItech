"""Offline tests for multi-lane independent concurrent autopilot and dashboard lane APIs."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

import continuity as c
import dashboard as db
import lanes as lane_mod
import launcher

FAKE_LANE_CLAUDE = r'''
import json, os, pathlib, re, sys, time
args = sys.argv[1:]
session = args[args.index('--session-id') + 1]
prompt = sys.stdin.read()
m = re.search(r'ROLE=LANE_WORKER \(([^)]+)\)', prompt)
lid = m.group(1)
scenario = os.environ.get('LANE_FAKE_SCENARIO', '')
local = pathlib.Path('.local')
local.mkdir(exist_ok=True)
start = time.monotonic()
time.sleep(1.8)
target = pathlib.Path(lid) / 'feature.py'
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text(f'LANE = {lid!r}\nSTEP = {session[:8]!r}\n', encoding='utf-8')
if scenario == 'bad_scope' and lid == 'lane-a':
    bad = pathlib.Path('lane-b/oops.py')
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text('OOPS = True\n', encoding='utf-8')
check_result = 'failed' if (scenario == 'failed_check' and lid == 'lane-a') else 'passed'
(local / 'timing.json').write_text(json.dumps({'start': start, 'end': time.monotonic()}))
cp = {
    'status': 'done',
    'summary': f'{lid} completed step',
    'plan': f'# Plan {lid}\n- [x] completed {lid}',
    'progress': f'# Progress {lid}\nUpdated {target.as_posix()}',
    'handoff': f'# Handoff {lid}\nVerified {lid} independently.',
    'checks': [{'command': f'python -m py_compile {target.as_posix()}', 'result': check_result}],
}
print(json.dumps({'type': 'result', 'is_error': False, 'session_id': session, 'structured_output': cp}))
'''


class LaneTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[2] / '.local/lanes-tests'
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='lane-', dir=scratch)
        self.root = Path(self.temp.name)
        for lid in ('lane-a', 'lane-b', 'lane-c'):
            (self.root / lid).mkdir()
            (self.root / lid / 'feature.py').write_text('LANE = None\n', encoding='utf-8')
        (self.root / 'docs').mkdir()
        (self.root / '.local').mkdir()
        (self.root / '.gitignore').write_text('.local/\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(self.root), 'init', '--quiet'], check=True)
        self.fake = self.root / '.local/fake_lane_claude.py'
        self.fake.write_text(FAKE_LANE_CLAUDE, encoding='utf-8')
        self.real_popen = subprocess.Popen
        lane_mod.save_lanes(self.root, [
            {'id': 'lane-a', 'name': 'Lane A', 'enabled': True, 'scopes': ['lane-a'], 'goal': 'Develop A'},
            {'id': 'lane-b', 'name': 'Lane B', 'enabled': True, 'scopes': ['lane-b'], 'goal': 'Develop B'},
            {'id': 'lane-c', 'name': 'Lane C', 'enabled': True, 'scopes': ['lane-c'], 'goal': 'Develop C'},
        ])

    def tearDown(self):
        self.temp.cleanup()

    def args(self, **changes):
        base = dict(max_turns=25, max_steps=1, timeout=15, retries=1, claude=sys.executable,
                    model=None, effort='max', lanes='', dry_run=False)
        return argparse.Namespace(**{**base, **changes})

    @contextlib.contextmanager
    def fake_claude(self, scenario=''):
        launched = []
        def launch(command, **kwargs):
            if command[0] != sys.executable:
                return self.real_popen(command, **kwargs)
            launched.append(command)
            return self.real_popen([sys.executable, str(self.fake), *command[1:]], **kwargs)
        with mock.patch.object(c.subprocess, 'Popen', side_effect=launch), \
             mock.patch.dict('os.environ', {'LANE_FAKE_SCENARIO': scenario}), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            yield launched

    def test_three_lanes_run_simultaneously_and_apply_independently(self):
        with self.fake_claude() as commands:
            self.assertEqual(lane_mod.run(self.root, self.args()), 0)
        self.assertEqual(len(commands), 3)
        sids = [cmd[cmd.index('--session-id') + 1] for cmd in commands]
        self.assertEqual(len(set(sids)), 3)
        for lid in ('lane-a', 'lane-b', 'lane-c'):
            self.assertIn(f"LANE = '{lid}'", (self.root / lid / 'feature.py').read_text(encoding='utf-8'))
            st = c.read_json(lane_mod.lanes_base(self.root) / lid / 'state.json')
            self.assertEqual((st['status'], st['applied_steps']), ('done', 1))
        timings = []
        for lid in ('lane-a', 'lane-b', 'lane-c'):
            step_dir = next((lane_mod.lanes_base(self.root) / lid / 'steps').iterdir())
            timings.append(c.read_json(step_dir / 'repo/.local/timing.json'))
        self.assertLess(max(t['start'] for t in timings), min(t['end'] for t in timings))
        self.assertIn('lane-a', (self.root / 'docs/AUTOPILOT_PLAN.md').read_text(encoding='utf-8'))

    def test_bad_scope_and_failed_check_reject_only_offending_lane(self):
        with self.fake_claude('bad_scope'):
            self.assertEqual(lane_mod.run(self.root, self.args(max_steps=1)), 2)
        self.assertEqual((self.root / 'lane-a/feature.py').read_text(encoding='utf-8'), 'LANE = None\n')
        self.assertFalse((self.root / 'lane-b/oops.py').exists())
        self.assertIn("LANE = 'lane-b'", (self.root / 'lane-b/feature.py').read_text(encoding='utf-8'))

        # Reset lane-a and test failed_check rejection
        (self.root / 'lane-a/feature.py').write_text('LANE = None\n', encoding='utf-8')
        with self.fake_claude('failed_check'):
            lane_mod.run(self.root, self.args(lanes='lane-a', max_steps=1))
        self.assertEqual((self.root / 'lane-a/feature.py').read_text(encoding='utf-8'), 'LANE = None\n')

    def test_validate_lanes_rejects_overlapping_and_protected_scopes(self):
        with self.assertRaisesRegex(ValueError, '重叠'):
            lane_mod.validate_lanes([
                {'id': 'a', 'name': 'A', 'enabled': True, 'scopes': ['services'], 'goal': 'g1'},
                {'id': 'b', 'name': 'B', 'enabled': True, 'scopes': ['services/platform'], 'goal': 'g2'},
            ])
        with self.assertRaisesRegex(ValueError, '受保护'):
            lane_mod.validate_lanes([
                {'id': 'a', 'name': 'A', 'enabled': True, 'scopes': ['tools/claude-continuity'], 'goal': 'g1'},
            ])

    def test_dashboard_lanes_overview_trace_and_config_api(self):
        srv, mgr, tok = db.create_server(self.root, '127.0.0.1', 0)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/overview', timeout=5) as resp:
                ov = json.loads(resp.read().decode('utf-8'))
            self.assertEqual(ov['lanes_overview']['enabled_count'], 3)

            with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/lane-trace?lane=lane-a', timeout=5) as resp:
                tr = json.loads(resp.read().decode('utf-8'))
            self.assertEqual(tr['lane_id'], 'lane-a')

            req = urllib.request.Request(
                f'http://127.0.0.1:{port}/api/lanes/config',
                data=json.dumps({'lanes': [
                    {'id': 'lane-a', 'name': 'A2', 'enabled': True, 'scopes': ['lane-a'], 'goal': 'New A'},
                    {'id': 'lane-b', 'name': 'B2', 'enabled': False, 'scopes': ['lane-b'], 'goal': 'New B'},
                ]}).encode('utf-8'),
                method='POST',
                headers={'Content-Type': 'application/json', 'X-Dashboard-Token': tok},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                res = json.loads(resp.read().decode('utf-8'))
            self.assertTrue(res['ok'])
            self.assertEqual(len(lane_mod.load_lanes(self.root)), 2)
        finally:
            mgr.shutdown()
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2)

    def test_launcher_lanes_flag_routes_to_lanes(self):
        with mock.patch.object(lane_mod, 'main', return_value=0) as mocked:
            self.assertEqual(launcher.main(['--lanes', '--dry-run', '--no-pause'], root=self.root), 0)
        mocked.assert_called_once_with(['--dry-run'], root=self.root)

    def test_evaluate_checks_handles_tdd_red_green_and_rejects_unfixed_failures(self):
        import autopilot as a
        self.assertTrue(a.evaluate_checks([
            {'command': 'pnpm --dir apps/desktop verify', 'result': 'failed'},
            {'command': 'pnpm --dir apps/desktop verify', 'result': 'passed'},
        ])[0])
        self.assertTrue(a.evaluate_checks([
            {'command': 'git diff --check', 'result': 'failed'},
            {'command': 'git -c core.whitespace=cr-at-eol diff --check', 'result': 'passed'},
        ])[0])
        self.assertTrue(a.evaluate_checks([
            {'command': 'python -B -X utf8 -m pytest research/test_metrics.py -q', 'result': 'failed'},
            {'command': 'python -B -X utf8 -m pytest research -q -p no:cacheprovider', 'result': 'passed'},
        ])[0])
        self.assertFalse(a.evaluate_checks([
            {'command': 'python services/platform/scripts/typecheck.py', 'result': 'passed'},
            {'command': 'python -m pytest services/platform/tests/test_a.py', 'result': 'failed'},
        ])[0])
        self.assertFalse(a.evaluate_checks([
            {'command': 'python -m pytest services/platform/tests/test_a.py', 'result': 'failed'},
            {'command': 'python -m pytest services/platform/tests/test_b.py', 'result': 'passed'},
        ])[0])

    def test_restart_resets_stagnant_counter_and_resumes(self):
        st_path = lane_mod.lanes_base(self.root) / 'lane-a' / 'state.json'
        c.write_json(st_path, {'lane_id': 'lane-a', 'status': 'error', 'step': 3, 'applied_steps': 0, 'stagnant': 3})
        with self.fake_claude():
            self.assertEqual(lane_mod.run(self.root, self.args(lanes='lane-a', max_steps=1)), 0)
        st = c.read_json(st_path)
        self.assertEqual((st['status'], st['applied_steps'], st['stagnant']), ('done', 1, 0))


if __name__ == '__main__':
    unittest.main()
