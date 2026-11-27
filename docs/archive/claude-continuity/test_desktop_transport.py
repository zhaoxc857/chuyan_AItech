"""Desktop transport protocol tests; no mouse input, UI calls or model requests."""
import contextlib
import argparse
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
import uuid

import continuity as c
import desktop_transport as d


def checkpoint():
    return {"status": "done", "summary": "真实 Desktop 通道测试已完成交接",
            "plan": "# 计划\n- [x] 完成当前连接测试并保存交接文档",
            "progress": "# 进展\n只验证测试任务的文件协议，没有修改业务源码。",
            "handoff": "# 交接\n测试已完成，真实界面操作需要另行验证。"}


class DesktopTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[2] / '.local/desktop-tests'
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=scratch)
        self.root = Path(self.temp.name)
        self.token = str(uuid.uuid4())
        self.session = str(uuid.uuid4())
        self.folder = self.root / '.local/test-session'
        self.job_path = d.control(self.root) / 'jobs' / (self.token + '.json')
        self.job = {'token': self.token, 'role': 'WORKER', 'cwd': str(self.root),
                    'folder': str(self.folder), 'result_path': str(self.folder / 'result.json'),
                    'status': 'registered', 'workers': 2}
        c.write_json(self.job_path, self.job)

    def tearDown(self):
        self.temp.cleanup()

    def hook(self, event, **extra):
        return d.managed_hook({'session_id': self.session, 'cwd': str(self.root),
                              'hook_event_name': event, **extra}, self.root)

    def acknowledge(self):
        return self.hook('UserPromptSubmit', prompt=f'[DESKTOP_AUTO:{self.token}] fixed prompt')

    def test_only_registered_matching_workdir_can_bind_desktop_session(self):
        value = d.managed_hook({'session_id': self.session, 'cwd': str(self.root / 'other'),
                               'hook_event_name': 'UserPromptSubmit',
                               'prompt': f'[DESKTOP_AUTO:{self.token}]'}, self.root)
        self.assertIsNone(value)
        self.assertIn('additionalContext', self.acknowledge()['hookSpecificOutput'])
        self.assertEqual(c.read_json(self.job_path)['session_id'], self.session)

    def test_missing_result_blocks_once_and_is_never_reported_complete(self):
        self.acknowledge()
        self.assertEqual(self.hook('Stop', stop_hook_active=False)['decision'], 'block')
        self.assertEqual(self.hook('Stop', stop_hook_active=True), {})
        self.assertEqual(c.read_json(self.job_path)['status'], 'error')

    def test_successful_stop_validates_result_and_updates_all_handoff_files(self):
        self.acknowledge()
        cp = checkpoint()
        c.write_json(self.folder / 'result.json', cp)
        self.assertEqual(self.hook('Stop'), {})
        self.assertTrue(c.read_json(self.job_path)['stop_verified'])
        for name, key in zip(c.DOCS, ('plan','progress','handoff')):
            self.assertEqual(c.read_text(self.folder / name).strip(), cp[key])
        self.hook('SessionEnd')
        self.assertEqual(c.read_json(self.job_path)['status'], 'completed')

    def test_placeholder_and_unexplained_empty_plan_are_rejected(self):
        with self.assertRaisesRegex(ValueError, '占位'):
            d.validate_result({**checkpoint(), 'summary': '占位'}, 'WORKER')
        with self.assertRaisesRegex(ValueError, '空任务'):
            d.validate_result({**checkpoint(), 'tasks': [], 'engineering_complete': False,
                               'manual_blockers': []}, 'PLANNER')

    def test_desktop_role_uses_visible_ui_and_hook_handshake_without_cli_fallback(self):
        root = self.root
        cp = checkpoint()
        created = []
        class FakeUI:
            def __init__(self, root): pass
            def create_chat(self, cwd, text):
                created.append(text)
                token = d.TOKEN.search(text).group(1)
                job = c.read_json(d.control(root) / 'jobs' / (token + '.json'))
                payload = {'session_id': str(uuid.uuid4()), 'cwd': str(cwd)}
                d.managed_hook({**payload, 'hook_event_name':'UserPromptSubmit', 'prompt':text}, root)
                c.write_json(Path(job['result_path']), cp)
                d.managed_hook({**payload, 'hook_event_name':'Stop'}, root)
                return {'window':123, 'url':'app://localhost/epitaxy/local_test', 'verified_message':True}
        args = argparse.Namespace(workers=2, max_turns=30, max_cycles=1, timeout=10, retries=0,
                                  retry_base=0.01, retry_max=0.02, cycle_delay=0, claude='claude', model=None)
        with (mock.patch.object(d, 'DesktopUI', FakeUI),
              mock.patch.object(c, 'run_slice', side_effect=AssertionError('No hidden CLI fallback')),
              contextlib.redirect_stdout(io.StringIO())):
            result = d.execute_role(root, root / '.local/controller', root, 'UI_TEST',
                                    'fixed test prompt', c.SCHEMA, args, threading.Event())
        self.assertEqual(result, cp)
        self.assertEqual(len(created), 1)
        state = c.read_json(root / '.local/controller/state.json')
        self.assertEqual(state['transport'], 'desktop')
        self.assertTrue(state['visible']['verified_message'])

    def test_existing_acknowledged_job_is_resumed_without_another_chat(self):
        folder = self.root / '.local/controller'
        run_dir = folder / 'desktop-sessions' / self.token
        task = {'id':'controller', 'goal':'无人值守 UI_TEST：controller', 'cwd':str(self.root)}
        state = c.initialize_task(folder, task)
        state.update(status='error', session_id=self.token, desktop_job=self.token, attempts=1)
        c.write_json(folder / 'state.json', state)
        self.job.update(role='UI_TEST', folder=str(run_dir), result_path=str(run_dir / 'result.json'))
        c.write_json(self.job_path, self.job)
        self.acknowledge()
        c.write_json(run_dir / 'result.json', checkpoint())
        self.hook('Stop')
        args = argparse.Namespace(workers=2, timeout=1, retries=0)
        with (mock.patch.object(d, 'DesktopUI', side_effect=AssertionError('No duplicate chat')),
              contextlib.redirect_stdout(io.StringIO())):
            result = d.execute_role(self.root, folder, self.root, 'UI_TEST', 'test', c.SCHEMA, args, threading.Event())
        self.assertEqual(result['status'], 'done')
        self.assertIsNone(c.read_json(folder / 'state.json')['error_kind'])

    def test_markdown_changed_heading_still_verifies_raw_message_not_unsent_draft(self):
        root, token = self.root, self.token
        text = f'[DESKTOP_AUTO:{token}] test'
        class FakeUI(d.DesktopUI):
            def __init__(self, sent=True):
                self.root, self.hwnd, self.text, self.sent, self.stage = root, 123, '', sent, 'blank'
            def snapshot(self):
                nodes = [{'type':'Document','name':'Claude','value':'app://localhost/epitaxy'},
                         {'type':'Button','name':'Folder: '+str(root),'runtime_id':[1]},
                         {'type':'Edit','name':'Prompt','value':self.text,'runtime_id':[2]}]
                if self.stage != 'blank':
                    nodes += [{'type':'Button','name':'Send','runtime_id':[3]},
                              {'type':'Text','name':text}]
                if self.stage == 'sent':
                    nodes += [{'type':'Group','name':'Chat messages'},
                              {'type':'Text','name':'You said: '+text.replace('_','')}]
                return nodes
            def choose_folder(self, target): pass
            def set_value(self, node, value): self.text, self.stage = value, 'draft'
            def invoke(self, node, hwnd=None):
                if self.sent: self.stage = 'sent'
        self.assertTrue(FakeUI().create_chat(root, text)['verified_message'])
        with mock.patch.object(d.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, '未重复发送'):
                FakeUI(sent=False).create_chat(root, text)


if __name__ == '__main__':
    unittest.main()
