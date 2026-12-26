"""MSI 验收脚本的离线回归。只使用临时文件和窗口替身。"""
import json
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

import verify_msi_startup as verify


class DesktopChecks(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_targetdir_quotes_value_not_whole_assignment(self):
        if os.name != "nt" or not str(self.root).isascii():
            self.skipTest("MSI 命令行需要 Windows 及 ASCII 临时目录")
        msi = self.root / "新版 app.msi"
        msi.touch()
        with patch.object(verify.subprocess, "run") as command, self.assertRaises(SystemExit):
            # No image produced by the stub installer.
            verify.main([str(msi), "--version", "0.1.5"], logs=self.root / "log with space")
        actual = command.call_args.args[0]
        self.assertIsInstance(actual, str)
        self.assertIn(' TARGETDIR="', actual)
        self.assertIn("log with space", actual)
        self.assertFalse(command.call_args.kwargs.get("shell"))

    def test_reuse_image_without_touching_it(self):
        if os.name != "nt" or not str(self.root).isascii():
            self.skipTest("MSI 命令行需要 Windows 及 ASCII 临时目录")
        image = self.root / "image"
        app = image / "中文安装路径" / "career-sim-desktop.exe"
        app.parent.mkdir(parents=True)
        app.write_bytes(b"sample")
        with (
            patch.object(verify, "run") as run,
            patch.object(verify.subprocess, "run") as command,
            patch("builtins.print"),
        ):
            verify.main(["--image", str(image), "--version", "0.1.2"], logs=self.root / "logs")
        command.assert_not_called()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], app)
        self.assertEqual(run.call_args.args[2], "0.1.2")
        self.assertFalse(run.call_args.args[1].exists())
        self.assertEqual(app.read_bytes(), b"sample")

    def test_cleanup_retries_only_short_lived_windows_file_locks(self):
        scratch = Mock()
        locked = PermissionError("browser still closing")
        locked.winerror = 32
        scratch.cleanup.side_effect = [locked, None]
        with patch.object(verify.time, "sleep") as sleep:
            verify.cleanup_work(scratch)
        self.assertEqual(scratch.cleanup.call_count, 2)
        sleep.assert_called_once()
        scratch.cleanup.side_effect = FileNotFoundError("unexpected")
        with self.assertRaises(FileNotFoundError):
            verify.cleanup_work(scratch)

    def test_cleanup_warns_for_known_files_without_reading_contents_or_reporting_clean(self):
        root = self.root / "work"
        log = root / "one/LocalLow/ChatterflyPY/LOG/APP/FyTool_123.log"
        beacon = root / "two/Roaming/Tencent/beacon"
        log.parent.mkdir(parents=True)
        log.touch()
        beacon.mkdir(parents=True)
        for suffix in ("", "-wal", "-shm"):
            (beacon / ("bc_123WINABC_42.db" + suffix)).touch()
        scratch = Mock()
        scratch.name = str(root)
        locked = PermissionError("locked")
        locked.winerror, locked.filename = 32, str(log)
        scratch.cleanup.side_effect = locked
        with (
            patch.object(verify.time, "sleep"),
            patch.object(Path, "open", side_effect=AssertionError("不读取第三方文件")),
            patch("builtins.print") as printed,
        ):
            self.assertFalse(verify.cleanup_work(scratch, appdata=("one", "two")))
        self.assertEqual(scratch.cleanup.call_count, 21)
        warning = str(printed.call_args)
        for text in ("警告", "清理未完成", "ChatterflyPY=1", "Tencent/beacon=3"):
            self.assertIn(text, warning)
        self.assertNotIn("123", warning)
        self.assertTrue(log.exists())

    def test_residual_check_refuses_unknown_files_and_directories_even_after_silent_cleanup(self):
        for i, path in enumerate((
            "LocalLow/ChatterflyPY/supervisor.log", "LocalLow/ChatterflyPY/LOG/APP/FyTool_1.log.tmp",
            "Roaming/Tencent/beacon/test.db", "Roaming/Tencent/beacon/bc_postgres_1.db",
            "Roaming/Tencent/beacon/bc_123_1.db.bak", "Local/com.career-sim.desktop/pgdata/PG_VERSION",
            "image/career-sim.exe", "LocalLow/ChatterflyPY/pgdata/",
        )):
            with self.subTest(path=path):
                root = self.root / str(i)
                item = root / "one" / path
                item.parent.mkdir(parents=True)
                if path.endswith("/"):
                    item.mkdir()
                else:
                    item.touch()
                scratch = Mock()
                scratch.name = str(root)
                with self.assertRaises(AssertionError):
                    verify.cleanup_work(scratch, appdata=("one", "two"))

    def test_cleanup_rejects_hard_link_and_foreign_lock(self):
        root = self.root / "work"
        log = root / "one/LocalLow/ChatterflyPY/LOG/APP/FyTool_123.log"
        log.parent.mkdir(parents=True)
        log.touch()
        log.with_name("FyTool_456.log").hardlink_to(log)
        scratch = Mock()
        scratch.name = str(root)
        with self.assertRaises(AssertionError):
            verify.cleanup_work(scratch, appdata=("one", "two"))
        locked = PermissionError("outside")
        locked.winerror, locked.filename = 32, str(self.root / log.relative_to(root))
        scratch.cleanup.side_effect = locked
        with patch.object(verify.time, "sleep"), self.assertRaises(PermissionError):
            verify.cleanup_work(scratch, appdata=("one", "two"))

    def test_incomplete_image_must_not_use_source_tree_fallback(self):
        app = self.root / "career-sim-desktop.exe"
        app.touch()
        with self.assertRaisesRegex(AssertionError, "career-sim.exe"):
            verify.check_payload(app)
        backend = self.root / "career-sim"
        backend.mkdir()
        (backend / "career-sim.exe").touch()
        with self.assertRaisesRegex(AssertionError, "index.html"):
            verify.check_payload(app)
        (backend / "ui").mkdir()
        (backend / "ui/index.html").touch()
        with self.assertRaisesRegex(AssertionError, "catalog.json"):
            verify.check_payload(app)
        content = backend / "content"
        shutil.copytree(
            Path(__file__).resolve().parents[1] / "content", content,
            ignore=shutil.ignore_patterns("drafts", "reviews", "tests", "tools", "samples", ".*"),
        )
        verify.check_payload(app)
        rubric = next((content / "i07").glob("rubric.*.json"))
        rubric.write_bytes(b"")
        with self.assertRaisesRegex(AssertionError, "rubric"):
            verify.check_payload(app)

    def test_catalog_upgrade_and_pre_timing_release(self):
        previous = verify.expected_scenarios("0.6.7")
        current = verify.expected_scenarios("0.7.2")
        self.assertEqual(len(previous), 18)
        self.assertEqual(current, previous | {"i07", "i08", "i09", "c07"})
        self.assertIsNone(verify.startup_timing(self.root / "no-log", {"version": "0.6.7"}))

    def test_startup_timing_only_accepts_the_current_instance_and_monotone_elapsed_time(self):
        log = self.root / "startup-timing.jsonl"
        runtime = {"version": "0.7.2", "instanceId": "current", "firstRun": False}
        phases = [
            "desktop_prepare", "initdb", "postgres_start", "database", "migrations", "seed",
            "api_ready", "service_ready", "first_interactive",
        ]
        rows = [
            {"instanceId": "current", "phase": phase, "durationMs": 10, "status": "ok"}
            for phase in phases
        ]
        rows[0]["elapsedMs"] = 10
        rows[1]["status"] = "skipped"
        rows[-2]["elapsedMs"] = 21
        rows[-1]["elapsedMs"] = 31
        old = {**rows[-1], "instanceId": "previous", "elapsedMs": 999}

        def save(events):
            log.write_text("".join(json.dumps(row) + "\n" for row in [old, *events]), encoding="utf-8")

        save(rows[:-1])
        with (
            patch.object(verify.time, "monotonic", side_effect=[0, 1, 31]),
            patch.object(verify.time, "sleep"),
            self.assertRaisesRegex(AssertionError, "first_interactive"),
        ):
            verify.startup_timing(log, runtime)
        save(rows)
        self.assertEqual(verify.startup_timing(log, runtime)["elapsedMs"], 31)
        save([*rows, rows[-1]])
        with self.assertRaisesRegex(AssertionError, "重复记录"):
            verify.startup_timing(log, runtime)
        rows[-1]["elapsedMs"] = 19
        save(rows)
        with self.assertRaisesRegex(AssertionError, "累计计时"):
            verify.startup_timing(log, runtime)

    def test_double_close_posts_two_messages_to_the_same_window(self):
        desktop = verify.Desktop(self.root / "app.exe", self.root / "one")
        proc = Mock(pid=42)
        proc.poll.return_value = None
        proc.wait.return_value = 0
        desktop.children.append(proc)
        with (
            patch.object(verify, "window_titles", return_value={99: "主窗"}),
            patch.object(verify, "post_close") as post,
        ):
            desktop.stop(double=True)
        self.assertEqual(post.call_args_list, [call(99), call(99)])

    def test_double_close_rejects_lingering_runtime(self):
        desktop = verify.Desktop(self.root / "app.exe", self.root / "one")
        desktop.data.mkdir()
        desktop.runtime.write_text("{}")
        desktop.children.append(Mock(poll=lambda: None, wait=lambda timeout: 0))
        with (
            patch.object(verify, "window_titles", return_value={99: "主窗"}),
            patch.object(verify, "post_close"),
            self.assertRaisesRegex(AssertionError, "早于服务退出"),
        ):
            desktop.stop(double=True)

    def test_failure_check_requires_visible_detail_and_restores_test_database(self):
        desktop = verify.Desktop(self.root / "app.exe", self.root / "two")
        pg = desktop.data / "pgdata"
        (pg / "global").mkdir(parents=True)
        (pg / "PG_VERSION").write_bytes(b"16\n")
        (pg / "global/pg_control").write_bytes(b"original")
        error = desktop.data / "logs/startup-error.txt"
        error.parent.mkdir()
        detail = "检查数据库目录失败：数据库目录非空但缺少 PG_VERSION，已保留原数据"

        def launch():
            self.assertFalse((pg / "PG_VERSION").exists())
            error.write_bytes(f"123-456\r\n{detail}".encode())
            return Mock(pid=123, poll=lambda: None)

        with (
            patch.object(desktop, "launch", side_effect=launch),
            patch.object(desktop, "stop") as stop,
            patch.object(verify, "window_titles", return_value={99: "本地服务启动失败"}),
            patch.object(verify, "window_text", return_value=detail),
            patch("builtins.print"),
        ):
            desktop.verify_missing_version()
        stop.assert_called_once()
        self.assertEqual((pg / "PG_VERSION").read_bytes(), b"16\n")
        self.assertEqual((pg / "global/pg_control").read_bytes(), b"original")

        # 错误只存在于磁盘，用户看到的仍是旧版笼统提示时必须失败。
        with (
            patch.object(desktop, "launch", side_effect=launch),
            patch.object(desktop, "stop"),
            patch.object(verify, "window_titles", return_value={99: "本地服务启动失败"}),
            patch.object(verify, "window_text", return_value="本地服务进程提前退出（退出码 1）"),
            patch.object(verify.time, "monotonic", side_effect=[0, 1, 61]),
            patch.object(verify.time, "sleep"),
            self.assertRaisesRegex(AssertionError, "加载窗未显示"),
        ):
            desktop.verify_missing_version()
        self.assertEqual((pg / "PG_VERSION").read_bytes(), b"16\n")
