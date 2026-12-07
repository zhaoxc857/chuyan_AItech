"""PostgreSQL 检查器的标准库离线回归；所有命令和 socket 均为受控替身。

文件系统用例仅在当前源码副本 .local/verification/ 下创建并清理自身数据。
不启动 PostgreSQL、pytest 后端套件、API、Worker，不访问系统凭据或网络。
"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import run_postgres_checks as runner


class PostgresRunnerTests(unittest.TestCase):
    def setUp(self):
        base = runner.confined(runner.ROOT / ".local/verification/pg-runner-unittest", runner.ROOT, "离线测试目录")
        base.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: base.rmdir() if base.exists() else None)
        temporary = tempfile.TemporaryDirectory(prefix="case-", dir=base)
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.root = self.workspace / "copy"
        self.platform = self.root / "services/platform"
        self.platform.mkdir(parents=True)
        (self.root / "contracts").mkdir()
        (self.platform / "scripts").mkdir()
        (self.platform / "scripts/run-tests.py").touch()
        (self.platform / "pyproject.toml").touch()
        (self.platform / "tests").mkdir()
        self.binaries = self.root / "pg-bin"
        self.binaries.mkdir()
        for name in ("initdb", "pg_ctl", "postgres"):
            (self.binaries / name).touch()
            (self.binaries / (name + ".exe")).touch()
        self.runtime = self.root / "runs/current"
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self.calls = []
        self.effects = {}
        self.running = False
        self.partial_start = True
        inherited = {
            "PATH": "controlled-system-path",
            "PLATFORM_DATABASE_URL": "postgresql://external/app",
            "PLATFORM_TEST_DATABASE_URL": "postgresql://external/tests",
            "PLATFORM_CONTRACTS_DIR": str(self.workspace / "external-contracts"),
            "PLATFORM_PROVIDER_ACTOR": "external-provider",
            "PLATFORM_PROVIDER_HTTP_BASE_URL": "https://external.invalid",
            "DATABASE_URL": "postgresql://external/generic",
            "PGHOST": "external-host", "PGPORT": "5432", "PGDATABASE": "external-db",
            "PGSERVICE": "external-service", "PGSERVICEFILE": "external-service-file",
            "PGPASSFILE": "external-credential-file", "PGOPTIONS": "external-options",
            "PYTEST_ADDOPTS": "-p external_plugin --basetemp=external",
            "PYTEST_PLUGINS": "external_plugin", "PYTEST_DEBUG_TEMPROOT": "external",
            "COVERAGE_FILE": "external-coverage", "COVERAGE_PROCESS_START": "external-config",
            "PYTHONPATH": "external-pythonpath", "PYTHONHOME": "external-pythonhome",
            "PYTHONPYCACHEPREFIX": "external-pycache",
            "TEMP": "external-temp", "TMP": "external-temp", "TMPDIR": "external-temp",
            "HOME": "external-home", "USERPROFILE": "external-home",
            "APPDATA": "external-appdata", "LOCALAPPDATA": "external-appdata",
            "XDG_CACHE_HOME": "external-cache", "PYTHONUSERBASE": "external-userbase",
        }
        self.enterContext(patch.dict(os.environ, inherited, clear=True))
        self.enterContext(patch.object(runner, "ROOT", self.root))
        self.enterContext(patch.object(runner, "PLATFORM", self.platform))
        self.enterContext(patch.object(runner, "WINDOWS", False))
        self.command_mock = self.enterContext(patch.object(runner.subprocess, "run", side_effect=self.fake_run))
        self.which = self.enterContext(patch.object(runner.shutil, "which", return_value=str(self.binaries / "pg_ctl")))
        self.copytree = self.enterContext(patch.object(runner.shutil, "copytree", side_effect=AssertionError("禁止隐式复制 PostgreSQL")))
        self.gettempdir = self.enterContext(patch.object(runner.tempfile, "gettempdir", side_effect=AssertionError("安全模式不得读取系统临时目录")))
        self.socket = self.enterContext(patch.object(runner.socket, "socket"))
        self.listener = MagicMock()
        self.listener.getsockname.return_value = ("127.0.0.1", 55439)
        self.socket.return_value.__enter__.return_value = self.listener

    def fake_run(self, command, **kwargs):
        name = Path(command[0]).stem
        if name == "initdb":
            stage = "initdb"
        elif name == "pg_ctl":
            if command[-1] == "stop":
                stage = command[command.index("-m") + 1]
            else:
                stage = command[-1]
        elif name == "icacls":
            stage = "acl"
        elif str(self.platform / "scripts/run-tests.py") in command:
            stage = "tests"
        else:
            raise AssertionError(f"未授权命令：{command}")
        self.calls.append((stage, list(command), kwargs))
        if stage == "start":
            self.running = self.partial_start
        effect = self.effects.get(stage)
        if callable(effect):
            effect = effect(command, kwargs)
        if isinstance(effect, BaseException):
            raise effect
        code = effect if effect is not None else (0 if stage != "status" or self.running else 3)
        if kwargs.get("check") and code:
            raise subprocess.CalledProcessError(code, command)
        if stage in {"fast", "immediate"} and code == 0:
            self.running = False
        return subprocess.CompletedProcess(command, code, stdout=b"", stderr=b"")

    def invoke(self, *args):
        if not args:
            args = ("--safe-copy", "--runtime-dir", "runs/current")
        with contextlib.redirect_stdout(self.stdout), contextlib.redirect_stderr(self.stderr):
            return runner.main(list(args))

    def stages(self):
        return [stage for stage, _, _ in self.calls]

    def call(self, stage):
        return next((command, kwargs) for name, command, kwargs in self.calls if name == stage)

    def assert_no_execution(self):
        self.command_mock.assert_not_called()
        self.socket.assert_not_called()
        self.copytree.assert_not_called()
        self.gettempdir.assert_not_called()

    def test_safe_success_confines_paths_environment_and_test_command(self):
        self.assertEqual(self.invoke(), 0, self.stderr.getvalue())
        self.assertEqual(self.stages(), ["initdb", "start", "tests", "fast"])
        self.assertFalse(self.running)
        self.assertTrue((self.runtime / "data").is_dir())  # 不删除失败排查证据。
        self.listener.bind.assert_called_once_with(("127.0.0.1", 0))
        self.socket.return_value.__exit__.assert_called_once()
        env = self.call("tests")[1]["env"]
        expected = "postgresql+psycopg://postgres@127.0.0.1:55439/career_sim_test"
        self.assertEqual(env["PLATFORM_DATABASE_URL"], expected)
        self.assertEqual(env["PLATFORM_TEST_DATABASE_URL"], expected)
        self.assertEqual(env["PLATFORM_REQUIRE_POSTGRES"], "1")
        self.assertEqual(env["PLATFORM_PROVIDER_ACTOR"], "mock")
        self.assertEqual(env["PLATFORM_CONTRACTS_DIR"], str(self.root / "contracts"))
        self.assertEqual(env["PGHOST"], "127.0.0.1")
        self.assertEqual(env["PGPORT"], "55439")
        self.assertEqual(env["PGDATABASE"], "career_sim_test")
        for key in ("PGSERVICE", "PGSERVICEFILE", "PGPASSFILE", "PGOPTIONS", "DATABASE_URL", "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DEBUG_TEMPROOT", "PYTHONPATH", "PYTHONHOME", "COVERAGE_FILE", "COVERAGE_PROCESS_START", "PLATFORM_PROVIDER_HTTP_BASE_URL"):
            self.assertNotIn(key, env)
        for key in ("TMP", "TEMP", "TMPDIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "PYTHONUSERBASE", "PYTHONPYCACHEPREFIX", "PGSYSCONFDIR"):
            with self.subTest(environment=key):
                self.assertTrue(Path(env[key]).resolve().is_relative_to(self.runtime))
        self.assertEqual(env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"], "1")
        self.assertEqual(env["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertEqual(os.environ["PLATFORM_DATABASE_URL"], "postgresql://external/app")
        for _, command, kwargs in self.calls:
            self.assertIs(kwargs["env"], env)
            self.assertGreater(kwargs["timeout"], 0)
            if "-D" in command:
                self.assertEqual(command[command.index("-D") + 1], str(self.runtime / "data"))
        start, _ = self.call("start")
        self.assertEqual(start[start.index("-l") + 1], str(self.runtime / "logs/postgres.log"))
        self.assertIn("-h 127.0.0.1 -p 55439", start[start.index("-o") + 1])
        self.assertIn("unix_socket_directories=''", start[start.index("-o") + 1])
        command, kwargs = self.call("tests")
        self.assertEqual(command[:4], [runner.sys.executable, "-B", "-s", str(self.platform / "scripts/run-tests.py")])
        self.assertEqual(command[command.index("-c") + 1], str(self.platform / "pyproject.toml"))
        self.assertIn(str(self.platform / "tests"), command)
        self.assertEqual(command[command.index("-p") + 1], "no:cacheprovider")
        self.assertIn(f"cache_dir={self.runtime / 'cache/pytest'}", command)
        self.assertEqual(command[command.index("--basetemp") + 1], str(self.runtime / "pytest-tmp"))
        self.assertEqual(command[command.index("--ignore") + 1], str(self.platform / "tests/test_byok_windows.py"))
        self.assertEqual(command[-1], "-ra")
        self.assertEqual(kwargs["cwd"], self.platform)
        self.assertIn("tests/test_byok_windows.py", self.stdout.getvalue())
        self.assertIn("不代表完整后端全部通过", self.stdout.getvalue())
        self.gettempdir.assert_not_called()
        self.copytree.assert_not_called()

    def test_safe_default_runtime_is_unique_and_in_source_copy(self):
        self.assertEqual(self.invoke("--safe-copy"), 0)
        initdb, _ = self.call("initdb")
        runtime = Path(initdb[initdb.index("-D") + 1]).parent
        self.assertEqual(runtime.parent, self.root / ".local/postgres-checks")
        self.assertEqual(len(runtime.name), 32)
        self.gettempdir.assert_not_called()

    def test_safe_accepts_absolute_path_inside_copy(self):
        self.assertEqual(self.invoke("--safe-copy", "--runtime-dir", str(self.runtime)), 0)
        self.assertTrue(self.runtime.is_dir())

    def test_safe_normalizes_dotdot_inside_copy(self):
        self.assertEqual(self.invoke("--safe-copy", "--runtime-dir", "runs/unused/../current"), 0)
        self.assertFalse((self.root / "runs/unused").exists())
        self.assertEqual(self.call("initdb")[0][2], str(self.runtime / "data"))

    def test_rejects_relative_absolute_and_root_escapes_without_writes(self):
        outside = self.workspace / "outside/new"
        for requested in ("../outside/new", str(outside), str(self.root), "."):
            with self.subTest(path=requested):
                self.assertNotEqual(self.invoke("--safe-copy", "--runtime-dir", requested), 0)
                self.assertFalse(outside.exists())
                self.assert_no_execution()

    def test_rejects_resolved_link_or_junction_escape(self):
        candidate = self.root / "linked/current"
        original = Path.resolve

        def redirected(path, *args, **kwargs):
            if path == candidate:
                return self.workspace / "outside/current"
            return original(path, *args, **kwargs)

        with patch.object(Path, "resolve", autospec=True, side_effect=redirected):
            self.assertNotEqual(self.invoke("--safe-copy", "--runtime-dir", "linked/current"), 0)
        self.assertIn("解析后", self.stderr.getvalue())
        self.assertFalse((self.root / "linked").exists())
        self.assert_no_execution()

    def test_rejects_preexisting_runtime_without_stopping_it(self):
        self.runtime.mkdir(parents=True)
        marker = self.runtime / "existing-instance"
        marker.write_text("owned by another run", encoding="utf-8")
        self.assertNotEqual(self.invoke(), 0)
        self.assertEqual(marker.read_text(encoding="utf-8"), "owned by another run")
        self.assertIn("拒绝复用", self.stderr.getvalue())
        self.assert_no_execution()

    def test_runtime_override_requires_safe_mode(self):
        self.assertNotEqual(self.invoke("--runtime-dir", "runs/current"), 0)
        self.assertFalse(self.runtime.exists())
        self.assert_no_execution()

    def test_safe_rejects_path_plugin_config_and_ignore_overrides(self):
        disallowed = [
            ["--basetemp", "external"], ["-o", "cache_dir=external"],
            ["--override-ini=addopts=-p external"], ["-p", "external"],
            ["-c", "external.ini"], ["--rootdir", "external"],
            ["tests/test_byok_windows.py"], ["--ignore=tests/test_rules.py"],
            ["--runtime-di", "external"], ["--maxfail=0"], ["--maxfail", "0"],
            ["-k"], ["-k", "-pplugin"], ["-r", "unknown"],
        ]
        for args in disallowed:
            with self.subTest(args=args):
                self.assertNotEqual(self.invoke("--safe-copy", "--runtime-dir", "runs/current", *args), 0)
                self.assertFalse(self.runtime.exists())
                self.assert_no_execution()

    def test_safe_allows_only_selection_and_report_options(self):
        args = ["-vv", "-q", "-x", "-ra", "-r", "s", "-k", "not slow and rules", "-m", "postgres", "--maxfail", "2", "--maxfail=3"]
        self.assertEqual(self.invoke("--safe-copy", "--runtime-dir", "runs/current", "--", *args), 0)
        command, _ = self.call("tests")
        self.assertEqual(command[-len(args):], args)
        self.assertIn(str(self.platform / "tests/test_byok_windows.py"), command)

    def test_help_does_not_discover_tools_create_directories_or_start_processes(self):
        with self.assertRaises(SystemExit) as caught:
            self.invoke("--help")
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("--safe-copy", self.stdout.getvalue())
        self.assertIn("--runtime-dir", self.stdout.getvalue())
        self.assertIn("系统临时目录", self.stdout.getvalue())
        self.which.assert_not_called()
        self.assert_no_execution()
        self.assertFalse(self.runtime.exists())

    def test_missing_postgres_fails_before_runtime_creation(self):
        self.which.return_value = None
        self.assertNotEqual(self.invoke(), 0)
        self.assertIn("不会降级 SQLite", self.stderr.getvalue())
        self.assertFalse(self.runtime.exists())
        self.assert_no_execution()

    def test_incomplete_postgres_tools_fail_before_runtime_creation(self):
        (self.binaries / "initdb").unlink()
        self.assertNotEqual(self.invoke(), 0)
        self.assertIn("工具不完整", self.stderr.getvalue())
        self.assertFalse(self.runtime.exists())
        self.assert_no_execution()

    def test_windows_unicode_runtime_fails_before_any_directory_or_process(self):
        with patch.object(runner, "WINDOWS", True):
            self.assertNotEqual(self.invoke("--safe-copy", "--runtime-dir", "中文/pg-run"), 0)
        self.assertIn("ASCII", self.stderr.getvalue())
        self.assertIn("启动前", self.stderr.getvalue())
        self.assertFalse((self.root / "中文").exists())
        self.which.assert_not_called()
        self.assert_no_execution()

    def test_windows_unicode_binaries_are_rejected_without_ascii_copy(self):
        # 单独模拟 ASCII 运行路径已通过，隔离验证工具路径的第二道检查。
        original = runner.require_ascii

        def only_binaries(runtime, binaries=None):
            if binaries is not None:
                original(Path("ascii/runtime"), Path("中文/postgres/bin"))

        with patch.object(runner, "WINDOWS", True), patch.object(runner, "require_ascii", side_effect=only_binaries):
            self.assertNotEqual(self.invoke(), 0)
        self.assertIn("ASCII", self.stderr.getvalue())
        self.assertFalse(self.runtime.exists())
        self.assert_no_execution()

    def test_runtime_creation_failure_does_not_start_pg_or_run_tests(self):
        def fail_mkdir(path, *args, **kwargs):
            if path == self.runtime:
                raise PermissionError("controlled runtime permission failure")
            return original_mkdir(path, *args, **kwargs)

        original_mkdir = Path.mkdir
        with patch.object(Path, "mkdir", autospec=True, side_effect=fail_mkdir):
            self.assertNotEqual(self.invoke(), 0)
        self.assertIn("PermissionError", self.stderr.getvalue())
        self.assertEqual(self.stages(), [])
        self.assertFalse(self.running)

    def test_default_runtime_directory_resolution_failure_is_nonzero(self):
        self.gettempdir.side_effect = PermissionError("controlled temp resolution failure")
        self.assertNotEqual(self.invoke("-ra"), 0)
        self.assertIn("无法解析系统临时目录", self.stderr.getvalue())
        self.which.assert_not_called()
        self.command_mock.assert_not_called()
        self.socket.assert_not_called()

    def test_windows_acl_failure_is_bounded_and_does_not_start_pg(self):
        self.effects["acl"] = 13
        # 本测试仅验证 Windows 命令；真实非 ASCII 拒绝规则在独立用例验证。
        with patch.object(runner, "WINDOWS", True), patch.object(runner, "require_ascii"):
            self.assertEqual(self.invoke(), 13)
        self.assertEqual(self.stages(), ["acl"])
        command, kwargs = self.call("acl")
        self.assertEqual(command[1], str(self.runtime))
        self.assertEqual(kwargs["timeout"], 10)
        self.assertEqual(kwargs["env"]["TEMP"], str(self.runtime / "tmp"))
        self.copytree.assert_not_called()

    def test_initdb_failure_preserves_code_without_stop(self):
        self.effects["initdb"] = 12
        self.assertEqual(self.invoke(), 12)
        self.assertEqual(self.stages(), ["initdb"])
        self.assertIn("initdb", self.stderr.getvalue())

    def test_initdb_timeout_without_start_does_not_stop_any_instance(self):
        self.effects["initdb"] = subprocess.TimeoutExpired("controlled initdb", runner.INIT_TIMEOUT)
        self.assertEqual(self.invoke(), 124)
        self.assertEqual(self.stages(), ["initdb"])
        self.assertIn("TimeoutExpired", self.stderr.getvalue())

    def test_partial_start_nonzero_is_stopped_and_original_code_survives(self):
        self.effects["start"] = 8
        self.assertEqual(self.invoke(), 8)
        self.assertEqual(self.stages(), ["initdb", "start", "fast"])
        self.assertFalse(self.running)
        self.assertIn("PostgreSQL 启动失败", self.stderr.getvalue())

    def test_partial_start_timeout_is_stopped_and_timeout_code_survives(self):
        self.effects["start"] = subprocess.TimeoutExpired("controlled start", runner.START_WAIT + 5)
        self.assertEqual(self.invoke(), 124)
        self.assertEqual(self.stages(), ["initdb", "start", "fast"])
        self.assertFalse(self.running)
        self.assertIn("TimeoutExpired", self.stderr.getvalue())

    def test_start_oserror_still_attempts_cleanup(self):
        self.effects["start"] = OSError("controlled startup failure")
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.stages(), ["initdb", "start", "fast"])
        self.assertFalse(self.running)

    def test_start_interruption_still_stops_partially_started_instance(self):
        self.effects["start"] = KeyboardInterrupt()
        self.assertEqual(self.invoke(), 130)
        self.assertEqual(self.stages(), ["initdb", "start", "fast"])
        self.assertFalse(self.running)

    def test_failed_start_with_absent_server_needs_no_immediate_stop(self):
        self.partial_start = False
        self.effects.update(start=7, fast=1)
        self.assertEqual(self.invoke(), 7)
        self.assertEqual(self.stages(), ["initdb", "start", "fast", "status"])
        self.assertIn("清理 fast stop 失败", self.stderr.getvalue())
        self.assertIn("status=3", self.stdout.getvalue())

    def test_test_failure_preserves_exit_code_and_stops_instance(self):
        self.effects["tests"] = 5
        self.assertEqual(self.invoke(), 5)
        self.assertEqual(self.stages(), ["initdb", "start", "tests", "fast"])
        self.assertFalse(self.running)
        self.assertIn("后端测试失败：退出码 5", self.stderr.getvalue())

    def test_test_timeout_preserves_timeout_and_stops_instance(self):
        self.effects["tests"] = subprocess.TimeoutExpired("controlled tests", runner.TEST_TIMEOUT)
        self.assertEqual(self.invoke(), 124)
        self.assertEqual(self.stages(), ["initdb", "start", "tests", "fast"])
        self.assertFalse(self.running)

    def test_test_launch_failure_preserves_error_and_stops_instance(self):
        self.effects["tests"] = OSError("controlled test launch error")
        self.assertEqual(self.invoke(), 1)
        self.assertFalse(self.running)
        self.assertIn("controlled test launch error", self.stderr.getvalue())
        self.assertEqual(self.stages()[-1], "fast")

    def test_test_interruption_preserves_interrupt_code_and_stops_instance(self):
        self.effects["tests"] = KeyboardInterrupt()
        self.assertEqual(self.invoke(), 130)
        self.assertFalse(self.running)
        self.assertIn("被中断", self.stderr.getvalue())

    def test_fast_stop_failure_uses_bounded_immediate_fallback(self):
        self.effects["fast"] = 6
        self.assertEqual(self.invoke(), 0, self.stderr.getvalue())
        self.assertEqual(self.stages(), ["initdb", "start", "tests", "fast", "status", "immediate"])
        self.assertFalse(self.running)
        self.assertIn("清理 fast stop 失败", self.stderr.getvalue())
        for stage in ("fast", "immediate"):
            command, kwargs = self.call(stage)
            self.assertEqual(command[command.index("-D") + 1], str(self.runtime / "data"))
            self.assertEqual(command[command.index("-t") + 1], str(runner.STOP_WAIT))
            self.assertEqual(kwargs["timeout"], runner.STOP_WAIT + 5)
        self.assertEqual(self.call("status")[1]["timeout"], runner.STATUS_TIMEOUT)

    def test_fast_stop_timeout_is_reported_even_if_immediate_recovers(self):
        self.effects["fast"] = subprocess.TimeoutExpired("controlled fast stop", runner.STOP_WAIT + 5)
        self.assertEqual(self.invoke(), 0)
        self.assertFalse(self.running)
        self.assertIn("清理 fast stop 失败：TimeoutExpired", self.stderr.getvalue())
        self.assertEqual(self.stages()[-1], "immediate")

    def test_cleanup_failure_makes_otherwise_successful_tests_nonzero(self):
        self.effects.update(fast=6, immediate=9)
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.stages(), ["initdb", "start", "tests", "fast", "status", "immediate", "status"])
        self.assertTrue(self.running)  # 仅为替身状态，明确没有假报停止。
        self.assertIn("清理 fast stop 失败", self.stderr.getvalue())
        self.assertIn("清理 immediate stop 失败", self.stderr.getvalue())
        self.assertIn("无法确认本次实例已停止", self.stderr.getvalue())

    def test_cleanup_failure_does_not_replace_test_failure(self):
        self.effects.update(tests=5, fast=6, immediate=9)
        self.assertEqual(self.invoke(), 5)
        self.assertIn("退出码 5", self.stderr.getvalue())
        self.assertIn("清理 immediate stop 失败", self.stderr.getvalue())

    def test_cleanup_failure_does_not_replace_start_failure(self):
        self.effects.update(start=8, fast=6, immediate=9)
        self.assertEqual(self.invoke(), 8)
        self.assertIn("PostgreSQL 启动失败", self.stderr.getvalue())
        self.assertIn("清理 immediate stop 失败", self.stderr.getvalue())
        self.assertNotIn("tests", self.stages())

    def test_cleanup_status_failures_have_no_unbounded_retries(self):
        self.effects.update(
            fast=OSError("controlled stop access error"),
            immediate=KeyboardInterrupt(),
            status=subprocess.TimeoutExpired("controlled status", runner.STATUS_TIMEOUT),
        )
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.stages().count("status"), 2)
        self.assertEqual(self.stages().count("fast"), 1)
        self.assertEqual(self.stages().count("immediate"), 1)
        self.assertIn("清理 status 失败", self.stderr.getvalue())

    def test_cleanup_refuses_data_directory_replaced_by_escaping_link(self):
        original = Path.resolve

        def redirected(path, *args, **kwargs):
            if path == self.runtime / "data":
                return self.workspace / "outside/data"
            return original(path, *args, **kwargs)

        def replace_after_tests(command, kwargs):
            self.enterContext(patch.object(Path, "resolve", autospec=True, side_effect=redirected))
            return 0

        self.effects["tests"] = replace_after_tests
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.stages(), ["initdb", "start", "tests"])
        self.assertIn("清理安全检查失败", self.stderr.getvalue())
        self.assertFalse((self.workspace / "outside").exists())

    def test_legacy_mode_still_overrides_both_databases_without_safe_exclusion(self):
        legacy_temp = self.workspace / "legacy-temp"
        legacy_temp.mkdir()
        self.gettempdir.side_effect = None
        self.gettempdir.return_value = str(legacy_temp)
        self.assertEqual(self.invoke("-ra"), 0)
        command, kwargs = self.call("tests")
        self.assertNotIn("--ignore", command)
        self.assertNotIn("--basetemp", command)
        env = kwargs["env"]
        self.assertEqual(env["PLATFORM_DATABASE_URL"], env["PLATFORM_TEST_DATABASE_URL"])
        self.assertIn("127.0.0.1:55439", env["PLATFORM_DATABASE_URL"])
        self.assertEqual(env["PLATFORM_REQUIRE_POSTGRES"], "1")
        self.assertFalse(self.running)

    def test_child_environment_merges_loopback_no_proxy_preserving_existing_entries(self):
        with patch.dict(os.environ, {"NO_PROXY": "corp.internal, 10.0.0.0/8,localhost"}, clear=True):
            env = runner.child_environment(self.runtime, 55439, safe_copy=False)
        for key in ("NO_PROXY", "no_proxy"):
            tokens = [item.strip() for item in env[key].split(",") if item.strip()]
            self.assertEqual(tokens, ["corp.internal", "10.0.0.0/8", "localhost", "127.0.0.1", "::1"])

    def test_child_environment_preserves_no_proxy_wildcard(self):
        for raw_value in ("*", "*, corp.internal"):
            with self.subTest(no_proxy=raw_value):
                with patch.dict(os.environ, {"NO_PROXY": raw_value}, clear=True):
                    env = runner.child_environment(self.runtime, 55439, safe_copy=False)
                self.assertEqual(env["NO_PROXY"], "*")
                self.assertEqual(env["no_proxy"], "*")


if __name__ == "__main__":
    unittest.main()
