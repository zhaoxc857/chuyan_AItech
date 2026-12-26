"""联合验收入口的离线回归：真实客户端序列化 + 连接/数据库/Worker 受控替身。

不启动 API/Worker、不连接数据库、不调用供应商；注册载荷用真实请求模型校验。
"""
from __future__ import annotations

import contextlib
from copy import deepcopy
from datetime import datetime, timezone
import io
import json
import subprocess
import sys
import unittest
from http.cookies import SimpleCookie
from types import SimpleNamespace
from unittest.mock import MagicMock, call, mock_open, patch
from urllib.parse import quote

import e2e_joint_acceptance as harness
from career_sim.api.schemas import RegisterRequest
from qa_providers import BAD_QUOTE

BASE = "http://127.0.0.1:8010"
DATABASE = "sqlite+pysqlite://"  # 仅传给替身，不建立真实连接
CLI_PASSWORD = "offline-only" + ":qa@local"
CLI_DATABASE = f"postgresql+psycopg://qa:{quote(CLI_PASSWORD, safe='')}@127.0.0.1:5432/career_sim_qa"
CONFIRM = "--confirm-disposable-qa"
PHASES = ["impact_ack", "impact_ack", "deadline_probe", "options_compare", "next_update", "next_update"]


def _exclude_measurement(data, reason):
    sid = data["baseline"]["sessionId"]
    data.update(
        baseline=None, series=[],
        incomparable=[{"sessionId": sid, "scenarioStableKey": "c01", "reason": reason}],
    )


class OfflineHttp:
    """拦截 HTTPConnection，而不是替换 ApiClient.write，保留实际 JSON/header/cookie。"""

    def __init__(self):
        self.logins = {}
        self.accounts = {}
        self.sessions = {}
        self.requests = []
        self.events = []
        self.mode = "healthy"
        self.open_connections = 0

    def connection(self, *args, **kwargs):
        server = self
        self.open_connections += 1

        class Connection:
            def request(self, method, path, body=None, headers=None):
                status, data, response_headers = server.respond(method, path, body, headers or {})
                self.response = SimpleNamespace(
                    status=status,
                    read=lambda: json.dumps(data, ensure_ascii=False).encode("utf-8"),
                    getheaders=lambda: response_headers,
                )

            def getresponse(self):
                return self.response

            def close(self):
                server.open_connections -= 1

        return Connection()

    @staticmethod
    def error(status, code):
        return status, {"code": code, "message": code, "requestId": "offline", "retryable": True}, []

    def respond(self, method, path, raw, headers):
        body = json.loads(raw) if raw else None
        cookies = SimpleCookie(headers.get("Cookie", ""))
        token = cookies.get("career_sim_session")
        login = self.logins.get(token.value) if token else None
        current_csrf = login.get("csrf") if login else None
        self.requests.append({
            "method": method, "path": path, "body": body, "headers": dict(headers),
            "expected_csrf": current_csrf,
        })
        self.events.append(("http", method, path))
        if path == "/api/v1/auth/csrf":
            if login is None:
                token = f"login-{len(self.logins)}"
                login = {"handle": None}
                self.logins[token] = login
            else:
                token = token.value
            csrf = f"csrf-{token}-{len(self.requests)}"
            login["csrf"] = csrf
            return 200, {"csrfToken": csrf}, [
                ("Set-Cookie", f"career_sim_session={token}; HttpOnly; Path=/"),
                ("Set-Cookie", f"csrf_token={csrf}; Path=/"),
            ]
        if path in {"/api/v1/auth/register", "/api/v1/auth/login"}:
            if path.endswith("register"):
                RegisterRequest.model_validate(body)
                self.accounts[body["handle"]] = body["password"]
            elif self.accounts.get(body["handle"]) != body["password"]:
                return self.error(401, "AUTH_REQUIRED")
            token = f"login-{len(self.logins)}"
            self.logins[token] = {"handle": body["handle"], "csrf": None}
            return (201 if path.endswith("register") else 200), {}, [
                ("Set-Cookie", f"career_sim_session={token}; HttpOnly; Path=/"),
                ("Set-Cookie", "csrf_token=rotated; Path=/"),
            ]
        if not login or not login.get("handle"):
            return self.error(401, "AUTH_REQUIRED")
        handle = login["handle"]
        if method != "GET":
            if headers.get("Origin") != BASE or not current_csrf or headers.get("X-CSRF-Token") != current_csrf:
                return self.error(403, "CSRF_TOKEN_INVALID")
            if not headers.get("Idempotency-Key"):
                return self.error(422, "IDEMPOTENCY_KEY_REQUIRED")
        if path.startswith("/api/v1/me/consents/"):
            return 200, {}, []
        if path == "/api/v1/auth/logout":
            login["handle"] = None
            return 204, None, []
        if path == "/api/v1/me":
            if method == "DELETE":
                for item in self.logins.values():
                    if item["handle"] == handle:
                        item["handle"] = None
                return 202, {}, []
            return 200, {"handle": handle, "consents": [
                {"purpose": purpose, "granted": True} for purpose in ("training_notice", "text_egress")
            ]}, []
        if path == "/api/v1/me/progress":
            sid = next(sid for sid, session in self.sessions.items()
                       if session["handle"] == handle and session["state"] == "REPORT_READY"
                       and not session.get("deleted"))
            return 200, {
                "schemaVersion": "1.0.0", "nextCursor": None,
                "series": [{"assessmentMode": "external", "points": [{"sessionId": sid}]}],
                "baseline": {"sessionId": sid, "reportId": f"report-{sid}",
                             "quality": "complete", "measuredAt": "2026-11-26T00:00:00Z"},
                "incomparable": [],
                "recommendations": [], "notice": "同口径不足两次练习，不绘制趋势。",
            }, []
        if path.startswith("/api/v1/scenarios"):
            item = {"scenarioStableKey": "c01", "releaseId": "release-c01"}
            return 200, {"items": [item]} if path == "/api/v1/scenarios?limit=50" else item, []
        if path == "/api/v1/sessions":
            if method == "POST":
                sid = f"session-{len(self.sessions)}"
                session = {"sessionId": sid, "handle": handle, "revision": 1,
                           "phaseCode": PHASES[0], "state": "OPEN", "turns": [], "keys": {}}
                self.sessions[sid] = session
                return 201, dict(session), []
            items = []
            for sid, session in self.sessions.items():
                if session["handle"] != handle or session.get("deleted"):
                    continue
                item = {"sessionId": sid, "scenarioStableKey": "c01", "state": session["state"],
                        "hasReport": session["state"] == "REPORT_READY"}
                if item["hasReport"]:
                    item.update(quality="complete", overallScore=80)
                items.append(item)
            return 200, {"items": items, "nextCursor": None}, []
        parts = path.split("/")
        sid = parts[4]
        session = self.sessions.get(sid)
        if not session or session["handle"] != handle or session.get("deleted"):
            return self.error(404, "NOT_FOUND")
        if len(parts) == 5:
            if method == "DELETE":
                session["deleted"] = True
                return 202, {}, []
            result = {key: value for key, value in session.items() if key != "keys"}
            result.update(progress={"completedTurns": len(session["turns"])}, allowedActions=["submit"])
            return 200, result, []
        action = parts[5]
        if action == "turns" and method == "GET":
            return 200, session["turns"][int(parts[6])], []
        if action in {"turns", "submit", "retry-score"} and method == "POST":
            if action == "turns" and (not body or not body.get("text")):
                return self.error(422, "VALIDATION_ERROR")
            if "If-Match" not in headers:
                return self.error(428, "IF_MATCH_REQUIRED")
            key = (path, headers["Idempotency-Key"])
            if key in session["keys"]:
                old_body, receipt = session["keys"][key]
                return (202, receipt, []) if body == old_body else self.error(409, "IDEMPOTENCY_CONFLICT")
            if int(headers["If-Match"]) != session["revision"]:
                return self.error(412, "REVISION_MISMATCH")
            if action == "turns":
                index = len(session["turns"])
                receipt = {"turnId": str(index), "phaseCode": PHASES[min(index, 5)],
                           "state": "COMPLETE", "roleMode": "mock", "question": {"text": "合成追问"},
                           "utterances": [
                               {"utteranceId": f"role-{index + 1:02d}", "role": "role",
                                "text": "合成回应", "confirmed": False},
                               {"utteranceId": f"answer-{index + 1:02d}", "role": "student",
                                "text": body["text"], "confirmed": True,
                                "segments": [{"segmentId": "s1", "text": body["text"],
                                              "startCp": 0, "endCp": len(body["text"])}]},
                           ], "answer": body["text"]}
                session["turns"].append(receipt)
                session["phaseCode"] = PHASES[min(index + 1, 5)]
            else:
                if action == "submit" and session["state"] != "OPEN":
                    return self.error(409, "SUBMIT_NOT_ALLOWED")
                session["state"] = "SCORE_FAILED" if action == "submit" and self.mode == "timeout" else "REPORT_READY"
                receipt = {"sessionId": sid, "id": sid, "state": "SUBMITTED",
                           "revision": session["revision"] + 1,
                           "statusUrl": f"/api/v1/sessions/{sid}",
                           "snapshotId": f"snapshot-{sid}"}
            session["revision"] += 1
            session["keys"][key] = (body, receipt)
            return 202, receipt, []
        if action == "report":
            if session["state"] != "REPORT_READY":
                return self.error(409, "REPORT_NOT_READY")
            quote = session["turns"][0]["answer"][:40]
            codes = ["D4.3", *[f"D1.{i}" for i in range(10)]]
            criteria = [{"code": code, "status": "observed", "evidence": [{
                "utteranceId": "answer-01", "segmentId": "s1", "quote": quote,
                "startCp": 0, "endCp": len(quote),
            }]} for code in codes]
            if self.mode == "misquote":
                criteria[0].update(status="not_observed", evidence=[])
            report = {"reportId": f"report-{sid}", "sessionId": sid,
                      "snapshotId": f"snapshot-{sid}", "releaseId": "release-c01",
                      "state": "REPORT_READY",
                      "criteria": criteria, "quality": "complete", "overallScore": 80,
                      "dimensions": [{"code": "D4", "status": "observed", "score": 4}],
                      "coverage": {"requiredObservedCriteria": 10, "requiredCriteria": 11,
                                   "insufficientCoverage": False}}
            if len(parts) > 6:
                report.pop("snapshotId")
                report.pop("releaseId")
                report["export"] = {
                    "deidentified": True, "notice": "本导出为个人脱敏副本，仅用于培训用途自查。",
                    "exportedAt": "2026-11-26T00:00:00Z",
                    "excludes": ["internal_job_ids", "provider_raw_outputs", "assessment_samples",
                                 "other_party_authorized_data"],
                }
            return 200, report, []
        raise AssertionError(f"未覆盖的离线请求：{method} {path}")


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(patch.object(harness, "RESULTS", []))
        self.clock = self.stack.enter_context(patch.object(harness, "datetime", wraps=datetime))
        self.clock.now.return_value = datetime(2026, 11, 26, tzinfo=timezone.utc)
        self.stack.enter_context(patch.dict(harness.os.environ, {
            **{name: "" for name in harness.DESTINATION_ENV},
            "PLATFORM_DATABASE_URL": "postgresql+psycopg://app:unused-app-secret@remote.invalid:5432/app",
        }))
        self.server = OfflineHttp()
        original_check = harness.check

        def record_check(name, ok, evidence=""):
            self.server.events.append(("check", name))
            return original_check(name, ok, evidence)

        self.stack.enter_context(patch.object(harness, "check", side_effect=record_check))
        self.stack.enter_context(patch.object(harness.http.client, "HTTPConnection", self.server.connection))
        self.worker_class = harness.WorkerProcess
        self.workers = self.stack.enter_context(patch.object(harness, "WorkerProcess", autospec=True))
        self.row = (1, 1)
        self.rejected = [{"code": "D4.3", "rejection": {"reason": "quote_not_in_segment"}}]
        self.engine = MagicMock()
        self.conn = MagicMock()
        self.engine.connect.return_value.__enter__.return_value = self.conn
        self.engine.connect.return_value.__exit__.side_effect = lambda *a: self.server.events.append(("db", "close"))
        self.engine.dispose.side_effect = lambda: self.server.events.append(("db", "dispose"))
        self.conn.execute.side_effect = self.query
        self.make_engine = self.stack.enter_context(patch("career_sim.db.make_engine", return_value=self.engine))

    def query(self, statement, params):
        sql = str(statement)
        self.server.events.append(("db", "query", sql))
        if "s.rejected_count" in sql:
            row = (len(self.rejected), self.rejected)
        else:
            row = self.row
        if "from reports where" in sql and "distinct" not in sql:
            session = self.server.sessions[params["sid"]]
            count = int(session["state"] == "REPORT_READY")
        elif "from evidence_spans" in sql:
            count = 0
        else:
            count = 1
        return SimpleNamespace(first=lambda: row, scalar=lambda: count)

    def assert_checks_pass(self):
        self.assertTrue(harness.RESULTS)
        self.assertEqual([], [(name, evidence) for name, ok, evidence in harness.RESULTS if not ok])
        self.assertEqual(0, self.server.open_connections)

    def assert_normal_csrf(self):
        anonymous = {"/api/v1/auth/register", "/api/v1/auth/login"}
        normal = [r for r in self.server.requests if r["method"] != "GET" and r["path"] not in anonymous]
        self.assertTrue(normal)
        for request in normal:
            self.assertIsNotNone(request["expected_csrf"], request)
            self.assertEqual(request["expected_csrf"], request["headers"].get("X-CSRF-Token"), request)

    def test_full_chain_open_registration_and_rotated_csrf(self):
        harness.run_full_chain(BASE, "qa-offline")
        self.assert_checks_pass()
        self.assert_normal_csrf()
        registered = next(r for r in self.server.requests if r["path"].endswith("register"))
        self.assertEqual({"handle", "password"}, set(registered["body"]))
        RegisterRequest.model_validate(registered["body"])
        self.assertEqual(3, len(self.server.logins))  # 匿名、注册、重新登录三个会话
        login_index = next(i for i, r in enumerate(self.server.requests) if r["path"].endswith("/login"))
        self.assertEqual("/api/v1/auth/csrf", self.server.requests[login_index + 1]["path"])
        consents = [r for r in self.server.requests if "/consents/" in r["path"]]
        deletes = [r for r in self.server.requests if r["method"] == "DELETE"]
        self.assertNotEqual(consents[0]["expected_csrf"], deletes[0]["expected_csrf"])
        self.assertIn("career_sim_session=", consents[0]["headers"]["Cookie"])
        self.assertIn("csrf_token=", consents[0]["headers"]["Cookie"])

    def run_pre_session_transport_case(self, target, stage, *, keep_account=False, cleanup_target=None, cli=False):
        self.workers.reset_mock()
        self.server.accounts.clear()
        self.server.logins.clear()
        self.server.sessions.clear()
        self.server.requests.clear()
        self.server.events.clear()
        harness.RESULTS.clear()
        steps = [
            ("GET", "/api/v1/auth/csrf"), ("POST", "/api/v1/auth/register"),
            ("GET", "/api/v1/auth/csrf"),
            ("PUT", "/api/v1/me/consents/training_notice"),
            ("PUT", "/api/v1/me/consents/text_egress"), ("GET", "/api/v1/me"),
            ("GET", "/api/v1/scenarios?limit=50"), ("GET", "/api/v1/scenarios/c01"),
            ("POST", "/api/v1/sessions"),
        ]
        cleanup_steps = [
            ("GET", "/api/v1/auth/csrf"), ("DELETE", "/api/v1/me"), ("GET", "/api/v1/me"),
        ]
        errors = {
            "prepare": ConnectionResetError(f"pre-session-{stage} {CLI_DATABASE} {CLI_PASSWORD}"),
            "cleanup": ConnectionResetError(f"cleanup-{cleanup_target} {CLI_DATABASE} {CLI_PASSWORD}"),
        }
        attempts, connections, active_errors = [], [], []

        def fail(label):
            self.server.events.append(("transport-error", label))
            raise errors[label]

        failure = MagicMock(side_effect=fail)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close
            index = len(connections)

            def request(method, path, body=None, headers=None):
                headers = dict(headers or {})
                attempts.append({"method": method, "path": path, "body": body, "headers": headers})
                self.server.events.append(("attempt", method, path))
                selected = index == target or (
                    cleanup_target is not None and index == target + 1 + cleanup_target
                )
                label, phase = ("prepare", stage) if index == target else ("cleanup", "getresponse")
                if selected and phase == "request":
                    failure(label)
                send(method, path, body=body, headers=headers)
                if selected:
                    if phase == "getresponse":
                        connection.getresponse = lambda: failure(label)
                    elif phase == "read":
                        connection.response.read = lambda: failure(label)

            def close_connection():
                close()
                self.server.events.append(("connection", "close", index))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        def stop_worker():
            active_errors.append(sys.exc_info()[1])
            self.server.events.append(("worker", "healthy", "stop"))

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            cleanup_tester = patches.enter_context(patch.object(harness, "cleanup_tester", wraps=harness.cleanup_tester))
            if cli:
                patches.enter_context(patch.object(self.workers.return_value, "stop", side_effect=stop_worker))
                later = [patches.enter_context(patch.object(harness, name)) for name in (
                    "run_isolation", "run_single_report", "run_guardrails", "run_timeout", "run_misquote", "summarize",
                )]
                self.assertEqual(1, harness.main(["--database-url", CLI_DATABASE, CONFIRM]))
                self.workers.assert_called_once_with(CLI_DATABASE, judge="healthy")
                self.workers.return_value.start.assert_called_once_with()
                self.workers.return_value.stop.assert_called_once_with()
                self.assertEqual([errors["prepare"]], active_errors)
                self.assertIs(errors["prepare"], active_errors[0])
                self.assertEqual(("worker", "healthy", "stop"), self.server.events[-1])
                for operation in later:
                    operation.assert_not_called()
                self.assertIn("原始异常已隐藏", stderr.getvalue())
            else:
                with self.assertRaises(ConnectionResetError) as caught:
                    harness.run_full_chain(BASE, f"qa-pre-session-{len(self.server.accounts)}", keep_account=keep_account)
                self.assertIs(errors["prepare"], caught.exception)
                self.workers.assert_not_called()
            cleanup_tester.assert_not_called()
            output = stdout.getvalue() + stderr.getvalue()
            self.assert_no_cli_secrets(output)
            for error in errors.values():
                self.assertNotIn(str(error), output)

        selected_cleanup = cleanup_steps if cleanup_target is None else cleanup_steps[:cleanup_target + 1]
        expected = [*steps[:target + 1], *selected_cleanup]
        self.assertEqual(expected, [(item["method"], item["path"]) for item in attempts])
        expected_sent = [item for index, item in enumerate(attempts) if index != target or stage != "request"]
        self.assertEqual([(item["method"], item["path"]) for item in expected_sent],
                         [(item["method"], item["path"]) for item in self.server.requests])
        self.assertEqual([call("prepare"), *([call("cleanup")] if cleanup_target is not None else [])],
                         failure.call_args_list)
        self.assertEqual(int(target == 8 and stage != "request"), len(self.server.sessions))
        self.assertEqual(1, len(self.server.accounts))
        handle = next(iter(self.server.accounts))
        if target == 8:
            creation = attempts[target]
            self.assertEqual({"scenarioId": "c01", "releaseId": "release-c01", "modality": "text"},
                             json.loads(creation["body"]))
            self.assertEqual(BASE, creation["headers"]["Origin"])
            self.assertNotIn("If-Match", creation["headers"])
            for session in self.server.sessions.values():
                self.assertEqual({"sessionId": "session-0", "handle": handle, "revision": 1,
                                  "phaseCode": PHASES[0], "state": "OPEN", "turns": [], "keys": {}}, session)
        login_token, login = next((token, login) for token, login in self.server.logins.items()
                                  if token != "login-0")
        self.assertEqual(handle if cleanup_target == 0 else None, login["handle"])
        for item in attempts[2:]:
            self.assertEqual(login_token, SimpleCookie(item["headers"].get("Cookie", ""))["career_sim_session"].value)
        deletes = [item for item in attempts if item["method"] == "DELETE"]
        self.assertEqual(0 if cleanup_target == 0 else 1, len(deletes))
        if deletes:
            deletion = deletes[0]
            self.assertEqual({}, json.loads(deletion["body"]))
            self.assertEqual(login["csrf"], deletion["headers"]["X-CSRF-Token"])
            self.assertEqual(BASE, deletion["headers"]["Origin"])
            self.assertNotIn("If-Match", deletion["headers"])
            self.assertNotEqual("rotated", deletion["headers"]["X-CSRF-Token"])
        writes = [item for item in attempts if item["method"] != "GET"]
        keys = [item["headers"]["Idempotency-Key"] for item in writes]
        self.assertTrue(all(keys))
        self.assertEqual(len(keys), len(set(keys)))
        if target == 2:
            self.assertEqual("rotated", SimpleCookie(attempts[target + 1]["headers"]["Cookie"])["csrf_token"].value)
        if deletes:
            self.assert_normal_csrf()
        failed_checks = [(name.rsplit(" / ", 1)[-1], evidence)
                         for name, ok, evidence in harness.RESULTS if not ok]
        expected_failed = [("注册后准备或会话创建请求异常", "原始异常已隐藏")]
        if cleanup_target is not None:
            expected_failed.append(("注册账号补偿清理异常", "原始异常已隐藏"))
        self.assertEqual(expected_failed, failed_checks)
        cleanup_success = [name.rsplit(" / ", 1)[-1] for name, ok, _ in harness.RESULTS
                           if ok and name.rsplit(" / ", 1)[-1] in {"删除账号 202", "删除账号后 401"}]
        self.assertEqual({None: ["删除账号 202", "删除账号后 401"], 0: [], 1: [], 2: ["删除账号 202"]}[cleanup_target],
                         cleanup_success)
        self.assertEqual(len(attempts), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(0, self.server.open_connections)
        failed_index = self.server.events.index(("transport-error", "prepare"))
        self.assertEqual(("connection", "close", target), self.server.events[failed_index + 1])
        self.assertEqual(("check", "注册后准备或会话创建请求异常"), self.server.events[failed_index + 2])
        self.assertEqual(("attempt", *cleanup_steps[0]), self.server.events[failed_index + 3])
        self.make_engine.assert_not_called()

    def test_pre_session_transport_errors_cleanup_registered_account(self):
        for target in range(2, 8):
            for stage in ("request", "getresponse", "read"):
                for keep_account in (False, True):
                    with self.subTest(target=target, stage=stage, keep_account=keep_account):
                        self.run_pre_session_transport_case(target, stage, keep_account=keep_account)

    def test_session_creation_transport_errors_cleanup_registered_account(self):
        for stage in ("request", "getresponse", "read"):
            for keep_account in (False, True):
                with self.subTest(stage=stage, keep_account=keep_account):
                    self.run_pre_session_transport_case(8, stage, keep_account=keep_account)

    def test_pre_session_error_survives_account_cleanup_transport_errors(self):
        for target in (2, 7):
            for stage in ("request", "getresponse", "read"):
                for cleanup_target in range(3):
                    with self.subTest(target=target, stage=stage, cleanup_target=cleanup_target):
                        self.run_pre_session_transport_case(target, stage, keep_account=True, cleanup_target=cleanup_target)

    def test_cli_first_pre_session_error_cleans_account_before_stopping_worker(self):
        for target in (2, 7):
            for stage in ("request", "getresponse", "read"):
                for cleanup_target in (None, 1):
                    with self.subTest(target=target, stage=stage, cleanup_target=cleanup_target):
                        self.run_pre_session_transport_case(target, stage, cleanup_target=cleanup_target, cli=True)

    def test_session_creation_error_survives_account_cleanup_transport_errors(self):
        for stage in ("request", "getresponse", "read"):
            for cleanup_target in range(3):
                with self.subTest(stage=stage, cleanup_target=cleanup_target):
                    self.run_pre_session_transport_case(8, stage, keep_account=True, cleanup_target=cleanup_target)

    def test_cli_session_creation_error_cleans_account_before_stopping_worker(self):
        for stage in ("request", "getresponse", "read"):
            for cleanup_target in (None, 1):
                with self.subTest(stage=stage, cleanup_target=cleanup_target):
                    self.run_pre_session_transport_case(8, stage, cleanup_target=cleanup_target, cli=True)

    def run_answer_session_read_transport_case(self, completed, stage, *, keep_account=False, cleanup_target=None, cli=False):
        self.workers.reset_mock()
        self.server.accounts.clear()
        self.server.logins.clear()
        self.server.sessions.clear()
        self.server.requests.clear()
        self.server.events.clear()
        harness.RESULTS.clear()
        session_path = "/api/v1/sessions/session-0"
        steps = [
            ("GET", "/api/v1/auth/csrf"), ("POST", "/api/v1/auth/register"),
            ("GET", "/api/v1/auth/csrf"),
            ("PUT", "/api/v1/me/consents/training_notice"),
            ("PUT", "/api/v1/me/consents/text_egress"), ("GET", "/api/v1/me"),
            ("GET", "/api/v1/scenarios?limit=50"), ("GET", "/api/v1/scenarios/c01"),
            ("POST", "/api/v1/sessions"),
            *[(method, path) for ordinal in range(completed) for method, path in (
                ("GET", session_path), ("POST", f"{session_path}/turns"),
                ("GET", f"{session_path}/turns/{ordinal}"),
            )],
            ("GET", session_path),
        ]
        cleanup_steps = [
            ("GET", "/api/v1/auth/csrf"), ("GET", session_path), ("DELETE", session_path),
            ("GET", session_path), ("DELETE", "/api/v1/me"), ("GET", "/api/v1/me"),
        ]
        selected_cleanup = {
            None: list(range(6)), 0: [0], 1: [0, 1, 4, 5], 2: [0, 1, 2, 4, 5],
            3: [0, 1, 2, 3, 4, 5], 4: list(range(5)), 5: list(range(6)),
        }[cleanup_target]
        target = len(steps) - 1
        errors = {
            "read": ConnectionResetError(f"answer-session-{stage} {CLI_DATABASE} {CLI_PASSWORD}"),
            "cleanup": ConnectionResetError(f"cleanup-{cleanup_target} {CLI_DATABASE} {CLI_PASSWORD}"),
        }
        attempts, connections, active_errors = [], [], []

        def fail(label):
            self.server.events.append(("transport-error", label))
            raise errors[label]

        failure = MagicMock(side_effect=fail)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close
            index = len(connections)

            def request(method, path, body=None, headers=None):
                attempts.append({"method": method, "path": path, "body": body, "headers": dict(headers or {})})
                self.server.events.append(("attempt", method, path))
                selected = index == target or (
                    cleanup_target is not None and index == target + 1 + cleanup_target
                )
                label, phase = ("read", stage) if index == target else ("cleanup", "getresponse")
                if selected and phase == "request":
                    failure(label)
                send(method, path, body=body, headers=headers)
                if selected:
                    if phase == "getresponse":
                        connection.getresponse = lambda: failure(label)
                    elif phase == "read":
                        connection.response.read = lambda: failure(label)

            def close_connection():
                close()
                self.server.events.append(("connection", "close", index))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        def stop_worker():
            active_errors.append(sys.exc_info()[1])
            self.server.events.append(("worker", "healthy", "stop"))

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            cleanup = patches.enter_context(patch.object(harness, "cleanup_tester", wraps=harness.cleanup_tester))
            if cli:
                patches.enter_context(patch.object(self.workers.return_value, "stop", side_effect=stop_worker))
                later = [patches.enter_context(patch.object(harness, name)) for name in (
                    "run_isolation", "run_single_report", "run_guardrails", "run_timeout", "run_misquote", "summarize",
                )]
                self.assertEqual(1, harness.main(["--database-url", CLI_DATABASE, CONFIRM]))
                self.workers.assert_called_once_with(CLI_DATABASE, judge="healthy")
                self.workers.return_value.start.assert_called_once_with()
                self.workers.return_value.stop.assert_called_once_with()
                self.assertEqual([errors["read"]], active_errors)
                self.assertIs(errors["read"], active_errors[0])
                self.assertEqual(("worker", "healthy", "stop"), self.server.events[-1])
                for operation in later:
                    operation.assert_not_called()
                self.assertIn("原始异常已隐藏", stderr.getvalue())
            else:
                with self.assertRaises(ConnectionResetError) as caught:
                    harness.run_full_chain(BASE, "qa-answer-session", keep_account=keep_account)
                self.assertIs(errors["read"], caught.exception)
                self.workers.assert_not_called()
            cleanup.assert_called_once()
            self.assertEqual({"client", "sessionId"}, set(cleanup.call_args.args[0]))
            self.assertEqual("session-0", cleanup.call_args.args[0]["sessionId"])
            client = cleanup.call_args.args[0]["client"]
            self.assertIsInstance(client, harness.ApiClient)
            output = stdout.getvalue() + stderr.getvalue()
            self.assert_no_cli_secrets(output)
            for error in errors.values():
                self.assertNotIn(str(error), output)

        expected = [*steps, *(cleanup_steps[index] for index in selected_cleanup)]
        self.assertEqual(expected, [(item["method"], item["path"]) for item in attempts])
        expected_sent = [item for index, item in enumerate(attempts) if index != target or stage != "request"]
        self.assertEqual([(item["method"], item["path"]) for item in expected_sent],
                         [(item["method"], item["path"]) for item in self.server.requests])
        self.assertEqual([call("read"), *([call("cleanup")] if cleanup_target is not None else [])],
                         failure.call_args_list)
        self.assertEqual(1, len(self.server.accounts))
        self.assertEqual(1, len(self.server.sessions))
        session = self.server.sessions["session-0"]
        self.assertEqual("OPEN", session["state"])
        self.assertEqual(1 + completed, session["revision"])
        self.assertEqual(PHASES[completed], session["phaseCode"])
        self.assertEqual(completed, len(session["turns"]))
        self.assertEqual(completed, len(session["keys"]))
        self.assertEqual(cleanup_target not in (0, 1), session.get("deleted", False))
        login_token, login = next((token, login) for token, login in self.server.logins.items() if token != "login-0")
        self.assertEqual(session["handle"] if cleanup_target == 0 else None, login["handle"])
        self.assertEqual(login_token, client.cookies["career_sim_session"])
        for item in attempts[2:]:
            self.assertEqual(login_token, SimpleCookie(item["headers"].get("Cookie", ""))["career_sim_session"].value)
        for item in attempts[target + 1:]:
            if item["method"] == "DELETE":
                self.assertEqual({}, json.loads(item["body"]))
                self.assertEqual(BASE, item["headers"]["Origin"])
                self.assertEqual(login["csrf"], item["headers"]["X-CSRF-Token"])
                if item["path"] == session_path:
                    self.assertEqual(str(1 + completed), item["headers"]["If-Match"])
                else:
                    self.assertNotIn("If-Match", item["headers"])
        keys = [item["headers"]["Idempotency-Key"] for item in attempts if item["method"] != "GET"]
        self.assertTrue(all(keys))
        self.assertEqual(len(keys), len(set(keys)))
        self.assert_normal_csrf()
        failed_checks = [(name.rsplit(" / ", 1)[-1], evidence) for name, ok, evidence in harness.RESULTS if not ok]
        expected_failed = [("作答前读取会话异常", "原始异常已隐藏")]
        if cleanup_target is not None:
            expected_failed.append(("作答前会话读取失败后的清理异常", "原始异常已隐藏"))
        self.assertEqual(expected_failed, failed_checks)
        cleanup_success = [name.rsplit(" / ", 1)[-1] for name, ok, _ in harness.RESULTS
                           if ok and name.rsplit(" / ", 1)[-1] in {
                               "删除会话 202", "删除后立即从普通 API 隐藏（404）", "删除账号 202", "删除账号后 401",
                           }]
        successes = {
            None: ["删除会话 202", "删除后立即从普通 API 隐藏（404）", "删除账号 202", "删除账号后 401"],
            0: [], 1: ["删除账号 202", "删除账号后 401"], 2: ["删除账号 202", "删除账号后 401"],
            3: ["删除会话 202", "删除账号 202", "删除账号后 401"],
            4: ["删除会话 202", "删除后立即从普通 API 隐藏（404）"],
            5: ["删除会话 202", "删除后立即从普通 API 隐藏（404）", "删除账号 202"],
        }
        self.assertEqual(successes[cleanup_target], cleanup_success)
        self.assertEqual(len(attempts), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(0, self.server.open_connections)
        failed_index = self.server.events.index(("transport-error", "read"))
        self.assertEqual(("connection", "close", target), self.server.events[failed_index + 1])
        self.assertEqual(("check", "作答前读取会话异常"), self.server.events[failed_index + 2])
        self.assertEqual(("attempt", *cleanup_steps[0]), self.server.events[failed_index + 3])
        self.make_engine.assert_not_called()

    def test_answer_session_read_transport_errors_cleanup_owned_resources(self):
        for completed in range(6):
            for stage in ("request", "getresponse", "read"):
                for keep_account in (False, True):
                    with self.subTest(completed=completed, stage=stage, keep_account=keep_account):
                        self.run_answer_session_read_transport_case(completed, stage, keep_account=keep_account)

    def test_answer_session_read_error_survives_cleanup_transport_errors(self):
        for completed in (0, 5):
            for stage in ("request", "getresponse", "read"):
                for cleanup_target in range(6):
                    with self.subTest(completed=completed, stage=stage, cleanup_target=cleanup_target):
                        self.run_answer_session_read_transport_case(
                            completed, stage, keep_account=True, cleanup_target=cleanup_target,
                        )

    def test_cli_answer_session_read_error_cleans_resources_before_stopping_worker(self):
        for stage in ("request", "getresponse", "read"):
            for cleanup_target in (None, 4):
                with self.subTest(stage=stage, cleanup_target=cleanup_target):
                    self.run_answer_session_read_transport_case(0, stage, cleanup_target=cleanup_target, cli=True)

    def run_answer_post_transport_case(self, completed, stage, *, keep_account=False, cleanup_target=None, cli=False):
        self.workers.reset_mock()
        self.server.accounts.clear()
        self.server.logins.clear()
        self.server.sessions.clear()
        self.server.requests.clear()
        self.server.events.clear()
        harness.RESULTS.clear()
        session_path = "/api/v1/sessions/session-0"
        steps = [
            ("GET", "/api/v1/auth/csrf"), ("POST", "/api/v1/auth/register"),
            ("GET", "/api/v1/auth/csrf"),
            ("PUT", "/api/v1/me/consents/training_notice"),
            ("PUT", "/api/v1/me/consents/text_egress"), ("GET", "/api/v1/me"),
            ("GET", "/api/v1/scenarios?limit=50"), ("GET", "/api/v1/scenarios/c01"),
            ("POST", "/api/v1/sessions"),
            *[(method, path) for ordinal in range(completed) for method, path in (
                ("GET", session_path), ("POST", f"{session_path}/turns"),
                ("GET", f"{session_path}/turns/{ordinal}"),
            )],
            ("GET", session_path), ("POST", f"{session_path}/turns"),
        ]
        cleanup_steps = [
            ("GET", "/api/v1/auth/csrf"), ("GET", session_path), ("DELETE", session_path),
            ("GET", session_path), ("DELETE", "/api/v1/me"), ("GET", "/api/v1/me"),
        ]
        selected_cleanup = {None: list(range(6)), 2: [0, 1, 2, 4, 5], 4: list(range(5))}[cleanup_target]
        target = len(steps) - 1
        errors = {
            "post": ConnectionResetError(f"answer-post-{stage} {CLI_DATABASE} {CLI_PASSWORD}"),
            "cleanup": ConnectionResetError(f"cleanup-{cleanup_target} {CLI_DATABASE} {CLI_PASSWORD}"),
        }
        attempts, connections, active_errors = [], [], []

        def fail(label):
            self.server.events.append(("transport-error", label))
            raise errors[label]

        failure = MagicMock(side_effect=fail)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close
            index = len(connections)

            def request(method, path, body=None, headers=None):
                attempts.append({"method": method, "path": path, "body": body, "headers": dict(headers or {})})
                self.server.events.append(("attempt", method, path))
                selected = index == target or (
                    cleanup_target is not None and index == target + 1 + cleanup_target
                )
                label, phase = ("post", stage) if index == target else ("cleanup", "getresponse")
                if selected and phase == "request":
                    failure(label)
                send(method, path, body=body, headers=headers)
                if selected:
                    if phase == "getresponse":
                        connection.getresponse = lambda: failure(label)
                    elif phase == "read":
                        connection.response.read = lambda: failure(label)

            def close_connection():
                close()
                self.server.events.append(("connection", "close", index))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        def stop_worker():
            active_errors.append(sys.exc_info()[1])
            self.server.events.append(("worker", "healthy", "stop"))

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            cleanup = patches.enter_context(patch.object(harness, "cleanup_tester", wraps=harness.cleanup_tester))
            if cli:
                patches.enter_context(patch.object(self.workers.return_value, "stop", side_effect=stop_worker))
                later = [patches.enter_context(patch.object(harness, name)) for name in (
                    "run_isolation", "run_single_report", "run_guardrails", "run_timeout", "run_misquote", "summarize",
                )]
                self.assertEqual(1, harness.main(["--database-url", CLI_DATABASE, CONFIRM]))
                self.workers.assert_called_once_with(CLI_DATABASE, judge="healthy")
                self.workers.return_value.start.assert_called_once_with()
                self.workers.return_value.stop.assert_called_once_with()
                self.assertEqual([errors["post"]], active_errors)
                self.assertIs(errors["post"], active_errors[0])
                self.assertEqual(("worker", "healthy", "stop"), self.server.events[-1])
                for operation in later:
                    operation.assert_not_called()
                self.assertIn("原始异常已隐藏", stderr.getvalue())
            else:
                with self.assertRaises(ConnectionResetError) as caught:
                    harness.run_full_chain(BASE, "qa-answer-post", keep_account=keep_account)
                self.assertIs(errors["post"], caught.exception)
                self.workers.assert_not_called()
            cleanup.assert_called_once()
            self.assertEqual({"client", "sessionId"}, set(cleanup.call_args.args[0]))
            self.assertEqual("session-0", cleanup.call_args.args[0]["sessionId"])
            client = cleanup.call_args.args[0]["client"]
            self.assertIsInstance(client, harness.ApiClient)
            output = stdout.getvalue() + stderr.getvalue()
            self.assert_no_cli_secrets(output)
            for error in errors.values():
                self.assertNotIn(str(error), output)

        expected = [*steps, *(cleanup_steps[index] for index in selected_cleanup)]
        self.assertEqual(expected, [(item["method"], item["path"]) for item in attempts])
        expected_sent = [item for index, item in enumerate(attempts) if index != target or stage != "request"]
        self.assertEqual([(item["method"], item["path"]) for item in expected_sent],
                         [(item["method"], item["path"]) for item in self.server.requests])
        self.assertEqual([call("post"), *([call("cleanup")] if cleanup_target is not None else [])],
                         failure.call_args_list)
        self.assertEqual(1, len(self.server.accounts))
        self.assertEqual(1, len(self.server.sessions))
        session = self.server.sessions["session-0"]
        processed = completed + int(stage != "request")
        self.assertEqual("OPEN", session["state"])
        self.assertEqual(1 + processed, session["revision"])
        self.assertEqual(PHASES[min(processed, 5)], session["phaseCode"])
        self.assertEqual(processed, len(session["turns"]))
        self.assertEqual(processed, len(session["keys"]))
        self.assertTrue(session.get("deleted"))  # DELETE 的 getresponse 断连前替身已处理删除。
        login_token, login = next((token, login) for token, login in self.server.logins.items() if token != "login-0")
        self.assertIsNone(login["handle"])
        self.assertEqual(login_token, client.cookies["career_sim_session"])
        answer_request = attempts[target]
        self.assertEqual({"modality": "text", "text": harness.answers_for(session["handle"])[completed]},
                         json.loads(answer_request["body"]))
        self.assertEqual(str(1 + completed), answer_request["headers"]["If-Match"])
        for item in attempts[2:]:
            self.assertEqual(login_token, SimpleCookie(item["headers"].get("Cookie", ""))["career_sim_session"].value)
        for item in attempts[target + 1:]:
            if item["method"] == "DELETE":
                self.assertEqual({}, json.loads(item["body"]))
                self.assertEqual(BASE, item["headers"]["Origin"])
                self.assertEqual(login["csrf"], item["headers"]["X-CSRF-Token"])
                if item["path"] == session_path:
                    self.assertEqual(str(1 + processed), item["headers"]["If-Match"])
                else:
                    self.assertNotIn("If-Match", item["headers"])
        keys = [item["headers"]["Idempotency-Key"] for item in attempts if item["method"] != "GET"]
        self.assertTrue(all(keys))
        self.assertEqual(len(keys), len(set(keys)))
        self.assert_normal_csrf()
        failed_checks = [(name.rsplit(" / ", 1)[-1], evidence) for name, ok, evidence in harness.RESULTS if not ok]
        expected_failed = [("作答请求异常", "原始异常已隐藏")]
        if cleanup_target is not None:
            expected_failed.append(("作答请求失败后的清理异常", "原始异常已隐藏"))
        self.assertEqual(expected_failed, failed_checks)
        cleanup_success = [name.rsplit(" / ", 1)[-1] for name, ok, _ in harness.RESULTS
                           if ok and name.rsplit(" / ", 1)[-1] in {
                               "删除会话 202", "删除后立即从普通 API 隐藏（404）", "删除账号 202", "删除账号后 401",
                           }]
        successes = {
            None: ["删除会话 202", "删除后立即从普通 API 隐藏（404）", "删除账号 202", "删除账号后 401"],
            2: ["删除账号 202", "删除账号后 401"],
            4: ["删除会话 202", "删除后立即从普通 API 隐藏（404）"],
        }
        self.assertEqual(successes[cleanup_target], cleanup_success)
        self.assertEqual(len(attempts), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(0, self.server.open_connections)
        failed_index = self.server.events.index(("transport-error", "post"))
        self.assertEqual(("connection", "close", target), self.server.events[failed_index + 1])
        self.assertEqual(("check", "作答请求异常"), self.server.events[failed_index + 2])
        self.assertEqual(("attempt", *cleanup_steps[0]), self.server.events[failed_index + 3])
        self.make_engine.assert_not_called()

    def test_answer_post_transport_errors_cleanup_owned_resources(self):
        for completed in (0, 5):
            for stage in ("request", "getresponse", "read"):
                for keep_account in (False, True):
                    with self.subTest(completed=completed, stage=stage, keep_account=keep_account):
                        self.run_answer_post_transport_case(completed, stage, keep_account=keep_account)

    def test_answer_post_error_survives_cleanup_transport_errors(self):
        for completed in (0, 5):
            for stage in ("request", "getresponse", "read"):
                for cleanup_target in (2, 4):
                    with self.subTest(completed=completed, stage=stage, cleanup_target=cleanup_target):
                        self.run_answer_post_transport_case(
                            completed, stage, keep_account=True, cleanup_target=cleanup_target,
                        )

    def test_cli_answer_post_error_cleans_resources_before_stopping_worker(self):
        for stage in ("request", "getresponse", "read"):
            for cleanup_target in (None, 4):
                with self.subTest(stage=stage, cleanup_target=cleanup_target):
                    self.run_answer_post_transport_case(0, stage, cleanup_target=cleanup_target, cli=True)

    def run_turn_poll_transport_case(
        self, completed, stage, *, pending=False, keep_account=False, cleanup_target=None, cli=False,
    ):
        self.workers.reset_mock()
        self.server.accounts.clear()
        self.server.logins.clear()
        self.server.sessions.clear()
        self.server.requests.clear()
        self.server.events.clear()
        harness.RESULTS.clear()
        session_path = "/api/v1/sessions/session-0"
        turn_path = f"{session_path}/turns/{completed}"
        steps = [
            ("GET", "/api/v1/auth/csrf"), ("POST", "/api/v1/auth/register"),
            ("GET", "/api/v1/auth/csrf"),
            ("PUT", "/api/v1/me/consents/training_notice"),
            ("PUT", "/api/v1/me/consents/text_egress"), ("GET", "/api/v1/me"),
            ("GET", "/api/v1/scenarios?limit=50"), ("GET", "/api/v1/scenarios/c01"),
            ("POST", "/api/v1/sessions"),
            *[(method, path) for ordinal in range(completed) for method, path in (
                ("GET", session_path), ("POST", f"{session_path}/turns"),
                ("GET", f"{session_path}/turns/{ordinal}"),
            )],
            ("GET", session_path), ("POST", f"{session_path}/turns"),
            *([("GET", turn_path)] if pending else []), ("GET", turn_path),
        ]
        cleanup_steps = [
            ("GET", "/api/v1/auth/csrf"), ("GET", session_path), ("DELETE", session_path),
            ("GET", session_path), ("DELETE", "/api/v1/me"), ("GET", "/api/v1/me"),
        ]
        selected_cleanup = {None: list(range(6)), 2: [0, 1, 2, 4, 5], 4: list(range(5))}[cleanup_target]
        target = len(steps) - 1
        errors = {
            "poll": ConnectionResetError(f"turn-poll-{stage} {CLI_DATABASE} {CLI_PASSWORD}"),
            "cleanup": ConnectionResetError(f"cleanup-{cleanup_target} {CLI_DATABASE} {CLI_PASSWORD}"),
        }
        attempts, connections, active_errors = [], [], []
        clock = [0.0]
        respond = self.server.respond

        def pending_response(method, path, raw, headers):
            status, data, response_headers = respond(method, path, raw, headers)
            if pending and method == "GET" and path == turn_path and len(attempts) == target:
                # 只改变返回值；不把排队响应写回已处理作答的替身存储。
                data = {**data, "state": "ROLE_PENDING"}
            return status, data, response_headers

        def fail(label):
            self.server.events.append(("transport-error", label))
            raise errors[label]

        failure = MagicMock(side_effect=fail)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close
            index = len(connections)

            def request(method, path, body=None, headers=None):
                attempts.append({"method": method, "path": path, "body": body, "headers": dict(headers or {})})
                self.server.events.append(("attempt", method, path))
                selected = index == target or (
                    cleanup_target is not None and index == target + 1 + cleanup_target
                )
                label, phase = ("poll", stage) if index == target else ("cleanup", "getresponse")
                if selected and phase == "request":
                    failure(label)
                send(method, path, body=body, headers=headers)
                if selected:
                    if phase == "getresponse":
                        connection.getresponse = lambda: failure(label)
                    elif phase == "read":
                        connection.response.read = lambda: failure(label)

            def close_connection():
                close()
                self.server.events.append(("connection", "close", index))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        def sleep(seconds):
            clock[0] += seconds

        def stop_worker():
            active_errors.append(sys.exc_info()[1])
            self.server.events.append(("worker", "healthy", "stop"))

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(self.server, "respond", side_effect=pending_response))
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            patches.enter_context(patch.object(harness.time, "monotonic", side_effect=lambda: clock[0]))
            sleeps = patches.enter_context(patch.object(harness.time, "sleep", side_effect=sleep))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            cleanup = patches.enter_context(patch.object(harness, "cleanup_tester", wraps=harness.cleanup_tester))
            if cli:
                patches.enter_context(patch.object(self.workers.return_value, "stop", side_effect=stop_worker))
                later = [patches.enter_context(patch.object(harness, name)) for name in (
                    "run_isolation", "run_single_report", "run_guardrails", "run_timeout", "run_misquote", "summarize",
                )]
                self.assertEqual(1, harness.main(["--database-url", CLI_DATABASE, CONFIRM]))
                self.workers.assert_called_once_with(CLI_DATABASE, judge="healthy")
                self.workers.return_value.start.assert_called_once_with()
                self.workers.return_value.stop.assert_called_once_with()
                self.assertEqual([errors["poll"]], active_errors)
                self.assertIs(errors["poll"], active_errors[0])
                self.assertEqual(("worker", "healthy", "stop"), self.server.events[-1])
                for operation in later:
                    operation.assert_not_called()
                self.assertIn("原始异常已隐藏", stderr.getvalue())
            else:
                with self.assertRaises(ConnectionResetError) as caught:
                    harness.run_full_chain(BASE, "qa-turn-poll", keep_account=keep_account)
                self.assertIs(errors["poll"], caught.exception)
                self.workers.assert_not_called()
            cleanup.assert_called_once()
            self.assertEqual({"client", "sessionId"}, set(cleanup.call_args.args[0]))
            self.assertEqual("session-0", cleanup.call_args.args[0]["sessionId"])
            client = cleanup.call_args.args[0]["client"]
            self.assertIsInstance(client, harness.ApiClient)
            self.assertEqual([call(1.0)] if pending else [], sleeps.call_args_list)
            output = stdout.getvalue() + stderr.getvalue()
            self.assert_no_cli_secrets(output)
            for error in errors.values():
                self.assertNotIn(str(error), output)

        expected = [*steps, *(cleanup_steps[index] for index in selected_cleanup)]
        self.assertEqual(expected, [(item["method"], item["path"]) for item in attempts])
        expected_sent = [item for index, item in enumerate(attempts) if index != target or stage != "request"]
        self.assertEqual([(item["method"], item["path"]) for item in expected_sent],
                         [(item["method"], item["path"]) for item in self.server.requests])
        self.assertEqual([call("poll"), *([call("cleanup")] if cleanup_target is not None else [])],
                         failure.call_args_list)
        self.assertEqual(1, len(self.server.accounts))
        self.assertEqual(1, len(self.server.sessions))
        session = self.server.sessions["session-0"]
        self.assertEqual("OPEN", session["state"])
        self.assertEqual(2 + completed, session["revision"])
        self.assertEqual(PHASES[min(completed + 1, 5)], session["phaseCode"])
        self.assertEqual(completed + 1, len(session["turns"]))
        self.assertEqual(completed + 1, len(session["keys"]))
        self.assertEqual("COMPLETE", session["turns"][-1]["state"])
        self.assertTrue(session.get("deleted"))  # DELETE 的响应丢失不撤销替身已执行的删除。
        login_token, login = next((token, login) for token, login in self.server.logins.items() if token != "login-0")
        self.assertIsNone(login["handle"])
        self.assertEqual(login_token, client.cookies["career_sim_session"])
        for item in attempts[2:]:
            self.assertEqual(login_token, SimpleCookie(item["headers"].get("Cookie", ""))["career_sim_session"].value)
        for item in attempts:
            if item["method"] == "GET" and item["path"] == turn_path:
                self.assertIsNone(item["body"])
                self.assertEqual(BASE, item["headers"]["Origin"])
                self.assertNotIn("If-Match", item["headers"])
                self.assertNotIn("Idempotency-Key", item["headers"])
        for item in attempts[target + 1:]:
            if item["method"] == "DELETE":
                self.assertEqual({}, json.loads(item["body"]))
                self.assertEqual(BASE, item["headers"]["Origin"])
                self.assertEqual(login["csrf"], item["headers"]["X-CSRF-Token"])
                if item["path"] == session_path:
                    self.assertEqual(str(2 + completed), item["headers"]["If-Match"])
                else:
                    self.assertNotIn("If-Match", item["headers"])
        keys = [item["headers"]["Idempotency-Key"] for item in attempts if item["method"] != "GET"]
        self.assertTrue(all(keys))
        self.assertEqual(len(keys), len(set(keys)))
        self.assert_normal_csrf()
        failed_checks = [(name.rsplit(" / ", 1)[-1], evidence) for name, ok, evidence in harness.RESULTS if not ok]
        expected_failed = [("作答轮询请求异常", "原始异常已隐藏")]
        if cleanup_target is not None:
            expected_failed.append(("作答轮询请求失败后的清理异常", "原始异常已隐藏"))
        self.assertEqual(expected_failed, failed_checks)
        cleanup_success = [name.rsplit(" / ", 1)[-1] for name, ok, _ in harness.RESULTS
                           if ok and name.rsplit(" / ", 1)[-1] in {
                               "删除会话 202", "删除后立即从普通 API 隐藏（404）", "删除账号 202", "删除账号后 401",
                           }]
        successes = {
            None: ["删除会话 202", "删除后立即从普通 API 隐藏（404）", "删除账号 202", "删除账号后 401"],
            2: ["删除账号 202", "删除账号后 401"],
            4: ["删除会话 202", "删除后立即从普通 API 隐藏（404）"],
        }
        self.assertEqual(successes[cleanup_target], cleanup_success)
        self.assertEqual(len(attempts), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(0, self.server.open_connections)
        failed_index = self.server.events.index(("transport-error", "poll"))
        self.assertEqual(("connection", "close", target), self.server.events[failed_index + 1])
        self.assertEqual(("check", "作答轮询请求异常"), self.server.events[failed_index + 2])
        self.assertEqual(("attempt", *cleanup_steps[0]), self.server.events[failed_index + 3])
        self.make_engine.assert_not_called()

    def test_turn_poll_transport_errors_cleanup_owned_resources(self):
        for completed in (0, 5):
            for stage in ("request", "getresponse", "read"):
                for pending in (False, True):
                    for keep_account in (False, True):
                        with self.subTest(completed=completed, stage=stage, pending=pending, keep_account=keep_account):
                            self.run_turn_poll_transport_case(
                                completed, stage, pending=pending, keep_account=keep_account,
                            )

    def test_turn_poll_error_survives_cleanup_transport_errors(self):
        for completed in (0, 5):
            for stage in ("request", "getresponse", "read"):
                for cleanup_target in (2, 4):
                    with self.subTest(completed=completed, stage=stage, cleanup_target=cleanup_target):
                        self.run_turn_poll_transport_case(
                            completed, stage, pending=True, keep_account=True, cleanup_target=cleanup_target,
                        )

    def test_cli_turn_poll_error_cleans_resources_before_stopping_worker(self):
        for stage in ("request", "getresponse", "read"):
            for cleanup_target in (None, 4):
                with self.subTest(stage=stage, cleanup_target=cleanup_target):
                    self.run_turn_poll_transport_case(0, stage, pending=True, cleanup_target=cleanup_target, cli=True)

    def run_refresh_transport_case(self, stage, *, keep_account=False, cleanup_target=None, cli=False):
        self.workers.reset_mock()
        self.server.accounts.clear()
        self.server.logins.clear()
        self.server.sessions.clear()
        self.server.requests.clear()
        self.server.events.clear()
        harness.RESULTS.clear()
        session_path = "/api/v1/sessions/session-0"
        steps = [
            ("GET", "/api/v1/auth/csrf"), ("POST", "/api/v1/auth/register"),
            ("GET", "/api/v1/auth/csrf"),
            ("PUT", "/api/v1/me/consents/training_notice"),
            ("PUT", "/api/v1/me/consents/text_egress"), ("GET", "/api/v1/me"),
            ("GET", "/api/v1/scenarios?limit=50"), ("GET", "/api/v1/scenarios/c01"),
            ("POST", "/api/v1/sessions"),
            *[(method, path) for ordinal in range(6) for method, path in (
                ("GET", session_path), ("POST", f"{session_path}/turns"),
                ("GET", f"{session_path}/turns/{ordinal}"),
            )],
            ("GET", session_path),
        ]
        cleanup_steps = [
            ("GET", "/api/v1/auth/csrf"), ("GET", session_path), ("DELETE", session_path),
            ("GET", session_path), ("DELETE", "/api/v1/me"), ("GET", "/api/v1/me"),
        ]
        selected_cleanup = {None: list(range(6)), 2: [0, 1, 2, 4, 5], 4: list(range(5))}[cleanup_target]
        target = len(steps) - 1
        errors = {
            "refresh": ConnectionResetError(f"refresh-{stage} {CLI_DATABASE} {CLI_PASSWORD}"),
            "cleanup": ConnectionResetError(f"cleanup-{cleanup_target} {CLI_DATABASE} {CLI_PASSWORD}"),
        }
        attempts, connections, clients, request_clients, active_errors = [], [], [], [], []
        initialize = harness.ApiClient.__init__
        api_request = harness.ApiClient.request

        def initialize_client(client, *args, **kwargs):
            initialize(client, *args, **kwargs)
            clients.append(client)

        def record_request(client, *args, **kwargs):
            request_clients.append(client)
            return api_request(client, *args, **kwargs)

        def fail(label):
            self.server.events.append(("transport-error", label))
            raise errors[label]

        failure = MagicMock(side_effect=fail)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close
            index = len(connections)

            def request(method, path, body=None, headers=None):
                attempts.append({"method": method, "path": path, "body": body, "headers": dict(headers or {})})
                self.server.events.append(("attempt", method, path))
                selected = index == target or (
                    cleanup_target is not None and index == target + 1 + cleanup_target
                )
                label, phase = ("refresh", stage) if index == target else ("cleanup", "getresponse")
                if selected and phase == "request":
                    failure(label)
                send(method, path, body=body, headers=headers)
                if selected:
                    if phase == "getresponse":
                        connection.getresponse = lambda: failure(label)
                    elif phase == "read":
                        connection.response.read = lambda: failure(label)

            def close_connection():
                close()
                self.server.events.append(("connection", "close", index))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        def stop_worker():
            active_errors.append(sys.exc_info()[1])
            self.server.events.append(("worker", "healthy", "stop"))

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(harness.ApiClient, "__init__", new=initialize_client))
            patches.enter_context(patch.object(harness.ApiClient, "request", new=record_request))
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            cleanup = patches.enter_context(patch.object(harness, "cleanup_tester", wraps=harness.cleanup_tester))
            if cli:
                patches.enter_context(patch.object(self.workers.return_value, "stop", side_effect=stop_worker))
                later = [patches.enter_context(patch.object(harness, name)) for name in (
                    "run_isolation", "run_single_report", "run_guardrails", "run_timeout", "run_misquote", "summarize",
                )]
                self.assertEqual(1, harness.main(["--database-url", CLI_DATABASE, CONFIRM]))
                self.workers.assert_called_once_with(CLI_DATABASE, judge="healthy")
                self.workers.return_value.start.assert_called_once_with()
                self.workers.return_value.stop.assert_called_once_with()
                self.assertEqual([errors["refresh"]], active_errors)
                self.assertIs(errors["refresh"], active_errors[0])
                self.assertEqual(("worker", "healthy", "stop"), self.server.events[-1])
                for operation in later:
                    operation.assert_not_called()
                self.assertIn("原始异常已隐藏", stderr.getvalue())
            else:
                with self.assertRaises(ConnectionResetError) as caught:
                    harness.run_full_chain(BASE, "qa-refresh", keep_account=keep_account)
                self.assertIs(errors["refresh"], caught.exception)
                self.workers.assert_not_called()
            cleanup.assert_called_once()
            self.assertEqual(2, len(clients))
            client, refreshed = clients
            self.assertIsNot(client, refreshed)
            self.assertIsNot(client.cookies, refreshed.cookies)
            self.assertEqual({"client": client, "sessionId": "session-0"}, cleanup.call_args.args[0])
            self.assertEqual([client] * target + [refreshed] + [client] * len(selected_cleanup), request_clients)
            output = stdout.getvalue() + stderr.getvalue()
            self.assert_no_cli_secrets(output)
            for error in errors.values():
                self.assertNotIn(str(error), output)

        expected = [*steps, *(cleanup_steps[index] for index in selected_cleanup)]
        self.assertEqual(expected, [(item["method"], item["path"]) for item in attempts])
        expected_sent = [item for index, item in enumerate(attempts) if index != target or stage != "request"]
        self.assertEqual([(item["method"], item["path"]) for item in expected_sent],
                         [(item["method"], item["path"]) for item in self.server.requests])
        self.assertEqual([call("refresh"), *([call("cleanup")] if cleanup_target is not None else [])],
                         failure.call_args_list)
        self.assertEqual(1, len(self.server.accounts))
        self.assertEqual(1, len(self.server.sessions))
        session = self.server.sessions["session-0"]
        self.assertEqual("OPEN", session["state"])
        self.assertEqual(7, session["revision"])
        self.assertEqual(PHASES[-1], session["phaseCode"])
        self.assertEqual(6, len(session["turns"]))
        self.assertEqual(6, len(session["keys"]))
        self.assertTrue(all(turn["state"] == "COMPLETE" for turn in session["turns"]))
        self.assertTrue(session.get("deleted"))  # DELETE 的响应断连前替身已处理删除。
        login_token, login = next((token, login) for token, login in self.server.logins.items() if token != "login-0")
        self.assertIsNone(login["handle"])
        self.assertEqual(login_token, client.cookies["career_sim_session"])
        self.assertEqual(login_token, refreshed.cookies["career_sim_session"])
        refresh_request = attempts[target]
        self.assertIsNone(refresh_request["body"])
        self.assertEqual(BASE, refresh_request["headers"]["Origin"])
        self.assertNotIn("If-Match", refresh_request["headers"])
        self.assertNotIn("Idempotency-Key", refresh_request["headers"])
        self.assertEqual(refreshed.cookies["csrf_token"],
                         SimpleCookie(refresh_request["headers"]["Cookie"])["csrf_token"].value)
        self.assertNotEqual(refreshed.cookies["csrf_token"], client.cookies["csrf_token"])
        self.assertEqual(login["csrf"], client.cookies["csrf_token"])
        for item in attempts[2:]:
            self.assertEqual(login_token, SimpleCookie(item["headers"].get("Cookie", ""))["career_sim_session"].value)
        for item in attempts[target + 1:]:
            if item["method"] == "DELETE":
                self.assertEqual({}, json.loads(item["body"]))
                self.assertEqual(BASE, item["headers"]["Origin"])
                self.assertEqual(login["csrf"], item["headers"]["X-CSRF-Token"])
                if item["path"] == session_path:
                    self.assertEqual("7", item["headers"]["If-Match"])
                else:
                    self.assertNotIn("If-Match", item["headers"])
        keys = [item["headers"]["Idempotency-Key"] for item in attempts if item["method"] != "GET"]
        self.assertTrue(all(keys))
        self.assertEqual(len(keys), len(set(keys)))
        self.assert_normal_csrf()
        failed_checks = [(name.rsplit(" / ", 1)[-1], evidence) for name, ok, evidence in harness.RESULTS if not ok]
        expected_failed = [("刷新恢复会话请求异常", "原始异常已隐藏")]
        if cleanup_target is not None:
            expected_failed.append(("刷新恢复会话请求失败后的清理异常", "原始异常已隐藏"))
        self.assertEqual(expected_failed, failed_checks)
        cleanup_success = [name.rsplit(" / ", 1)[-1] for name, ok, _ in harness.RESULTS
                           if ok and name.rsplit(" / ", 1)[-1] in {
                               "删除会话 202", "删除后立即从普通 API 隐藏（404）", "删除账号 202", "删除账号后 401",
                           }]
        successes = {
            None: ["删除会话 202", "删除后立即从普通 API 隐藏（404）", "删除账号 202", "删除账号后 401"],
            2: ["删除账号 202", "删除账号后 401"],
            4: ["删除会话 202", "删除后立即从普通 API 隐藏（404）"],
        }
        self.assertEqual(successes[cleanup_target], cleanup_success)
        self.assertEqual(len(attempts), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(0, self.server.open_connections)
        failed_index = self.server.events.index(("transport-error", "refresh"))
        self.assertEqual(("connection", "close", target), self.server.events[failed_index + 1])
        self.assertEqual(("check", "刷新恢复会话请求异常"), self.server.events[failed_index + 2])
        self.assertEqual(("attempt", *cleanup_steps[0]), self.server.events[failed_index + 3])
        self.make_engine.assert_not_called()

    def test_refresh_transport_errors_cleanup_owned_resources(self):
        for stage in ("request", "getresponse", "read"):
            for keep_account in (False, True):
                with self.subTest(stage=stage, keep_account=keep_account):
                    self.run_refresh_transport_case(stage, keep_account=keep_account)

    def test_refresh_error_survives_cleanup_transport_errors(self):
        for stage in ("request", "getresponse", "read"):
            for cleanup_target in (2, 4):
                with self.subTest(stage=stage, cleanup_target=cleanup_target):
                    self.run_refresh_transport_case(stage, keep_account=True, cleanup_target=cleanup_target)

    def test_cli_refresh_error_cleans_resources_before_stopping_worker(self):
        for stage in ("request", "getresponse", "read"):
            for cleanup_target in (None, 4):
                with self.subTest(stage=stage, cleanup_target=cleanup_target):
                    self.run_refresh_transport_case(stage, cleanup_target=cleanup_target, cli=True)

    def run_pre_submit_transport_case(self, stage, *, keep_account=False, cleanup_target=None, cli=False):
        self.workers.reset_mock()
        self.server.accounts.clear()
        self.server.logins.clear()
        self.server.sessions.clear()
        self.server.requests.clear()
        self.server.events.clear()
        harness.RESULTS.clear()
        session_path = "/api/v1/sessions/session-0"
        steps = [
            ("GET", "/api/v1/auth/csrf"), ("POST", "/api/v1/auth/register"),
            ("GET", "/api/v1/auth/csrf"),
            ("PUT", "/api/v1/me/consents/training_notice"),
            ("PUT", "/api/v1/me/consents/text_egress"), ("GET", "/api/v1/me"),
            ("GET", "/api/v1/scenarios?limit=50"), ("GET", "/api/v1/scenarios/c01"),
            ("POST", "/api/v1/sessions"),
            *[(method, path) for ordinal in range(6) for method, path in (
                ("GET", session_path), ("POST", f"{session_path}/turns"),
                ("GET", f"{session_path}/turns/{ordinal}"),
            )],
            ("GET", session_path),  # 独立 cookie 副本客户端的刷新恢复已成功。
            ("GET", session_path),  # 原 client 在提交前读取最新 revision。
        ]
        cleanup_steps = [
            ("GET", "/api/v1/auth/csrf"), ("GET", session_path), ("DELETE", session_path),
            ("GET", session_path), ("DELETE", "/api/v1/me"), ("GET", "/api/v1/me"),
        ]
        selected_cleanup = {None: list(range(6)), 2: [0, 1, 2, 4, 5], 4: list(range(5))}[cleanup_target]
        target = len(steps) - 1
        errors = {
            "pre-submit": ConnectionResetError(f"pre-submit-{stage} {CLI_DATABASE} {CLI_PASSWORD}"),
            "cleanup": ConnectionResetError(f"cleanup-{cleanup_target} {CLI_DATABASE} {CLI_PASSWORD}"),
        }
        attempts, connections, clients, request_clients, active_errors = [], [], [], [], []
        initialize = harness.ApiClient.__init__
        api_request = harness.ApiClient.request

        def initialize_client(client, *args, **kwargs):
            initialize(client, *args, **kwargs)
            clients.append(client)

        def record_request(client, *args, **kwargs):
            request_clients.append(client)
            return api_request(client, *args, **kwargs)

        def fail(label):
            self.server.events.append(("transport-error", label))
            raise errors[label]

        failure = MagicMock(side_effect=fail)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close
            index = len(connections)

            def request(method, path, body=None, headers=None):
                attempts.append({"method": method, "path": path, "body": body, "headers": dict(headers or {})})
                self.server.events.append(("attempt", method, path))
                selected = index == target or (
                    cleanup_target is not None and index == target + 1 + cleanup_target
                )
                label, phase = ("pre-submit", stage) if index == target else ("cleanup", "getresponse")
                if selected and phase == "request":
                    failure(label)
                send(method, path, body=body, headers=headers)
                if selected:
                    if phase == "getresponse":
                        connection.getresponse = lambda: failure(label)
                    elif phase == "read":
                        connection.response.read = lambda: failure(label)

            def close_connection():
                close()
                self.server.events.append(("connection", "close", index))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        def stop_worker():
            active_errors.append(sys.exc_info()[1])
            self.server.events.append(("worker", "healthy", "stop"))

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(harness.ApiClient, "__init__", new=initialize_client))
            patches.enter_context(patch.object(harness.ApiClient, "request", new=record_request))
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            cleanup = patches.enter_context(patch.object(harness, "cleanup_tester", wraps=harness.cleanup_tester))
            if cli:
                patches.enter_context(patch.object(self.workers.return_value, "stop", side_effect=stop_worker))
                later = [patches.enter_context(patch.object(harness, name)) for name in (
                    "run_isolation", "run_single_report", "run_guardrails", "run_timeout", "run_misquote", "summarize",
                )]
                self.assertEqual(1, harness.main(["--database-url", CLI_DATABASE, CONFIRM]))
                self.workers.assert_called_once_with(CLI_DATABASE, judge="healthy")
                self.workers.return_value.start.assert_called_once_with()
                self.workers.return_value.stop.assert_called_once_with()
                self.assertEqual([errors["pre-submit"]], active_errors)
                self.assertIs(errors["pre-submit"], active_errors[0])
                self.assertEqual(("worker", "healthy", "stop"), self.server.events[-1])
                for operation in later:
                    operation.assert_not_called()
                self.assertIn("原始异常已隐藏", stderr.getvalue())
            else:
                with self.assertRaises(ConnectionResetError) as caught:
                    harness.run_full_chain(BASE, "qa-pre-submit", keep_account=keep_account)
                self.assertIs(errors["pre-submit"], caught.exception)
                self.workers.assert_not_called()
            cleanup.assert_called_once()
            self.assertEqual(2, len(clients))
            client, refreshed = clients
            self.assertIsNot(client, refreshed)
            self.assertIsNot(client.cookies, refreshed.cookies)
            self.assertEqual({"client": client, "sessionId": "session-0"}, cleanup.call_args.args[0])
            self.assertEqual([client] * (target - 1) + [refreshed] + [client] * (1 + len(selected_cleanup)),
                             request_clients)
            output = stdout.getvalue() + stderr.getvalue()
            self.assert_no_cli_secrets(output)
            for error in errors.values():
                self.assertNotIn(str(error), output)

        expected = [*steps, *(cleanup_steps[index] for index in selected_cleanup)]
        self.assertEqual(expected, [(item["method"], item["path"]) for item in attempts])
        expected_sent = [item for index, item in enumerate(attempts) if index != target or stage != "request"]
        self.assertEqual([(item["method"], item["path"]) for item in expected_sent],
                         [(item["method"], item["path"]) for item in self.server.requests])
        self.assertEqual([call("pre-submit"), *([call("cleanup")] if cleanup_target is not None else [])],
                         failure.call_args_list)
        self.assertEqual(1, len(self.server.accounts))
        self.assertEqual(1, len(self.server.sessions))
        session = self.server.sessions["session-0"]
        self.assertEqual("OPEN", session["state"])
        self.assertEqual(7, session["revision"])
        self.assertEqual(PHASES[-1], session["phaseCode"])
        self.assertEqual(6, len(session["turns"]))
        self.assertEqual(6, len(session["keys"]))
        self.assertTrue(all(turn["state"] == "COMPLETE" for turn in session["turns"]))
        self.assertTrue(session.get("deleted"))  # DELETE 的响应断连前替身已处理删除。
        login_token, login = next((token, login) for token, login in self.server.logins.items() if token != "login-0")
        self.assertIsNone(login["handle"])
        self.assertEqual(login_token, client.cookies["career_sim_session"])
        self.assertEqual(login_token, refreshed.cookies["career_sim_session"])
        for item in attempts[target - 1:target + 1]:
            self.assertIsNone(item["body"])
            self.assertEqual(BASE, item["headers"]["Origin"])
            self.assertNotIn("If-Match", item["headers"])
            self.assertNotIn("Idempotency-Key", item["headers"])
            self.assertEqual(refreshed.cookies["csrf_token"],
                             SimpleCookie(item["headers"]["Cookie"])["csrf_token"].value)
        self.assertNotEqual(refreshed.cookies["csrf_token"], client.cookies["csrf_token"])
        self.assertEqual(login["csrf"], client.cookies["csrf_token"])
        for item in attempts[2:]:
            self.assertEqual(login_token, SimpleCookie(item["headers"].get("Cookie", ""))["career_sim_session"].value)
        for item in attempts[target + 1:]:
            if item["method"] == "DELETE":
                self.assertEqual({}, json.loads(item["body"]))
                self.assertEqual(BASE, item["headers"]["Origin"])
                self.assertEqual(login["csrf"], item["headers"]["X-CSRF-Token"])
                if item["path"] == session_path:
                    self.assertEqual("7", item["headers"]["If-Match"])
                else:
                    self.assertNotIn("If-Match", item["headers"])
        keys = [item["headers"]["Idempotency-Key"] for item in attempts if item["method"] != "GET"]
        self.assertTrue(all(keys))
        self.assertEqual(len(keys), len(set(keys)))
        self.assert_normal_csrf()
        failed_checks = [(name.rsplit(" / ", 1)[-1], evidence) for name, ok, evidence in harness.RESULTS if not ok]
        expected_failed = [("提交前读取会话异常", "原始异常已隐藏")]
        if cleanup_target is not None:
            expected_failed.append(("提交前会话读取失败后的清理异常", "原始异常已隐藏"))
        self.assertEqual(expected_failed, failed_checks)
        self.assertIn(("check", "刷新后恢复当前阶段与 allowedActions（服务端为准）"), self.server.events)
        self.assertTrue(all(ok for name, ok, _ in harness.RESULTS
                            if name.rsplit(" / ", 1)[-1] == "刷新后恢复当前阶段与 allowedActions（服务端为准）"))
        cleanup_success = [name.rsplit(" / ", 1)[-1] for name, ok, _ in harness.RESULTS
                           if ok and name.rsplit(" / ", 1)[-1] in {
                               "删除会话 202", "删除后立即从普通 API 隐藏（404）", "删除账号 202", "删除账号后 401",
                           }]
        successes = {
            None: ["删除会话 202", "删除后立即从普通 API 隐藏（404）", "删除账号 202", "删除账号后 401"],
            2: ["删除账号 202", "删除账号后 401"],
            4: ["删除会话 202", "删除后立即从普通 API 隐藏（404）"],
        }
        self.assertEqual(successes[cleanup_target], cleanup_success)
        self.assertEqual(len(attempts), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(0, self.server.open_connections)
        failed_index = self.server.events.index(("transport-error", "pre-submit"))
        self.assertEqual(("connection", "close", target), self.server.events[failed_index + 1])
        self.assertEqual(("check", "提交前读取会话异常"), self.server.events[failed_index + 2])
        self.assertEqual(("attempt", *cleanup_steps[0]), self.server.events[failed_index + 3])
        self.make_engine.assert_not_called()

    def test_pre_submit_transport_errors_cleanup_owned_resources(self):
        for stage in ("request", "getresponse", "read"):
            for keep_account in (False, True):
                with self.subTest(stage=stage, keep_account=keep_account):
                    self.run_pre_submit_transport_case(stage, keep_account=keep_account)

    def test_pre_submit_error_survives_cleanup_transport_errors(self):
        for stage in ("request", "getresponse", "read"):
            for cleanup_target in (2, 4):
                with self.subTest(stage=stage, cleanup_target=cleanup_target):
                    self.run_pre_submit_transport_case(stage, keep_account=True, cleanup_target=cleanup_target)

    def test_cli_pre_submit_error_cleans_resources_before_stopping_worker(self):
        for stage in ("request", "getresponse", "read"):
            for cleanup_target in (None, 4):
                with self.subTest(stage=stage, cleanup_target=cleanup_target):
                    self.run_pre_submit_transport_case(stage, cleanup_target=cleanup_target, cli=True)

    def test_pre_session_error_does_not_delete_unconfirmed_registration(self):
        respond = self.server.respond
        for registration_status in (409, 500):
            with self.subTest(registration_status=registration_status):
                harness.RESULTS.clear()
                attempts = []
                error = ConnectionResetError("synthetic preparation failure")

                def rejected_registration(method, path, raw, headers):
                    attempts.append((method, path))
                    if path == "/api/v1/auth/register":
                        return self.server.error(registration_status, "REGISTRATION_REJECTED")
                    if len(attempts) == 3:
                        raise error
                    return respond(method, path, raw, headers)

                with patch.object(self.server, "respond", side_effect=rejected_registration):
                    with self.assertRaises(ConnectionResetError) as caught:
                        harness.run_full_chain(BASE, "qa-rejected-registration", keep_account=True)
                self.assertIs(error, caught.exception)
                self.assertEqual([
                    ("GET", "/api/v1/auth/csrf"), ("POST", "/api/v1/auth/register"),
                    ("GET", "/api/v1/auth/csrf"),
                ], attempts)
                self.assertEqual({}, self.server.accounts)
                self.assertEqual({}, self.server.sessions)
                self.assertTrue(all(login["handle"] is None for login in self.server.logins.values()))
                self.assertEqual(0, self.server.open_connections)
                failures = [name.rsplit(" / ", 1)[-1] for name, ok, _ in harness.RESULTS if not ok]
                self.assertEqual(["开放注册 qa-rejected-registration", "注册后准备或会话创建请求异常"], failures)
        self.workers.assert_not_called()
        self.make_engine.assert_not_called()

    def run_full_chain_export_case(self, transform, *, quality="complete", request_window=None):
        respond = self.server.respond
        start = len(self.server.requests)

        def changed_response(method, path, raw, headers):
            status, data, response_headers = respond(method, path, raw, headers)
            if method == "GET" and status == 200:
                data = deepcopy(data)
                score = 80 if quality == "complete" else None
                if path.endswith(("/report", "/report/export")):
                    data.update(quality=quality, overallScore=score)
                elif path == "/api/v1/sessions":
                    for item in data["items"]:
                        item.update(quality=quality, overallScore=score)
                elif path == "/api/v1/me/progress" and quality != "complete":
                    _exclude_measurement(data, "quality_not_complete")
                if path.endswith("/report/export"):
                    return transform(status, data, response_headers)
            return status, data, response_headers

        harness.RESULTS.clear()
        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(self.server, "respond", side_effect=changed_response))
            if request_window is not None:
                patches.enter_context(patch.object(self.clock, "now", side_effect=request_window))
            harness.run_full_chain(BASE, f"qa-export-{len(self.server.accounts)}")
        self.assertEqual(0, self.server.open_connections)
        requests = self.server.requests[start:]
        self.assertEqual(1, sum(r["method"] == "GET" and r["path"].endswith("/report/export") for r in requests))
        self.assertEqual(1, sum(r["method"] == "POST" and r["path"].endswith("/auth/login") for r in requests))
        self.assertEqual(2, sum(r["method"] == "DELETE" for r in requests))
        self.assertTrue(all(session.get("deleted") for session in self.server.sessions.values()))
        self.assertTrue(all(login["handle"] is None for login in self.server.logins.values()))
        failures = [name.rsplit(" / ", 1)[-1] for name, ok, _ in harness.RESULTS if not ok]
        self.assertEqual([], [name for name in failures if not name.startswith("导出")])
        return failures

    def test_export_metadata_requires_all_fields_and_no_additional_fields(self):
        for field in ("deidentified", "notice", "exportedAt", "excludes"):
            with self.subTest(missing=field):
                def change_payload(status, data, headers):
                    data["export"].pop(field)
                    return status, data, headers
                self.assertTrue(self.run_full_chain_export_case(change_payload))
        for field, value in (("unexpected", None), ("provider_raw_outputs", {"text": "synthetic"})):
            with self.subTest(additional=field):
                def change_payload(status, data, headers):
                    data["export"][field] = value
                    return status, data, headers
                self.assertTrue(self.run_full_chain_export_case(change_payload))

    def test_export_metadata_rejects_malformed_excludes(self):
        for value in (None, False, 0, "internal_job_ids", {}, [], [None], [True],
                      [["internal_job_ids"]], [{"field": "internal_job_ids"}],
                      ["internal_job_ids", "provider_raw_outputs", "assessment_samples", []],
                      ["internal_job_ids", "provider_raw_outputs", "assessment_samples", {}]):
            with self.subTest(value=value):
                def change_payload(status, data, headers):
                    data["export"]["excludes"] = value
                    return status, data, headers
                self.assertTrue(self.run_full_chain_export_case(change_payload))

    def test_export_metadata_requires_four_unique_known_exclusions(self):
        for index in range(4):
            for mode in ("missing", "duplicate", "unknown", "additional"):
                with self.subTest(index=index, mode=mode):
                    def change_payload(status, data, headers):
                        exclusions = data["export"]["excludes"]
                        if mode == "missing":
                            exclusions.pop(index)
                        elif mode == "duplicate":
                            exclusions[index] = exclusions[(index + 1) % 4]
                        elif mode == "unknown":
                            exclusions[index] = "not_an_export_exclusion"
                        else:
                            exclusions.append(exclusions[index])
                        return status, data, headers
                    self.assertTrue(self.run_full_chain_export_case(change_payload))

    def test_export_metadata_rejects_non_rfc3339_timestamps(self):
        for value in (None, False, 0, [], {}, "", "not-a-date", "2026-11-26",
                      "2026-11-26T00:00:00", "2026-11-26 00:00:00Z",
                      "20261126T000000Z", "2026-W48-4T00:00:00Z",
                      "2026-11-26T00:00Z", "2026-11-26T00:00:00+0000",
                      "2026-11-26T00:00:00,5Z", "2026-11-26T00:00:00Z\n",
                      "２０２６-１１-２６T００:００:００Z"):
            with self.subTest(value=value):
                def change_payload(status, data, headers):
                    data["export"]["exportedAt"] = value
                    return status, data, headers
                self.assertTrue(self.run_full_chain_export_case(change_payload))

    def test_export_metadata_rejects_invalid_calendar_offsets_and_unsupported_precision(self):
        # 放宽时间窗口，避免仅因过旧/超前而通过负例，独立检验时间语法及日历。
        window = (datetime.min.replace(tzinfo=timezone.utc), datetime.max.replace(tzinfo=timezone.utc))
        for value in ("2026-02-29T00:00:00Z", "2026-11-31T00:00:00Z",
                      "2026-00-26T00:00:00Z", "2026-13-26T00:00:00Z",
                      "2026-11-00T00:00:00Z", "2026-11-26T24:00:00Z",
                      "2026-11-26T00:60:00Z", "2026-11-26T00:00:60Z",
                      "2026-11-26T00:00:00+24:00", "2026-11-26T00:00:00+00:60",
                      "2026-11-26T00:00:00-00:60", "0000-11-26T00:00:00Z",
                      "2026-11-26T00:00:00.0000001Z", "2026-11-26T00:00:00.9999999Z"):
            with self.subTest(value=value):
                def change_payload(status, data, headers):
                    data["export"]["exportedAt"] = value
                    return status, data, headers
                self.assertTrue(self.run_full_chain_export_case(change_payload, request_window=window))

    def test_export_metadata_rejects_stale_or_future_timestamps(self):
        for value in ("2026-11-25T00:00:00Z", "2026-11-27T00:00:00Z",
                      "2026-11-25T23:59:58.999999Z", "2026-11-26T00:00:01.000001Z",
                      "2026-11-26T00:00:00+01:00", "2026-11-26T00:00:00-01:00",
                      "0001-01-01T00:00:00+23:59", "9999-12-31T23:59:59-23:59"):
            with self.subTest(value=value):
                def change_payload(status, data, headers):
                    data["export"]["exportedAt"] = value
                    return status, data, headers
                self.assertTrue(self.run_full_chain_export_case(change_payload))

    def test_export_metadata_accepts_current_times_offsets_and_exclusion_order(self):
        for quality in ("complete", "partial", "insufficient"):
            for value in ("2026-11-26T00:00:00Z", "2026-11-26t00:00:00z",
                          "2026-11-26T00:00:00.123456Z", "2026-11-26T08:00:00+08:00",
                          "2026-11-25T19:00:00-05:00", "2026-11-25T23:59:59Z",
                          "2026-11-26T00:00:01Z"):
                with self.subTest(quality=quality, value=value):
                    def change_payload(status, data, headers):
                        data["export"]["exportedAt"] = value
                        data["export"]["excludes"].reverse()
                        return status, data, headers
                    self.assertEqual([], self.run_full_chain_export_case(change_payload, quality=quality))

    def test_export_metadata_uses_both_request_boundaries_and_rejects_clock_reversal(self):
        start = datetime(2026, 11, 26, tzinfo=timezone.utc)
        end = datetime(2026, 11, 26, 0, 0, 5, tzinfo=timezone.utc)
        for value, valid in (("2026-11-25T23:59:59Z", True), ("2026-11-26T00:00:05Z", True),
                             ("2026-11-26T00:00:06Z", True),
                             ("2026-11-25T23:59:58.999999Z", False),
                             ("2026-11-26T00:00:06.000001Z", False)):
            with self.subTest(value=value):
                def change_payload(status, data, headers):
                    data["export"]["exportedAt"] = value
                    return status, data, headers
                failures = self.run_full_chain_export_case(change_payload, request_window=(start, end))
                self.assertEqual(not valid, bool(failures))
        failures = self.run_full_chain_export_case(lambda *response: response, request_window=(end, start))
        self.assertTrue(failures)

    def test_export_rejects_unsuccessful_http_with_valid_payload(self):
        for status in (401, 404, 500):
            with self.subTest(status=status):
                self.assertTrue(self.run_full_chain_export_case(lambda _s, data, headers: (status, data, headers)))

    def test_export_malformed_payloads_fail_without_skipping_cleanup(self):
        for body in (None, [], "bad", False, 0, {}, {"export": {"deidentified": True}}):
            with self.subTest(body=body):
                self.assertTrue(self.run_full_chain_export_case(lambda status, _d, headers: (status, body, headers)))
        for metadata in (None, [], "bad", False, 0, {}):
            with self.subTest(metadata=metadata):
                def change_payload(status, data, headers):
                    data["export"] = metadata
                    return status, data, headers
                self.assertTrue(self.run_full_chain_export_case(change_payload))

    def test_export_requires_current_session_and_report_binding(self):
        for field in ("sessionId", "reportId"):
            for value in (None, "another-id", "", True, [], {}):
                with self.subTest(field=field, value=value):
                    def change_payload(status, data, headers):
                        if value is None:
                            data.pop(field)
                        else:
                            data[field] = value
                        return status, data, headers
                    self.assertTrue(self.run_full_chain_export_case(change_payload))

    def test_export_requires_all_report_content_and_no_extra_payload(self):
        for field in ("quality", "overallScore", "dimensions", "criteria", "coverage"):
            with self.subTest(missing=field):
                def remove_field(status, data, headers):
                    data.pop(field)
                    return status, data, headers
                self.assertTrue(self.run_full_chain_export_case(remove_field))
        for field, value in (("quality", "partial"), ("overallScore", 79), ("overallScore", "80"),
                             ("overallScore", float("nan")), ("overallScore", float("inf")),
                             ("dimensions", []), ("criteria", []), ("coverage", {}),
                             ("unexpected", "foreign report data")):
            with self.subTest(field=field, value=value):
                def change_payload(status, data, headers):
                    data[field] = value
                    return status, data, headers
                self.assertTrue(self.run_full_chain_export_case(change_payload))
        for quality in ("partial", "insufficient"):
            for mode in ("missing", "false", "zero"):
                with self.subTest(quality=quality, mode=mode):
                    def change_payload(status, data, headers):
                        if mode == "missing":
                            data.pop("overallScore")
                        else:
                            data["overallScore"] = False if mode == "false" else 0
                        return status, data, headers
                    self.assertTrue(self.run_full_chain_export_case(change_payload, quality=quality))

    def test_export_compares_nested_content_without_boolean_numeric_aliases(self):
        cases = [
            (("criteria", -1, "evidence", 0, "quote"), "不属于本次报告的引文"),
            (("criteria", 0, "evidence", 0, "startCp"), False),
            (("dimensions", 0, "score"), 3),
            (("dimensions", 0, "score"), "4"),
            (("coverage", "requiredCriteria"), 10),
            (("coverage", "insufficientCoverage"), 0),
        ]
        for path, value in cases:
            with self.subTest(path=path, value=value):
                def change_payload(status, data, headers):
                    target = data
                    for key in path[:-1]:
                        target = target[key]
                    target[path[-1]] = value
                    return status, data, headers
                self.assertTrue(self.run_full_chain_export_case(change_payload))

    def test_export_rejects_internal_identifiers_even_when_empty(self):
        for field in ("snapshotId", "releaseId"):
            for value in (None, "", False, "internal-id"):
                with self.subTest(field=field, value=value):
                    def change_payload(status, data, headers):
                        data[field] = value
                        return status, data, headers
                    self.assertTrue(self.run_full_chain_export_case(change_payload))

    def test_export_requires_exact_deidentification_and_training_notice(self):
        for field, values in (("deidentified", (None, False, 1, "true")),
                              ("notice", (None, "", "可用于招聘评估", True, 123, [], {}))):
            for value in values:
                with self.subTest(field=field, value=value):
                    def change_payload(status, data, headers):
                        if value is None:
                            data["export"].pop(field)
                        else:
                            data["export"][field] = value
                        return status, data, headers
                    self.assertTrue(self.run_full_chain_export_case(change_payload))

    def test_export_accepts_matching_quality_nulls_numeric_values_and_key_order(self):
        for quality in ("complete", "partial", "insufficient"):
            with self.subTest(quality=quality):
                def reorder_payload(status, data, headers):
                    data = dict(reversed(list(data.items())))
                    data["coverage"] = dict(reversed(list(data["coverage"].items())))
                    if quality == "complete":
                        data["overallScore"] = 80.0
                    data["dimensions"][0]["score"] = 4.0
                    return status, data, headers
                self.assertEqual([], self.run_full_chain_export_case(reorder_payload, quality=quality))

    def run_full_chain_history_case(self, transform, *, report_changes=None):
        respond = self.server.respond
        start = len(self.server.requests)

        def changed_response(method, path, raw, headers):
            status, data, response_headers = respond(method, path, raw, headers)
            if method == "GET" and path == "/api/v1/sessions":
                return transform(status, deepcopy(data), response_headers)
            if method == "GET" and status == 200 and path.endswith(("/report", "/report/export")) and report_changes:
                data.update(report_changes)
            if method == "GET" and path == "/api/v1/me/progress" and report_changes:
                if report_changes.get("quality", "complete") in ("partial", "insufficient"):
                    _exclude_measurement(data, "quality_not_complete")
            return status, data, response_headers

        harness.RESULTS.clear()
        with patch.object(self.server, "respond", side_effect=changed_response):
            harness.run_full_chain(BASE, f"qa-history-{len(self.server.accounts)}")
        self.assertEqual(0, self.server.open_connections)
        requests = self.server.requests[start:]
        self.assertEqual(1, sum(r["method"] == "GET" and r["path"] == "/api/v1/sessions" for r in requests))
        self.assertEqual(2, sum(r["method"] == "DELETE" for r in requests))
        failures = [name.rsplit(" / ", 1)[-1] for name, ok, _ in harness.RESULTS if not ok]
        self.assertEqual([], [name for name in failures if not name.startswith("历史")])
        return failures

    def test_history_rejects_unsuccessful_http_with_valid_page(self):
        for status in (401, 404, 500):
            with self.subTest(status=status):
                self.assertTrue(self.run_full_chain_history_case(lambda _s, data, headers: (status, data, headers)))

    def test_history_malformed_pages_fail_without_skipping_cleanup(self):
        for body in (None, [], "failure", {}, {"items": None}, {"items": {}}, {"items": "bad"},
                     {"items": [None]}, {"items": ["bad"]}, {"items": [3]}):
            with self.subTest(body=body):
                self.assertTrue(self.run_full_chain_history_case(lambda status, _d, headers: (status, body, headers)))

    def test_history_requires_exactly_one_matching_session(self):
        for mode in ("empty", "foreign", "missing-id", "duplicate", "conflicting-duplicate", "malformed-neighbor"):
            with self.subTest(mode=mode):
                def change_page(status, data, headers):
                    item = data["items"][0]
                    if mode == "empty":
                        data["items"] = []
                    elif mode == "foreign":
                        item["sessionId"] = "another-session"
                    elif mode == "missing-id":
                        item.pop("sessionId")
                    elif mode == "duplicate":
                        data["items"].append(dict(item))
                    elif mode == "conflicting-duplicate":
                        data["items"].append({**item, "overallScore": 79})
                    else:
                        data["items"].append(None)
                    return status, data, headers
                self.assertTrue(self.run_full_chain_history_case(change_page))

    def test_history_requires_ready_report_and_correct_scenario(self):
        for field, values in (("state", (None, "OPEN", "SCORING", "SCORE_FAILED")),
                              ("hasReport", (None, False, 1, "true")),
                              ("scenarioStableKey", (None, "another-task"))):
            for value in values:
                with self.subTest(field=field, value=value):
                    def change_page(status, data, headers):
                        if value is None:
                            data["items"][0].pop(field)
                        else:
                            data["items"][0][field] = value
                        return status, data, headers
                    self.assertTrue(self.run_full_chain_history_case(change_page))

    def test_history_quality_must_match_report(self):
        for value in (None, "partial", "insufficient", "unknown", True):
            with self.subTest(value=value):
                def change_page(status, data, headers):
                    if value is None:
                        data["items"][0].pop("quality")
                    else:
                        data["items"][0]["quality"] = value
                    return status, data, headers
                self.assertTrue(self.run_full_chain_history_case(change_page))

    def test_history_score_must_match_numeric_report_score(self):
        for value in (None, 79, "80", True, False, [], {}, float("nan"), float("inf"), -float("inf")):
            with self.subTest(value=value):
                def change_page(status, data, headers):
                    if value is None:
                        data["items"][0].pop("overallScore")
                    else:
                        data["items"][0]["overallScore"] = value
                    return status, data, headers
                self.assertTrue(self.run_full_chain_history_case(change_page))
        for score in (0, 1):
            with self.subTest(boolean_equivalent=score):
                def change_page(status, data, headers):
                    data["items"][0]["overallScore"] = bool(score)
                    return status, data, headers
                self.assertTrue(self.run_full_chain_history_case(change_page, report_changes={"overallScore": score}))

    def test_history_accepts_matching_scores_and_unrelated_sessions(self):
        for score in (0, 80.0, 100):
            with self.subTest(score=score):
                def change_page(status, data, headers):
                    item = data["items"][0]
                    item["overallScore"] = float(score)
                    data["items"] = [{"sessionId": "earlier-session"}, item, {"sessionId": "later-session"}]
                    return status, data, headers
                self.assertEqual([], self.run_full_chain_history_case(change_page, report_changes={"overallScore": score}))

    def test_history_accepts_missing_scores_only_when_report_has_none(self):
        for quality in ("partial", "insufficient"):
            for include_score in (False, True):
                with self.subTest(quality=quality, include_score=include_score):
                    def change_page(status, data, headers):
                        item = data["items"][0]
                        item["quality"] = quality
                        if include_score:
                            item["overallScore"] = None
                        else:
                            item.pop("overallScore")
                        return status, data, headers
                    changes = {"quality": quality, "overallScore": None}
                    self.assertEqual([], self.run_full_chain_history_case(change_page, report_changes=changes))
        for value in (0, False, "", 80):
            with self.subTest(unexpected_score=value):
                def change_page(status, data, headers):
                    data["items"][0].update(quality="partial", overallScore=value)
                    return status, data, headers
                changes = {"quality": "partial", "overallScore": None}
                self.assertTrue(self.run_full_chain_history_case(change_page, report_changes=changes))

    def run_full_chain_progress_case(self, transform, *, quality="complete", fallback=False):
        respond = self.server.respond
        start = len(self.server.requests)

        def changed_response(method, path, raw, headers):
            status, data, response_headers = respond(method, path, raw, headers)
            if method == "GET" and status == 200:
                data = deepcopy(data)
                if path.endswith(("/report", "/report/export")):
                    data.update(quality=quality, overallScore=80 if quality == "complete" else None)
                elif path == "/api/v1/sessions":
                    for item in data["items"]:
                        item.update(quality=quality, overallScore=80 if quality == "complete" else None)
                elif path.endswith("/turns/5") and fallback:
                    # 仅末轮降级，避免只检查首轮也能通过。
                    data["roleMode"] = "script_fallback"
                elif path == "/api/v1/me/progress":
                    # 固定合成载荷，独立于后端 growth.progress() 与待测验收断言。
                    if quality != "complete" or fallback:
                        _exclude_measurement(data,
                            "quality_not_complete" if quality != "complete" else "script_fallback_affected"
                        )
                        if quality != "complete" and fallback:
                            data["incomparable"].append({
                                **data["incomparable"][0], "reason": "script_fallback_affected",
                            })
                    return transform(status, data, response_headers)
            return status, data, response_headers

        harness.RESULTS.clear()
        with patch.object(self.server, "respond", side_effect=changed_response):
            harness.run_full_chain(BASE, f"qa-progress-{len(self.server.accounts)}")
        self.assertEqual(0, self.server.open_connections)
        requests = self.server.requests[start:]
        self.assertEqual(1, sum(r["method"] == "GET" and r["path"] == "/api/v1/me/progress" for r in requests))
        self.assertEqual(2, sum(r["method"] == "DELETE" for r in requests))
        failures = [name.rsplit(" / ", 1)[-1] for name, ok, _ in harness.RESULTS if not ok]
        self.assertEqual([], [name for name in failures if not name.startswith("成长")])
        return failures

    def test_progress_accepts_single_practice_quality_and_fallback_combinations(self):
        for quality in ("complete", "partial", "insufficient"):
            for fallback in (False, True):
                with self.subTest(quality=quality, fallback=fallback):
                    self.assertEqual([], self.run_full_chain_progress_case(
                        lambda status, data, headers: (status, data, headers),
                        quality=quality, fallback=fallback,
                    ))

    def test_progress_rejects_unsuccessful_http_with_valid_payload(self):
        for status in (401, 404, 500):
            with self.subTest(status=status):
                self.assertTrue(self.run_full_chain_progress_case(lambda _s, data, headers: (status, data, headers)))

    def test_progress_malformed_payloads_fail_without_skipping_cleanup(self):
        for body in (None, [], "series", {"series": []}, {"series": None}, {"series": {}},
                     {"series": "bad"}, {"series": False}):
            with self.subTest(body=body):
                self.assertTrue(self.run_full_chain_progress_case(lambda status, _d, headers: (status, body, headers)))
        for field in ("series", "baseline", "incomparable"):
            with self.subTest(missing=field):
                def remove_field(status, data, headers):
                    data.pop(field)
                    return status, data, headers
                self.assertTrue(self.run_full_chain_progress_case(remove_field))

    def test_progress_rejects_fabricated_single_practice_trends_and_cursors(self):
        for field, value in (("series", [{"points": []}]),
                             ("series", [{"points": [{"sessionId": "session-0"}]}]),
                             ("series", {"points": []}), ("series", {}), ("series", ""),
                             ("series", None), ("series", False), ("series", 0),
                             ("nextCursor", "another-series"), ("nextCursor", ""),
                             ("nextCursor", False), ("nextCursor", 0), ("nextCursor", []),
                             ("nextCursor", {})):
            with self.subTest(field=field, value=value):
                def change_page(status, data, headers):
                    data[field] = value
                    return status, data, headers
                self.assertTrue(self.run_full_chain_progress_case(change_page))
        def omit_optional_cursor(status, data, headers):
            data.pop("nextCursor")
            return status, data, headers
        self.assertEqual([], self.run_full_chain_progress_case(omit_optional_cursor))

    def test_progress_requires_current_report_baseline_only_when_eligible(self):
        for baseline in (None, [], "bad", {}):
            with self.subTest(baseline=baseline):
                def change_page(status, data, headers):
                    data["baseline"] = baseline
                    return status, data, headers
                self.assertTrue(self.run_full_chain_progress_case(change_page))
        for field, values in (("sessionId", (None, "another-session", True, [])),
                              ("reportId", (None, "another-report", "", True, [])),
                              ("quality", (None, "partial", "insufficient", True, []))):
            for value in values:
                with self.subTest(field=field, value=value):
                    def change_page(status, data, headers):
                        if value is None:
                            data["baseline"].pop(field)
                        else:
                            data["baseline"][field] = value
                        return status, data, headers
                    self.assertTrue(self.run_full_chain_progress_case(change_page))
        for quality, fallback in (("partial", False), ("insufficient", False), ("complete", True), ("partial", True)):
            for baseline in ({}, [], "", False, 0,
                             {"sessionId": "session-0", "reportId": "report-session-0", "quality": "complete"}):
                with self.subTest(quality=quality, fallback=fallback, baseline=baseline):
                    def change_page(status, data, headers):
                        data["baseline"] = baseline
                        return status, data, headers
                    self.assertTrue(self.run_full_chain_progress_case(change_page, quality=quality, fallback=fallback))

    def test_progress_requires_exact_current_session_incomparable_reasons(self):
        for value in (None, {}, "bad", False, 0, [], [None], ["bad"], [{}]):
            with self.subTest(incomparable=value):
                def change_page(status, data, headers):
                    data["incomparable"] = value
                    return status, data, headers
                self.assertTrue(self.run_full_chain_progress_case(change_page, fallback=True))
        for field, values in (("sessionId", (None, "another-session", [], True)),
                              ("scenarioStableKey", (None, "another-task", [], True)),
                              ("reason", (None, "different_task_version", "quality_not_complete", [], True))):
            for value in values:
                with self.subTest(field=field, value=value):
                    def change_page(status, data, headers):
                        if value is None:
                            data["incomparable"][0].pop(field)
                        else:
                            data["incomparable"][0][field] = value
                        return status, data, headers
                    self.assertTrue(self.run_full_chain_progress_case(change_page, fallback=True))

    def test_progress_rejects_missing_duplicate_or_extra_exclusion_reasons(self):
        for quality, fallback in (("complete", False), ("partial", False),
                                  ("insufficient", False), ("complete", True),
                                  ("partial", True), ("insufficient", True)):
            for mode in ("missing", "duplicate", "extra", "wrong-reason"):
                with self.subTest(quality=quality, fallback=fallback, mode=mode):
                    def change_page(status, data, headers):
                        reasons = data["incomparable"]
                        if not reasons:
                            reasons.append({"sessionId": data["baseline"]["sessionId"],
                                            "scenarioStableKey": "c01", "reason": "insufficient_points"})
                        elif mode == "missing":
                            reasons.pop()
                        elif mode == "duplicate":
                            if len(reasons) == 1:
                                reasons.append(dict(reasons[0]))
                            else:
                                reasons[-1] = dict(reasons[0])
                        elif mode == "extra":
                            reasons.append({**reasons[0], "sessionId": "another-session"})
                        else:
                            reasons[0]["reason"] = "different_provider_profile"
                        return status, data, headers
                    self.assertTrue(self.run_full_chain_progress_case(change_page, quality=quality, fallback=fallback))
        def reverse_reasons(status, data, headers):
            data["incomparable"].reverse()
            return status, data, headers
        self.assertEqual([], self.run_full_chain_progress_case(reverse_reasons, quality="partial", fallback=True))

    def run_full_chain_evidence_case(self, transform):
        respond = self.server.respond
        start = len(self.server.requests)

        def changed_response(method, path, raw, headers):
            status, data, response_headers = respond(method, path, raw, headers)
            if method == "GET" and status == 200 and "/sessions/" in path:
                data = deepcopy(data)
                # 证据用例只改变证据语义；合法导出同步复制该报告，避免无关不一致。
                transform(path.removesuffix("/export"), data)
            return status, data, response_headers

        harness.RESULTS.clear()
        with patch.object(self.server, "respond", side_effect=changed_response):
            harness.run_full_chain(BASE, f"qa-evidence-{len(self.server.accounts)}")
        self.assertEqual(0, self.server.open_connections)
        self.assertEqual(2, sum(r["method"] == "DELETE" for r in self.server.requests[start:]))
        failures = [name.rsplit(" / ", 1)[-1] for name, ok, _ in harness.RESULTS if not ok]
        self.assertEqual([], [name for name in failures if name !=
                             "每条 observed 证据都唯一匹配本会话已确认学生句段及码点区间"])
        return failures

    def test_evidence_rejects_unknown_or_cross_turn_references(self):
        for field, value in (("utteranceId", "foreign-answer"), ("utteranceId", "answer-06"),
                             ("segmentId", "missing"), ("utteranceId", None), ("segmentId", [])):
            with self.subTest(field=field, value=value):
                def transform(path, data):
                    if path.endswith("/report"):
                        data["criteria"][0]["evidence"][0][field] = value
                self.assertTrue(self.run_full_chain_evidence_case(transform))

    def test_evidence_requires_confirmed_student_source(self):
        for changes in ({"role": "role"}, {"confirmed": False}, {"confirmed": 1},
                        {"confirmed": None}):
            with self.subTest(changes=changes):
                def transform(path, data):
                    if "/turns/" in path:
                        data["utterances"][1].update(changes)
                self.assertTrue(self.run_full_chain_evidence_case(transform))

    def test_evidence_rejects_invalid_code_point_ranges(self):
        for changes in ({"startCp": -1}, {"startCp": 1}, {"startCp": True}, {"startCp": False},
                        {"startCp": 0.0}, {"startCp": "0"}, {"startCp": None},
                        {"endCp": 0}, {"endCp": 1}, {"endCp": 10000},
                        {"endCp": False}, {"endCp": 40.0}, {"endCp": "40"}):
            with self.subTest(changes=changes):
                def transform(path, data):
                    if path.endswith("/report"):
                        data["criteria"][0]["evidence"][0].update(changes)
                self.assertTrue(self.run_full_chain_evidence_case(transform))

    def test_evidence_rejects_empty_missing_and_ambiguous_quotes(self):
        for bad_quote in ("", "原文不存在的合成短引", "哈哈"):
            with self.subTest(quote=bad_quote):
                def transform(path, data):
                    if path.endswith("/report"):
                        data["criteria"][0]["evidence"][0].update(
                            quote=bad_quote, startCp=0, endCp=len(bad_quote)
                        )
                answers = (patch.object(harness, "answers_for", return_value=["哈哈哈"] * 6)
                           if bad_quote == "哈哈" else contextlib.nullcontext())
                with answers:
                    self.assertTrue(self.run_full_chain_evidence_case(transform))

    def test_evidence_checks_later_spans_and_later_criteria(self):
        for criterion_index in (0, -1):
            with self.subTest(criterion=criterion_index):
                def transform(path, data):
                    if path.endswith("/report"):
                        spans = data["criteria"][criterion_index]["evidence"]
                        spans.append({**spans[0], "segmentId": "foreign-segment"})
                self.assertTrue(self.run_full_chain_evidence_case(transform))

    def test_evidence_malformed_spans_fail_without_skipping_cleanup(self):
        for evidence in ([None], ["invalid"], [3], [{}], {"quote": "invalid"}, None, []):
            with self.subTest(evidence=evidence):
                def transform(path, data):
                    if path.endswith("/report"):
                        data["criteria"][0]["evidence"] = evidence
                self.assertTrue(self.run_full_chain_evidence_case(transform))

    def test_evidence_rejects_missing_or_duplicate_source_segments(self):
        for mode in ("missing", "duplicate", "empty", "non-object", "duplicate-answer"):
            with self.subTest(mode=mode):
                def transform(path, data):
                    if "/turns/" in path:
                        answer = data["utterances"][1]
                        if mode == "missing":
                            answer.pop("segments")
                        elif mode == "duplicate":
                            answer["segments"].append(dict(answer["segments"][0]))
                        elif mode == "empty":
                            answer["segments"][0]["text"] = ""
                        elif mode == "non-object":
                            answer["segments"] = [None]
                        else:
                            data["utterances"].append(deepcopy(answer))
                self.assertTrue(self.run_full_chain_evidence_case(transform))

    def test_evidence_accepts_multiple_spans_with_segment_local_unicode_offsets(self):
        def transform(path, data):
            if "/turns/" in path:
                data["utterances"][1]["segments"] = [
                    {"segmentId": "s1", "text": "前句说明。", "startCp": 0, "endCp": 5},
                    {"segmentId": "s2", "text": "👩‍💻é计划；继续。", "startCp": 5, "endCp": 15},
                ]
            elif path.endswith("/report"):
                for criterion in data["criteria"]:
                    criterion["evidence"] = [
                        {"utteranceId": "answer-01", "segmentId": "s1", "quote": "前句说明。", "startCp": 0, "endCp": 5},
                        {"utteranceId": "answer-06", "segmentId": "s2", "quote": "é计划", "startCp": 3, "endCp": 6},
                    ]
        with patch.object(harness, "answers_for", return_value=["前句说明。👩‍💻é计划；继续。"] * 6):
            self.assertEqual([], self.run_full_chain_evidence_case(transform))

    def run_timeout_receipt_case(
        self, transform, *, report_transform=None, turn_transform=None, expected_report=True,
    ):
        respond = self.server.respond
        self.server.mode = "timeout"
        harness.RESULTS.clear()
        start = len(self.server.requests)
        starts = self.workers.return_value.start.call_count
        stops = self.workers.return_value.stop.call_count
        disposals = self.engine.dispose.call_count

        def changed_response(method, path, raw, headers):
            status, data, response_headers = respond(method, path, raw, headers)
            if method == "POST" and path.endswith(("/submit", "/retry-score")):
                status, data = transform(path.rsplit("/", 1)[-1], status, deepcopy(data))
            elif method == "GET" and path.endswith("/report") and status == 200 and report_transform:
                status, data = report_transform(status, deepcopy(data))
            elif method == "GET" and "/turns/" in path and status == 200 and turn_transform:
                data = turn_transform(deepcopy(data))
            return status, data, response_headers

        with patch.object(self.server, "respond", side_effect=changed_response), patch.object(
            harness, "poll_until", side_effect=lambda predicate, **kwargs: predicate()
        ):
            harness.run_timeout(BASE, DATABASE)
        self.assertEqual(0, self.server.open_connections)
        self.assertEqual(2, self.workers.return_value.start.call_count - starts)
        self.assertEqual(2, self.workers.return_value.stop.call_count - stops)
        self.assertEqual(2, self.engine.dispose.call_count - disposals)
        requests = self.server.requests[start:]
        for action in ("submit", "retry-score"):
            self.assertEqual(1, sum(r["method"] == "POST" and r["path"].endswith("/" + action)
                                    for r in requests))
        self.assert_normal_csrf()
        receipt = [ok for name, ok, _ in harness.RESULTS if " / 授权重试评分" in name]
        snapshot = [ok for name, ok, _ in harness.RESULTS if " / 重试沿用原快照" in name]
        self.assertEqual(1, len(receipt))
        self.assertEqual(1, len(snapshot))
        report = [ok for name, ok, _ in harness.RESULTS if " / 重试后报告可读且绑定" in name]
        self.assertEqual([expected_report], report)
        others = [(name, evidence) for name, ok, evidence in harness.RESULTS
                  if not ok and " / 授权重试评分" not in name and " / 重试沿用原快照" not in name
                  and " / 重试后报告可读且绑定" not in name]
        self.assertEqual([], others)
        retry_index = next(i for i, r in enumerate(requests) if r["path"].endswith("/retry-score"))
        report_path = requests[retry_index]["path"].removesuffix("/retry-score") + "/report"
        self.assertEqual([(retry_index + 2, "GET", report_path)], [
            (i, r["method"], r["path"]) for i, r in enumerate(requests)
            if i > retry_index and r["path"].endswith("/report")
        ])
        return receipt[0], snapshot[0], requests

    def test_timeout_retry_receipt_accepts_original_session_and_snapshot(self):
        receipt, snapshot, requests = self.run_timeout_receipt_case(lambda action, status, data: (status, data))
        self.assertEqual((True, True), (receipt, snapshot))
        self.assert_checks_pass()
        submit = next(r for r in requests if r["path"].endswith("/submit"))
        retry_index = next(i for i, r in enumerate(requests) if r["path"].endswith("/retry-score"))
        retry = requests[retry_index]
        session_path = submit["path"].removesuffix("/submit")
        self.assertEqual(session_path + "/retry-score", retry["path"])
        self.assertEqual(("GET", session_path),
                         (requests[retry_index - 1]["method"], requests[retry_index - 1]["path"]))
        self.assertEqual({}, retry["body"])
        self.assertEqual(int(submit["headers"]["If-Match"]) + 1, int(retry["headers"]["If-Match"]))
        self.assertNotEqual(submit["headers"]["Idempotency-Key"], retry["headers"]["Idempotency-Key"])
        self.assertEqual(6, sum(r["method"] == "POST" and r["path"].endswith("/turns") for r in requests))

    def test_timeout_retry_receipt_rejects_non_202_status(self):
        for rejected_status in (200, 201, 400, 409, 429, 503):
            with self.subTest(status=rejected_status):
                def transform(action, status, data):
                    return (rejected_status if action == "retry-score" else status), data
                self.assertEqual((False, True), self.run_timeout_receipt_case(transform)[:2])

    def test_timeout_retry_receipt_rejects_wrong_or_missing_session(self):
        for mode in ("missing", None, "", "other-session", 1, True, [], {}):
            with self.subTest(session_id=mode):
                def transform(action, status, data):
                    if action == "retry-score":
                        if mode == "missing":
                            data.pop("sessionId")
                        else:
                            data["sessionId"] = mode
                    return status, data
                self.assertEqual((False, True), self.run_timeout_receipt_case(transform)[:2])

    def test_timeout_retry_receipt_rejects_non_submitted_state(self):
        for mode in ("missing", None, "", "OPEN", "SCORE_FAILED", "REPORT_READY", True, [], {}):
            with self.subTest(state=mode):
                def transform(action, status, data):
                    if action == "retry-score":
                        if mode == "missing":
                            data.pop("state")
                        else:
                            data["state"] = mode
                    return status, data
                self.assertEqual((False, True), self.run_timeout_receipt_case(transform)[:2])

    def test_timeout_retry_receipt_rejects_non_object_payload(self):
        for payload in (None, [], ["receipt"], "receipt", 1, True):
            with self.subTest(payload=payload):
                def transform(action, status, data):
                    return status, payload if action == "retry-score" else data
                self.assertEqual((False, False), self.run_timeout_receipt_case(transform)[:2])

    def test_timeout_retry_receipt_rejects_invalid_snapshot_at_either_stage(self):
        for stage in ("submit", "retry-score"):
            for mode in ("missing", None, "", " \t\n", 1, True, [], {}):
                with self.subTest(stage=stage, snapshot_id=mode):
                    def transform(action, status, data):
                        if action == stage:
                            if mode == "missing":
                                data.pop("snapshotId")
                            else:
                                data["snapshotId"] = mode
                        return status, data
                    self.assertEqual((True, False), self.run_timeout_receipt_case(
                        transform, expected_report=stage == "retry-score",
                    )[:2])

    def test_timeout_retry_receipt_rejects_matching_invalid_snapshots(self):
        for mode in ("missing", None, "", " \t\n", 1, True, [], {}):
            with self.subTest(snapshot_id=mode):
                def transform(action, status, data):
                    if mode == "missing":
                        data.pop("snapshotId")
                    else:
                        data["snapshotId"] = mode
                    return status, data
                self.assertEqual((True, False), self.run_timeout_receipt_case(
                    transform, expected_report=False,
                )[:2])

    def test_timeout_retry_receipt_rejects_changed_snapshot(self):
        def transform(action, status, data):
            if action == "retry-score":
                data["snapshotId"] = "other-snapshot"
            return status, data
        self.assertEqual((True, False), self.run_timeout_receipt_case(transform)[:2])

    def run_timeout_report_case(self, transform, *, expected=True):
        return self.run_timeout_receipt_case(
            lambda action, status, data: (status, data),
            report_transform=transform, expected_report=expected,
        )

    def test_timeout_retry_report_accepts_original_binding(self):
        self.run_timeout_report_case(lambda status, data: (status, data))
        self.assert_checks_pass()
        events = self.server.events
        retry = events.index(("http", "POST", "/api/v1/sessions/session-0/retry-score"))
        report = events.index(("http", "GET", "/api/v1/sessions/session-0/report"), retry)
        self.assertEqual(("http", "GET", "/api/v1/sessions/session-0"), events[report - 2])
        self.assertEqual(("check", "重试后 REPORT_READY"), events[report - 1])
        self.assertEqual(("check", "重试后报告可读且绑定原会话、快照与发布包，综合分符合质量口径且证据匹配原作答"), events[report + 1])
        self.assertEqual(2, sum(event[:2] == ("db", "query") for event in events[report + 1:]))
        self.assertEqual([
            ("db", "close"), ("db", "dispose"), ("check", "重试后仍只有一份报告与一个快照"),
        ], events[-3:])

    def test_timeout_retry_report_rejects_non_200_status(self):
        for status in (201, 202, 204, 400, 409, 503):
            with self.subTest(status=status):
                self.run_timeout_report_case(lambda _status, data: (status, data), expected=False)

    def test_timeout_retry_report_rejects_non_object_payload(self):
        for payload in (None, [], ["report"], "report", 1, True):
            with self.subTest(payload=payload):
                self.run_timeout_report_case(lambda status, data: (status, payload), expected=False)

    def run_timeout_report_field_cases(self, field):
        for value in ("missing", None, "", " \t\n", "other-identity", 1, True, [], {}):
            with self.subTest(field=field, value=value):
                def transform(status, data):
                    if value == "missing":
                        data.pop(field)
                    else:
                        data[field] = value
                    return status, data
                self.run_timeout_report_case(transform, expected=False)

    def test_timeout_retry_report_rejects_wrong_or_missing_session(self):
        self.run_timeout_report_field_cases("sessionId")

    def test_timeout_retry_report_rejects_wrong_or_missing_snapshot(self):
        self.run_timeout_report_field_cases("snapshotId")

    def test_timeout_retry_report_rejects_wrong_or_missing_release(self):
        self.run_timeout_report_field_cases("releaseId")

    @staticmethod
    def invalid_report_state_cases():
        return [{}] + [
            {"state": state}
            for state in (None, "", " \t\n", "OPEN", "SUBMITTED", "SCORE_FAILED",
                          "ABANDONED", "DELETING", "report_ready", "REPORT_READY ",
                          True, False, 1, [], {}, ["REPORT_READY"], {"state": "REPORT_READY"})
        ]

    def test_timeout_retry_report_state_accepts_ready_report_for_each_quality(self):
        for quality in ("complete", "partial", "insufficient"):
            with self.subTest(quality=quality):
                def transform(status, data):
                    data.update(state="REPORT_READY", quality=quality,
                                overallScore=80 if quality == "complete" else None)
                    return status, data
                self.run_timeout_report_case(transform)
                self.assert_checks_pass()

    def test_timeout_retry_report_state_rejects_missing_or_invalid_state(self):
        for fields in self.invalid_report_state_cases():
            with self.subTest(fields=fields):
                def transform(status, data):
                    data.pop("state", None)
                    data.update(deepcopy(fields))
                    return status, data
                self.run_timeout_report_case(transform, expected=False)
                failures = [(name, evidence) for name, ok, evidence in harness.RESULTS if not ok]
                self.assertEqual(1, len(failures))
                self.assertIn(f"state={fields.get('state')}", failures[0][1])

    def test_cli_timeout_retry_report_state_returns_failed_summary_after_cleanup(self):
        respond = self.server.respond
        self.server.mode = "timeout"
        for fields in self.invalid_report_state_cases():
            with self.subTest(fields=fields):
                harness.RESULTS.clear()
                starts = self.workers.return_value.start.call_count
                stops = self.workers.return_value.stop.call_count
                disposals = self.engine.dispose.call_count
                request_start = len(self.server.requests)

                def changed_response(method, path, raw, headers):
                    status, data, response_headers = respond(method, path, raw, headers)
                    if method == "GET" and path.endswith("/report") and status == 200:
                        data.pop("state", None)
                        data.update(deepcopy(fields))
                    return status, data, response_headers

                with patch.object(self.server, "respond", side_effect=changed_response), patch.object(
                    harness, "poll_until", side_effect=lambda predicate, **kwargs: predicate(),
                ), patch.object(harness, "run_misquote") as misquote, patch.object(
                    harness, "summarize", wraps=harness.summarize,
                ) as summary, contextlib.redirect_stdout(io.StringIO()) as stdout, contextlib.redirect_stderr(io.StringIO()) as stderr:
                    self.assertEqual(1, harness.main([
                        "--database-url", CLI_DATABASE, CONFIRM, "--skip-full-chain",
                    ]))
                misquote.assert_called_once_with(BASE, CLI_DATABASE)
                summary.assert_called_once_with()
                self.assertEqual("", stderr.getvalue())
                self.assertIn("===== 汇总：8/9 项通过 =====", stdout.getvalue())
                failures = [(name, evidence) for name, ok, evidence in harness.RESULTS if not ok]
                self.assertEqual(1, len(failures))
                self.assertIn("重试后报告可读且绑定", failures[0][0])
                self.assertIn(f"state={fields.get('state')}", failures[0][1])
                self.assertIn("  FAIL " + failures[0][0], stdout.getvalue())
                self.assert_no_cli_secrets(stdout.getvalue() + stderr.getvalue())
                self.assertEqual(0, self.server.open_connections)
                self.assertEqual(2, self.workers.return_value.start.call_count - starts)
                self.assertEqual(2, self.workers.return_value.stop.call_count - stops)
                self.assertEqual(2, self.engine.dispose.call_count - disposals)
                requests = self.server.requests[request_start:]
                for action in ("submit", "retry-score"):
                    self.assertEqual(1, sum(r["method"] == "POST" and r["path"].endswith("/" + action)
                                            for r in requests))
                self.assert_normal_csrf()

    def run_timeout_evidence_case(self, *, report_transform=None, turn_transform=None, expected=False):
        receipt, snapshot, requests = self.run_timeout_receipt_case(
            lambda action, status, data: (status, data),
            report_transform=report_transform, turn_transform=turn_transform, expected_report=expected,
        )
        self.assertEqual((True, True), (receipt, snapshot))
        self.assertEqual(6, sum(r["method"] == "POST" and r["path"].endswith("/turns") for r in requests))
        turn_reads = [i for i, r in enumerate(requests) if r["method"] == "GET" and "/turns/" in r["path"]]
        self.assertEqual(6, len(turn_reads))
        submit = next(i for i, r in enumerate(requests) if r["path"].endswith("/submit"))
        retry = next(i for i, r in enumerate(requests) if r["path"].endswith("/retry-score"))
        self.assertLess(max(turn_reads), submit)
        self.assertLess(submit, retry)
        session_path = requests[retry]["path"].removesuffix("/retry-score")
        self.assertEqual([("GET", session_path), ("GET", session_path + "/report")], [
            (r["method"], r["path"]) for r in requests[retry + 1:]
        ])
        self.assertEqual(0 if expected else 1, sum(not ok for _, ok, _ in harness.RESULTS))

    def test_timeout_retry_evidence_accepts_multiple_unicode_segment_local_spans(self):
        text = "前句说明。👩‍💻é计划；继续。"

        def turn_transform(data):
            data["utterances"][1]["segments"] = [
                {"segmentId": "s1", "text": text[:5], "startCp": 0, "endCp": 5},
                {"segmentId": "s2", "text": text[5:], "startCp": 5, "endCp": len(text)},
            ]
            return data

        def report_transform(status, data):
            for item in data["criteria"]:
                item["evidence"] = [
                    {"utteranceId": "answer-01", "segmentId": "s1", "quote": text[:5], "startCp": 0, "endCp": 5},
                    {"utteranceId": "answer-06", "segmentId": "s2", "quote": "é计划", "startCp": 3, "endCp": 6},
                ]
            return status, data

        with patch.object(harness, "ANSWERS", [text] * 6):
            self.run_timeout_evidence_case(report_transform=report_transform, turn_transform=turn_transform, expected=True)
        self.assert_checks_pass()

    def test_timeout_retry_evidence_rejects_malformed_criteria_and_later_spans(self):
        cases = ("missing", "null", "mapping", "non-object", "empty", "no-observed", "no-evidence",
                 "bad-span", "foreign-answer", "cross-turn", "foreign-segment", "wrong-quote",
                 "bool-offset", "out-of-range", "later-span")
        for mode in cases:
            with self.subTest(mode=mode):
                def transform(status, data):
                    if mode == "missing":
                        data.pop("criteria")
                    elif mode in ("null", "mapping", "non-object", "empty"):
                        data["criteria"] = {"null": None, "mapping": {}, "non-object": [None], "empty": []}[mode]
                    elif mode == "no-observed":
                        for item in data["criteria"]:
                            item["status"] = "not_observed"
                    else:
                        item = data["criteria"][-1]
                        span = item["evidence"][0]
                        if mode == "no-evidence":
                            item["evidence"] = []
                        elif mode == "bad-span":
                            item["evidence"] = [None]
                        elif mode == "later-span":
                            item["evidence"].append({**span, "segmentId": "foreign-segment"})
                        else:
                            field, value = {
                                "foreign-answer": ("utteranceId", "foreign-answer"),
                                "cross-turn": ("utteranceId", "answer-06"),
                                "foreign-segment": ("segmentId", "foreign-segment"),
                                "wrong-quote": ("quote", "不属于原作答的合成引文"),
                                "bool-offset": ("startCp", False),
                                "out-of-range": ("endCp", 10000),
                            }[mode]
                            span[field] = value
                    return status, data
                self.run_timeout_evidence_case(report_transform=transform)

    def test_timeout_retry_evidence_requires_complete_confirmed_student_sources(self):
        cases = ("role", "unconfirmed", "truthy-confirmed", "missing-utterances", "missing-segments",
                 "duplicate-segment", "duplicate-answer", "empty-text", "failed", "discarded")
        for mode in cases:
            with self.subTest(mode=mode):
                def transform(data):
                    if data["turnId"] != "0":
                        return data
                    answer = data["utterances"][1]
                    if mode == "role":
                        answer["role"] = "role"
                    elif mode in ("unconfirmed", "truthy-confirmed"):
                        answer["confirmed"] = False if mode == "unconfirmed" else 1
                    elif mode == "missing-utterances":
                        data.pop("utterances")
                    elif mode == "missing-segments":
                        answer.pop("segments")
                    elif mode == "duplicate-segment":
                        answer["segments"].append(deepcopy(answer["segments"][0]))
                    elif mode == "duplicate-answer":
                        data["utterances"].append(deepcopy(answer))
                    elif mode == "empty-text":
                        answer["segments"][0]["text"] = ""
                    else:
                        data["state"] = mode.upper()
                    return data
                self.run_timeout_evidence_case(turn_transform=transform)
                failures = [evidence for _, ok, evidence in harness.RESULTS if not ok]
                self.assertIn(f"completedTurns={5 if mode in ('failed', 'discarded') else 6}", failures[0])

    def test_cli_timeout_retry_evidence_rejects_quote_absent_from_original_answer(self):
        respond = self.server.respond
        self.server.mode = "timeout"

        def changed_response(method, path, raw, headers):
            status, data, response_headers = respond(method, path, raw, headers)
            if method == "GET" and path.endswith("/report") and status == 200:
                data["criteria"][-1]["evidence"][0]["quote"] = "不属于原作答的合成引文"
            return status, data, response_headers

        with patch.object(self.server, "respond", side_effect=changed_response), patch.object(
            harness, "poll_until", side_effect=lambda predicate, **kwargs: predicate(),
        ), patch.object(harness, "run_misquote") as misquote, patch.object(
            harness, "summarize", wraps=harness.summarize,
        ) as summary, contextlib.redirect_stdout(io.StringIO()) as stdout, contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(1, harness.main([
                "--database-url", CLI_DATABASE, CONFIRM, "--skip-full-chain",
            ]))
        misquote.assert_called_once_with(BASE, CLI_DATABASE)
        summary.assert_called_once_with()
        self.assertEqual("", stderr.getvalue())
        self.assertIn("===== 汇总：8/9 项通过 =====", stdout.getvalue())
        failures = [(name, evidence) for name, ok, evidence in harness.RESULTS if not ok]
        self.assertEqual(1, len(failures))
        self.assertIn("重试后报告可读且绑定", failures[0][0])
        self.assertIn("  FAIL " + failures[0][0], stdout.getvalue())
        self.assert_no_cli_secrets(stdout.getvalue() + stderr.getvalue())
        self.assertEqual(0, self.server.open_connections)
        self.assertEqual(2, self.workers.return_value.start.call_count)
        self.assertEqual(2, self.workers.return_value.stop.call_count)
        self.assertEqual(2, self.engine.dispose.call_count)
        for action in ("submit", "retry-score"):
            self.assertEqual(1, sum(r["method"] == "POST" and r["path"].endswith("/" + action)
                                    for r in self.server.requests))
        self.assert_normal_csrf()

    def test_timeout_retry_report_accepts_bound_report_without_overall_score(self):
        for quality in ("partial", "insufficient"):
            with self.subTest(quality=quality):
                def transform(status, data):
                    data.update(quality=quality, overallScore=None)
                    return status, data
                self.run_timeout_report_case(transform)
                self.assert_checks_pass()

    @staticmethod
    def report_score_cases(accepted):
        if accepted:
            return [
                {"quality": "complete", "overallScore": score} for score in (0, 1, 80.5, 100)
            ] + [
                {"quality": quality, **fields}
                for quality in ("partial", "insufficient")
                for fields in ({}, {"overallScore": None})
            ]
        return [{"overallScore": 80}] + [
            {"quality": quality, "overallScore": None}
            for quality in (None, "", "unknown", "COMPLETE", True, 0, [], {})
        ] + [{"quality": "complete"}] + [
            {"quality": "complete", "overallScore": score}
            for score in (None, True, False, "", "80", [], {}, -1, 100.1,
                          float("nan"), float("inf"), -float("inf"))
        ] + [
            {"quality": quality, "overallScore": score}
            for quality in ("partial", "insufficient")
            for score in (0, 1, 80.0, False, True, "", "80", [], {},
                          float("nan"), float("inf"), -float("inf"))
        ]

    def run_full_chain_report_score_case(self, fields, expected):
        respond = self.server.respond
        harness.RESULTS.clear()
        start = len(self.server.requests)

        def changed_response(method, path, raw, headers):
            status, data, response_headers = respond(method, path, raw, headers)
            if method == "GET" and status == 200:
                if path.endswith(("/report", "/report/export")):
                    data.pop("quality", None)
                    data.pop("overallScore", None)
                    data.update(deepcopy(fields))
                elif path == "/api/v1/sessions":
                    for item in data["items"]:
                        item.pop("quality", None)
                        item.pop("overallScore", None)
                        item.update(deepcopy(fields))
                elif path == "/api/v1/me/progress" and fields.get("quality") != "complete":
                    _exclude_measurement(data, "quality_not_complete")
            return status, data, response_headers

        with patch.object(self.server, "respond", side_effect=changed_response):
            harness.run_full_chain(BASE, f"qa-report-score-{len(self.server.accounts)}")
        self.assertEqual([expected], [ok for name, ok, _ in harness.RESULTS if " / 综合分" in name])
        self.assertEqual(0, self.server.open_connections)
        self.assertEqual(2, sum(r["method"] == "DELETE" for r in self.server.requests[start:]))
        self.assert_normal_csrf()
        if expected:
            self.assert_checks_pass()

    def test_full_chain_report_score_accepts_valid_quality_and_numeric_boundaries(self):
        for fields in self.report_score_cases(True):
            with self.subTest(fields=fields):
                self.run_full_chain_report_score_case(fields, True)

    def test_full_chain_report_score_rejects_invalid_quality_and_scores(self):
        for fields in self.report_score_cases(False):
            with self.subTest(fields=fields):
                self.run_full_chain_report_score_case(fields, False)

    def run_timeout_report_score_case(self, fields, expected):
        def transform(status, data):
            data.pop("quality", None)
            data.pop("overallScore", None)
            data.update(deepcopy(fields))
            return status, data
        self.run_timeout_report_case(transform, expected=expected)

    def test_timeout_retry_report_score_accepts_valid_quality_and_numeric_boundaries(self):
        for fields in self.report_score_cases(True):
            with self.subTest(fields=fields):
                self.run_timeout_report_score_case(fields, True)
                self.assert_checks_pass()

    def test_timeout_retry_report_score_rejects_invalid_quality_and_scores(self):
        for fields in self.report_score_cases(False):
            with self.subTest(fields=fields):
                self.run_timeout_report_score_case(fields, False)

    def test_cli_timeout_retry_report_score_returns_failed_summary_after_cleanup(self):
        respond = self.server.respond
        self.server.mode = "timeout"

        def changed_response(method, path, raw, headers):
            status, data, response_headers = respond(method, path, raw, headers)
            if method == "GET" and path.endswith("/report") and status == 200:
                data["overallScore"] = True
            return status, data, response_headers

        with patch.object(self.server, "respond", side_effect=changed_response), patch.object(
            harness, "poll_until", side_effect=lambda predicate, **kwargs: predicate(),
        ), patch.object(harness, "run_misquote") as misquote, patch.object(
            harness, "summarize", wraps=harness.summarize,
        ) as summary, contextlib.redirect_stdout(io.StringIO()) as stdout, contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(1, harness.main([
                "--database-url", CLI_DATABASE, CONFIRM, "--skip-full-chain",
            ]))
        misquote.assert_called_once_with(BASE, CLI_DATABASE)
        summary.assert_called_once_with()
        self.assertEqual("", stderr.getvalue())
        self.assertIn("===== 汇总：8/9 项通过 =====", stdout.getvalue())
        failures = [(name, evidence) for name, ok, evidence in harness.RESULTS if not ok]
        self.assertEqual(1, len(failures))
        self.assertIn("重试后报告可读且绑定", failures[0][0])
        self.assertIn("  FAIL " + failures[0][0], stdout.getvalue())
        self.assert_no_cli_secrets(stdout.getvalue() + stderr.getvalue())
        self.assertEqual(0, self.server.open_connections)
        self.assertEqual(2, self.workers.return_value.start.call_count)
        self.assertEqual(2, self.workers.return_value.stop.call_count)
        self.assertEqual(2, self.engine.dispose.call_count)
        self.assert_normal_csrf()

    def run_timeout_report_transport_case(self, stage, *, cli=False):
        harness.RESULTS.clear()
        start = len(self.server.requests)
        event_start = len(self.server.events)
        engine_calls = self.make_engine.call_count
        query_calls = self.conn.execute.call_count
        disposals = self.engine.dispose.call_count
        database = CLI_DATABASE if cli else DATABASE
        error = ConnectionResetError(CLI_DATABASE + "?token=url-query-secret " + CLI_PASSWORD)
        connections, report_connections, workers = [], [], []

        def fail():
            self.server.events.append(("transport-error", stage))
            raise error

        failure = MagicMock(side_effect=fail)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close

            def request(method, path, body=None, headers=None):
                send(method, path, body=body, headers=headers)
                # 第一次报告仍返回真实替身的 409，只破坏重试后的最终报告传输。
                if method == "GET" and path.endswith("/report") and connection.response.status == 200:
                    report_connections.append(connection)
                    if stage == "request":
                        failure()
                    elif stage == "getresponse":
                        connection.getresponse = failure
                    else:
                        connection.response.read = failure

            def close_connection():
                close()
                if connection in report_connections:
                    self.server.events.append(("report-connection", "close"))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        def build_worker(selected_database, judge="healthy"):
            self.assertEqual(database, selected_database)
            worker = MagicMock()

            def start_worker():
                self.server.mode = judge.split(":")[0]
                self.server.events.append(("worker", judge, "start"))

            worker.start.side_effect = start_worker
            worker.stop.side_effect = lambda: self.server.events.append(("worker", judge, "stop"))
            workers.append(worker)
            return worker

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            factory = patches.enter_context(patch.object(harness, "WorkerProcess", side_effect=build_worker))
            patches.enter_context(patch.object(harness, "poll_until", side_effect=lambda predicate, **kwargs: predicate()))
            misquote = patches.enter_context(patch.object(harness, "run_misquote"))
            summary = patches.enter_context(patch.object(harness, "summarize"))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if cli:
                self.assertEqual(1, harness.main([
                    "--database-url", database, CONFIRM, "--skip-full-chain",
                ]))
                self.assertIn("原始异常已隐藏", stderr.getvalue())
            else:
                with self.assertRaises(ConnectionResetError) as caught:
                    harness.run_timeout(BASE, database)
                self.assertIs(error, caught.exception)
                self.assertEqual("", stderr.getvalue())
            output = stdout.getvalue() + stderr.getvalue()
            self.assert_no_cli_secrets(output)
            self.assertNotIn(str(error), output)
            misquote.assert_not_called()
            summary.assert_not_called()

        failure.assert_called_once_with()
        factory.assert_has_calls([call(database, judge="timeout:99"), call(database)])
        self.assertEqual(2, factory.call_count)
        self.assertEqual(2, len(workers))
        self.assertIsNot(workers[0], workers[1])
        for worker in workers:
            worker.start.assert_called_once_with()
            worker.stop.assert_called_once_with()
        self.assertEqual(1, len(report_connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(1, self.make_engine.call_count - engine_calls)
        self.assertEqual(1, self.conn.execute.call_count - query_calls)
        self.assertEqual(1, self.engine.dispose.call_count - disposals)
        self.assert_checks_pass()
        self.assert_normal_csrf()
        self.assertEqual([True], [ok for name, ok, _ in harness.RESULTS if name.endswith(" / 重试后 REPORT_READY")])
        for label in ("重试后报告可读且绑定原会话、快照与发布包，综合分符合质量口径且证据匹配原作答", "重试后仍只有一份报告与一个快照"):
            self.assertEqual([], [name for name, _, _ in harness.RESULTS if name.endswith(" / " + label)])

        requests = self.server.requests[start:]
        self.assertEqual(len(requests), len(connections))
        retry = next(i for i, r in enumerate(requests) if r["path"].endswith("/retry-score"))
        session_path = requests[retry]["path"].removesuffix("/retry-score")
        report_path = session_path + "/report"
        self.assertEqual([
            (retry + 1, "GET", session_path), (retry + 2, "GET", report_path),
        ], [(i, r["method"], r["path"]) for i, r in enumerate(requests) if i > retry])
        self.assertEqual(2, sum(r["path"] == report_path for r in requests))
        for action in ("submit", "retry-score"):
            self.assertEqual(1, sum(r["method"] == "POST" and r["path"] == session_path + "/" + action
                                    for r in requests))
        events = self.server.events[event_start:]
        self.assertLess(events.index(("db", "dispose")), events.index(("worker", "timeout:99", "stop")))
        self.assertLess(events.index(("worker", "timeout:99", "stop")), events.index(("worker", "healthy", "start")))
        self.assertEqual([
            ("http", "GET", session_path), ("check", "重试后 REPORT_READY"),
            ("http", "GET", report_path), ("transport-error", stage),
            ("report-connection", "close"), ("worker", "healthy", "stop"),
        ], events[-6:])

    def test_timeout_retry_report_transport_errors_propagate_after_cleanup(self):
        for stage in ("request", "getresponse", "read"):
            with self.subTest(stage=stage):
                self.run_timeout_report_transport_case(stage)

    def test_cli_timeout_retry_report_transport_errors_fail_without_leaking_secrets(self):
        for stage in ("request", "getresponse", "read"):
            with self.subTest(stage=stage):
                self.run_timeout_report_transport_case(stage, cli=True)

    def run_timeout_retry_counts_case(self, counts, *, cli=False):
        harness.RESULTS.clear()
        database = CLI_DATABASE if cli else DATABASE
        session_id = f"session-{len(self.server.sessions)}"
        session_path = f"/api/v1/sessions/{session_id}"
        request_start, event_start = len(self.server.requests), len(self.server.events)
        report_sql = "select count(*) from reports where session_id = :sid"
        snapshot_sql = "select count(*) from assessment_snapshots where session_id = :sid"
        count_label = "重试后仍只有一份报告与一个快照"
        evidence = f"reports={counts[0]} snapshots={counts[1]}"
        connections, workers, engines, db_connections, scalars = [], [], [], [], []

        for phase, queries in (("failed", [(report_sql, 0)]),
                               ("retry", list(zip((report_sql, snapshot_sql), counts)))):
            engine, conn = MagicMock(), MagicMock()
            context = engine.connect.return_value
            context.__enter__.return_value = conn
            context.__exit__.side_effect = lambda *args, phase=phase: self.server.events.append(("db", phase, "close"))
            engine.dispose.side_effect = lambda phase=phase: self.server.events.append(("db", phase, "dispose"))

            def query(statement, params, *, phase=phase, remaining=iter(queries)):
                sql, value = next(remaining)
                self.assertEqual(sql, str(statement))
                self.assertEqual({"sid": session_id}, params)
                self.server.events.append(("db", phase, "query", sql))
                scalar = MagicMock(return_value=value)
                scalars.append(scalar)
                return SimpleNamespace(scalar=scalar)

            conn.execute.side_effect = query
            engines.append(engine)
            db_connections.append(conn)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            connection.close = MagicMock(side_effect=connection.close)
            connections.append(connection)
            return connection

        def build_worker(selected_database, judge="healthy"):
            self.assertEqual(database, selected_database)
            worker = MagicMock()

            def start_worker():
                self.server.mode = judge.split(":")[0]
                self.server.events.append(("worker", judge, "start"))

            worker.start.side_effect = start_worker
            worker.stop.side_effect = lambda: self.server.events.append(("worker", judge, "stop"))
            workers.append(worker)
            return worker

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            factory = patches.enter_context(patch.object(harness, "WorkerProcess", side_effect=build_worker))
            database_factory = patches.enter_context(patch("career_sim.db.make_engine", side_effect=engines))
            polling = patches.enter_context(patch.object(
                harness, "poll_until", side_effect=lambda predicate, **kwargs: predicate(),
            ))
            misquote = patches.enter_context(patch.object(
                harness, "run_misquote", side_effect=lambda *args: self.server.events.append(("scenario", "misquote")),
            ))
            summary = patches.enter_context(patch.object(harness, "summarize", wraps=harness.summarize))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if cli:
                self.assertEqual(1, harness.main([
                    "--database-url", database, CONFIRM, "--skip-full-chain",
                ]))
                misquote.assert_called_once_with(BASE, database)
                summary.assert_called_once_with()
                self.assertIn("===== 汇总：8/9 项通过 =====", stdout.getvalue())
                self.assertIn(f"  FAIL 联合验收：模拟模型超时后状态可见且不误报成功 / {count_label} — {evidence}", stdout.getvalue())
            else:
                self.assertIsNone(harness.run_timeout(BASE, database))
                misquote.assert_not_called()
                summary.assert_not_called()
                self.assertNotIn("===== 汇总：", stdout.getvalue())
            self.assertEqual("", stderr.getvalue())
            self.assert_no_cli_secrets(stdout.getvalue() + stderr.getvalue())
            self.assertIn(f"  [FAIL] {count_label} — {evidence}", stdout.getvalue())

        self.assertEqual([60] * 6 + [240, 180], [c.kwargs["timeout"] for c in polling.call_args_list])
        self.assertEqual([call(database, judge="timeout:99"), call(database)], factory.call_args_list)
        self.assertEqual(2, len(workers))
        self.assertIsNot(workers[0], workers[1])
        for worker in workers:
            worker.start.assert_called_once_with()
            worker.stop.assert_called_once_with()
        requests = self.server.requests[request_start:]
        self.assertEqual(len(requests), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(0, self.server.open_connections)
        self.assertEqual([call(database)] * 2, database_factory.call_args_list)
        self.assertIsNot(engines[0], engines[1])
        self.assertIsNot(db_connections[0], db_connections[1])
        for engine, conn, query_count in zip(engines, db_connections, (1, 2)):
            engine.connect.assert_called_once_with()
            engine.connect.return_value.__enter__.assert_called_once_with()
            engine.connect.return_value.__exit__.assert_called_once_with(None, None, None)
            engine.dispose.assert_called_once_with()
            self.assertEqual(query_count, conn.execute.call_count)
        self.assertEqual(3, len(scalars))
        for scalar in scalars:
            scalar.assert_called_once_with()
        failed = [(name.rsplit(" / ", 1)[-1], detail) for name, ok, detail in harness.RESULTS if not ok]
        self.assertEqual([(count_label, evidence)], failed)
        for label in ("SCORE_FAILED 期间库中报告份数为 0（不用假分冒充）",
                      "授权重试评分 202 且回执绑定原会话并为 SUBMITTED",
                      "重试沿用原快照（不重新作答、不产生第二份快照）",
                      "重试后 REPORT_READY", "重试后报告可读且绑定原会话、快照与发布包，综合分符合质量口径且证据匹配原作答"):
            self.assertEqual([True], [ok for name, ok, _ in harness.RESULTS if name.endswith(" / " + label)])
        self.assertEqual([False], [ok for name, ok, _ in harness.RESULTS if name.endswith(" / " + count_label)])
        self.assert_normal_csrf()
        for action in ("submit", "retry-score"):
            self.assertEqual(1, sum(r["method"] == "POST" and r["path"] == session_path + "/" + action
                                    for r in requests))
        self.assertEqual(6, sum(r["method"] == "POST" and r["path"] == session_path + "/turns" for r in requests))
        retry = next(i for i, r in enumerate(requests) if r["path"] == session_path + "/retry-score")
        self.assertEqual([
            ("GET", session_path), ("GET", session_path + "/report"),
        ], [(r["method"], r["path"]) for r in requests[retry + 1:]])
        self.assertEqual(2, sum(r["path"] == session_path + "/report" for r in requests))
        events = self.server.events[event_start:]
        self.assertLess(events.index(("db", "failed", "close")), events.index(("db", "failed", "dispose")))
        self.assertLess(events.index(("db", "failed", "dispose")), events.index(("worker", "timeout:99", "stop")))
        self.assertLess(events.index(("worker", "timeout:99", "stop")), events.index(("worker", "healthy", "start")))
        tail = [
            ("http", "GET", session_path + "/report"),
            ("check", "重试后报告可读且绑定原会话、快照与发布包，综合分符合质量口径且证据匹配原作答"),
            ("db", "retry", "query", report_sql), ("db", "retry", "query", snapshot_sql),
            ("db", "retry", "close"), ("db", "retry", "dispose"),
            ("check", count_label), ("worker", "healthy", "stop"),
        ] + ([("scenario", "misquote")] if cli else [])
        self.assertEqual(tail, events[-len(tail):])

    def test_timeout_retry_counts_reject_missing_or_duplicate_report_or_snapshot(self):
        for counts in ((0, 1), (2, 1), (1, 0), (1, 2)):
            with self.subTest(reports=counts[0], snapshots=counts[1]):
                self.run_timeout_retry_counts_case(counts)

    def test_cli_timeout_retry_counts_return_failed_summary(self):
        for counts in ((0, 1), (2, 1), (1, 0), (1, 2)):
            with self.subTest(reports=counts[0], snapshots=counts[1]):
                self.run_timeout_retry_counts_case(counts, cli=True)

    def run_timeout_retry_count_query_error_case(self, *, cli=False):
        harness.RESULTS.clear()
        database = CLI_DATABASE if cli else DATABASE
        session_path = "/api/v1/sessions/session-0"
        report_sql = "select count(*) from reports where session_id = :sid"
        error = RuntimeError(CLI_DATABASE + "?token=url-query-secret " + CLI_PASSWORD)
        connections, workers = [], []
        retry_engine, retry_conn = MagicMock(), MagicMock()
        retry_context = retry_engine.connect.return_value
        retry_context.__enter__.return_value = retry_conn
        retry_context.__exit__.side_effect = lambda *args: self.server.events.append(("db", "retry", "close"))
        retry_engine.dispose.side_effect = lambda: self.server.events.append(("db", "retry", "dispose"))
        self.make_engine.side_effect = [self.engine, retry_engine]

        def fail_query(statement, params):
            self.assertEqual(report_sql, str(statement))
            self.assertEqual({"sid": "session-0"}, params)
            self.server.events.append(("db", "retry", "query-error"))
            raise error

        retry_conn.execute.side_effect = fail_query

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close
            is_final_report = False

            def request(method, path, body=None, headers=None):
                nonlocal is_final_report
                send(method, path, body=body, headers=headers)
                is_final_report = method == "GET" and path == session_path + "/report" and connection.response.status == 200

            def close_connection():
                close()
                if is_final_report:
                    self.server.events.append(("report-connection", "close"))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        def build_worker(selected_database, judge="healthy"):
            self.assertEqual(database, selected_database)
            worker = MagicMock()

            def start_worker():
                self.server.mode = judge.split(":")[0]
                self.server.events.append(("worker", judge, "start"))

            worker.start.side_effect = start_worker
            worker.stop.side_effect = lambda: self.server.events.append(("worker", judge, "stop"))
            workers.append(worker)
            return worker

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            factory = patches.enter_context(patch.object(harness, "WorkerProcess", side_effect=build_worker))
            polling = patches.enter_context(patch.object(
                harness, "poll_until", side_effect=lambda predicate, **kwargs: predicate(),
            ))
            misquote = patches.enter_context(patch.object(harness, "run_misquote"))
            summary = patches.enter_context(patch.object(harness, "summarize"))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if cli:
                self.assertEqual(1, harness.main([
                    "--database-url", database, CONFIRM, "--skip-full-chain",
                ]))
                self.assertIn("原始异常已隐藏", stderr.getvalue())
            else:
                with self.assertRaises(RuntimeError) as caught:
                    harness.run_timeout(BASE, database)
                self.assertIs(error, caught.exception)
                self.assertEqual("", stderr.getvalue())
            output = stdout.getvalue() + stderr.getvalue()
            self.assert_no_cli_secrets(output)
            self.assertNotIn(str(error), output)
            self.assertNotIn("===== 汇总：", output)
            misquote.assert_not_called()
            summary.assert_not_called()

        self.assertEqual([60] * 6 + [240, 180], [c.kwargs["timeout"] for c in polling.call_args_list])
        self.assertEqual([call(database, judge="timeout:99"), call(database)], factory.call_args_list)
        self.assertEqual(2, len(workers))
        self.assertIsNot(workers[0], workers[1])
        for worker in workers:
            worker.start.assert_called_once_with()
            worker.stop.assert_called_once_with()
        self.assertEqual(len(self.server.requests), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual([call(database)] * 2, self.make_engine.call_args_list)
        self.assertIsNot(self.engine, retry_engine)
        self.assertIsNot(self.conn, retry_conn)
        for engine, conn in ((self.engine, self.conn), (retry_engine, retry_conn)):
            engine.connect.assert_called_once_with()
            engine.connect.return_value.__enter__.assert_called_once_with()
            engine.dispose.assert_called_once_with()
            conn.execute.assert_called_once()
            statement, params = conn.execute.call_args.args
            self.assertEqual(report_sql, str(statement))
            self.assertEqual({"sid": "session-0"}, params)
        self.engine.connect.return_value.__exit__.assert_called_once_with(None, None, None)
        retry_context.__exit__.assert_called_once()
        exception_type, exception, traceback = retry_context.__exit__.call_args.args
        self.assertIs(RuntimeError, exception_type)
        self.assertIs(error, exception)
        self.assertIsNotNone(traceback)
        self.assert_checks_pass()
        self.assert_normal_csrf()
        for label in ("SCORE_FAILED 期间库中报告份数为 0（不用假分冒充）",
                      "授权重试评分 202 且回执绑定原会话并为 SUBMITTED",
                      "重试沿用原快照（不重新作答、不产生第二份快照）",
                      "重试后 REPORT_READY", "重试后报告可读且绑定原会话、快照与发布包，综合分符合质量口径且证据匹配原作答"):
            self.assertEqual([True], [ok for name, ok, _ in harness.RESULTS if name.endswith(" / " + label)])
        self.assertEqual([], [name for name, _, _ in harness.RESULTS if name.endswith(" / 重试后仍只有一份报告与一个快照")])
        requests = self.server.requests
        retry = next(i for i, r in enumerate(requests) if r["path"] == session_path + "/retry-score")
        self.assertEqual([
            ("GET", session_path), ("GET", session_path + "/report"),
        ], [(r["method"], r["path"]) for r in requests[retry + 1:]])
        self.assertEqual(2, sum(r["path"] == session_path + "/report" for r in requests))
        for action in ("submit", "retry-score"):
            self.assertEqual(1, sum(r["method"] == "POST" and r["path"] == session_path + "/" + action
                                    for r in requests))
        events = self.server.events
        self.assertLess(events.index(("db", "close")), events.index(("db", "dispose")))
        self.assertLess(events.index(("db", "dispose")), events.index(("worker", "timeout:99", "stop")))
        self.assertLess(events.index(("worker", "timeout:99", "stop")), events.index(("worker", "healthy", "start")))
        self.assertEqual([
            ("http", "GET", session_path + "/report"), ("report-connection", "close"),
            ("check", "重试后报告可读且绑定原会话、快照与发布包，综合分符合质量口径且证据匹配原作答"), ("db", "retry", "query-error"),
            ("db", "retry", "close"), ("db", "retry", "dispose"), ("worker", "healthy", "stop"),
        ], events[-7:])

    def test_timeout_retry_count_query_error_propagates_after_cleanup(self):
        self.run_timeout_retry_count_query_error_case()

    def test_cli_timeout_retry_count_query_error_fails_without_leaking_secrets(self):
        self.run_timeout_retry_count_query_error_case(cli=True)

    def run_timeout_retry_poll_transport_case(self, *, cli=False):
        harness.RESULTS.clear()
        database = CLI_DATABASE if cli else DATABASE
        session_path = "/api/v1/sessions/session-0"
        original_poll = harness.poll_until
        error = ConnectionResetError(CLI_DATABASE + "?token=url-query-secret " + CLI_PASSWORD)
        connections, poll_connections, workers = [], [], []
        retried = False
        clock = MagicMock(side_effect=[1000.0, 1000.0, 1180.0])
        sleep = MagicMock()

        def fail():
            self.server.events.append(("transport-error", "read"))
            raise error

        failure = MagicMock(side_effect=fail)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close

            def request(method, path, body=None, headers=None):
                nonlocal retried
                send(method, path, body=body, headers=headers)
                if method == "POST" and path == session_path + "/retry-score":
                    self.assertEqual(202, connection.response.status)
                    retried = True
                elif retried and method == "GET" and path == session_path:
                    self.assertEqual(200, connection.response.status)
                    # 只破坏重试终态 GET 的响应体，不影响重试前读取 revision 或首次 409 报告。
                    poll_connections.append(connection)
                    connection.response.read = failure

            def close_connection():
                close()
                if connection in poll_connections:
                    self.server.events.append(("poll-connection", "close"))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        def build_worker(selected_database, judge="healthy"):
            self.assertEqual(database, selected_database)
            worker = MagicMock()

            def start_worker():
                self.server.mode = judge.split(":")[0]
                self.server.events.append(("worker", judge, "start"))

            worker.start.side_effect = start_worker
            worker.stop.side_effect = lambda: self.server.events.append(("worker", judge, "stop"))
            workers.append(worker)
            return worker

        def poll(predicate, **kwargs):
            if kwargs["timeout"] != 180:
                return predicate()
            self.assertEqual({"timeout": 180, "interval": 1.5}, kwargs)
            # 保留真实轮询的异常路径；额外截止值仅在回归时防止无限等待。
            with patch.object(harness.time, "monotonic", clock), patch.object(harness.time, "sleep", sleep):
                return original_poll(predicate, **kwargs)

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            factory = patches.enter_context(patch.object(harness, "WorkerProcess", side_effect=build_worker))
            polling = patches.enter_context(patch.object(harness, "poll_until", side_effect=poll))
            misquote = patches.enter_context(patch.object(harness, "run_misquote"))
            summary = patches.enter_context(patch.object(harness, "summarize"))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if cli:
                self.assertEqual(1, harness.main([
                    "--database-url", database, CONFIRM, "--skip-full-chain",
                ]))
                self.assertIn("原始异常已隐藏", stderr.getvalue())
            else:
                with self.assertRaises(ConnectionResetError) as caught:
                    harness.run_timeout(BASE, database)
                self.assertIs(error, caught.exception)
                self.assertEqual("", stderr.getvalue())
            output = stdout.getvalue() + stderr.getvalue()
            self.assert_no_cli_secrets(output)
            self.assertNotIn(str(error), output)
            misquote.assert_not_called()
            summary.assert_not_called()

        failure.assert_called_once_with()
        self.assertEqual([call()] * 2, clock.call_args_list)
        sleep.assert_not_called()
        self.assertEqual([60] * 6 + [240, 180], [c.kwargs["timeout"] for c in polling.call_args_list])
        self.assertEqual([call(database, judge="timeout:99"), call(database)], factory.call_args_list)
        self.assertEqual(2, len(workers))
        self.assertIsNot(workers[0], workers[1])
        for worker in workers:
            worker.start.assert_called_once_with()
            worker.stop.assert_called_once_with()
        self.assertEqual(1, len(poll_connections))
        self.assertEqual(len(self.server.requests), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.make_engine.assert_called_once_with(database)
        self.assertEqual(1, self.conn.execute.call_count)
        self.engine.dispose.assert_called_once_with()
        self.assert_checks_pass()
        self.assert_normal_csrf()
        for label in ("授权重试评分 202 且回执绑定原会话并为 SUBMITTED", "重试沿用原快照（不重新作答、不产生第二份快照）"):
            self.assertEqual([True], [ok for name, ok, _ in harness.RESULTS if name.endswith(" / " + label)])
        for label in ("重试后 REPORT_READY", "重试后报告可读且绑定原会话、快照与发布包，综合分符合质量口径且证据匹配原作答", "重试后仍只有一份报告与一个快照"):
            self.assertEqual([], [name for name, _, _ in harness.RESULTS if name.endswith(" / " + label)])

        requests = self.server.requests
        retry = next(i for i, r in enumerate(requests) if r["path"] == session_path + "/retry-score")
        self.assertEqual([("GET", session_path)], [(r["method"], r["path"]) for r in requests[retry + 1:]])
        self.assertEqual(1, sum(r["path"] == session_path + "/report" for r in requests))
        for action in ("submit", "retry-score"):
            self.assertEqual(1, sum(r["method"] == "POST" and r["path"] == session_path + "/" + action
                                    for r in requests))
        events = self.server.events
        self.assertLess(events.index(("db", "dispose")), events.index(("worker", "timeout:99", "stop")))
        self.assertLess(events.index(("worker", "timeout:99", "stop")), events.index(("worker", "healthy", "start")))
        self.assertEqual([
            ("check", "重试沿用原快照（不重新作答、不产生第二份快照）"), ("http", "GET", session_path),
            ("transport-error", "read"), ("poll-connection", "close"), ("worker", "healthy", "stop"),
        ], events[-5:])

    def test_timeout_retry_poll_transport_error_propagates_after_cleanup(self):
        self.run_timeout_retry_poll_transport_case()

    def test_cli_timeout_retry_poll_transport_error_fails_without_leaking_secrets(self):
        self.run_timeout_retry_poll_transport_case(cli=True)

    def run_timeout_retry_poll_recovery_case(self, *, cli=False):
        harness.RESULTS.clear()
        database = CLI_DATABASE if cli else DATABASE
        session_path = "/api/v1/sessions/session-0"
        respond, original_poll = self.server.respond, harness.poll_until
        connections, workers, responses = [], [], []
        retried = False

        def recovering_session(method, path, raw, headers):
            nonlocal retried
            status, data, response_headers = respond(method, path, raw, headers)
            if method == "POST" and path == session_path + "/retry-score":
                self.assertEqual(202, status)
                retried = True
            elif retried and method == "GET" and path == session_path:
                self.assertEqual(200, status)
                self.assertEqual("REPORT_READY", data["state"])
                # 首次只改 HTTP 状态，保留就绪载荷，避免仅由非终态正文掩盖状态检查缺失。
                status = 503 if not responses else 200
                responses.append((status, deepcopy(data)))
                self.server.events.append(("poll-response", status))
            return status, data, response_headers

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close
            is_poll = False

            def request(method, path, body=None, headers=None):
                nonlocal is_poll
                is_poll = retried and method == "GET" and path == session_path
                send(method, path, body=body, headers=headers)

            def close_connection():
                close()
                if is_poll:
                    self.server.events.append(("poll-connection", "close"))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        def build_worker(selected_database, judge="healthy"):
            self.assertEqual(database, selected_database)
            worker = MagicMock()

            def start_worker():
                self.server.mode = judge.split(":")[0]
                self.server.events.append(("worker", judge, "start"))

            worker.start.side_effect = start_worker
            worker.stop.side_effect = lambda: self.server.events.append(("worker", judge, "stop"))
            workers.append(worker)
            return worker

        def poll(predicate, **kwargs):
            if kwargs["timeout"] != 180:
                return predicate()
            self.assertEqual({"timeout": 180, "interval": 1.5}, kwargs)
            clock = MagicMock(side_effect=[1000.0, 1000.0, 1001.5, 1180.0])
            sleep = MagicMock(side_effect=lambda seconds: self.server.events.append(("poll-sleep", seconds)))
            with patch.object(harness.time, "monotonic", clock), patch.object(harness.time, "sleep", sleep):
                result = original_poll(predicate, **kwargs)
            self.assertEqual([call()] * 3, clock.call_args_list)
            sleep.assert_called_once_with(1.5)
            self.assertEqual([503, 200], [status for status, _ in responses])
            self.assertEqual(responses[1][1], result)
            self.server.events.append(("poll", "recovered"))
            return result

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(self.server, "respond", side_effect=recovering_session))
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            factory = patches.enter_context(patch.object(harness, "WorkerProcess", side_effect=build_worker))
            polling = patches.enter_context(patch.object(harness, "poll_until", side_effect=poll))
            misquote = patches.enter_context(patch.object(
                harness, "run_misquote", side_effect=lambda *args: self.server.events.append(("scenario", "misquote")),
            ))
            summary = patches.enter_context(patch.object(harness, "summarize", wraps=harness.summarize))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if cli:
                self.assertEqual(0, harness.main([
                    "--database-url", database, CONFIRM, "--skip-full-chain",
                ]))
                misquote.assert_called_once_with(BASE, database)
                summary.assert_called_once_with()
                self.assertIn("===== 汇总：", stdout.getvalue())
            else:
                self.assertIsNone(harness.run_timeout(BASE, database))
                misquote.assert_not_called()
                summary.assert_not_called()
            self.assertEqual("", stderr.getvalue())
            self.assert_no_cli_secrets(stdout.getvalue() + stderr.getvalue())

        self.assertEqual([60] * 6 + [240, 180], [c.kwargs["timeout"] for c in polling.call_args_list])
        self.assertEqual([call(database, judge="timeout:99"), call(database)], factory.call_args_list)
        self.assertEqual(2, len(workers))
        self.assertIsNot(workers[0], workers[1])
        for worker in workers:
            worker.start.assert_called_once_with()
            worker.stop.assert_called_once_with()
        self.assertEqual(len(self.server.requests), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual([call(database)] * 2, self.make_engine.call_args_list)
        self.assertEqual(3, self.conn.execute.call_count)
        self.assertEqual(2, self.engine.dispose.call_count)
        self.assert_checks_pass()
        self.assert_normal_csrf()
        for label in ("重试后 REPORT_READY", "重试后报告可读且绑定原会话、快照与发布包，综合分符合质量口径且证据匹配原作答", "重试后仍只有一份报告与一个快照"):
            self.assertEqual([True], [ok for name, ok, _ in harness.RESULTS if name.endswith(" / " + label)])
        requests = self.server.requests
        retry = next(i for i, r in enumerate(requests) if r["path"] == session_path + "/retry-score")
        self.assertEqual([
            ("GET", session_path), ("GET", session_path), ("GET", session_path + "/report"),
        ], [(r["method"], r["path"]) for r in requests[retry + 1:]])
        self.assertEqual(2, sum(r["path"] == session_path + "/report" for r in requests))
        for action in ("submit", "retry-score"):
            self.assertEqual(1, sum(r["method"] == "POST" and r["path"] == session_path + "/" + action
                                    for r in requests))
        events = self.server.events
        start = events.index(("check", "重试沿用原快照（不重新作答、不产生第二份快照）"))
        self.assertEqual([
            ("http", "GET", session_path), ("poll-response", 503), ("poll-connection", "close"),
            ("poll-sleep", 1.5), ("http", "GET", session_path), ("poll-response", 200),
            ("poll-connection", "close"), ("poll", "recovered"), ("check", "重试后 REPORT_READY"),
            ("http", "GET", session_path + "/report"), ("check", "重试后报告可读且绑定原会话、快照与发布包，综合分符合质量口径且证据匹配原作答"),
        ], events[start + 1:start + 12])
        self.assertLess(events.index(("db", "dispose")), events.index(("worker", "timeout:99", "stop")))
        self.assertLess(events.index(("worker", "timeout:99", "stop")), events.index(("worker", "healthy", "start")))
        self.assertEqual([
            ("db", "close"), ("db", "dispose"), ("check", "重试后仍只有一份报告与一个快照"),
            ("worker", "healthy", "stop"),
        ] + ([("scenario", "misquote")] if cli else []), events[-(5 if cli else 4):])

    def test_timeout_retry_poll_recovery_waits_after_503_and_finishes(self):
        self.run_timeout_retry_poll_recovery_case()

    def test_cli_timeout_retry_poll_recovery_returns_successful_summary(self):
        self.run_timeout_retry_poll_recovery_case(cli=True)

    def run_timeout_retry_poll_deadline_case(self, *, cli=False):
        harness.RESULTS.clear()
        database = CLI_DATABASE if cli else DATABASE
        session_path = "/api/v1/sessions/session-0"
        respond, original_poll = self.server.respond, harness.poll_until
        connections, workers = [], []
        retried = False

        def delayed_session(method, path, raw, headers):
            nonlocal retried
            status, data, response_headers = respond(method, path, raw, headers)
            if method == "POST" and path == session_path + "/retry-score":
                retried = True
            elif retried and method == "GET" and path == session_path:
                self.assertEqual(200, status)
                data = {**data, "state": "SUBMITTED"}
                self.server.events.append(("poll-state", data["state"]))
            return status, data, response_headers

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            connection.close = MagicMock(side_effect=connection.close)
            connections.append(connection)
            return connection

        def build_worker(selected_database, judge="healthy"):
            self.assertEqual(database, selected_database)
            worker = MagicMock()

            def start_worker():
                self.server.mode = judge.split(":")[0]
                self.server.events.append(("worker", judge, "start"))

            worker.start.side_effect = start_worker
            worker.stop.side_effect = lambda: self.server.events.append(("worker", judge, "stop"))
            workers.append(worker)
            return worker

        def poll(predicate, **kwargs):
            if kwargs["timeout"] != 180:
                return predicate()
            self.assertEqual({"timeout": 180, "interval": 1.5}, kwargs)
            # 只让重试终态轮询运行真实截止逻辑；恰到 deadline 时不再发起第三次 GET。
            with patch.object(harness.time, "monotonic", side_effect=[1000.0, 1000.0, 1178.5, 1180.0]) as clock:
                with patch.object(harness.time, "sleep") as sleep:
                    result = original_poll(predicate, **kwargs)
            self.assertEqual([call()] * 4, clock.call_args_list)
            self.assertEqual([call(1.5)] * 2, sleep.call_args_list)
            self.assertIsNone(result)
            self.server.events.append(("poll", "expired"))
            return result

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(self.server, "respond", side_effect=delayed_session))
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            factory = patches.enter_context(patch.object(harness, "WorkerProcess", side_effect=build_worker))
            polling = patches.enter_context(patch.object(harness, "poll_until", side_effect=poll))
            misquote = patches.enter_context(patch.object(
                harness, "run_misquote", side_effect=lambda *args: self.server.events.append(("scenario", "misquote")),
            ))
            summary = patches.enter_context(patch.object(harness, "summarize", wraps=harness.summarize))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if cli:
                self.assertEqual(1, harness.main([
                    "--database-url", database, CONFIRM, "--skip-full-chain",
                ]))
                misquote.assert_called_once_with(BASE, database)
                summary.assert_called_once_with()
                self.assertIn("===== 汇总：", stdout.getvalue())
            else:
                self.assertIsNone(harness.run_timeout(BASE, database))
                misquote.assert_not_called()
                summary.assert_not_called()
            self.assertEqual("", stderr.getvalue())
            self.assert_no_cli_secrets(stdout.getvalue() + stderr.getvalue())

        self.assertEqual([60] * 6 + [240, 180], [c.kwargs["timeout"] for c in polling.call_args_list])
        self.assertEqual([call(database, judge="timeout:99"), call(database)], factory.call_args_list)
        self.assertEqual(2, len(workers))
        self.assertIsNot(workers[0], workers[1])
        for worker in workers:
            worker.start.assert_called_once_with()
            worker.stop.assert_called_once_with()
        self.assertEqual(len(self.server.requests), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(0, self.server.open_connections)
        self.assertEqual([call(database)] * 2, self.make_engine.call_args_list)
        self.assertEqual(3, self.conn.execute.call_count)
        self.assertEqual(2, self.engine.dispose.call_count)
        failed = [(name.rsplit(" / ", 1)[-1], evidence) for name, ok, evidence in harness.RESULTS if not ok]
        self.assertEqual([("重试后 REPORT_READY", "state=None")], failed)
        for label in ("重试后报告可读且绑定原会话、快照与发布包，综合分符合质量口径且证据匹配原作答", "重试后仍只有一份报告与一个快照"):
            self.assertEqual([True], [ok for name, ok, _ in harness.RESULTS if name.endswith(" / " + label)])
        self.assert_normal_csrf()
        requests = self.server.requests
        retry = next(i for i, r in enumerate(requests) if r["path"] == session_path + "/retry-score")
        self.assertEqual([
            ("GET", session_path), ("GET", session_path), ("GET", session_path + "/report"),
        ], [(r["method"], r["path"]) for r in requests[retry + 1:]])
        for action in ("submit", "retry-score"):
            self.assertEqual(1, sum(r["method"] == "POST" and r["path"] == session_path + "/" + action
                                    for r in requests))
        events = self.server.events
        self.assertEqual(2, events.count(("poll-state", "SUBMITTED")))
        expired = events.index(("poll", "expired"))
        self.assertEqual([
            ("check", "重试后 REPORT_READY"), ("http", "GET", session_path + "/report"),
            ("check", "重试后报告可读且绑定原会话、快照与发布包，综合分符合质量口径且证据匹配原作答"),
        ], events[expired + 1:expired + 4])
        self.assertEqual([
            ("db", "close"), ("db", "dispose"), ("check", "重试后仍只有一份报告与一个快照"),
            ("worker", "healthy", "stop"),
        ] + ([("scenario", "misquote")] if cli else []), events[-(5 if cli else 4):])

    def test_timeout_retry_poll_deadline_keeps_failure_after_report_success(self):
        self.run_timeout_retry_poll_deadline_case()

    def test_cli_timeout_retry_poll_deadline_returns_failed_summary(self):
        self.run_timeout_retry_poll_deadline_case(cli=True)

    def test_other_three_registration_entries_and_guardrail_negatives(self):
        for mode, run in (("timeout", lambda: harness.run_timeout(BASE, DATABASE)),
                          ("misquote", lambda: harness.run_misquote(BASE, DATABASE)),
                          ("guard", lambda: harness.run_guardrails(BASE))):
            with self.subTest(entry=mode):
                self.server.mode = mode
                harness.RESULTS.clear()
                start = len(self.server.requests)
                run()
                self.assert_checks_pass()
                requests = self.server.requests[start:]
                registration = next(r for r in requests if r["path"].endswith("register"))
                self.assertEqual({"handle", "password"}, set(registration["body"]))
                RegisterRequest.model_validate(registration["body"])
                consents = [r for r in requests if "/consents/" in r["path"]]
                self.assertEqual(2, len(consents))
                for request in consents:
                    self.assertEqual(request["expected_csrf"], request["headers"].get("X-CSRF-Token"))
                if mode == "guard":
                    cross = next(r for r in requests if r["headers"]["Origin"] == "http://evil.example")
                    self.assertEqual(cross["expected_csrf"], cross["headers"]["X-CSRF-Token"])
                    self.assertTrue(any(r["method"] == "POST" and "/turns" in r["path"] and "X-CSRF-Token" not in r["headers"] for r in requests))
        self.assertEqual(3, self.workers.return_value.start.call_count)
        self.assertEqual(3, self.workers.return_value.stop.call_count)

    def test_low_level_client_does_not_repair_security_negatives(self):
        client = harness.ApiClient(BASE)
        client.write("POST", "/api/v1/auth/register", {"handle": "qa-negative", "password": harness.QA_PASSWORD})
        csrf = client.csrf()
        self.assertEqual(403, client.write("DELETE", "/api/v1/me", {}, idempotency_key="missing")[0])
        self.assertNotIn("X-CSRF-Token", self.server.requests[-1]["headers"])
        self.assertEqual(403, client.write("DELETE", "/api/v1/me", {}, idempotency_key="cross", csrf_token=csrf, origin="http://evil.example")[0])
        self.assertEqual("http://evil.example", self.server.requests[-1]["headers"]["Origin"])
        self.assertEqual(csrf, self.server.requests[-1]["headers"]["X-CSRF-Token"])
        self.assertEqual(0, self.server.open_connections)

    def run_cleanup_session_transport_case(self, phase, stage):
        tester = harness.run_full_chain(BASE, f"qa-cleanup-{len(self.server.accounts)}", keep_account=True)
        session_path = f"/api/v1/sessions/{tester['sessionId']}"
        revision = self.server.sessions[tester["sessionId"]]["revision"]
        previous_csrf = tester["client"].cookies["csrf_token"]
        steps = [("GET", "/api/v1/auth/csrf"), ("GET", session_path),
                 ("DELETE", session_path), ("GET", session_path)]
        target = {"revision": 1, "delete": 2, "hidden": 3}[phase]
        error = ConnectionResetError(f"injected-cleanup-{phase}-{stage}")
        attempts, connections = [], []
        harness.RESULTS.clear()
        self.server.requests.clear()
        self.server.events.clear()

        def fail():
            self.server.events.append(("transport-error", phase, stage))
            raise error

        failure = MagicMock(side_effect=fail)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close

            def request(method, path, body=None, headers=None):
                attempts.append({"method": method, "path": path, "body": body, "headers": dict(headers or {})})
                self.server.events.append(("connection", "request", method, path))
                selected = len(attempts) - 1 == target
                if selected:
                    self.assertEqual(steps[target], (method, path))
                    # request 故障发生在替身服务处理前；其余故障发生在处理后。
                    if stage == "request":
                        failure()
                send(method, path, body=body, headers=headers)
                if selected:
                    if stage == "getresponse":
                        connection.getresponse = failure
                    elif stage == "read":
                        connection.response.read = failure

            def close_connection():
                close()
                self.server.events.append(("connection", "close"))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        with patch.object(harness.http.client, "HTTPConnection", side_effect=connect):
            with self.assertRaises(ConnectionResetError) as caught:
                harness.cleanup_tester(tester)
        self.assertIs(error, caught.exception)
        failure.assert_called_once_with()
        self.assertEqual(steps[:target + 1] + [("DELETE", "/api/v1/me"), ("GET", "/api/v1/me")],
                         [(r["method"], r["path"]) for r in attempts])
        self.assertEqual(len(attempts), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(0, self.server.open_connections)
        events = self.server.events
        failed = events.index(("transport-error", phase, stage))
        self.assertEqual([("connection", "close"), ("connection", "request", "DELETE", "/api/v1/me")],
                         events[failed + 1:failed + 3])
        expected_checks = [("删除会话 202", True)] if phase == "hidden" else []
        expected_checks += [("删除账号 202", True), ("删除账号后 401", True)]
        self.assertEqual(expected_checks, [(name.rsplit(" / ", 1)[-1], ok) for name, ok, _ in harness.RESULTS])
        self.assert_checks_pass()
        self.assert_normal_csrf()
        self.assertTrue(all(login["handle"] != tester["handle"] for login in self.server.logins.values()))
        account_delete = attempts[-2]
        csrf = tester["client"].cookies["csrf_token"]
        self.assertNotEqual(previous_csrf, csrf)
        self.assertEqual(csrf, account_delete["headers"]["X-CSRF-Token"])
        self.assertEqual({}, json.loads(account_delete["body"]))
        self.assertTrue(account_delete["headers"]["Idempotency-Key"])
        self.assertNotIn("If-Match", account_delete["headers"])
        if phase != "revision":
            session_delete = attempts[2]
            self.assertEqual(csrf, session_delete["headers"]["X-CSRF-Token"])
            self.assertEqual(str(revision), session_delete["headers"]["If-Match"])
            self.assertTrue(session_delete["headers"]["Idempotency-Key"])
            self.assertNotEqual(session_delete["headers"]["Idempotency-Key"],
                                account_delete["headers"]["Idempotency-Key"])
        # 账号失效不冒充会话已删除，尤其 request 阶段可能尚未执行 DELETE。
        deleted = phase == "hidden" or (phase == "delete" and stage != "request")
        self.assertEqual(deleted, self.server.sessions[tester["sessionId"]].get("deleted", False))
        self.make_engine.assert_not_called()
        self.workers.assert_not_called()

    def test_cleanup_revision_transport_errors_still_delete_account(self):
        for stage in ("request", "getresponse", "read"):
            with self.subTest(stage=stage):
                self.run_cleanup_session_transport_case("revision", stage)

    def test_cleanup_session_delete_transport_errors_still_delete_account(self):
        for stage in ("request", "getresponse", "read"):
            with self.subTest(stage=stage):
                self.run_cleanup_session_transport_case("delete", stage)

    def test_cleanup_hidden_check_transport_errors_still_delete_account(self):
        for stage in ("request", "getresponse", "read"):
            with self.subTest(stage=stage):
                self.run_cleanup_session_transport_case("hidden", stage)

    def test_isolation_cleanup_uses_each_current_session(self):
        a = harness.run_full_chain(BASE, "qa-a-offline", keep_account=True)
        b = harness.run_full_chain(BASE, "qa-b-offline", keep_account=True)
        self.assertFalse(any(r["method"] == "DELETE" for r in self.server.requests))
        harness.run_isolation(BASE, a, b)
        self.assert_checks_pass()
        self.assert_normal_csrf()
        self.assertEqual(2, sum(r["method"] == "DELETE" for r in self.server.requests))

    def run_isolation_cleanup_transport_case(self, phase, stage, owners=(0,), *, cli=False):
        self.workers.reset_mock()
        testers = [
            harness.run_full_chain(BASE, f"qa-cleanup-{label}-{len(self.server.accounts)}", keep_account=True)
            for label in ("a", "b")
        ]
        tokens = [tester["client"].cookies["career_sim_session"] for tester in testers]
        previous_csrf = [tester["client"].cookies["csrf_token"] for tester in testers]
        steps = [("GET", "/api/v1/auth/csrf"), ("DELETE", "/api/v1/me"), ("GET", "/api/v1/me")]
        target = {"csrf": 0, "delete": 1, "after": 2}[phase]
        errors = {owner: ConnectionResetError(f"cleanup-{owner}-{phase}-{stage} {CLI_DATABASE} {CLI_PASSWORD}")
                  for owner in owners}
        attempts, connections, started = [], [], set()
        harness.RESULTS.clear()
        self.server.requests.clear()
        self.server.events.clear()

        def fail(owner):
            self.server.events.append(("transport-error", owner, phase, stage))
            raise errors[owner]

        failure = MagicMock(side_effect=fail)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close

            def request(method, path, body=None, headers=None):
                headers = dict(headers or {})
                token = SimpleCookie(headers.get("Cookie", "")).get("career_sim_session")
                owner = tokens.index(token.value) if token and token.value in tokens else None
                if owner is not None and path == "/api/v1/auth/csrf":
                    started.add(owner)
                cleanup = owner in started
                selected = cleanup and owner in errors and (method, path) == steps[target]
                if cleanup:
                    attempts.append({"owner": owner, "method": method, "path": path,
                                     "body": body, "headers": headers})
                    self.server.events.append(("cleanup", "request", owner, method, path))
                # request 故障在服务处理前，其余故障在处理后，不能混同删除是否执行。
                if selected and stage == "request":
                    failure(owner)
                send(method, path, body=body, headers=headers)
                if selected:
                    if stage == "getresponse":
                        connection.getresponse = lambda: failure(owner)
                    elif stage == "read":
                        connection.response.read = lambda: failure(owner)

            def close_connection():
                close()
                self.server.events.append(("connection", "close"))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if cli:
                patches.enter_context(patch.object(self.workers.return_value, "stop", side_effect=lambda: (
                    self.server.events.append(("worker", "healthy", "stop"))
                )))
                full_chain = patches.enter_context(patch.object(harness, "run_full_chain", side_effect=testers))
                later = [patches.enter_context(patch.object(harness, name)) for name in (
                    "run_single_report", "run_guardrails", "run_timeout", "run_misquote", "summarize",
                )]
                self.assertEqual(1, harness.main(["--database-url", CLI_DATABASE, CONFIRM]))
                self.assertEqual(2, full_chain.call_count)
                for invocation in full_chain.call_args_list:
                    self.assertEqual(BASE, invocation.args[0])
                    self.assertEqual({"keep_account": True}, invocation.kwargs)
                for operation in later:
                    operation.assert_not_called()
                self.workers.assert_called_once_with(CLI_DATABASE, judge="healthy")
                self.workers.return_value.start.assert_called_once_with()
                self.workers.return_value.stop.assert_called_once_with()
                self.assertEqual(("worker", "healthy", "stop"), self.server.events[-1])
                self.assertIn("原始异常已隐藏", stderr.getvalue())
            else:
                with self.assertRaises(ConnectionResetError) as caught:
                    harness.run_isolation(BASE, *testers)
                self.assertIs(errors[min(owners)], caught.exception)
                self.workers.assert_not_called()
                self.assertEqual("", stderr.getvalue())
            output = stdout.getvalue() + stderr.getvalue()
            self.assert_no_cli_secrets(output)
            for error in errors.values():
                self.assertNotIn(str(error), output)
            self.assertNotIn("Traceback", output)

        self.assertEqual([call(owner) for owner in sorted(owners)], failure.call_args_list)
        expected_attempts = []
        expected_checks = []
        for owner, tester in enumerate(testers):
            label = "AB"[owner]
            expected_steps = steps[:target + 1] if owner in errors else steps
            expected_attempts.extend((owner, method, path) for method, path in expected_steps)
            expected_checks.append((f"测试者 {label} 账号清理异常", False) if owner in errors
                                   else (f"测试者 {label} 删除账号后 401", True))
            # 替身只模拟登录失效，不证明物理删除账号或会话。
            deleted = owner not in errors or phase == "after" or (phase == "delete" and stage != "request")
            active = any(login["handle"] == tester["handle"] for login in self.server.logins.values())
            self.assertEqual(not deleted, active)
            self.assertFalse(self.server.sessions[tester["sessionId"]].get("deleted", False))
            if owner not in errors or phase != "csrf":
                self.assertNotEqual(previous_csrf[owner], tester["client"].cookies["csrf_token"])
            for attempt in (item for item in attempts if item["owner"] == owner and item["method"] == "DELETE"):
                self.assertEqual({}, json.loads(attempt["body"]))
                self.assertEqual(tester["client"].cookies["csrf_token"], attempt["headers"]["X-CSRF-Token"])
                self.assertEqual(BASE, attempt["headers"]["Origin"])
                self.assertTrue(attempt["headers"]["Idempotency-Key"])
                self.assertNotIn("If-Match", attempt["headers"])
        self.assertEqual(expected_attempts, [(item["owner"], item["method"], item["path"]) for item in attempts])
        cleanup_checks = [(name.rsplit(" / ", 1)[-1], ok) for name, ok, _ in harness.RESULTS if "测试者 " in name]
        self.assertEqual(expected_checks, cleanup_checks)
        self.assertEqual(len(owners), sum(not ok for _, ok, _ in harness.RESULTS))
        keys = [item["headers"]["Idempotency-Key"] for item in attempts if item["method"] == "DELETE"]
        self.assertEqual(len(keys), len(set(keys)))
        if any(item["method"] == "DELETE" for item in self.server.requests):
            self.assert_normal_csrf()
        else:
            self.assertTrue(all(item["method"] == "GET" for item in self.server.requests))
        self.assertEqual(len(self.server.requests) + (len(owners) if stage == "request" else 0), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(0, self.server.open_connections)
        for owner in owners:
            events = self.server.events
            failed = events.index(("transport-error", owner, phase, stage))
            self.assertEqual(("connection", "close"), events[failed + 1])
            if owner == 0:
                self.assertLess(failed + 1, events.index(("cleanup", "request", 1, *steps[0])))
        self.make_engine.assert_not_called()

    def test_isolation_cleanup_csrf_transport_errors_still_attempt_other_account(self):
        for owner in (0, 1):
            for stage in ("request", "getresponse", "read"):
                with self.subTest(owner=owner, stage=stage):
                    self.run_isolation_cleanup_transport_case("csrf", stage, (owner,))

    def test_isolation_cleanup_delete_transport_errors_still_attempt_other_account(self):
        for owner in (0, 1):
            for stage in ("request", "getresponse", "read"):
                with self.subTest(owner=owner, stage=stage):
                    self.run_isolation_cleanup_transport_case("delete", stage, (owner,))

    def test_isolation_cleanup_confirmation_transport_errors_still_attempt_other_account(self):
        for owner in (0, 1):
            for stage in ("request", "getresponse", "read"):
                with self.subTest(owner=owner, stage=stage):
                    self.run_isolation_cleanup_transport_case("after", stage, (owner,))

    def test_isolation_cleanup_two_failures_preserve_first_exception(self):
        for phase in ("csrf", "delete", "after"):
            for stage in ("request", "getresponse", "read"):
                with self.subTest(phase=phase, stage=stage):
                    self.run_isolation_cleanup_transport_case(phase, stage, (0, 1))

    def test_cli_isolation_cleanup_transport_errors_fail_without_leaking_secrets(self):
        for owner in (0, 1):
            for phase in ("csrf", "delete", "after"):
                for stage in ("request", "getresponse", "read"):
                    with self.subTest(owner=owner, phase=phase, stage=stage):
                        self.run_isolation_cleanup_transport_case(phase, stage, (owner,), cli=True)

    def run_isolation_observation_transport_case(self, target, stage, cleanup_owners=(), *, cli=False):
        self.workers.reset_mock()
        testers = [
            harness.run_full_chain(BASE, f"qa-observe-{label}-{len(self.server.accounts)}", keep_account=True)
            for label in ("a", "b")
        ]
        tokens = [tester["client"].cookies["career_sim_session"] for tester in testers]
        previous_csrf = [tester["client"].cookies["csrf_token"] for tester in testers]
        a, b = [tester["sessionId"] for tester in testers]
        observations = [
            (0, f"/api/v1/sessions/{b}"),
            (0, f"/api/v1/sessions/{b}/report"),
            (0, f"/api/v1/sessions/{b}/report/export"),
            (1, f"/api/v1/sessions/{a}/report"),
            (1, f"/api/v1/sessions/{a}/report/export"),
            (0, f"/api/v1/sessions/{a}/report"),
            (1, f"/api/v1/sessions/{b}/report"),
            (0, "/api/v1/me"), (1, "/api/v1/me"),
            (0, f"/api/v1/sessions/{a}/report/export"),
            (1, f"/api/v1/sessions/{b}/report/export"),
        ]
        errors = {"observation": ConnectionResetError(f"observe-{target}-{stage} {CLI_DATABASE} {CLI_PASSWORD}")}
        errors.update({f"cleanup-{owner}": ConnectionResetError(f"cleanup-{owner} {CLI_DATABASE} {CLI_PASSWORD}")
                       for owner in cleanup_owners})
        attempts, connections = [], []
        harness.RESULTS.clear()
        self.server.requests.clear()
        self.server.events.clear()

        def fail(label):
            self.server.events.append(("transport-error", label))
            raise errors[label]

        failure = MagicMock(side_effect=fail)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close

            def request(method, path, body=None, headers=None):
                headers = dict(headers or {})
                token = SimpleCookie(headers.get("Cookie", ""))["career_sim_session"].value
                owner = tokens.index(token)
                index = len(attempts)
                label = "observation" if index == target else f"cleanup-{owner}"
                selected = index == target or (method == "DELETE" and owner in cleanup_owners)
                failure_stage = stage if index == target else "getresponse"
                attempts.append({"owner": owner, "method": method, "path": path,
                                 "body": body, "headers": headers})
                self.server.events.append(("attempt", owner, method, path))
                if index == target:
                    self.assertEqual((owner, path), observations[target])
                    self.assertEqual("GET", method)
                # 观察故障区分处理前/后；伴随的清理故障固定在 DELETE 已处理后。
                if selected and failure_stage == "request":
                    failure(label)
                send(method, path, body=body, headers=headers)
                if selected:
                    if failure_stage == "getresponse":
                        connection.getresponse = lambda: failure(label)
                    elif failure_stage == "read":
                        connection.response.read = lambda: failure(label)

            def close_connection():
                close()
                self.server.events.append(("connection", "close"))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if cli:
                patches.enter_context(patch.object(self.workers.return_value, "stop", side_effect=lambda: (
                    self.server.events.append(("worker", "healthy", "stop"))
                )))
                full_chain = patches.enter_context(patch.object(harness, "run_full_chain", side_effect=testers))
                later = [patches.enter_context(patch.object(harness, name)) for name in (
                    "run_single_report", "run_guardrails", "run_timeout", "run_misquote", "summarize",
                )]
                self.assertEqual(1, harness.main(["--database-url", CLI_DATABASE, CONFIRM]))
                self.assertEqual(2, full_chain.call_count)
                for invocation in full_chain.call_args_list:
                    self.assertEqual(BASE, invocation.args[0])
                    self.assertEqual({"keep_account": True}, invocation.kwargs)
                for operation in later:
                    operation.assert_not_called()
                self.workers.assert_called_once_with(CLI_DATABASE, judge="healthy")
                self.workers.return_value.start.assert_called_once_with()
                self.workers.return_value.stop.assert_called_once_with()
                self.assertEqual(("worker", "healthy", "stop"), self.server.events[-1])
                self.assertIn("原始异常已隐藏", stderr.getvalue())
            else:
                with self.assertRaises(ConnectionResetError) as caught:
                    harness.run_isolation(BASE, *testers)
                self.assertIs(errors["observation"], caught.exception)
                self.workers.assert_not_called()
                self.assertEqual("", stderr.getvalue())
            output = stdout.getvalue() + stderr.getvalue()
            self.assert_no_cli_secrets(output)
            self.assertNotIn("Traceback", output)
            for error in errors.values():
                self.assertNotIn(str(error), output)

        steps = [("GET", "/api/v1/auth/csrf"), ("DELETE", "/api/v1/me"), ("GET", "/api/v1/me")]
        expected_attempts = [(owner, "GET", path) for owner, path in observations[:target + 1]]
        for owner, tester in enumerate(testers):
            expected_attempts.extend((owner, method, path) for method, path in (
                steps[:2] if owner in cleanup_owners else steps
            ))
            self.assertNotEqual(previous_csrf[owner], tester["client"].cookies["csrf_token"])
            self.assertFalse(any(login["handle"] == tester["handle"] for login in self.server.logins.values()))
            self.assertFalse(self.server.sessions[tester["sessionId"]].get("deleted", False))
        self.assertEqual(expected_attempts, [(r["owner"], r["method"], r["path"]) for r in attempts])
        self.assertEqual([call("observation"), *[call(f"cleanup-{owner}") for owner in sorted(cleanup_owners)]],
                         failure.call_args_list)
        completed_checks = [
            (1, "A 访问 B 的会话 → 404（不暴露对象存在）"),
            (2, "A 访问 B 的报告 → 404"), (3, "A 访问 B 的导出 → 404"),
            (4, "B 访问 A 的报告 → 404"), (5, "B 访问 A 的导出 → 404"),
            (7, "两人证据各自锚定在自己的作答（引文不串台）"),
            (9, "报告不出现对方账号名"),
            (10, "A 本人导出与报告绑定、脱敏且不含对方账号名"),
            (11, "B 本人导出与报告绑定、脱敏且不含对方账号名"),
        ]
        expected_checks = [(name, True) for count, name in completed_checks if count <= target]
        expected_checks.append(("双测试者隔离观察异常", False))
        expected_checks.extend((f"测试者 {'AB'[owner]} 账号清理异常", False) if owner in cleanup_owners
                               else (f"测试者 {'AB'[owner]} 删除账号后 401", True) for owner in (0, 1))
        self.assertEqual(expected_checks, [(name.rsplit(" / ", 1)[-1], ok) for name, ok, _ in harness.RESULTS])
        for _, ok, evidence in harness.RESULTS:
            if not ok:
                self.assertEqual("原始异常已隐藏", evidence)
        deletes = [r for r in attempts if r["method"] == "DELETE"]
        self.assertEqual(2, len(deletes))
        self.assertEqual(2, len({r["headers"]["Idempotency-Key"] for r in deletes}))
        for item in deletes:
            self.assertEqual({}, json.loads(item["body"]))
            self.assertEqual(testers[item["owner"]]["client"].cookies["csrf_token"], item["headers"]["X-CSRF-Token"])
            self.assertEqual(BASE, item["headers"]["Origin"])
            self.assertTrue(item["headers"]["Idempotency-Key"])
            self.assertNotIn("If-Match", item["headers"])
        self.assert_normal_csrf()
        self.assertEqual(len(attempts), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(0, self.server.open_connections)
        events = self.server.events
        failed = events.index(("transport-error", "observation"))
        self.assertEqual(("connection", "close"), events[failed + 1])
        self.assertLess(failed + 1, events.index(("attempt", 0, *steps[0])))
        for owner in cleanup_owners:
            failed = events.index(("transport-error", f"cleanup-{owner}"))
            self.assertEqual(("connection", "close"), events[failed + 1])
            if owner == 0:
                self.assertLess(failed + 1, events.index(("attempt", 1, *steps[0])))
        self.make_engine.assert_not_called()

    def test_isolation_observation_transport_errors_still_cleanup_both_accounts(self):
        for target in range(11):
            for stage in ("request", "getresponse", "read"):
                with self.subTest(target=target, stage=stage):
                    self.run_isolation_observation_transport_case(target, stage)

    def test_isolation_observation_error_survives_cleanup_transport_errors(self):
        for target in (0, 10):
            for stage in ("request", "getresponse", "read"):
                for owners in ((0,), (1,), (0, 1)):
                    with self.subTest(target=target, stage=stage, owners=owners):
                        self.run_isolation_observation_transport_case(target, stage, owners)

    def test_cli_isolation_observation_errors_fail_only_after_cleanup(self):
        for target in (0, 10):
            for stage in ("request", "getresponse", "read"):
                for owners in ((), (0, 1)):
                    with self.subTest(target=target, stage=stage, owners=owners):
                        self.run_isolation_observation_transport_case(target, stage, owners, cli=True)

    def run_isolation_response_case(self, owner, suffix, transform, *, cross=False):
        testers = (
            harness.run_full_chain(BASE, "qa-a-isolation", keep_account=True),
            harness.run_full_chain(BASE, "qa-b-isolation", keep_account=True),
        )
        tester, other = testers[owner], testers[1 - owner]
        target = other if cross else tester
        path = "/api/v1/me" if suffix == "/me" else f"/api/v1/sessions/{target['sessionId']}{suffix}"
        cookie = "; ".join(f"{key}={value}" for key, value in tester["client"].cookies.items())
        respond = self.server.respond

        def changed_response(method, request_path, raw, headers):
            result = respond(method, request_path, raw, headers)
            if method == "GET" and request_path == path and headers.get("Cookie") == cookie:
                return transform(result, tester, other)
            return result

        harness.RESULTS.clear()
        self.server.requests.clear()
        with patch.object(self.server, "respond", side_effect=changed_response):
            harness.run_isolation(BASE, *testers)
        self.assertEqual(0, self.server.open_connections)
        deletes = [r for r in self.server.requests if r["method"] == "DELETE"]
        self.assertEqual(2, len(deletes))
        return testers, [name for name, ok, _ in harness.RESULTS if not ok]

    def test_isolation_observes_both_owned_and_both_cross_exports(self):
        testers, failures = self.run_isolation_response_case(0, "/report/export", lambda result, *_: result)
        self.assertEqual([], failures)
        for owner, tester in enumerate(testers):
            token = tester["client"].cookies["career_sim_session"]
            for target in testers:
                with self.subTest(owner=owner, own=target is tester):
                    path = f"/api/v1/sessions/{target['sessionId']}/report/export"
                    requests = [r for r in self.server.requests if r["method"] == "GET"
                                and r["path"] == path
                                and SimpleCookie(r["headers"]["Cookie"])["career_sim_session"].value == token]
                    self.assertEqual(1, len(requests))

    def test_isolation_rejects_successful_cross_exports_in_either_direction(self):
        for owner in (0, 1):
            with self.subTest(owner=owner):
                _, failures = self.run_isolation_response_case(
                    owner, "/report/export", lambda *_: (200, {}, []), cross=True,
                )
                self.assertTrue(any("导出" in name for name in failures), failures)

    def test_isolation_rejects_foreign_identity_inside_each_export(self):
        for owner in (0, 1):
            for location in ("summary", "evidence"):
                with self.subTest(owner=owner, location=location):
                    def leak_identity(result, tester, other):
                        status, data, headers = result
                        if location == "summary":
                            data["summary"] = {"feedback": [other["handle"]]}
                        else:
                            data["criteria"][0]["evidence"][0]["quote"] = other["handle"]
                        return status, data, headers

                    _, failures = self.run_isolation_response_case(owner, "/report/export", leak_identity)
                    self.assertTrue(any("导出" in name for name in failures), failures)

    def test_isolation_rejects_failed_and_non_object_owned_exports(self):
        keep_body = object()
        cases = [(status, keep_body) for status in (401, 404, 500)] + [
            (200, None), (200, []), (200, {}), (200, "upstream failure"), (200, {"code": "NOT_FOUND"}),
        ]
        for owner in (0, 1):
            for index, (status, body) in enumerate(cases):
                with self.subTest(owner=owner, case=index):
                    def replace_export(result, *_):
                        return status, result[1] if body is keep_body else body, result[2]

                    _, failures = self.run_isolation_response_case(owner, "/report/export", replace_export)
                    self.assertTrue(any("导出" in name for name in failures), failures)

    def test_isolation_rejects_unbound_or_unmarked_owned_exports(self):
        cases = (
            ("sessionId", None), ("sessionId", "another-session"),
            ("reportId", None), ("reportId", "another-report"),
            ("export", None), ("export", []), ("export", {}),
            ("export", {"deidentified": False}), ("export", {"deidentified": "true"}),
        )
        for owner in (0, 1):
            for field, value in cases:
                with self.subTest(owner=owner, field=field, value=value):
                    def change_identity(result, *_):
                        status, data, headers = result
                        if value is None:
                            data.pop(field)
                        else:
                            data[field] = value
                        return status, data, headers

                    _, failures = self.run_isolation_response_case(owner, "/report/export", change_identity)
                    self.assertTrue(any("导出" in name for name in failures), failures)

    def test_isolation_rejects_unsuccessful_owner_report_and_identity_reads(self):
        for owner in (0, 1):
            for suffix in ("/report", "/me"):
                with self.subTest(owner=owner, resource=suffix):
                    _, failures = self.run_isolation_response_case(
                        owner, suffix, lambda result, *_: (500, result[1], result[2]),
                    )
                    self.assertTrue(failures)

    def test_single_report_checks_counts_before_cleanup(self):
        for row, valid in (((1, 1), True), ((2, 1), False), ((1, 2), False), ((0, 0), False), (None, False)):
            with self.subTest(row=row):
                harness.RESULTS.clear()
                self.server.events.clear()
                self.row = row
                tester = harness.run_single_report(BASE, DATABASE)
                results = [ok for name, ok, _ in harness.RESULTS if "UNIQUE(snapshot_id)" in name]
                self.assertEqual([valid], results)
                events = self.server.events
                queries = [i for i, event in enumerate(events) if event[:2] == ("db", "query")]
                first_delete = next(i for i, event in enumerate(events) if event[:2] == ("http", "DELETE"))
                self.assertEqual(2, len(queries))
                self.assertLess(max(queries), first_delete)
                check_index = next(i for i, event in enumerate(events) if event[0] == "check" and "UNIQUE(snapshot_id)" in event[1])
                self.assertLess(max(queries), check_index)
                self.assertLess(check_index, first_delete)
                self.assertLess(events.index(("db", "close")), first_delete)
                self.assertLess(events.index(("db", "dispose")), first_delete)
                self.assertTrue(self.server.sessions[tester["sessionId"]]["deleted"])
                self.assert_normal_csrf()
                self.assertEqual(0, self.server.open_connections)
        self.assertEqual(5, self.engine.dispose.call_count)

    def test_single_report_failures_still_cleanup_and_release(self):
        for stage in ("create", "connect", "enter", "query", "assertion", "dispose"):
            with self.subTest(stage=stage), contextlib.ExitStack() as patches:
                self.server.events.clear()
                # 每个故障独立建替身，避免 Mock.side_effect 属性恢复造成跨子场景污染。
                engine = MagicMock()
                conn = MagicMock()
                engine.connect.return_value.__enter__.return_value = conn
                conn.execute.side_effect = self.query
                factory = patches.enter_context(patch("career_sim.db.make_engine", return_value=engine))
                error = RuntimeError(f"injected-{stage}")
                if stage == "create":
                    factory.side_effect = error
                elif stage == "connect":
                    engine.connect.side_effect = error
                elif stage == "enter":
                    engine.connect.return_value.__enter__.side_effect = error
                elif stage == "query":
                    conn.execute.side_effect = error
                elif stage == "dispose":
                    engine.dispose.side_effect = error
                else:
                    original = harness.check

                    def fail_uniqueness(name, ok, evidence=""):
                        if "UNIQUE(snapshot_id)" in name:
                            raise error
                        return original(name, ok, evidence)

                    patches.enter_context(patch.object(harness, "check", fail_uniqueness))
                with self.assertRaisesRegex(RuntimeError, f"injected-{stage}"):
                    harness.run_single_report(BASE, DATABASE)
                deletes = [event for event in self.server.events if event[:2] == ("http", "DELETE")]
                self.assertEqual(2, len(deletes))
                self.assertEqual(0 if stage == "create" else 1, engine.dispose.call_count)
                if stage in {"query", "assertion", "dispose"}:
                    engine.connect.return_value.__exit__.assert_called_once()
                else:
                    engine.connect.return_value.__exit__.assert_not_called()
                self.assert_normal_csrf()
                self.assertEqual(0, self.server.open_connections)

    def test_misquote_audit_requires_same_d43_record_and_exact_reason(self):
        cases = [
            ([{"code": "D4.3", "rejection": {"reason": "quote_not_in_segment"}}], True),
            ([{"code": "D4.3", "rejection": {"reason": "quote_not_unique"}}], False),
            ([{"code": "D4.3", "rejection": {"reason": "invalid_reason"}}], False),
            ([{"code": "D4.3", "rejection": {"reason": "quote_not_unique"}},
              {"code": "D1.1", "rejection": {"reason": "quote_not_in_segment"}}], False),
            ([{"code": "D1.1", "rejection": {"reason": "quote_not_in_segment"}}], False),
            ([], False),
        ]
        self.server.mode = "misquote"
        for rejected, valid in cases:
            with self.subTest(rejected=rejected):
                harness.RESULTS.clear()
                self.rejected = rejected
                harness.run_misquote(BASE, DATABASE)
                self.assertEqual([valid], [ok for name, ok, _ in harness.RESULTS if "拒收记录留档可审计" in name])
                self.assertEqual([], [name for name, ok, _ in harness.RESULTS if not ok and "拒收记录留档可审计" not in name])
        self.assertNotIn(BAD_QUOTE, "".join(harness.ANSWERS))
        self.assertEqual(6, self.engine.dispose.call_count)

    def assert_no_cli_secrets(self, output):
        for secret in (CLI_PASSWORD, quote(CLI_PASSWORD, safe=""), "url-query-secret"):
            self.assertNotIn(secret, output)
        self.assertNotIn("Traceback", output)

    def assert_cli_rejected(self, arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as guards:
            mkdir = guards.enter_context(patch.object(harness.Path, "mkdir"))
            files = guards.enter_context(patch("builtins.open", mock_open()))
            processes = guards.enter_context(patch.object(harness.subprocess, "Popen"))
            sockets = guards.enter_context(patch("socket.create_connection"))
            dns = guards.enter_context(patch("socket.getaddrinfo"))
            http = guards.enter_context(patch.object(
                harness.http.client, "HTTPConnection", side_effect=self.server.connection,
            ))
            https = guards.enter_context(patch.object(harness.http.client, "HTTPSConnection"))
            guards.enter_context(contextlib.redirect_stdout(stdout))
            guards.enter_context(contextlib.redirect_stderr(stderr))
            with self.assertRaises(SystemExit) as result:
                harness.main(arguments)
        self.assertEqual(2, result.exception.code)
        self.assertEqual("", stdout.getvalue())
        self.assert_no_cli_secrets(stderr.getvalue())
        for effect in (mkdir, files, processes, sockets, dns, http, https, self.workers, self.make_engine):
            effect.assert_not_called()
        self.assertEqual([], self.server.requests)

    def test_cli_rejects_missing_ambiguous_and_nonlocal_targets_before_side_effects(self):
        valid = ["--database-url", CLI_DATABASE, CONFIRM]
        cases = [[], [CONFIRM], ["--database-url", CLI_DATABASE],
                 ["--database-url", CLI_DATABASE, "--confirm-disposable"],
                 valid + ["--database-url", CLI_DATABASE],
                 valid + ["--base", BASE, "--base", BASE],
                 valid + ["--unknown=" + CLI_DATABASE + "?token=url-query-secret"]]
        for base in (
            "", "http://127.0.0.1:8010/;", "http://127.0.0.1:8010/;?",
            "http://example.invalid:8010", "http://192.168.1.2:8010", "http://0.0.0.0:8010",
            "http://[::]:8010", "http://[::ffff:127.0.0.1]:8010", "http://localhost.evil:8010",
            "http://localhost.:8010", "http://127.1:8010", "http://2130706433:8010",
            "http://127.0.0.1", "http://127.0.0.1:0", "http://127.0.0.1:65536",
            "http://127.0.0.1:not-a-port", "http://[::1]ignored:8010", "http://[::1:8010",
            f"http://qa:{quote(CLI_PASSWORD, safe='')}@127.0.0.1:8010",
            "http://127.0.0.1:8010/api", "http://127.0.0.1:8010?token=url-query-secret",
            "http://127.0.0.1:8010?", "http://127.0.0.1:8010#url-query-secret",
            "http://127.0.0.1:8010/;path=ignored", "http://127.0.0.1:8010\n",
            "http://127.0.0.1:8010\\@example.invalid", "http://127.0.0.1,localhost:8010",
        ):
            cases.append(valid + ["--base", base])
        for database in (
            "", DATABASE, "host=127.0.0.1 dbname=qa", "postgresql+asyncpg://127.0.0.1:5432/qa",
            "postgresql://example.invalid:5432/qa", "postgresql://0.0.0.0:5432/qa",
            "postgresql://127.0.0.1,example.invalid:5432/qa",
            "postgresql://127.0.0.1:5432,127.0.0.2:5433/qa",
            "postgresql://[::1],[::1]:5432/qa", "postgresql:///qa", "postgresql://:5432/qa",
            "postgresql://127.0.0.1/qa", "postgresql://127.0.0.1:0/qa",
            "postgresql://127.0.0.1:65536/qa", "postgresql://127.0.0.1:5432/",
            "postgresql://127.0.0.1:5432", "postgresql://127.0.0.1:5432/qa/other",
            "postgresql://127.0.0.1:5432/qa;options=ignored",
            "postgresql://127.0.0.1:5432/qa#url-query-secret",
            "postgresql://%2Ftmp:5432/qa", "postgresql://127.0.0.1%2cexample.invalid:5432/qa",
            "postgresql://[::1]ignored:5432/qa", "postgresql://[::1%25lo]:5432/qa",
            "postgresql://127.0.0.1:5432/qa%20host%3Dexample.invalid",
            "postgresql://qa:bad%escape@127.0.0.1:5432/qa",
            "postgresql://qa:bad@extra@127.0.0.1:5432/qa",
            "postgresql://127.0.0.1:5432/postgresql%3A%2F%2Fremote%2Fqa",
        ):
            cases.append(["--database-url", database, CONFIRM])
        for query in (
            "", "host=example.invalid", "hostaddr=203.0.113.1", "port=5433", "dbname=other",
            "service=qa", "servicefile=other", "options=-c+search_path=other",
            "host=127.0.0.1&host=example.invalid", "HOSTADDR=203.0.113.1",
            "%68ost=example.invalid", "password=url-query-secret", "sslpassword=url-query-secret",
        ):
            cases.append(["--database-url", CLI_DATABASE + "?" + query, CONFIRM])
        for skip in ([], ["--skip-full-chain"]):
            with self.subTest(application_environment=False, skipped=bool(skip)):
                with patch.dict(harness.os.environ):
                    harness.os.environ.pop("PLATFORM_DATABASE_URL", None)
                    self.assert_cli_rejected([CONFIRM] + skip)
            for index, arguments in enumerate(cases):
                # 不把原始 URL 放入 subTest 标签，避免失败报告回显合成秘密。
                with self.subTest(case=index, skipped=bool(skip)):
                    self.assert_cli_rejected(arguments + skip)

    def test_cli_rejects_libpq_destination_environment_before_side_effects(self):
        for name in harness.DESTINATION_ENV:
            for skip in ([], ["--skip-full-chain"]):
                with self.subTest(variable=name, skipped=bool(skip)):
                    with patch.dict(harness.os.environ, {name: "url-query-secret"}):
                        self.assert_cli_rejected(["--database-url", CLI_DATABASE, CONFIRM] + skip)

    def test_cli_accepts_explicit_loopback_targets_without_echoing_credentials(self):
        cases = [
            ([], CLI_DATABASE, BASE, CLI_DATABASE),
            (["--base", "http://localhost:8010/"], CLI_DATABASE, BASE, CLI_DATABASE),
            (["--base", "https://[::1]:8443/"], "postgresql://[::1]:5433/qa",
             "https://[::1]:8443", "postgresql+psycopg://[::1]:5433/qa"),
            (["--base", "http://127.0.0.2:8011"], "postgresql+psycopg://localhost:5432/qa",
             "http://127.0.0.2:8011", "postgresql+psycopg://127.0.0.1:5432/qa"),
        ]
        for index, (options, database, expected_base, expected_database) in enumerate(cases):
            with self.subTest(case=index), contextlib.ExitStack() as patches:
                timeout = patches.enter_context(patch.object(harness, "run_timeout"))
                misquote = patches.enter_context(patch.object(harness, "run_misquote"))
                output = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
                self.assertEqual(0, harness.main([
                    "--database-url", database, CONFIRM, "--skip-full-chain", *options,
                ]))
                timeout.assert_called_once_with(expected_base, expected_database)
                misquote.assert_called_once_with(expected_base, expected_database)
                self.assertIn("base=" + expected_base, output.getvalue())
                self.assertIn("database=" + harness.database_label(expected_database), output.getvalue())
                self.assertIn("人工确认", output.getvalue())
                self.assertIn("未自动证明", output.getvalue())
                self.assert_no_cli_secrets(output.getvalue())
        self.workers.assert_not_called()
        self.make_engine.assert_not_called()
        self.assertEqual([], self.server.requests)

    def run_cli_second_preparation_transport_case(self, stage, cleanup_target=None):
        self.workers.reset_mock()
        tester = harness.run_full_chain(
            BASE, f"qa-prepare-a-{len(self.server.accounts)}", keep_account=True,
        )
        client, sid = tester["client"], tester["sessionId"]
        token = client.cookies["career_sim_session"]
        previous_csrf = client.cookies["csrf_token"]
        revision = self.server.sessions[sid]["revision"]
        accounts = dict(self.server.accounts)
        session_ids = set(self.server.sessions)
        errors = {
            "prepare": ConnectionResetError(f"prepare-{stage} {CLI_DATABASE} {CLI_PASSWORD}"),
            "cleanup": ConnectionResetError(f"cleanup-{cleanup_target} {CLI_DATABASE} {CLI_PASSWORD}"),
        }
        steps = [
            ("GET", "/api/v1/auth/csrf"), ("GET", f"/api/v1/sessions/{sid}"),
            ("DELETE", f"/api/v1/sessions/{sid}"), ("GET", f"/api/v1/sessions/{sid}"),
            ("DELETE", "/api/v1/me"), ("GET", "/api/v1/me"),
        ]
        cleanup_path = {"csrf": steps[0], "session": steps[2], "account": steps[4]}.get(cleanup_target)
        attempts, connections, active_errors = [], [], []
        harness.RESULTS.clear()
        self.server.requests.clear()
        self.server.events.clear()
        real_full_chain = harness.run_full_chain

        def prepare(*args, **kwargs):
            if full_chain.call_count == 1:
                return tester
            self.assertEqual(2, full_chain.call_count)
            return real_full_chain(*args, **kwargs)

        def fail(label):
            self.server.events.append(("transport-error", label))
            raise errors[label]

        failure = MagicMock(side_effect=fail)

        def connect(*args, **kwargs):
            connection = self.server.connection(*args, **kwargs)
            send, close = connection.request, connection.close
            index = len(connections)

            def request(method, path, body=None, headers=None):
                headers = dict(headers or {})
                first = not attempts
                selected = first or (method, path) == cleanup_path
                label, phase = ("prepare", stage) if first else ("cleanup", "getresponse")
                attempts.append({"method": method, "path": path, "body": body, "headers": headers})
                self.server.events.append(("attempt", method, path))
                if first:
                    self.assertEqual(steps[0], (method, path))
                    self.assertNotIn("career_sim_session", SimpleCookie(headers.get("Cookie", "")))
                else:
                    self.assertEqual(token, SimpleCookie(headers.get("Cookie", ""))["career_sim_session"].value)
                if selected and phase == "request":
                    failure(label)
                send(method, path, body=body, headers=headers)
                if selected:
                    if phase == "getresponse":
                        connection.getresponse = lambda: failure(label)
                    elif phase == "read":
                        connection.response.read = lambda: failure(label)

            def close_connection():
                close()
                self.server.events.append(("connection", "close", index))

            connection.request = request
            connection.close = MagicMock(side_effect=close_connection)
            connections.append(connection)
            return connection

        def stop_worker():
            active_errors.append(sys.exc_info()[1])
            self.server.events.append(("worker", "healthy", "stop"))

        with contextlib.ExitStack() as patches:
            patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=connect))
            patches.enter_context(patch.object(self.workers.return_value, "stop", side_effect=stop_worker))
            full_chain = patches.enter_context(patch.object(harness, "run_full_chain", side_effect=prepare))
            cleanup = patches.enter_context(patch.object(harness, "cleanup_tester", wraps=harness.cleanup_tester))
            later = [patches.enter_context(patch.object(harness, name)) for name in (
                "run_isolation", "run_single_report", "run_guardrails", "run_timeout", "run_misquote", "summarize",
            )]
            stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            self.assertEqual(1, harness.main(["--database-url", CLI_DATABASE, CONFIRM]))
            self.assertEqual(2, full_chain.call_count)
            for invocation in full_chain.call_args_list:
                self.assertEqual(BASE, invocation.args[0])
                self.assertEqual({"keep_account": True}, invocation.kwargs)
            for operation in later:
                operation.assert_not_called()
            self.workers.assert_called_once_with(CLI_DATABASE, judge="healthy")
            self.workers.return_value.start.assert_called_once_with()
            self.workers.return_value.stop.assert_called_once_with()
            self.assertEqual(("worker", "healthy", "stop"), self.server.events[-1])
            self.assertEqual(1, len(active_errors))
            self.assertIs(errors["prepare"], active_errors[0])
            self.assertIn("原始异常已隐藏", stderr.getvalue())
            output = stdout.getvalue() + stderr.getvalue()
            self.assert_no_cli_secrets(output)
            for error in errors.values():
                self.assertNotIn(str(error), output)

        selected_steps = {
            None: steps, "csrf": steps[:1],
            "session": [*steps[:3], *steps[4:]], "account": steps[:5],
        }[cleanup_target]
        self.assertEqual([steps[0], *selected_steps], [(r["method"], r["path"]) for r in attempts])
        cleanup.assert_called_once_with(tester)
        self.assertEqual([call("prepare"), *([call("cleanup")] if cleanup_target else [])], failure.call_args_list)
        expected_requests = attempts[1:] if stage == "request" else attempts
        self.assertEqual([(r["method"], r["path"]) for r in expected_requests],
                         [(r["method"], r["path"]) for r in self.server.requests])
        self.assertEqual(accounts, self.server.accounts)
        self.assertEqual(session_ids, set(self.server.sessions))
        self.assertEqual(cleanup_target != "csrf", self.server.sessions[sid].get("deleted", False))
        self.assertEqual(cleanup_target == "csrf",
                         any(login["handle"] == tester["handle"] for login in self.server.logins.values()))
        self.assertNotEqual(previous_csrf, self.server.logins[token]["csrf"])
        if cleanup_target == "csrf":
            self.assertEqual(previous_csrf, client.cookies["csrf_token"])
        else:
            self.assertEqual(self.server.logins[token]["csrf"], client.cookies["csrf_token"])
        deletes = [r for r in attempts if r["method"] == "DELETE"]
        self.assertEqual(0 if cleanup_target == "csrf" else 2, len(deletes))
        self.assertEqual(len(deletes), len({r["headers"]["Idempotency-Key"] for r in deletes}))
        for item in deletes:
            self.assertEqual({}, json.loads(item["body"]))
            self.assertEqual(client.cookies["csrf_token"], item["headers"]["X-CSRF-Token"])
            self.assertEqual(BASE, item["headers"]["Origin"])
            self.assertTrue(item["headers"]["Idempotency-Key"])
            if item["path"].endswith(sid):
                self.assertEqual(str(revision), item["headers"]["If-Match"])
            else:
                self.assertNotIn("If-Match", item["headers"])
        if deletes:
            self.assert_normal_csrf()
        failed_checks = [(name.rsplit(" / ", 1)[-1], evidence)
                         for name, ok, evidence in harness.RESULTS if not ok]
        expected_failed = [("测试者 B 准备异常", "原始异常已隐藏")]
        if cleanup_target:
            expected_failed.append(("测试者 A 补偿清理异常", "原始异常已隐藏"))
        self.assertEqual(expected_failed, failed_checks)
        expected_success = {
            None: ["删除会话 202", "删除后立即从普通 API 隐藏（404）", "删除账号 202", "删除账号后 401"],
            "csrf": [], "session": ["删除账号 202", "删除账号后 401"],
            "account": ["删除会话 202", "删除后立即从普通 API 隐藏（404）"],
        }[cleanup_target]
        self.assertEqual(expected_success, [name.rsplit(" / ", 1)[-1] for name, ok, _ in harness.RESULTS if ok])
        self.assertEqual(len(attempts), len(connections))
        for connection in connections:
            connection.close.assert_called_once_with()
        self.assertEqual(0, self.server.open_connections)
        events = self.server.events
        failed = events.index(("transport-error", "prepare"))
        self.assertEqual(("connection", "close", 0), events[failed + 1])
        self.assertLess(failed + 1, events.index(("attempt", *steps[0]), failed + 2))
        self.make_engine.assert_not_called()

    def test_cli_second_preparation_transport_errors_cleanup_retained_tester(self):
        for stage in ("request", "getresponse", "read"):
            with self.subTest(stage=stage):
                self.run_cli_second_preparation_transport_case(stage)

    def test_cli_second_preparation_error_survives_cleanup_transport_errors(self):
        for stage in ("request", "getresponse", "read"):
            for target in ("csrf", "session", "account"):
                with self.subTest(stage=stage, cleanup_target=target):
                    self.run_cli_second_preparation_transport_case(stage, target)

    def test_cli_full_chain_uses_selected_database_with_controlled_workers(self):
        workers = []

        def build_worker(database, judge="healthy"):
            self.assertEqual(CLI_DATABASE, database)
            worker = MagicMock()
            worker.start.side_effect = lambda: setattr(self.server, "mode", judge.split(":")[0])
            workers.append(worker)
            return worker

        self.workers.side_effect = build_worker
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, harness.main(["--database-url", CLI_DATABASE, CONFIRM]))
        self.assert_checks_pass()
        self.assertEqual(4, len(workers))
        for worker in workers:
            worker.start.assert_called_once()
            worker.stop.assert_called_once()
        self.assertEqual(4, self.make_engine.call_count)
        for mock_call in self.make_engine.call_args_list:
            self.assertEqual((CLI_DATABASE,), mock_call.args)
        self.assert_no_cli_secrets(output.getvalue())

    def test_cli_runtime_errors_do_not_echo_database_or_query_secrets(self):
        error = RuntimeError(CLI_DATABASE + "?password=url-query-secret " + CLI_PASSWORD)
        for stage in ("network", "database", "worker-construction", "process-start"):
            with self.subTest(stage=stage), contextlib.ExitStack() as patches:
                self.server.mode = "timeout"
                logs = None
                if stage == "network":
                    patches.enter_context(patch.object(harness.http.client, "HTTPConnection", side_effect=error))
                elif stage == "database":
                    patches.enter_context(patch("career_sim.db.make_engine", side_effect=error))
                elif stage == "worker-construction":
                    patches.enter_context(patch.object(harness, "WorkerProcess", side_effect=error))
                else:
                    patches.enter_context(patch.object(harness, "WorkerProcess", self.worker_class))
                    patches.enter_context(patch.object(harness.Path, "mkdir"))
                    logs = patches.enter_context(patch("builtins.open", mock_open()))
                    patches.enter_context(patch.object(harness.subprocess, "Popen", side_effect=error))
                stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
                stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
                self.assertEqual(1, harness.main([
                    "--database-url", CLI_DATABASE, CONFIRM, "--skip-full-chain",
                ]))
                self.assertIn("原始异常已隐藏", stderr.getvalue())
                self.assert_no_cli_secrets(stdout.getvalue() + stderr.getvalue())
                if logs is not None:
                    self.assert_no_cli_secrets("".join(call.args[0] for call in logs().write.call_args_list))
        self.assertEqual(0, self.server.open_connections)

    def test_fault_worker_start_and_announcement_failures_always_stop(self):
        cases = (
            ("timeout:99", harness.run_timeout, "timeout", "已拉起注入 judge 超时的 Worker"),
            ("healthy", harness.run_timeout, "timeout", "已拉起健康 Worker，准备 retry-score"),
            ("misquote", harness.run_misquote, "misquote", "已拉起「错引评审」Worker"),
        )
        for judge, run, mode, announcement in cases:
            for stage in ("start", "announcement"):
                with self.subTest(judge=judge, stage=stage), contextlib.ExitStack() as patches:
                    self.server.mode = mode
                    workers = []
                    error = RuntimeError("controlled worker lifecycle failure")

                    def build_worker(database, judge="healthy"):
                        self.assertEqual(DATABASE, database)
                        worker = MagicMock()
                        if judge == target_judge and stage == "start":
                            worker.start.side_effect = error
                        workers.append(worker)
                        return worker

                    target_judge = judge
                    patches.enter_context(patch.object(harness, "WorkerProcess", side_effect=build_worker))
                    original_info = harness.info

                    def announce(text):
                        if stage == "announcement" and text.startswith(announcement):
                            raise error
                        original_info(text)

                    patches.enter_context(patch.object(harness, "info", side_effect=announce))
                    with self.assertRaisesRegex(RuntimeError, "controlled worker lifecycle failure"):
                        run(BASE, DATABASE)
                    self.assertEqual(2 if judge == "healthy" else 1, len(workers))
                    for worker in workers:
                        worker.start.assert_called_once()
                        worker.stop.assert_called_once()
                    self.assertEqual(0, self.server.open_connections)

    def test_cli_process_start_and_log_failures_cleanup_owned_resources(self):
        for stage in ("process", "write", "flush"):
            with self.subTest(stage=stage), contextlib.ExitStack() as patches:
                patches.enter_context(patch.object(harness, "WorkerProcess", self.worker_class))
                patches.enter_context(patch.object(harness.Path, "mkdir"))
                files = patches.enter_context(patch("builtins.open", mock_open()))
                processes = patches.enter_context(patch.object(harness.subprocess, "Popen"))
                process = processes.return_value
                process.poll.return_value = None
                error = RuntimeError("controlled startup failure")
                if stage == "process":
                    processes.side_effect = error
                else:
                    getattr(files(), stage).side_effect = error
                stdout = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
                stderr = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
                self.assertEqual(1, harness.main([
                    "--database-url", CLI_DATABASE, CONFIRM, "--skip-full-chain",
                ]))
                files().close.assert_called_once()
                if stage == "process":
                    process.terminate.assert_not_called()
                    process.wait.assert_not_called()
                else:
                    process.terminate.assert_called_once()
                    process.wait.assert_called_once_with(timeout=10)
                self.assert_no_cli_secrets(stdout.getvalue() + stderr.getvalue())
                self.assertEqual(0, self.server.open_connections)

    def test_worker_process_keeps_raw_diagnostics_out_of_logs_and_url_out_of_argv(self):
        with contextlib.ExitStack() as patches:
            mkdir = patches.enter_context(patch.object(harness.Path, "mkdir"))
            files = patches.enter_context(patch("builtins.open", mock_open()))
            processes = patches.enter_context(patch.object(harness.subprocess, "Popen"))
            processes.return_value.poll.return_value = None
            worker = self.worker_class(CLI_DATABASE)
            try:
                worker.start()
                worker.stop()
            finally:
                worker.log.close()
            mkdir.assert_called_once()
            processes.assert_called_once()
            call = processes.call_args
            self.assertEqual(CLI_DATABASE, call.kwargs["env"]["PLATFORM_DATABASE_URL"])
            self.assertNotIn(CLI_DATABASE, " ".join(call.args[0]))
            self.assertEqual(subprocess.DEVNULL, call.kwargs["stdout"])
            self.assertEqual(subprocess.DEVNULL, call.kwargs["stderr"])
            self.assertEqual("qa worker process started\n", "".join(
                call.args[0] for call in files().write.call_args_list
            ))
            processes.return_value.terminate.assert_called_once()
            processes.return_value.wait.assert_called_once_with(timeout=10)

    def test_help_without_platform_dependencies_or_side_effects(self):
        # -I -S 禁用 PYTHONPATH/site-packages；导入钩子另外拒绝平台、QA 供应商及运行依赖。
        script = str(harness.QA_DIR / "e2e_joint_acceptance.py")
        code = """import importlib.abc, runpy, sys
class OfflineOnly(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'career_sim', 'qa_providers', 'sqlalchemy', 'pydantic'}:
            raise AssertionError('help imported runtime dependency: ' + fullname)
sys.meta_path.insert(0, OfflineOnly())
sys.argv = [sys.argv[1], '--help']
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        result = subprocess.run([sys.executable, "-I", "-S", "-X", "utf8", "-c", code, script], capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(0, result.returncode, result.stderr)
        for option in ("--base", "--database-url", "--confirm-disposable-qa", "--skip-full-chain"):
            self.assertIn(option, result.stdout)
        self.assertNotIn("--invite-codes", result.stdout)
        self.assertNotIn("--spawn-worker", result.stdout)
        self.workers.assert_not_called()
        self.make_engine.assert_not_called()
        self.assertEqual([], self.server.requests)


class WorkerProcessLifecycleTests(unittest.TestCase):
    """仅用内存日志与 Popen 替身检验资源所有权，不拉起任何 Worker。"""

    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(harness.Path, "mkdir"))
        self.files = self.stack.enter_context(patch("builtins.open"))
        self.processes = self.stack.enter_context(patch.object(harness.subprocess, "Popen"))

    def make_worker(self):
        log = io.StringIO()
        self.addCleanup(log.close)
        self.files.return_value = log
        process = MagicMock()
        process.poll.return_value = None
        self.processes.return_value = process
        return harness.WorkerProcess(DATABASE), process, log

    def test_stop_without_start_closes_log_and_is_idempotent(self):
        worker, process, log = self.make_worker()
        worker.stop()
        worker.stop()
        self.assertTrue(log.closed)
        self.assertIsNone(worker.process)
        self.processes.assert_not_called()
        self.assertEqual([], process.method_calls)

    def test_stop_terminates_and_waits_before_releasing_resources(self):
        worker, process, log = self.make_worker()
        worker.start()

        def wait(*, timeout):
            self.assertEqual(10, timeout)
            self.assertFalse(log.closed)
            self.assertIs(process, worker.process)
            return 0

        process.wait.side_effect = wait
        worker.stop()
        worker.stop()
        self.assertEqual([call.poll(), call.terminate(), call.wait(timeout=10)], process.method_calls)
        self.assertTrue(log.closed)
        self.assertIsNone(worker.process)

    def test_stop_already_exited_worker_closes_log_without_signals(self):
        worker, process, log = self.make_worker()
        worker.start()
        process.poll.return_value = 0
        worker.stop()
        self.assertEqual([call.poll()], process.method_calls)
        self.assertTrue(log.closed)
        self.assertIsNone(worker.process)

    def test_stop_kills_then_waits_after_grace_period_expires(self):
        worker, process, log = self.make_worker()
        worker.start()
        process.wait.side_effect = [subprocess.TimeoutExpired("qa-worker", 10), 0]
        worker.stop()
        self.assertEqual([
            call.poll(), call.terminate(), call.wait(timeout=10), call.kill(), call.wait(timeout=10),
        ], process.method_calls)
        self.assertTrue(log.closed)
        self.assertIsNone(worker.process)

    def test_cleanup_errors_close_log_and_retain_process_for_retry(self):
        for stage in ("poll", "terminate", "wait", "kill", "reap"):
            with self.subTest(stage=stage):
                worker, process, log = self.make_worker()
                worker.start()
                error = RuntimeError("controlled cleanup failure")
                if stage in {"kill", "reap"}:
                    process.wait.side_effect = [subprocess.TimeoutExpired("qa-worker", 10), error]
                    if stage == "kill":
                        process.kill.side_effect = error
                else:
                    getattr(process, stage).side_effect = error
                with self.assertRaisesRegex(RuntimeError, "controlled cleanup failure"):
                    worker.stop()
                self.assertTrue(log.closed)
                self.assertIs(process, worker.process)
                # 已退出的替身允许调用方再次清理；不能因上次异常丢掉进程所有权。
                process.poll.side_effect = None
                process.poll.return_value = 0
                worker.stop()
                self.assertIsNone(worker.process)

    def test_second_wait_timeout_is_bounded_and_keeps_process_owned(self):
        worker, process, log = self.make_worker()
        worker.start()
        process.wait.side_effect = subprocess.TimeoutExpired("qa-worker", 10)
        with self.assertRaises(subprocess.TimeoutExpired):
            worker.stop()
        self.assertEqual([
            call.poll(), call.terminate(), call.wait(timeout=10), call.kill(), call.wait(timeout=10),
        ], process.method_calls)
        self.assertTrue(log.closed)
        self.assertIs(process, worker.process)


if __name__ == "__main__":
    unittest.main()
