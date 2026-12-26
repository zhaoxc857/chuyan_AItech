"""离线替身检查，不启动 Windows Installer 或真实桌面进程。"""
import copy
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import verify_msi_upgrade as upgrade


class UpgradeChecks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="career-upgrade-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.msi = self.root / "CareerSim-0.1.4-windows-x64-zh-CN.msi"
        self.msi.write_bytes(b"test image")

    @unittest.skipUnless(os.name == "nt", "Windows 命令行流程，使用模拟的安装包和清理函数")
    def test_upgrade_does_not_claim_full_cleanup_for_third_party_or_unknown_files(self):
        scratch_dir = tempfile.TemporaryDirectory(prefix="career-upgrade-test-")
        self.addCleanup(scratch_dir.cleanup)
        root = Path(scratch_dir.name).resolve()
        if not str(root).isascii():
            self.skipTest("MSI 命令行需要 ASCII 临时目录")
        appdata = root / "profile/Profile/AppData"
        log = appdata / "LocalLow/ChatterflyPY/LOG/APP/FyTool_123.log"
        log.parent.mkdir(parents=True)
        log.touch()
        scratch = Mock()
        scratch.name = str(root)
        locked = PermissionError("locked")
        locked.winerror, locked.filename = 32, str(log)
        scratch.cleanup.side_effect = locked
        with (
            patch.object(upgrade.sys, "argv", ["verify", "old", "new"]),
            patch.object(upgrade, "package_version", side_effect=["0.5.2", "0.5.3"] * 2),
            patch.object(upgrade.tempfile, "TemporaryDirectory", return_value=scratch),
            patch.object(upgrade, "extract"), patch.object(upgrade, "run"),
            patch.object(upgrade.time, "sleep"), patch("shutil.rmtree") as remove,
            patch("builtins.print") as printed,
        ):
            upgrade.main()
            self.assertNotIn("均已清理", str(printed.call_args_list))
            self.assertIn("清理未完成", str(printed.call_args_list))
            remove.assert_called_once_with(root.resolve(), ignore_errors=True)
            (appdata / "unexpected.db").touch()
            with self.assertRaises(AssertionError):
                upgrade.main()

    def test_hash_mismatch_rejected_before_extract(self):
        checksum = hashlib.sha256(self.msi.read_bytes()).hexdigest()
        (self.root / "SHA256SUMS.txt").write_text(checksum + "  " + self.msi.name, encoding="utf-8")
        self.assertEqual(upgrade.package_version(self.msi), "0.1.4")
        self.msi.write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "摘要"):
            upgrade.package_version(self.msi)

    def test_only_admin_extraction_to_a_new_dir(self):
        dest = self.root / "new image"
        with (
            patch.dict(os.environ, {"SystemRoot": str(self.root)}),
            patch.object(upgrade.subprocess, "CREATE_NO_WINDOW", 0, create=True),
            patch.object(upgrade.subprocess, "run") as execute,
        ):
            with self.assertRaisesRegex(AssertionError, "镜像"):
                upgrade.extract(self.msi, dest)
            command = execute.call_args.args[0]
            self.assertIn(" /a ", command)
            self.assertNotIn(" /i ", command)
            self.assertNotIn(" /x ", command)
            self.assertIn(' TARGETDIR="' + str(dest) + '"', command)
            self.assertFalse(execute.call_args.kwargs["shell"])
            with self.assertRaises(FileExistsError):
                upgrade.extract(self.msi, dest)
            execute.assert_called_once()

    def test_sandbox_and_shutdown_even_on_assertion(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "unused", "PLATFORM_PROVIDER_MODE": "auto"}):
            desktop = upgrade.isolated_desktop(self.root / "desktop.exe", self.root / "test")
        self.assertNotIn("OPENAI_API_KEY", desktop.env)
        self.assertEqual(desktop.env["PLATFORM_PROVIDER_MODE"], "mock")
        for name in ["LOCALAPPDATA", "APPDATA", "WEBVIEW2_USER_DATA_FOLDER", "CAREER_SIM_DATA_DIR",
                     "TEMP", "TMP", "USERPROFILE", "HOME", "PUBLIC"]:
            self.assertTrue(Path(desktop.env[name]).is_relative_to(desktop.work))
        desktop.launch = Mock()
        desktop.check = Mock(side_effect=AssertionError("startup"))
        desktop.stop = Mock()
        with self.assertRaisesRegex(AssertionError, "startup"):
            with upgrade.running(desktop, "0.1.4", first=True):
                self.fail("unexpected client")
        desktop.stop.assert_called_once()

    def test_control_header_change_detects_a_new_cluster(self):
        path = self.root / "pgdata/global"
        path.mkdir(parents=True)
        (path.parent / "PG_VERSION").write_text("17", encoding="ascii")
        control = path / "pg_control"
        control.write_bytes(b"12345678abc")
        first = upgrade.cluster_identity(self.root)
        control.write_bytes(b"12345678xyz")
        self.assertEqual(upgrade.cluster_identity(self.root), first)
        control.write_bytes(b"12345679xyz")
        self.assertNotEqual(upgrade.cluster_identity(self.root), first)

    def test_postgres_must_come_from_current_image_without_reinitializing(self):
        if not str(self.root).isascii():
            self.skipTest("回归需要 ASCII 临时目录")
        desktop = Mock(data=self.root, exe=self.root / "new/desktop.exe")
        old, new = [self.root / image / "career-sim/postgres/bin/postgres.exe" for image in ("old", "new")]
        for binary in (old, new):
            binary.parent.mkdir(parents=True)
            binary.touch()
        log = self.root / "logs/supervisor.log"
        log.parent.mkdir()
        runtime = {"instanceId": "new-id", "firstRun": False}
        for binary, init in [(new, ""), (old, ""), (new, "exec initdb: forbidden")]:
            log.write_text(f"instance=old-id x\nexec initdb: expected\ninstance=new-id y\n{init}\n"
                           f"exec postgres: {binary} -D data\n启动完成 instance=new-id 正常\n", encoding="utf-8")
            if binary == new and not init:
                upgrade.verify_pg_binary(desktop, runtime)
            else:
                with self.assertRaises(AssertionError):
                    upgrade.verify_pg_binary(desktop, runtime)

    def test_upgrade_expects_exact_tie_wording_only_for_the_known_c01_mock(self):
        old = "本次「向客户解释项目延期」练习中，「表达结构」表现最好。已观察 11/11 项绑定指标，任务综合分 75.0。"
        new = "本次「向客户解释项目延期」练习中，已计分的 6 个维度均为 75.0 分。已观察 11/11 项绑定指标，任务综合分 75.0。"
        report = {
            "scenarioStableKey": "c01", "summary": old, "overallScore": 75.0,
            "dimensions": [{"code": f"D{i}", "score": 75.0} for i in range(1, 7)],
            "criteria": [{"level": 4, "status": "observed"} for _ in range(11)],
        }
        expected = upgrade.expected_upgrade_report(report, "0.5.2", "0.5.3")
        self.assertEqual(report["summary"], old)
        self.assertEqual(expected, {**report, "summary": new})
        self.assertEqual(upgrade.expected_upgrade_report(report, "0.5.1", "0.5.2"), report)
        self.assertEqual(upgrade.expected_upgrade_report(expected, "0.5.3", "0.6.0"), expected)
        for changed in [
            {"summary": "别的摘要"}, {"overallScore": 76.0}, {"scenarioStableKey": "i02"},
            {"criteria": [{"level": 5, "status": "observed"}] * 11},
            {"criteria": report["criteria"][:-1]}, {"dimensions": [{"score": 65.0}] * 6},
        ]:
            with self.assertRaises(AssertionError):
                upgrade.expected_upgrade_report({**report, **changed}, "0.5.2", "0.5.3")

    def test_report_fingerprint_excludes_only_separately_verified_actor_fields(self):
        session = {"sessionId": "s", "state": "REPORT_READY", "recentTurns": [
            {"turnId": str(n), "ordinal": n, "studentAnswer": {"text": f"回答 {n}"}} for n in range(1, 9)
        ]}
        report = {
            "state": "REPORT_READY", "sessionId": "s", "reportId": "r", "generatedAt": "now",
            "quality": "complete", "overallScore": 80, "generatedBy": {"providerProfileId": "mock-demo"},
            "dimensions": [{"code": f"D{n}", "status": "observed", "score": 80} for n in range(1, 7)],
            "criteria": [{"code": "D1.1", "status": "observed", "level": 4, "evidence": [{"quote": "回答"}]}],
        }
        initial = upgrade.fingerprint(session, report)
        report["generatedBy"].update(actorProvider="mock", actorModelId="mock-actor-v1")
        self.assertEqual(initial, upgrade.fingerprint(session, report))
        for field in ("student", "overall", "dimension", "criterion", "quote", "judge", "summary", "action"):
            s, r = copy.deepcopy((session, report))
            if field == "student":
                s["recentTurns"][0]["studentAnswer"]["text"] = "变动"
            elif field == "overall":
                r["overallScore"] = 70
            elif field == "dimension":
                r["dimensions"][0]["score"] = 70
            elif field == "criterion":
                r["criteria"][0]["level"] = 3
            elif field == "quote":
                r["criteria"][0]["evidence"][0]["quote"] = "变动"
            elif field == "judge":
                r["generatedBy"]["judgeModelId"] = "mock-judge-v2"
            elif field == "summary":
                r["summary"] = "变动"
            else:
                r["criteria"][0]["action"] = "变动"
            self.assertNotEqual(initial, upgrade.fingerprint(s, r), field)

    def test_actor_corrections_require_conservative_turn_sources_and_never_real_models(self):
        def report(provider, model):
            return {"generatedBy": {"actorProvider": provider, "actorModelId": model}}

        before = report("mock", "mock-actor-v1")
        absent = {"recentTurns": [{"roleReply": {"text": "答复"}}]}
        mock = {"recentTurns": [{"roleReply": {"text": "答复"}, "actorSource": "mock"}]}
        mixed = {"recentTurns": mock["recentTurns"] + [dict(actorSource="script_fallback", roleReply={"text": "预置"})]}
        with patch("builtins.print") as printed:
            upgrade.compare_actor(before, before, absent)
            for source, turn in [("unknown", absent), ("mock", mock), ("mixed", mixed)]:
                upgrade.compare_actor(before, report(source, source), turn)
            self.assertIn("actorProvider", printed.call_args.args)
            self.assertIn("actorModelId", printed.call_args.args)
        for source, model, turn in [("unknown", "unknown", mock), ("mock", "mock", absent), ("mixed", "mixed", mock),
                                    ("mock", "mock-unexpected", mock), ("chatgpt-plan", "real", mock),
                                    ("openai-compatible", "mock", mock), ("unknown", "gpt-4", absent)]:
            with self.assertRaises(AssertionError):
                upgrade.compare_actor(before, report(source, model), turn)

    def fake_images(self):
        root = self.root.resolve()
        for version in ("old", "new"):
            directory = root / version / "应用"
            directory.mkdir(parents=True)
            (directory / "career-sim-desktop.exe").write_text(version, encoding="ascii")
        previous, current = (root / folder / "应用/career-sim-desktop.exe" for folder in ("old", "new"))
        return root, previous, current

    def test_same_path_switch_uses_only_the_two_fresh_images(self):
        root, previous, current = self.fake_images()
        with patch.object(upgrade, "check_payload"):
            with self.assertRaises(AssertionError):
                upgrade.swap_images(root, self.msi, current)
            actual = upgrade.swap_images(root, previous, current)
        self.assertEqual(previous, actual)
        self.assertEqual(actual.read_text(encoding="ascii"), "new")
        self.assertEqual((root / "retired/应用/career-sim-desktop.exe").read_text(encoding="ascii"), "old")

    def test_retirement_rejects_wrong_root_crossed_images_duplicate_program_or_occupied_target(self):
        root, previous, current = self.fake_images()
        with self.assertRaises(AssertionError):
            upgrade.retire_image(root / "untrusted", previous, current)
        with self.assertRaises(AssertionError):
            upgrade.retire_image(root, current, previous)
        with self.assertRaises(AssertionError):
            upgrade.retire_image(root, self.msi, current)
        (root / "new/career-sim-desktop.exe").touch()
        with self.assertRaisesRegex(AssertionError, "只有一个"):
            upgrade.retire_image(root, previous, current)
        (root / "retired").mkdir()
        with self.assertRaisesRegex(AssertionError, "占用"):
            upgrade.retire_image(root, previous, current)
        self.assertTrue(previous.is_file() and current.is_file())

    @unittest.skipUnless(os.name == "nt", "仅在 Windows 的临时目录验证真实 NTFS 目录联接")
    def test_retirement_leaves_the_original_broken_junction_and_new_image_alone(self):
        import _winapi

        root, previous, current = self.fake_images()
        data = root / "profile/Local/com.career-sim.desktop"
        data.mkdir(parents=True)
        target = previous.parent / "career-sim/postgres"
        target.mkdir(parents=True)
        alias = data / "pgsql"
        _winapi.CreateJunction(str(target), str(alias))
        self.assertTrue(alias.is_dir())
        with patch.object(upgrade.Path, "rename", side_effect=PermissionError("occupied")):
            with self.assertRaises(PermissionError):
                upgrade.retire_image(root, previous, current)
        self.assertTrue(alias.is_dir() and previous.is_file())
        saved = upgrade.retire_image(root, previous, current)
        upgrade.verify_retired(*saved)
        self.assertTrue(current.is_file())
        self.assertFalse(previous.exists())
        self.assertTrue((root / "retired/应用/career-sim-desktop.exe").is_file())
