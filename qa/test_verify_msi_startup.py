"""MSI 验收脚本的离线回归。只使用临时文件和窗口替身。"""
import os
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
        verify.check_payload(app)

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
        detail = "启动数据库失败：数据库目录非空但缺少 PG_VERSION，已保留原数据"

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
