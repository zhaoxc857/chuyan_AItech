"""Offline end-to-end checks with real Git/worktrees and fake Claude child processes."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import autopilot as a
import continuity as c
import launcher

FAKE = r'''
import json, os, pathlib, re, sys, time
args = sys.argv[1:]
session = args[args.index('--session-id') + 1]
prompt = sys.stdin.read()
role = prompt.splitlines()[0].split('=', 1)[1]
scenario = os.environ.get('AUTOPILOT_FAKE_SCENARIO', '')
local = pathlib.Path('.local')
local.mkdir(exist_ok=True)
counter = local / ('fake-' + role)
n = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(n + 1))
if scenario == 'auth' or (scenario == 'review-auth' and role == 'REVIEWER'):
    print(json.dumps({'type':'result','is_error':True,'session_id':session,'errors':['authentication_failed 401']}))
    sys.exit(1)
if scenario == 'rate' and role == 'WORKER' and n == 0:
    print(json.dumps({'type':'result','is_error':True,'session_id':session,'errors':['rate_limit 429']}))
    sys.exit(1)
cp = {'status':'continue', 'summary':'OFFLINE STEP', 'plan':'# FAKE_PLAN\n- [x] inspect\n- [ ] next',
      'progress':'# FAKE_PROGRESS\nOnly actual fixture changes are reported.',
      'handoff':'# FAKE_HANDOFF\nContinue according to the real source files.'}
if role == 'PLANNER':
    if scenario == 'bad_planner' and n == 0:
        cp.update(tasks=[], engineering_complete=False, manual_blockers=[])
    else:
        names = [p.stem for p in sorted(pathlib.Path('src').glob('*.py')) if p.stem in ('a','b','c')]
        completed = all(pathlib.Path('src/' + name + '.py').read_text().strip() == 'VALUE = 1' for name in names)
        cp.update(tasks=[] if completed else [
            {'id':name, 'goal':'Set fixture '+name+' to one', 'scopes':['src/'+name+'.py'],
             'acceptance':'VALUE is one and syntax compiles'} for name in names],
            engineering_complete=completed, manual_blockers=[])
        if completed:
            cp['status'] = 'done'
elif role == 'WORKER':
    task = json.loads(re.search(r'TASK_SPEC=(.+)\n', prompt).group(1))
    start = time.monotonic()
    time.sleep(0.5)
    for name in task['scopes']:
        pathlib.Path(name).write_text('VALUE = 1\n')
    if scenario == 'scope':
        pathlib.Path('src/other.py').write_text('OUTSIDE = True\n')
    (local/'timing.json').write_text(json.dumps({'start':start,'end':time.monotonic()}))
    cp['status'] = 'done'
elif role == 'REVIEWER':
    names = [p.stem for p in sorted(pathlib.Path('src').glob('*.py')) if p.stem in ('a','b','c')]
    for name in names:
        path = pathlib.Path('src/' + name + '.py')
        compile(path.read_bytes(), str(path), 'exec')
        assert path.read_text().strip() == 'VALUE = 1'
    cp.update(approved=scenario != 'reject', checks=[{'command':'compile fixture source and assert VALUE = 1',
              'result':'failed' if scenario == 'reject' else 'passed'}])
print(json.dumps({'type':'result','is_error':False,'session_id':session,'structured_output':cp}))
'''


class AutopilotTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[2] / '.local/autopilot-tests'
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='case-', dir=scratch)
        self.root = Path(self.temp.name)
        (self.root / 'src').mkdir()
        (self.root / 'docs').mkdir()
        (self.root / '.local').mkdir()
        (self.root / '.gitignore').write_text('.local/\n.env\n', encoding='utf-8')
        for name in ('a', 'b'):
            (self.root / f'src/{name}.py').write_text('VALUE = 0\n', encoding='utf-8')
        (self.root / 'docs/project-plan-2026.md').write_text('# Original plan\nKeep this original paragraph.\n', encoding='utf-8')
        (self.root / '.env').write_text('SECRET=must-not-copy\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(self.root), 'init', '--quiet'], check=True)
        self.fake = self.root / '.local/fake_claude.py'
        self.fake.write_text(FAKE, encoding='utf-8')
        self.real_popen = subprocess.Popen

    def tearDown(self):
        self.temp.cleanup()

    def args(self, **changes):
        values = dict(workers=2, max_turns=30, max_cycles=3, timeout=10, retries=1,
                      retry_base=0.01, retry_max=0.02, cycle_delay=0, claude=sys.executable,
                      model=None, dry_run=False)
        return argparse.Namespace(**{**values, **changes})

    @contextlib.contextmanager
    def fake_claude(self, scenario=''):
        launched = []
        def launch(command, **kwargs):
            if command[0] != sys.executable:
                return self.real_popen(command, **kwargs)
            launched.append(command)
            return self.real_popen([sys.executable, str(self.fake), *command[1:]], **kwargs)
        with mock.patch.object(c.subprocess, 'Popen', side_effect=launch), \
             mock.patch.dict(os.environ, {'AUTOPILOT_FAKE_SCENARIO': scenario}), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            yield launched

    def test_full_document_plan_parallel_review_apply_and_new_sessions(self):
        with self.fake_claude() as commands:
            self.assertEqual(a.run(self.root, self.args()), 0)
        self.assertEqual(len(commands), 5)  # planner, 2 concurrent workers, reviewer, final planner
        session_ids = [cmd[cmd.index('--session-id') + 1] for cmd in commands]
        self.assertEqual(len(set(session_ids)), 5)
        for name in ('a', 'b'):
            self.assertEqual((self.root / f'src/{name}.py').read_text(), 'VALUE = 1\n')
        original = (self.root / 'docs/project-plan-2026.md').read_text(encoding='utf-8')
        self.assertIn('Keep this original paragraph.', original)
        self.assertEqual(original.count(a.START), 1)
        for name in a.AUTO_DOCS.values():
            self.assertTrue((self.root / name).is_file())
        directory = sorted((a.base(self.root) / 'rounds').iterdir())[0]
        times = [c.read_json(directory / f'workers/{name}/.local/timing.json') for name in ('a','b')]
        self.assertLess(max(x['start'] for x in times), min(x['end'] for x in times))
        self.assertFalse((directory / 'repo/.env').exists())
        # Original repo is still unborn: the snapshot commit belongs only to the shadow repo.
        head = subprocess.run(['git','-C',str(self.root),'rev-parse','--verify','HEAD'], capture_output=True)
        self.assertNotEqual(head.returncode, 0)
        self.assertEqual(c.read_json(directory / 'transaction/journal.json')['status'], 'committed')

    def test_rate_limit_retries_with_new_uuids_then_continues(self):
        with self.fake_claude('rate') as commands:
            self.assertEqual(a.run(self.root, self.args()), 0)
        self.assertEqual(len(commands), 7)
        ids = [cmd[cmd.index('--session-id') + 1] for cmd in commands]
        self.assertEqual(len(set(ids)), 7)

    def test_authentication_failure_stops_without_empty_loop(self):
        with self.fake_claude('auth') as commands:
            self.assertEqual(a.run(self.root, self.args(retries=5)), 2)
        self.assertEqual(len(commands), 1)
        self.assertEqual(c.read_json(a.base(self.root) / 'state.json')['status'], 'auth')
        self.assertEqual((self.root / 'src/a.py').read_text(), 'VALUE = 0\n')

    def test_failed_review_keeps_original_sources_and_preserves_work(self):
        with self.fake_claude('reject'):
            self.assertEqual(a.run(self.root, self.args(max_cycles=1)), 2)
        self.assertEqual((self.root / 'src/a.py').read_text(), 'VALUE = 0\n')
        directory = next((a.base(self.root) / 'rounds').iterdir())
        self.assertEqual(c.read_json(directory / 'round.json')['phase'], 'rejected')
        self.assertEqual((directory / 'workers/a/src/a.py').read_text(), 'VALUE = 1\n')

    def test_resume_review_does_not_repeat_completed_workers(self):
        with self.fake_claude('review-auth') as first:
            self.assertEqual(a.run(self.root, self.args()), 2)
        self.assertEqual(len(first), 4)
        with self.fake_claude() as second:
            self.assertEqual(a.run(self.root, self.args()), 0)
        self.assertEqual(len(second), 2)  # resume review, then next planner

    def test_worker_scope_violation_never_applied(self):
        with self.fake_claude('scope'):
            self.assertEqual(a.run(self.root, self.args(max_cycles=1)), 2)
        self.assertFalse((self.root / 'src/other.py').exists())
        self.assertEqual((self.root / 'src/a.py').read_text(), 'VALUE = 0\n')

    def test_journal_recovers_after_partial_file_application(self):
        directory = self.root / '.local/transaction'
        changes = {name: {'expected': a.digest(self.root / name), 'data': b'VALUE = 2\n'}
                   for name in ('src/a.py','src/b.py')}
        a.prepare_transaction(self.root, directory, changes)
        a.write_bytes(self.root / 'src/a.py', b'VALUE = 2\n')
        a.finish_transaction(self.root, directory)
        self.assertEqual((self.root / 'src/b.py').read_text(), 'VALUE = 2\n')
        self.assertEqual(c.read_json(directory / 'journal.json')['status'], 'committed')

    def test_journal_detects_external_edit_before_any_apply(self):
        directory = self.root / '.local/transaction'
        changes = {name: {'expected': a.digest(self.root / name), 'data': b'VALUE = 2\n'}
                   for name in ('src/a.py','src/b.py')}
        a.prepare_transaction(self.root, directory, changes)
        (self.root / 'src/b.py').write_text('USER_EDIT = True\n')
        with self.assertRaises(a.Halt):
            a.finish_transaction(self.root, directory)
        self.assertEqual((self.root / 'src/a.py').read_text(), 'VALUE = 0\n')
        self.assertEqual((self.root / 'src/b.py').read_text(), 'USER_EDIT = True\n')

    def test_scope_overlap_and_path_traversal_are_rejected(self):
        tasks = [{'id':'a','goal':'g','acceptance':'a','scopes':['src']},
                 {'id':'b','goal':'g','acceptance':'a','scopes':['src/b.py']}]
        with self.assertRaises(ValueError):
            a.validate_tasks(tasks, 2)
        for name in ('../outside', 'C:/outside', 'src/../outside', '.local/test'):
            with self.assertRaises(ValueError):
                a.validate_tasks([{'id':'a','goal':'g','acceptance':'a','scopes':[name]}], 2)

    def test_dry_run_does_not_create_workspaces_or_call_model(self):
        with self.fake_claude() as launched:
            self.assertEqual(a.run(self.root, self.args(dry_run=True)), 0)
        self.assertEqual(launched, [])
        self.assertFalse(a.base(self.root).exists())

    def test_three_workers_concurrent_execution_and_apply(self):
        (self.root / 'src/c.py').write_text('VALUE = 0\n', encoding='utf-8')
        with self.fake_claude() as commands:
            self.assertEqual(a.run(self.root, self.args(workers=3)), 0)
        self.assertEqual(len(commands), 6)  # planner, 3 workers, reviewer, final planner
        session_ids = [cmd[cmd.index('--session-id') + 1] for cmd in commands]
        self.assertEqual(len(set(session_ids)), 6)
        for name in ('a', 'b', 'c'):
            self.assertEqual((self.root / f'src/{name}.py').read_text(), 'VALUE = 1\n')
        directory = sorted((a.base(self.root) / 'rounds').iterdir())[0]
        times = [c.read_json(directory / f'workers/{name}/.local/timing.json') for name in ('a', 'b', 'c')]
        self.assertLess(max(x['start'] for x in times), min(x['end'] for x in times))

    def test_invalid_empty_planner_triggers_fresh_uuid_retry(self):
        with self.fake_claude('bad_planner') as commands:
            self.assertEqual(a.run(self.root, self.args(retries=2)), 0)
        self.assertEqual(len(commands), 7)  # round1: bad + retried planner, 2 workers, reviewer; round2: bad + retried planner
        ids = [cmd[cmd.index('--session-id') + 1] for cmd in commands]
        self.assertEqual(len(set(ids)), 7)

    def test_launcher_defaults_to_cli_transport_and_check_passes(self):
        with mock.patch.object(a, 'main', return_value=0) as mocked_main:
            self.assertEqual(launcher.main(['--dry-run', '--no-pause'], root=self.root), 0)
        mocked_main.assert_called_once_with(['--transport', 'cli', '--dry-run'], root=self.root)
        with mock.patch.object(launcher.shutil, 'which', side_effect=lambda name: f'C:/bin/{name}.exe'), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(launcher.check(self.root), 0)

    def test_effort_defaults_to_max_and_respects_override(self):
        with self.fake_claude() as commands:
            self.assertEqual(a.run(self.root, self.args(workers=1, max_cycles=1)), 2)
        self.assertTrue(commands)
        self.assertEqual(commands[0][commands[0].index('--effort') + 1], 'max')
        with self.fake_claude() as commands2:
            self.assertEqual(a.run(self.root, self.args(workers=1, max_cycles=1, effort='xhigh')), 2)
        self.assertEqual(commands2[0][commands2[0].index('--effort') + 1], 'xhigh')


if __name__ == '__main__':
    unittest.main()
