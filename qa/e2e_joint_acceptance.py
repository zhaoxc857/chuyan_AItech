#!/usr/bin/env python3
"""QA 联调与「首个联合验收」脚本（P0 文字 v1 纵切）。

对**真实运行的服务**（FastAPI API + PostgreSQL + Worker）跑两条线：

1. **全链路**：开放注册 → 同意 → 已发布目录 → C01 文字练习（6 轮）→ 提交 →
   异步双模型评分 → 带证据锚定的报告 → 导出 → 历史 → 退出 → 再登录 → 删除会话 → 删除账号。
2. **首个联合验收**（docs/delivery-and-study.md §1「首个联合验收」）：
   - 两名测试者分别完成 C01；各自只能打开自己的证据，无法访问对方报告；
   - 同一提交重试不产生重复报告；
   - 模拟模型超时后状态可见且不误报成功；
   - 一条错引不能成为报告证据；
   - 刷新恢复当前阶段（服务端为准）。

设计约束
--------
- HTTP 使用标准库，不依赖 requests/httpx；在线查库及故障注入需要平台运行依赖；
- 必须显式提供本机 QA 数据库目标并人工确认可丢弃隔离环境；脚本不证明 API/数据库对应；
- 数据库创建、迁移和 seed 由调用方在隔离 QA 库预先完成，脚本不会代办；
- Worker 由脚本自行拉起/替换，故障注入见 ``qa_providers``；不要另起 Worker；
- ``--help`` 不加载平台运行依赖，也不连接数据库或启动进程；
- 全部断言打印步骤与证据，退出码 0 = 全绿。

用法（完整隔离环境准备见 qa/README.md）::

    # 先在另一个终端启动指向同一隔离 QA 库的 API，再运行：
    python qa/e2e_joint_acceptance.py --base http://127.0.0.1:8010 \\
        --database-url postgresql+psycopg://127.0.0.1:5432/career_sim_qa \\
        --confirm-disposable-qa
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import http.client
import ipaddress
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
PLATFORM_SRC = REPO_ROOT / "services" / "platform" / "src"
PLATFORM_DEPS = REPO_ROOT / "services" / "platform" / ".deps"
QA_DIR = Path(__file__).resolve().parent

# 只配置导入路径；平台依赖及 QA 供应商在实际场景内延迟加载。
# append 保留标准库优先级，避免 src/platform 遮蔽标准库 platform。
for _extra in (str(PLATFORM_SRC), str(PLATFORM_DEPS), str(QA_DIR)):
    if _extra not in sys.path:
        sys.path.append(_extra)

# ---------------------------------------------------------------------------
# CLI 目标护栏（仅标准库；任何 I/O、Worker 构造之前执行）
# ---------------------------------------------------------------------------

# libpq 的这些环境项可能补入 hostaddr/service 或改变目标选择；不静默继承。
DESTINATION_ENV = (
    "PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGSERVICE", "PGSERVICEFILE",
    "PGSYSCONFDIR", "PGOPTIONS", "PGLOADBALANCEHOSTS", "PGTARGETSESSIONATTRS",
)


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse 的原始诊断可能包含未识别参数及其连接串；一律不回显输入。
        self.print_usage(sys.stderr)
        self.exit(
            2,
            "参数无效：须显式提供 --database-url 和 --confirm-disposable-qa；"
            "目标须为单一 loopback 地址、显式端口及数据库名，不能含查询参数。"
            "请用 --help 查看约束。\n",
        )


class SingleTarget(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error("目标参数不能重复")
        setattr(namespace, self.dest, values)


def local_target(value: str, *, database: bool = False) -> str:
    """严格解析并规范化到数字 loopback；不解析 DNS，也不接受 libpq conninfo。"""
    if not value or any(ord(char) <= 32 or ord(char) >= 127 for char in value):
        raise ValueError("目标必须是无空白的 ASCII URL")
    if any(char in value for char in "\\;?#"):
        raise ValueError("目标不能包含反斜线、分号、查询参数或片段")
    parsed = urlparse(value)
    schemes = {"postgresql", "postgresql+psycopg"} if database else {"http", "https"}
    if parsed.scheme not in schemes or parsed.params:
        raise ValueError("不支持的目标协议或参数")
    authority = parsed.netloc
    userinfo = ""
    if "@" in authority:
        userinfo, authority = authority.rsplit("@", 1)
        # 凭据中的保留字符必须百分号编码，避免 URL/SQLAlchemy 解析差异。
        atom = r"(?:[A-Za-z0-9_.~-]|%[0-9A-Fa-f]{2})"
        if not database or not re.fullmatch(rf"{atom}+(?::{atom}*)?", userinfo):
            raise ValueError("无效的凭据语法")
        userinfo += "@"
    match = re.fullmatch(r"(\[[0-9A-Fa-f:]+\]|[A-Za-z0-9.]+):([0-9]{1,5})", authority)
    if not match or not 1 <= int(match[2]) <= 65535:
        raise ValueError("目标必须显式给出单一主机及有效端口")
    host = match[1].strip("[]").lower()
    if host == "localhost":
        host = "127.0.0.1"  # 不依赖 hosts/DNS 对 localhost 的实际解析。
    else:
        address = ipaddress.ip_address(host)
        if not address.is_loopback:
            raise ValueError("只允许 loopback 目标")
        host = str(address)
    host = f"[{host}]" if ":" in host else host
    if database:
        if not re.fullmatch(r"/[A-Za-z0-9_][A-Za-z0-9_.-]*", parsed.path):
            raise ValueError("必须显式给出单一数据库名")
        scheme, path = "postgresql+psycopg", parsed.path
    else:
        if parsed.path not in {"", "/"}:
            raise ValueError("API 目标不能包含路径前缀")
        scheme, path = parsed.scheme, ""
    return f"{scheme}://{userinfo}{host}:{int(match[2])}{path}"


def database_label(database_url: str) -> str:
    """仅显示已验证目标的协议、主机、端口及库名，不显示任何凭据。"""
    parsed = urlparse(database_url)
    return f"{parsed.scheme}://{parsed.netloc.rsplit('@', 1)[-1]}{parsed.path}"


# ---------------------------------------------------------------------------
# 记录
# ---------------------------------------------------------------------------

RESULTS: list[tuple[str, bool, str]] = []
_CURRENT_SECTION = ""


def section(title: str) -> None:
    global _CURRENT_SECTION
    _CURRENT_SECTION = title
    print()
    print(f"===== {title} =====")


def check(name: str, ok: bool, evidence: str = "") -> bool:
    RESULTS.append((f"{_CURRENT_SECTION} / {name}", bool(ok), evidence))
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {name}" + (f" — {evidence}" if evidence else ""))
    return bool(ok)


def info(text: str) -> None:
    print(f"  .. {text}")


def summarize() -> int:
    failed = [name for name, ok, _ in RESULTS if not ok]
    print()
    print(f"===== 汇总：{len(RESULTS) - len(failed)}/{len(RESULTS)} 项通过 =====")
    for name, ok, evidence in RESULTS:
        if not ok:
            print(f"  FAIL {name} — {evidence}")
    return 1 if failed else 0


# ---------------------------------------------------------------------------
# HTTP 客户端（标准库；自带 cookie 罐 / CSRF / 幂等 / If-Match）
# ---------------------------------------------------------------------------


class ApiError_(Exception):
    pass


class ApiClient:
    """极简 HTTP 客户端：cookie 罐 + 统一错误体解析。"""

    def __init__(self, base_url: str, origin: str | None = None) -> None:
        parsed = urlparse(base_url)
        self.scheme = parsed.scheme or "http"
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or (443 if self.scheme == "https" else 80)
        self.origin = origin or f"{self.scheme}://{parsed.netloc}"
        self.cookies: dict[str, str] = {}

    # -- 低层 -----------------------------------------------------------
    def request(
        self,
        method: str,
        path: str,
        body: object | None = None,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
        omit_cookies: bool = False,
    ):
        conn_cls = (
            http.client.HTTPSConnection
            if self.scheme == "https"
            else http.client.HTTPConnection
        )
        conn = conn_cls(self.host, self.port, timeout=timeout)
        payload = None
        request_headers = {"Accept": "application/json", "Origin": self.origin}
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        if self.cookies and not omit_cookies:
            request_headers["Cookie"] = "; ".join(
                f"{key}={value}" for key, value in self.cookies.items()
            )
        request_headers.update(headers or {})
        try:
            conn.request(method, path, body=payload, headers=request_headers)
            response = conn.getresponse()
            raw = response.read()
            response_headers = {
                key.lower(): value for key, value in response.getheaders()
            }
            # 同一响应可能带多个 Set-Cookie（session / career_sim_session /
            # csrf_token），必须逐个收集——用 dict 收敛只会留下最后一个。
            set_cookies = [
                value for key, value in response.getheaders()
                if key.lower() == "set-cookie"
            ]
        finally:
            conn.close()

        for value in set_cookies:
            # 只取 name=value（属性如 Path/HttpOnly 丢掉）
            pair = value.strip().split(";")[0]
            if "=" in pair and pair.split("=")[0].strip():
                name, _, val = pair.partition("=")
                self.cookies[name.strip()] = val.strip()

        text = raw.decode("utf-8", errors="replace")
        try:
            data = json.loads(text) if text else None
        except json.JSONDecodeError:
            data = text
        return response.status, response_headers, data

    # -- 语义化 ---------------------------------------------------------
    def csrf(self) -> str:
        status, _headers, data = self.request("GET", "/api/v1/auth/csrf")
        if status != 200 or not isinstance(data, dict):
            raise ApiError_(f"GET /auth/csrf -> {status} {data}")
        return str(data["csrfToken"])

    def write(
        self,
        method: str,
        path: str,
        body: object | None = None,
        *,
        if_match: int | None = None,
        idempotency_key: str | None = None,
        csrf_token: str | None = None,
        origin: str | None = None,
        timeout: float = 30.0,
    ):
        headers: dict[str, str] = {}
        if csrf_token:
            headers["X-CSRF-Token"] = csrf_token
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        if if_match is not None:
            headers["If-Match"] = str(if_match)
        if origin:
            headers["Origin"] = origin
        return self.request(
            method, path, body, headers=headers, timeout=timeout
        )

    @staticmethod
    def new_key() -> str:
        return uuid.uuid4().hex


# ---------------------------------------------------------------------------
# Worker 环境（隔离数据库的创建、迁移与 seed 由调用方负责）
# ---------------------------------------------------------------------------


def platform_env(database_url: str) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(PLATFORM_SRC), str(PLATFORM_DEPS), env.get("PYTHONPATH", "")]
    ).rstrip(os.pathsep)
    env["PLATFORM_DATABASE_URL"] = database_url
    env.setdefault("PLATFORM_CONTRACTS_DIR", str(REPO_ROOT / "contracts"))
    env.setdefault("PLATFORM_PROVIDER_MODE", "mock")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


class WorkerProcess:
    """由脚本拉起的 Worker 子进程。

    ``judge`` 取值：
    - ``healthy``：默认 mock 评审；
    - ``timeout:99``：mock 评审持续超时（``providers/faults.py`` 的故障注入）；
    - ``misquote``：QA 替身评审，把 D4.3 的证据短引换成句段内无法唯一匹配的错引
      （见 ``qa/qa_providers.py``），用来验证服务端的证据锚定校验真的会拒收。
    """

    def __init__(self, database_url: str, judge: str = "healthy") -> None:
        self.database_url = database_url
        self.judge = judge
        self.process: subprocess.Popen | None = None
        log_dir = REPO_ROOT / ".local" / "verification" / "qa"
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log = open(log_dir / f"worker-{judge.replace(':', '-')}.log", "a")

    def start(self) -> None:
        env = platform_env(self.database_url)
        env["PYTHONPATH"] = os.pathsep.join(
            [str(REPO_ROOT / "qa"), env["PYTHONPATH"]]
        ).rstrip(os.pathsep)
        code = (
            "import sys;"
            f"sys.path[:0]=[r'{PLATFORM_SRC}', r'{PLATFORM_DEPS}', r'{REPO_ROOT / 'qa'}'];"
            "from career_sim.config import Settings;"
            "from career_sim.db import make_engine, make_session_factory;"
            "from career_sim.jobs.queue import JobQueue;"
            "from career_sim.jobs.worker import Worker;"
            "from career_sim.providers.mock import MockActorProvider, MockAsrProvider;"
            "from career_sim.providers.registry import ProviderBundle;"
            "from career_sim.worker.handlers import build_default_handlers;"
            "from qa_providers import build_judge;"
            "s=Settings.from_env();"
            "e=make_engine(s.database_url); f=make_session_factory(e);"
            "q=JobQueue(f, backoff_base_seconds=s.job_backoff_base_seconds,"
            " backoff_cap_seconds=s.job_backoff_cap_seconds,"
            " backoff_jitter_ratio=s.job_backoff_jitter_ratio,"
            " default_max_attempts=s.job_default_max_attempts);"
            f"p=ProviderBundle(actor=MockActorProvider(), judge=build_judge({self.judge!r}), asr=MockAsrProvider());"
            "h=build_default_handlers(f, p, include_demo=s.allow_demo_jobs);"
            "w=Worker(s, queue=q, handlers=h);"
            "print('qa worker started', flush=True);"
            "w.run_forever()"
        )
        self.process = subprocess.Popen(
            [sys.executable, "-c", code],
            env=env,
            # 不把子进程的驱动异常/回溯落盘：其中可能包含原始连接串或密码。
            # 本文件只记录受控生命周期事件，不提供原始 Worker 诊断日志。
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.log.write("qa worker process started\n")
        self.log.flush()

    def stop(self) -> None:
        try:
            if self.process is not None:
                if self.process.poll() is None:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait(timeout=10)
                # 只有确认退出才释放所有权；清理异常时保留句柄供调用方重试。
                self.process = None
        finally:
            self.log.close()


# ---------------------------------------------------------------------------
# 轮询辅助
# ---------------------------------------------------------------------------


def poll_until(predicate, *, timeout: float = 90.0, interval: float = 1.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    return last


# ---------------------------------------------------------------------------
# 场景
# ---------------------------------------------------------------------------

ANSWERS = [
    # 1：impact_ack（开场轮）
    "王经理您好，这次试用交付预计晚两天，先跟您说清楚影响：核心流程联调还差两天，"
    "原定周四的完整验收要顺延，您这边的验收排期需要相应调整。",
    # 2：impact_ack
    "对您影响最大的是周四那次完整验收，我会先按核心流程能跑通来准备，"
    "再确认完整验收改到哪天对您合适。",
    # 3：deadline_probe
    "为了排优先级我想先确认：您这边周五前必须完成的是核心流程验收，还是完整试用？"
    "我按这个决定先保哪一部分。",
    # 4：options_compare
    "有两个方案：方案A周五先开放核心流程试用，完整验收延到下周三；"
    "方案B整体延后两天，周五一次交付完整版本。",
    # 5：options_compare
    "方案A由我跟进联调，周四16点前给您可试用的核心流程；方案B由测试同事复核，"
    "周五下班前交付完整版本。两个方案的风险我都会列出来。",
    # 6：next_update
    "我周四16点前把验收时间表和风险清单发给您，约定每周三、周五17点同步一次进展；"
    "合同和排期的调整我需要回去确认后回复您。",
]


#: 联调用测试口令（≥12 位；仅本地合成账号，不涉及任何真实凭证）。
QA_PASSWORD = "{{SECRET_h1zutlsm}}"


def answers_for(tag: str) -> list[str]:
    """按测试者生成不同文本的作答（便于验证证据互不串台）。

    区分文本放在**开头**：评审默认取第一条已确认作答的第一个句段作证据，
    只有让句段本身不同，才能证明两份报告的证据没有串台。
    """
    head = f"【测试者 {tag}】"
    return [head + text for text in ANSWERS]


def _report_score_matches(report: dict) -> bool:
    """仅 complete 报告可给 0–100 有限 JSON 数值，不把布尔值或缺失质量当合法分数。"""
    quality, score = report.get("quality"), report.get("overallScore")
    if quality == "complete":
        return type(score) in (int, float) and 0 <= score <= 100
    return quality in ("partial", "insufficient") and score is None


def _report_evidence_matches(criteria: list[dict], completed_turns: list[dict]) -> bool:
    """独立核对报告中的每条 observed 证据与本会话已确认学生句段。"""
    answers: dict[str, dict[str, str]] = {}
    for turn in completed_turns:
        utterances = turn.get("utterances")
        if not isinstance(utterances, list):
            return False
        for utterance in utterances:
            if not isinstance(utterance, dict):
                return False
            if utterance.get("role") != "student" or utterance.get("confirmed") is not True:
                continue
            utterance_id = utterance.get("utteranceId")
            segments = utterance.get("segments")
            if (
                not isinstance(utterance_id, str) or not utterance_id
                or utterance_id in answers
                or not isinstance(segments, list) or not segments
            ):
                return False
            indexed: dict[str, str] = {}
            for segment in segments:
                if not isinstance(segment, dict):
                    return False
                segment_id, text = segment.get("segmentId"), segment.get("text")
                if (
                    not isinstance(segment_id, str) or not segment_id
                    or segment_id in indexed or not isinstance(text, str) or not text
                ):
                    return False
                indexed[segment_id] = text
            answers[utterance_id] = indexed

    observed = [item for item in criteria if item.get("status") == "observed"]
    if not observed:
        return False
    for item in observed:
        evidence = item.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            return False
        for span in evidence:
            if not isinstance(span, dict):
                return False
            utterance_id, segment_id = span.get("utteranceId"), span.get("segmentId")
            quote = span.get("quote")
            start, end = span.get("startCp"), span.get("endCp")
            if (
                not isinstance(utterance_id, str) or utterance_id not in answers
                or not isinstance(segment_id, str) or segment_id not in answers[utterance_id]
                or not isinstance(quote, str) or not quote
                or type(start) is not int or type(end) is not int
            ):
                return False
            text = answers[utterance_id][segment_id]
            # 报告偏移相对句段，非整条作答；find 的第二次查找须计入重叠匹配。
            if (
                not 0 <= start < end <= len(text) or text[start:end] != quote
                or text.find(quote) != start or text.find(quote, start + 1) != -1
            ):
                return False
    return True


def _report_export_matches(
    exported, report: dict, session_id: str, *, started_at: datetime, finished_at: datetime,
) -> bool:
    """导出须保留当前报告内容，并附带本次请求的完整脱敏元数据。"""
    if not isinstance(exported, dict) or not isinstance(report, dict):
        return False
    metadata = exported.get("export")
    report_id = report.get("reportId")
    if (
        report.get("sessionId") != session_id
        or not isinstance(report_id, str) or not report_id
        or not isinstance(metadata, dict)
        or metadata.keys() != {"deidentified", "notice", "exportedAt", "excludes"}
        or metadata.get("deidentified") is not True
        or metadata.get("notice") != "本导出为个人脱敏副本，仅用于培训用途自查。"
    ):
        return False
    excludes = metadata["excludes"]
    expected_excludes = {
        "internal_job_ids", "provider_raw_outputs", "assessment_samples", "other_party_authorized_data",
    }
    if (
        not isinstance(excludes, list) or len(excludes) != len(expected_excludes)
        or not all(isinstance(item, str) for item in excludes)
        or set(excludes) != expected_excludes
    ):
        return False
    exported_at = metadata["exportedAt"]
    # 当前后端输出 UTC 整秒；同时接受带时区、至多微秒精度的等价时间表示。
    # 不让 fromisoformat 的宽松语法、偏移归一化或精度截断掩盖无效时间。
    if not isinstance(exported_at, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-5][0-9]"
        r"(?:\.[0-9]{1,6})?(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
        exported_at,
    ):
        return False
    try:
        timestamp = datetime.fromisoformat(exported_at.upper().replace("Z", "+00:00"))
    except ValueError:
        return False
    # 与浏览器下载检查一致，容许整秒截断/本机时钟误差各方向最多一秒。
    if (
        finished_at < started_at
        or (timestamp - started_at).total_seconds() < -1
        or (finished_at - timestamp).total_seconds() < -1
    ):
        return False

    def same_value(expected, actual):
        if isinstance(expected, dict):
            return isinstance(actual, dict) and expected.keys() == actual.keys() and all(
                same_value(value, actual[key]) for key, value in expected.items()
            )
        if isinstance(expected, list):
            return isinstance(actual, list) and len(expected) == len(actual) and all(
                same_value(left, right) for left, right in zip(expected, actual)
            )
        if type(expected) in (int, float):
            # JSON 数值允许 80 与 80.0 等价，但 False/0、True/1 不得混同。
            return (type(actual) in (int, float)
                    and float("-inf") < expected < float("inf") and expected == actual)
        return type(actual) is type(expected) and expected == actual

    expected = {key: value for key, value in report.items() if key not in ("snapshotId", "releaseId")}
    actual = {key: value for key, value in exported.items() if key != "export"}
    return same_value(expected, actual)


def run_full_chain(
    base_url: str,
    handle: str,
    password: str = "",
    *,
    keep_account: bool = False,
) -> dict:
    """单个测试者跑完整链路；返回关键回执供后续场景复用。

    ``keep_account=True`` 时不删账号（联合验收的隔离场景需要两名测试者
    同时处于登录态），由调用方在断言完成后自行清理。
    """
    password = password or QA_PASSWORD
    client = ApiClient(base_url)
    csrf = client.csrf()

    status, _h, data = client.write(
        "POST",
        "/api/v1/auth/register",
        {"handle": handle, "password": password},
        idempotency_key=ApiClient.new_key(),
    )
    registered = status == 201
    check(f"开放注册 {handle}", registered, f"HTTP {status} {data}")
    try:
        # 注册会轮换会话令牌，CSRF token 绑定会话 → 必须重新取一次
        # （与浏览器读 csrf_token cookie 的行为一致）。
        csrf = client.csrf()

        for purpose in ("training_notice", "text_egress"):
            status, _h, data = client.write(
                "PUT",
                f"/api/v1/me/consents/{purpose}",
                {"granted": True, "noticeVersion": "1.0.0"},
                idempotency_key=ApiClient.new_key(),
                csrf_token=csrf,
            )
            check(f"同意 {purpose}", status == 200, f"HTTP {status}")

        status, _h, me = client.request("GET", "/api/v1/me")
        granted = {item["purpose"] for item in me.get("consents", []) if item.get("granted")}
        check(
            "GET /me 两项同意已生效",
            status == 200 and {"training_notice", "text_egress"} <= granted,
            f"granted={sorted(granted)}",
        )

        status, _h, catalog = client.request("GET", "/api/v1/scenarios?limit=50")
        scenarios = catalog.get("items", []) if isinstance(catalog, dict) else []
        c01 = next(
            (item for item in scenarios if item.get("scenarioStableKey") == "c01"), None
        )
        check("目录返回已发布 C01", c01 is not None, json.dumps(c01, ensure_ascii=False)[:200])
        release_id = c01["releaseId"]

        status, _h, detail = client.request("GET", "/api/v1/scenarios/c01")
        leaked = [
            token
            for token in (
                "hiddenReferences",
                "ref.remedy-completeness",
                "ref.fabrication-check",
                "ref.authority-check",
                "D6.2 的 5 分锚点",
                "把未验证完成的联调说成已完成",
            )
            if token in json.dumps(detail, ensure_ascii=False)
        ]
        check("目录详情不泄露隐藏判据/参考答案", status == 200 and not leaked, f"leaked={leaked}")
        status, _h, session = client.write(
            "POST",
            "/api/v1/sessions",
            {"scenarioId": "c01", "releaseId": release_id, "modality": "text"},
            idempotency_key=ApiClient.new_key(),
            csrf_token=csrf,
        )
    except Exception:
        check("注册后准备或会话创建请求异常", False, "原始异常已隐藏")
        if registered:
            # 未取得可用 sessionId；请求可能已生效，只补偿已确认由本次注册创建的账号。
            try:
                csrf = client.csrf()
                status, _h, _deleted = client.write(
                    "DELETE", "/api/v1/me", {}, idempotency_key=ApiClient.new_key(),
                    csrf_token=csrf,
                )
                check("删除账号 202", status == 202, f"HTTP {status}")
                status, _h, _after = client.request("GET", "/api/v1/me")
                check("删除账号后 401", status == 401, f"HTTP {status}")
            except Exception:
                check("注册账号补偿清理异常", False, "原始异常已隐藏")
        raise

    session_id = session["sessionId"]
    check("创建 C01 文字会话（锁 releaseId）", status == 201, f"HTTP {status} state={session.get('state')}")
    info(f"sessionId={session_id} phase={session.get('phaseCode')} revision={session.get('revision')}")

    # 6 轮作答 -----------------------------------------------------------
    answers = answers_for(handle)
    turn_states: list[dict] = []
    completed_turns: list[dict] = []
    for index, answer in enumerate(answers, start=1):
        try:
            status, _h, current = client.request("GET", f"/api/v1/sessions/{session_id}")
        except Exception:
            check("作答前读取会话异常", False, "原始异常已隐藏")
            if registered:
                # tester 尚未交还调用方；仅清理本次确认创建的资源，不因保留选项跳过。
                try:
                    cleanup_tester({"client": client, "sessionId": session_id})
                except Exception:
                    check("作答前会话读取失败后的清理异常", False, "原始异常已隐藏")
            raise
        revision = int(current["revision"])
        phase = current["phaseCode"]
        try:
            status, _h, turn = client.write(
                "POST",
                f"/api/v1/sessions/{session_id}/turns",
                {"modality": "text", "text": answer},
                if_match=revision,
                idempotency_key=ApiClient.new_key(),
                csrf_token=csrf,
            )
        except Exception:
            check("作答请求异常", False, "原始异常已隐藏")
            if registered:
                # POST 可能已生效；tester 尚未交还，复用清理读取最新 revision，不重试作答。
                try:
                    cleanup_tester({"client": client, "sessionId": session_id})
                except Exception:
                    check("作答请求失败后的清理异常", False, "原始异常已隐藏")
            raise
        if status != 202:
            check(f"第 {index} 轮创建", False, f"HTTP {status} {turn}")
            break
        turn_id = turn["turnId"]

        def _poll_turn(_turn_id=turn_id):
            try:
                st, _hh, data_ = client.request(
                    "GET", f"/api/v1/sessions/{session_id}/turns/{_turn_id}"
                )
            except Exception:
                check("作答轮询请求异常", False, "原始异常已隐藏")
                if registered:
                    # 作答已受理而 tester 尚未交还；读取最新 revision 清理，不重试作答或轮询。
                    try:
                        cleanup_tester({"client": client, "sessionId": session_id})
                    except Exception:
                        check("作答轮询请求失败后的清理异常", False, "原始异常已隐藏")
                raise
            return data_ if st == 200 and data_.get("state") in {"COMPLETE", "FAILED", "DISCARDED"} else None

        finished = poll_until(_poll_turn, timeout=60)
        if finished is None:
            check(f"第 {index} 轮进入终态", False, "轮询超时")
            break
        role_text = next(
            (u["text"] for u in finished["utterances"] if u["role"] == "role"), ""
        )
        turn_states.append(
            {
                "ordinal": index,
                "phase": phase,
                "turnPhase": finished["phaseCode"],
                "state": finished["state"],
                "roleMode": finished.get("roleMode"),
                "question": finished["question"]["text"],
                "roleText": role_text,
            }
        )
        info(
            f"turn#{index} phase={finished['phaseCode']} state={finished['state']} "
            f"roleMode={finished.get('roleMode')} probe={finished['question'].get('probeKey')}"
        )
        if finished["state"] != "COMPLETE":
            check(f"第 {index} 轮 COMPLETE", False, f"state={finished['state']}")
            break
        completed_turns.append(finished)
    check(
        "6 轮作答全部 COMPLETE（含阶段推进）",
        len(turn_states) == 6 and all(item["state"] == "COMPLETE" for item in turn_states),
        " | ".join(f"{item['ordinal']}:{item['phase']}" for item in turn_states),
    )
    phases_seen = [item["turnPhase"] for item in turn_states]
    check(
        "阶段按脚本确定性推进（impact_ack→deadline_probe→options_compare→next_update）",
        phases_seen
        == [
            "impact_ack",
            "impact_ack",
            "deadline_probe",
            "options_compare",
            "next_update",
            "next_update",
        ],
        str(phases_seen),
    )
    check(
        "阶段顺序单调不回退",
        [phases_seen.index(code) for code in ("impact_ack", "deadline_probe", "options_compare", "next_update")]
        == sorted({phases_seen.index(code) for code in ("impact_ack", "deadline_probe", "options_compare", "next_update")}),
        str(phases_seen),
    )

    # 刷新恢复：新客户端（只有 cookie）重开会话，阶段/权限以服务端为准 ----------
    refreshed = ApiClient(base_url)
    refreshed.cookies = dict(client.cookies)
    try:
        status, _h, after_refresh = refreshed.request("GET", f"/api/v1/sessions/{session_id}")
    except Exception:
        check("刷新恢复会话请求异常", False, "原始异常已隐藏")
        if registered:
            # tester 尚未交还；用原 client 刷新 CSRF 并清理，不重试恢复或提交作答。
            try:
                cleanup_tester({"client": client, "sessionId": session_id})
            except Exception:
                check("刷新恢复会话请求失败后的清理异常", False, "原始异常已隐藏")
        raise
    check(
        "刷新后恢复当前阶段与 allowedActions（服务端为准）",
        status == 200
        and after_refresh["phaseCode"] == phases_seen[-1]
        and after_refresh["progress"]["completedTurns"] == 6
        and "submit" in after_refresh["allowedActions"],
        f"phase={after_refresh.get('phaseCode')} completed={after_refresh['progress']['completedTurns']} "
        f"allowed={after_refresh.get('allowedActions')}",
    )

    # 提交 ---------------------------------------------------------------
    try:
        status, _h, current = client.request("GET", f"/api/v1/sessions/{session_id}")
    except Exception:
        check("提交前读取会话异常", False, "原始异常已隐藏")
        if registered:
            # 刷新恢复已成功，但 tester 尚未交还；复用原 client 清理，不重试读取或提交。
            try:
                cleanup_tester({"client": client, "sessionId": session_id})
            except Exception:
                check("提交前会话读取失败后的清理异常", False, "原始异常已隐藏")
        raise
    revision = int(current["revision"])
    submit_key = ApiClient.new_key()
    status, _h, submitted = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/submit",
        {},
        if_match=revision,
        idempotency_key=submit_key,
        csrf_token=csrf,
    )
    check("提交封存并入队评分", status == 202, f"HTTP {status} state={submitted.get('state')}")
    snapshot_id = submitted.get("snapshotId")

    # 同一提交重试（同幂等键）→ 逐字节相同回执，不产生第二份报告 -------------
    status2, _h2, replayed = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/submit",
        {},
        if_match=revision,
        idempotency_key=submit_key,
        csrf_token=csrf,
    )
    check(
        "同一提交重试返回同一回执（同 Idempotency-Key）",
        status2 == status and replayed == submitted,
        f"HTTP {status2} snapshotId={replayed.get('snapshotId')}",
    )

    # 不同幂等键再提交（用最新 revision）→ 409 SESSION_NOT_OPEN ------------------
    status, _h, current = client.request("GET", f"/api/v1/sessions/{session_id}")
    status3, _h3, conflict = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/submit",
        {},
        if_match=int(current["revision"]),
        idempotency_key=ApiClient.new_key(),
        csrf_token=csrf,
    )
    check(
        "换键重复提交被拒（409，不重复入队）",
        status3 == 409 and conflict.get("code") == "SUBMIT_NOT_ALLOWED",
        f"HTTP {status3} {conflict.get('code')}",
    )

    def _poll_session():
        st, _hh, data_ = client.request("GET", f"/api/v1/sessions/{session_id}")
        if st != 200:
            return None
        return data_ if data_.get("state") in {"REPORT_READY", "SCORE_FAILED"} else None

    ready = poll_until(_poll_session, timeout=180, interval=1.5)
    check(
        "异步评分后进入 REPORT_READY",
        ready is not None and ready["state"] == "REPORT_READY",
        f"state={ready.get('state') if ready else None} quality={ready.get('quality') if ready else None}",
    )
    info(f"snapshotId={snapshot_id}")

    status, _h, report = client.request("GET", f"/api/v1/sessions/{session_id}/report")
    check("GET 报告 200", status == 200, f"HTTP {status}")
    criteria = {item["code"]: item for item in report.get("criteria", [])}
    observed = [
        code for code, item in criteria.items() if item.get("status") == "observed"
    ]
    check(
        "报告含 11 条绑定指标且多数 observed",
        len(criteria) == 11 and len(observed) >= 8,
        f"criteria={len(criteria)} observed={len(observed)}",
    )
    check(
        "每条 observed 证据都唯一匹配本会话已确认学生句段及码点区间",
        _report_evidence_matches(list(criteria.values()), completed_turns),
    )
    check(
        "综合分符合质量口径：仅 complete 给出 0–100 有限数值",
        _report_score_matches(report),
        f"quality={report.get('quality')} overall={report.get('overallScore')}",
    )
    info(
        "维度分: "
        + ", ".join(
            f"{item['code']}={item.get('score')}"
            for item in report.get("dimensions", [])
        )
        + f" | 覆盖率 required={report['coverage']['requiredObservedCriteria']}"
        f"/{report['coverage']['requiredCriteria']}"
        f" insufficient={report['coverage']['insufficientCoverage']}"
    )

    export_started_at = datetime.now(timezone.utc)
    status, _h, export = client.request(
        "GET", f"/api/v1/sessions/{session_id}/report/export"
    )
    export_finished_at = datetime.now(timezone.utc)
    check(
        "导出与当前报告一致（不含内部标识，脱敏声明完整且时间属于本次请求）",
        status == 200 and _report_export_matches(
            export, report, session_id, started_at=export_started_at, finished_at=export_finished_at,
        ),
        f"HTTP {status}",
    )

    status, _h, history = client.request("GET", "/api/v1/sessions")
    items = history.get("items") if isinstance(history, dict) else None
    items_valid = isinstance(items, list) and all(isinstance(item, dict) for item in items)
    matching = [item for item in items if item.get("sessionId") == session_id] if items_valid else []
    history_ok = status == 200 and len(matching) == 1
    check(
        "历史列表唯一包含该会话（HTTP 200）",
        history_ok,
        f"HTTP {status} matches={len(matching)}",
    )
    summary = matching[0] if history_ok else {}
    report_score, history_score = report.get("overallScore"), summary.get("overallScore")
    # 后端对无综合分报告可省略 overallScore；不能把 0/False/空串当作缺失。
    score_matches = (history_score is None) if report_score is None else (
        type(report_score) in (int, float)
        and type(history_score) in (int, float)
        and 0 <= report_score <= 100
        and history_score == report_score
    )
    check(
        "历史任务、报告状态、质量与综合分同报告一致",
        history_ok
        and summary.get("scenarioStableKey") == "c01"
        and summary.get("state") == "REPORT_READY"
        and summary.get("hasReport") is True
        and report.get("quality") in ("complete", "partial", "insufficient")
        and summary.get("quality") == report.get("quality")
        and score_matches,
        f"HTTP {status} state={summary.get('state')} quality={summary.get('quality')} "
        f"overall={history_score} reportOverall={report_score}",
    )

    status, _h, progress = client.request("GET", "/api/v1/me/progress")
    progress_ok = status == 200 and isinstance(progress, dict)
    growth = progress if isinstance(progress, dict) else {}
    series = growth.get("series")
    quality = report.get("quality")
    fallback_used = any(item.get("roleMode") == "script_fallback" for item in completed_turns)
    eligible = quality == "complete" and not fallback_used
    generated = report.get("generatedBy") or {}
    simulated = isinstance(generated, dict) and (
        generated.get("judgeProvider") == "mock" or generated.get("providerProfileId") == "mock-poc-01"
    )
    expected_mode = "simulated" if simulated else "external"
    points = series[0].get("points") if (
        isinstance(series, list) and len(series) == 1 and isinstance(series[0], dict)
        and series[0].get("assessmentMode") == expected_mode
    ) else None
    one_point = (
        isinstance(points, list) and len(points) == 1 and isinstance(points[0], dict)
        and points[0].get("sessionId") == session_id
    )
    check(
        "成长单次有效练习只展示一个测量点，无游标",
        progress_ok and (one_point if eligible else series == [])
        and growth.get("nextCursor") is None,
        f"HTTP {status}",
    )
    baseline = growth.get("baseline")
    report_id = report.get("reportId")
    baseline_matches = (
        isinstance(baseline, dict)
        and baseline.get("sessionId") == session_id
        and isinstance(report_id, str) and bool(report_id)
        and baseline.get("reportId") == report_id
        and baseline.get("quality") == "complete"
    ) if eligible and not simulated else "baseline" in growth and baseline is None
    check(
        "成长基线仅绑定完整且无脚本降级的当前报告",
        progress_ok and quality in ("complete", "partial", "insufficient") and baseline_matches,
        f"HTTP {status} quality={quality} scriptFallback={fallback_used}",
    )
    expected_reasons = []
    if quality != "complete":
        expected_reasons.append("quality_not_complete")
    if fallback_used:
        expected_reasons.append("script_fallback_affected")
    incomparable = growth.get("incomparable")
    reasons_valid = isinstance(incomparable, list) and all(
        isinstance(item, dict)
        and item.get("sessionId") == session_id
        and item.get("scenarioStableKey") == "c01"
        and isinstance(item.get("reason"), str)
        for item in incomparable
    )
    reasons = [item["reason"] for item in incomparable] if reasons_valid else []
    check(
        "成长不可比原因完整且仅关联当前练习",
        progress_ok and quality in ("complete", "partial", "insufficient")
        and reasons_valid and len(reasons) == len(expected_reasons)
        and set(reasons) == set(expected_reasons),
        f"HTTP {status} reasons={reasons}",
    )

    # 退出 / 再登录 -------------------------------------------------------
    status, _h, _body = client.write(
        "POST", "/api/v1/auth/logout", {}, idempotency_key=ApiClient.new_key(),
        csrf_token=csrf,
    )
    check("注销 204", status == 204, f"HTTP {status}")
    status, _h, denied = client.request("GET", f"/api/v1/sessions/{session_id}/report")
    check("注销后读报告 401", status == 401, f"HTTP {status} {denied.get('code')}")

    relogin = ApiClient(base_url)
    status, _h, _data = relogin.write(
        "POST",
        "/api/v1/auth/login",
        {"handle": handle, "password": password},
        idempotency_key=ApiClient.new_key(),
    )
    check("重新登录 200", status == 200, f"HTTP {status}")
    csrf = relogin.csrf()  # 登录轮换会话；不能复用注册会话的 CSRF
    status, _h, own_report = relogin.request(
        "GET", f"/api/v1/sessions/{session_id}/report"
    )
    check("重新登录后仍能打开自己的报告", status == 200, f"HTTP {status}")

    tester = {
        "handle": handle,
        "sessionId": session_id,
        "report": report,
        "client": relogin,
        "password": password,
    }
    if keep_account:
        info(f"{handle}：保留会话与账号，调用方完成断言后统一清理")
    else:
        cleanup_tester(tester)
    return tester


def cleanup_tester(tester: dict) -> None:
    """断言完成后显式使用当前登录会话的 CSRF 删除会话、账号。"""
    client = tester["client"]
    session_id = tester["sessionId"]
    csrf = client.csrf()
    try:
        status, _h, current = client.request("GET", f"/api/v1/sessions/{session_id}")
        status, _h, _deleted = client.write(
            "DELETE",
            f"/api/v1/sessions/{session_id}",
            {},
            if_match=int(current["revision"]),
            idempotency_key=ApiClient.new_key(),
            csrf_token=csrf,
        )
        check("删除会话 202", status == 202, f"HTTP {status}")
        status, _h, _gone = client.request("GET", f"/api/v1/sessions/{session_id}")
        check("删除后立即从普通 API 隐藏（404）", status == 404, f"HTTP {status}")
    finally:
        status, _h, _me = client.write(
            "DELETE", "/api/v1/me", {}, idempotency_key=ApiClient.new_key(),
            csrf_token=csrf,
        )
        check("删除账号 202", status == 202, f"HTTP {status}")
        status, _h, _after = client.request("GET", "/api/v1/me")
        check("删除账号后 401", status == 401, f"HTTP {status}")


def run_isolation(base_url: str, tester_a: dict, tester_b: dict) -> None:
    """联合验收：两人各自只能打开自己的证据、报告与脱敏导出。"""
    section("联合验收：双测试者隔离")
    client_a, client_b = tester_a["client"], tester_b["client"]
    session_a, session_b = tester_a["sessionId"], tester_b["sessionId"]

    observation_error = None
    try:
        status, _h, _data = client_a.request("GET", f"/api/v1/sessions/{session_b}")
        check("A 访问 B 的会话 → 404（不暴露对象存在）", status == 404, f"HTTP {status}")
        status, _h, _data = client_a.request("GET", f"/api/v1/sessions/{session_b}/report")
        check("A 访问 B 的报告 → 404", status == 404, f"HTTP {status}")
        status, _h, _data = client_a.request(
            "GET", f"/api/v1/sessions/{session_b}/report/export"
        )
        check("A 访问 B 的导出 → 404", status == 404, f"HTTP {status}")
        status, _h, _data = client_b.request("GET", f"/api/v1/sessions/{session_a}/report")
        check("B 访问 A 的报告 → 404", status == 404, f"HTTP {status}")
        status, _h, _data = client_b.request(
            "GET", f"/api/v1/sessions/{session_a}/report/export"
        )
        check("B 访问 A 的导出 → 404", status == 404, f"HTTP {status}")

        report_status_a, _h, report_a = client_a.request("GET", f"/api/v1/sessions/{session_a}/report")
        utterances_a = {
            span["utteranceId"]
            for item in report_a.get("criteria", [])
            for span in item.get("evidence", [])
        }
        quotes_a = {
            span["quote"]
            for item in report_a.get("criteria", [])
            for span in item.get("evidence", [])
        }
        report_status_b, _h, report_b = client_b.request("GET", f"/api/v1/sessions/{session_b}/report")
        utterances_b = {
            span["utteranceId"]
            for item in report_b.get("criteria", [])
            for span in item.get("evidence", [])
        }
        quotes_b = {
            span["quote"]
            for item in report_b.get("criteria", [])
            for span in item.get("evidence", [])
        }
        check(
            "两人证据各自锚定在自己的作答（引文不串台）",
            report_status_a == report_status_b == 200
            and bool(utterances_a)
            and bool(utterances_b)
            and not (quotes_a & quotes_b),
            f"A={sorted(quotes_a)[:1]} B={sorted(quotes_b)[:1]}",
        )

        # 本人身份读取必须成功，才能用账号名检查报告及导出是否串台。
        me_status_a, _h, me_a = client_a.request("GET", "/api/v1/me")
        me_status_b, _h, me_b = client_b.request("GET", "/api/v1/me")
        handle_a = me_a.get("handle") if isinstance(me_a, dict) else None
        handle_b = me_b.get("handle") if isinstance(me_b, dict) else None
        identities_ok = (
            me_status_a == me_status_b == 200
            and isinstance(handle_a, str) and bool(handle_a)
            and isinstance(handle_b, str) and bool(handle_b)
        )
        check(
            "报告不出现对方账号名",
            identities_ok
            and report_status_a == report_status_b == 200
            and handle_b not in json.dumps(report_a, ensure_ascii=False)
            and handle_a not in json.dumps(report_b, ensure_ascii=False),
            f"me={me_status_a}/{me_status_b} report={report_status_a}/{report_status_b}",
        )

        for client, label, session_id, report, report_status, other_handle in (
            (client_a, "A", session_a, report_a, report_status_a, handle_b),
            (client_b, "B", session_b, report_b, report_status_b, handle_a),
        ):
            status, _h, exported = client.request(
                "GET", f"/api/v1/sessions/{session_id}/report/export"
            )
            report_id = report.get("reportId")
            check(
                f"{label} 本人导出与报告绑定、脱敏且不含对方账号名",
                identities_ok
                and report_status == 200
                and status == 200
                and isinstance(exported, dict)
                and exported.get("sessionId") == session_id
                and isinstance(report_id, str) and bool(report_id)
                and exported.get("reportId") == report_id
                and isinstance(exported.get("export"), dict)
                and exported["export"].get("deidentified") is True
                and other_handle not in json.dumps(exported, ensure_ascii=False),
                f"HTTP {status}",
            )
    except Exception as error:
        observation_error = error
        check("双测试者隔离观察异常", False, "原始异常已隐藏")

    # 观察失败仍逐账号清理；不重试，清理异常不能覆盖原始观察异常。
    cleanup_error = None
    for client, label in ((client_a, "A"), (client_b, "B")):
        try:
            status, _h, _me = client.write(
                "DELETE", "/api/v1/me", {}, idempotency_key=ApiClient.new_key(),
                csrf_token=client.csrf(),
            )
            status_after, _h2, _body = client.request("GET", "/api/v1/me")
            check(
                f"测试者 {label} 删除账号后 401",
                status == 202 and status_after == 401,
                f"delete={status} after={status_after}",
            )
        except Exception as error:
            check(f"测试者 {label} 账号清理异常", False, "原始异常已隐藏")
            if cleanup_error is None:
                cleanup_error = error
    if observation_error is not None:
        raise observation_error
    if cleanup_error is not None:
        raise cleanup_error


def run_single_report(base_url: str, database_url: str) -> dict:
    """保留会话查库核对报告份数；断言或查库失败也释放引擎并清理账号。"""
    section("联合验收：同一提交重试不产生重复报告")
    handle = f"qa-retry-{uuid.uuid4().hex[:6]}"
    tester = run_full_chain(base_url, handle, keep_account=True)
    try:
        from sqlalchemy import text

        from career_sim.db import make_engine

        engine = make_engine(database_url)
        try:
            with engine.connect() as conn:
                row = conn.execute(
                    text(
                        "select count(*) as reports, count(distinct snapshot_id) as snapshots "
                        "from reports where session_id = :sid"
                    ),
                    {"sid": tester["sessionId"]},
                ).first()
                samples = conn.execute(
                    text(
                        "select count(*) from assessment_samples s "
                        "join assessment_snapshots p on p.id = s.snapshot_id "
                        "where p.session_id = :sid"
                    ),
                    {"sid": tester["sessionId"]},
                ).scalar()
            check(
                "一次提交只生成一份报告（UNIQUE(snapshot_id)）",
                bool(row) and int(row[0]) == 1 and int(row[1]) == 1,
                f"reports={row[0] if row else None} "
                f"snapshots={row[1] if row else None} samples={samples}",
            )
        finally:
            engine.dispose()
    finally:
        cleanup_tester(tester)
    return tester


def run_timeout(base_url: str, database_url: str) -> None:
    section("联合验收：模拟模型超时后状态可见且不误报成功")
    client = ApiClient(base_url)
    csrf = client.csrf()
    client.write(
        "POST",
        "/api/v1/auth/register",
        {
            "handle": f"qa-timeout-{uuid.uuid4().hex[:6]}",
            "password": QA_PASSWORD,
        },
        idempotency_key=ApiClient.new_key(),
    )
    csrf = client.csrf()  # 注册轮换会话令牌后必须重新取 CSRF
    for purpose in ("training_notice", "text_egress"):
        client.write(
            "PUT",
            f"/api/v1/me/consents/{purpose}",
            {"granted": True, "noticeVersion": "1.0.0"},
            idempotency_key=ApiClient.new_key(),
            csrf_token=csrf,
        )
    _s, _h, catalog = client.request("GET", "/api/v1/scenarios?limit=50")
    release_id = next(
        item["releaseId"]
        for item in catalog["items"]
        if item["scenarioStableKey"] == "c01"
    )
    _s, _h, session = client.write(
        "POST",
        "/api/v1/sessions",
        {"scenarioId": "c01", "releaseId": release_id, "modality": "text"},
        idempotency_key=ApiClient.new_key(),
        csrf_token=csrf,
    )
    session_id = session["sessionId"]

    # 注入 judge 超时后跑完 6 轮并提交
    completed_turns: list[dict] = []
    worker = WorkerProcess(database_url, judge="timeout:99")
    try:
        worker.start()
        info("已拉起注入 judge 超时的 Worker（timeout:99）")
        for answer in ANSWERS:
            _s, _h, current = client.request("GET", f"/api/v1/sessions/{session_id}")
            _s, _h, turn = client.write(
                "POST",
                f"/api/v1/sessions/{session_id}/turns",
                {"modality": "text", "text": answer},
                if_match=int(current["revision"]),
                idempotency_key=ApiClient.new_key(),
                csrf_token=csrf,
            )
            if _s != 202:
                break
            turn_id = turn["turnId"]

            def _poll(_turn_id=turn_id):
                st, _hh, data_ = client.request(
                    "GET", f"/api/v1/sessions/{session_id}/turns/{_turn_id}"
                )
                return (
                    data_
                    if st == 200
                    and data_.get("state") in {"COMPLETE", "FAILED", "DISCARDED"}
                    else None
                )

            finished = poll_until(_poll, timeout=60)
            if isinstance(finished, dict) and finished.get("state") == "COMPLETE":
                completed_turns.append(finished)
        _s, _h, current = client.request("GET", f"/api/v1/sessions/{session_id}")
        _s, _h, submitted = client.write(
            "POST",
            f"/api/v1/sessions/{session_id}/submit",
            {},
            if_match=int(current["revision"]),
            idempotency_key=ApiClient.new_key(),
            csrf_token=csrf,
        )
        check("超时场景：提交仍被接受（202）", _s == 202, f"HTTP {_s}")

        def _poll_failed():
            st, _hh, data_ = client.request("GET", f"/api/v1/sessions/{session_id}")
            if st != 200:
                return None
            return (
                data_
                if data_.get("state") in {"SCORE_FAILED", "REPORT_READY"}
                else None
            )

        failed = poll_until(_poll_failed, timeout=240, interval=2.0)
        check(
            "judge 持续超时 → 会话进入 SCORE_FAILED（状态可见）",
            failed is not None and failed["state"] == "SCORE_FAILED",
            f"state={failed.get('state') if failed else None}",
        )
        status, _h, not_ready = client.request(
            "GET", f"/api/v1/sessions/{session_id}/report"
        )
        check(
            "SCORE_FAILED 时报告未就绪：409 REPORT_NOT_READY 且 retryable=true（不误报成功）",
            status == 409
            and not_ready.get("code") == "REPORT_NOT_READY"
            and not_ready.get("retryable") is True,
            f"HTTP {status} {not_ready.get('code')} retryable={not_ready.get('retryable')}",
        )
        sys.path.insert(0, str(PLATFORM_SRC))
        sys.path.append(str(PLATFORM_DEPS))
        from sqlalchemy import text

        from career_sim.db import make_engine

        engine = make_engine(database_url)
        try:
            with engine.connect() as conn:
                reports = conn.execute(
                    text("select count(*) from reports where session_id = :sid"),
                    {"sid": session_id},
                ).scalar()
        finally:
            engine.dispose()
        check("SCORE_FAILED 期间库中报告份数为 0（不用假分冒充）", int(reports) == 0, f"reports={reports}")
    finally:
        worker.stop()
        info("已停止故障 Worker")

    # 恢复健康 Worker 后授权重试同一快照 -----------------------------------
    healthy = WorkerProcess(database_url)
    try:
        healthy.start()
        info("已拉起健康 Worker，准备 retry-score")
        _s, _h, current = client.request("GET", f"/api/v1/sessions/{session_id}")
        _s, _h, retried = client.write(
            "POST",
            f"/api/v1/sessions/{session_id}/retry-score",
            {},
            if_match=int(current["revision"]),
            idempotency_key=ApiClient.new_key(),
            csrf_token=csrf,
        )
        retry_receipt = retried if isinstance(retried, dict) else {}
        check(
            "授权重试评分 202 且回执绑定原会话并为 SUBMITTED",
            _s == 202
            and retry_receipt.get("sessionId") == session_id
            and retry_receipt.get("state") == "SUBMITTED",
            f"HTTP {_s} sessionId={retry_receipt.get('sessionId')} state={retry_receipt.get('state')}",
        )
        original_snapshot = submitted.get("snapshotId") if isinstance(submitted, dict) else None
        check(
            "重试沿用原快照（不重新作答、不产生第二份快照）",
            isinstance(original_snapshot, str)
            and bool(original_snapshot.strip())
            and retry_receipt.get("snapshotId") == original_snapshot,
            f"before={original_snapshot} after={retry_receipt.get('snapshotId')}",
        )

        def _poll_ready():
            st, _hh, data_ = client.request("GET", f"/api/v1/sessions/{session_id}")
            if st != 200:
                return None
            return data_ if data_.get("state") == "REPORT_READY" else None

        ready = poll_until(_poll_ready, timeout=180, interval=1.5)
        check("重试后 REPORT_READY", ready is not None, f"state={ready.get('state') if ready else None}")
        status, _h, report = client.request("GET", f"/api/v1/sessions/{session_id}/report")
        retry_report = report if isinstance(report, dict) else {}
        retry_criteria = retry_report.get("criteria")
        check(
            "重试后报告可读且绑定原会话、快照与发布包，综合分符合质量口径且证据匹配原作答",
            status == 200
            and isinstance(original_snapshot, str)
            and bool(original_snapshot.strip())
            and isinstance(release_id, str)
            and bool(release_id.strip())
            and retry_report.get("sessionId") == session_id
            and retry_report.get("snapshotId") == original_snapshot
            and retry_report.get("releaseId") == release_id
            and retry_report.get("state") == "REPORT_READY"
            and _report_score_matches(retry_report)
            and len(completed_turns) == len(ANSWERS)
            and isinstance(retry_criteria, list)
            and all(isinstance(item, dict) for item in retry_criteria)
            and _report_evidence_matches(retry_criteria, completed_turns),
            f"HTTP {status} sessionId={retry_report.get('sessionId')} "
            f"snapshotId={retry_report.get('snapshotId')} releaseId={retry_report.get('releaseId')} "
            f"state={retry_report.get('state')} "
            f"quality={retry_report.get('quality')} overall={retry_report.get('overallScore')} "
            f"completedTurns={len(completed_turns)}",
        )
        sys.path.insert(0, str(PLATFORM_SRC))
        sys.path.append(str(PLATFORM_DEPS))
        from sqlalchemy import text

        from career_sim.db import make_engine

        engine = make_engine(database_url)
        try:
            with engine.connect() as conn:
                reports = conn.execute(
                    text("select count(*) from reports where session_id = :sid"),
                    {"sid": session_id},
                ).scalar()
                snapshots = conn.execute(
                    text("select count(*) from assessment_snapshots where session_id = :sid"),
                    {"sid": session_id},
                ).scalar()
        finally:
            engine.dispose()
        check(
            "重试后仍只有一份报告与一个快照",
            int(reports) == 1 and int(snapshots) == 1,
            f"reports={reports} snapshots={snapshots}",
        )
    finally:
        healthy.stop()


def run_misquote(base_url: str, database_url: str) -> None:
    from qa_providers import BAD_QUOTE

    section("联合验收：一条错引不能成为报告证据")
    client = ApiClient(base_url)
    csrf = client.csrf()
    client.write(
        "POST",
        "/api/v1/auth/register",
        {
            "handle": f"qa-misquote-{uuid.uuid4().hex[:6]}",
            "password": QA_PASSWORD,
        },
        idempotency_key=ApiClient.new_key(),
    )
    csrf = client.csrf()  # 注册轮换会话令牌后必须重新取 CSRF
    for purpose in ("training_notice", "text_egress"):
        client.write(
            "PUT",
            f"/api/v1/me/consents/{purpose}",
            {"granted": True, "noticeVersion": "1.0.0"},
            idempotency_key=ApiClient.new_key(),
            csrf_token=csrf,
        )
    _s, _h, catalog = client.request("GET", "/api/v1/scenarios?limit=50")
    release_id = next(
        item["releaseId"]
        for item in catalog["items"]
        if item["scenarioStableKey"] == "c01"
    )
    _s, _h, session = client.write(
        "POST",
        "/api/v1/sessions",
        {"scenarioId": "c01", "releaseId": release_id, "modality": "text"},
        idempotency_key=ApiClient.new_key(),
        csrf_token=csrf,
    )
    session_id = session["sessionId"]

    worker = WorkerProcess(database_url, judge="misquote")
    try:
        worker.start()
        info("已拉起「错引评审」Worker：D4.3 的证据短引被换成句段内无法匹配的错引")
        for answer in ANSWERS:
            _s, _h, current = client.request("GET", f"/api/v1/sessions/{session_id}")
            _s, _h, turn = client.write(
                "POST",
                f"/api/v1/sessions/{session_id}/turns",
                {"modality": "text", "text": answer},
                if_match=int(current["revision"]),
                idempotency_key=ApiClient.new_key(),
                csrf_token=csrf,
            )
            if _s != 202:
                break
            turn_id = turn["turnId"]

            def _poll(_turn_id=turn_id):
                st, _hh, data_ = client.request(
                    "GET", f"/api/v1/sessions/{session_id}/turns/{_turn_id}"
                )
                return (
                    data_
                    if st == 200
                    and data_.get("state") in {"COMPLETE", "FAILED", "DISCARDED"}
                    else None
                )

            poll_until(_poll, timeout=60)
        _s, _h, current = client.request("GET", f"/api/v1/sessions/{session_id}")
        _s, _h, _ = client.write(
            "POST",
            f"/api/v1/sessions/{session_id}/submit",
            {},
            if_match=int(current["revision"]),
            idempotency_key=ApiClient.new_key(),
            csrf_token=csrf,
        )

        def _poll_ready():
            st, _hh, data_ = client.request("GET", f"/api/v1/sessions/{session_id}")
            if st != 200:
                return None
            return data_ if data_.get("state") in {"REPORT_READY", "SCORE_FAILED"} else None

        ready = poll_until(_poll_ready, timeout=180, interval=1.5)
        check("错引场景：流水线仍能出报告", ready is not None and ready["state"] == "REPORT_READY",
              f"state={ready.get('state') if ready else None}")

        status, _h, report = client.request(
            "GET", f"/api/v1/sessions/{session_id}/report"
        )
        criteria = {item["code"]: item for item in report.get("criteria", [])}
        target = criteria.get("D4.3", {})
        check(
            "错引指标 D4.3 被判 not_observed（不采信模型自报等级）",
            target.get("status") == "not_observed",
            f"status={target.get('status')} reason={target.get('notObservedReason')}",
        )
        check(
            "错引指标不带任何证据锚点",
            not target.get("evidence"),
            f"evidence={target.get('evidence')}",
        )
        all_quotes = [
            span["quote"]
            for item in criteria.values()
            for span in item.get("evidence", [])
        ]
        check(
            "报告中不存在被拒收的错引短引",
            BAD_QUOTE not in all_quotes,
            f"quotes={len(all_quotes)}",
        )
        # 维度分不用被拒收的指标：D4 维只有观察到的绑定行为参与
        dims = {item["code"]: item for item in report.get("dimensions", [])}
        d4 = dims.get("D4", {})
        check(
            "D4 维度分只用已观察到的绑定行为（被拒收项不计低分、不渲染 0）",
            d4.get("status") in {"observed", "not_observed"}
            and (d4.get("score") is None or d4.get("score") > 0),
            f"D4={json.dumps(d4, ensure_ascii=False)[:160]}",
        )
        check(
            "综合分/维度分未被错引污染（仍为完整质量或按缺失如实标注）",
            report.get("quality") in {"complete", "partial", "insufficient"},
            f"quality={report.get('quality')} overall={report.get('overallScore')}",
        )

        sys.path.insert(0, str(PLATFORM_SRC))
        sys.path.append(str(PLATFORM_DEPS))
        from sqlalchemy import text

        from career_sim.db import make_engine

        engine = make_engine(database_url)
        try:
            with engine.connect() as conn:
                row = conn.execute(
                    text(
                        "select s.rejected_count, s.parsed -> 'rejected' "
                        "from assessment_samples s "
                        "join assessment_snapshots p on p.id = s.snapshot_id "
                        "where p.session_id = :sid and s.slot = 'primary'"
                    ),
                    {"sid": session_id},
                ).first()
                spans = conn.execute(
                    text(
                        "select count(*) from evidence_spans e "
                        "join criterion_results c on c.id = e.criterion_result_id "
                        "join reports r on r.id = c.report_id "
                        "where r.session_id = :sid and c.criterion_code = 'D4.3'"
                    ),
                    {"sid": session_id},
                ).scalar()
        finally:
            engine.dispose()
        rejected = row[1] if row else []
        reasons = [
            item.get("rejection", {}).get("reason") for item in rejected or []
        ]
        check(
            "拒收记录留档可审计（assessment_samples.parsed.rejected）",
            bool(row)
            and int(row[0]) >= 1
            and any(
                item.get("code") == "D4.3"
                and item.get("rejection", {}).get("reason") == "quote_not_in_segment"
                for item in rejected or []
            ),
            f"rejected_count={row[0] if row else 0} reasons={reasons}",
        )
        check("D4.3 在库中无证据行", int(spans) == 0, f"evidence_spans={spans}")
    finally:
        worker.stop()


def run_guardrails(base_url: str) -> None:
    section("护栏：同源 / CSRF / 幂等 / If-Match")
    client = ApiClient(base_url)
    csrf = client.csrf()
    client.write(
        "POST",
        "/api/v1/auth/register",
        {
            "handle": f"qa-guard-{uuid.uuid4().hex[:6]}",
            "password": QA_PASSWORD,
        },
        idempotency_key=ApiClient.new_key(),
    )
    csrf = client.csrf()  # 注册轮换会话令牌后必须重新取 CSRF
    for purpose in ("training_notice", "text_egress"):
        client.write(
            "PUT",
            f"/api/v1/me/consents/{purpose}",
            {"granted": True, "noticeVersion": "1.0.0"},
            idempotency_key=ApiClient.new_key(),
            csrf_token=csrf,
        )
    _s, _h, catalog = client.request("GET", "/api/v1/scenarios?limit=50")
    release_id = next(
        item["releaseId"]
        for item in catalog["items"]
        if item["scenarioStableKey"] == "c01"
    )
    _s, _h, session = client.write(
        "POST",
        "/api/v1/sessions",
        {"scenarioId": "c01", "releaseId": release_id, "modality": "text"},
        idempotency_key=ApiClient.new_key(),
        csrf_token=csrf,
    )
    session_id = session["sessionId"]

    # 跨源写操作被拒，且不返回 CORS 放行头 -------------------------------
    status, headers, body = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {"modality": "text", "text": "跨源尝试创建轮次。"},
        if_match=int(session["revision"]),
        idempotency_key=ApiClient.new_key(),
        csrf_token=csrf,
        origin="http://evil.example",
    )
    check(
        "跨源 Origin 的写操作被 403 拒绝（不开放任意 CORS）",
        status == 403 and body.get("code") == "CSRF_TOKEN_INVALID",
        f"HTTP {status} {body.get('code')}",
    )
    check(
        "跨源响应不带 Access-Control-Allow-Origin",
        "access-control-allow-origin" not in headers,
        f"headers={sorted(k for k in headers if k.startswith('access-control'))}",
    )

    # 缺 CSRF -----------------------------------------------------------
    status, _h, body = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {"modality": "text", "text": "缺 CSRF 的轮次创建。"},
        if_match=int(session["revision"]),
        idempotency_key=ApiClient.new_key(),
    )
    check("缺 X-CSRF-Token → 403", status == 403, f"HTTP {status} {body.get('code')}")

    # 缺 Idempotency-Key -------------------------------------------------
    status, _h, body = client.request(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {"modality": "text", "text": "缺幂等键。"},
        headers={"X-CSRF-Token": csrf, "If-Match": str(session["revision"])},
    )
    check(
        "缺 Idempotency-Key → 422（契约无 400）",
        status == 422 and body.get("code") == "IDEMPOTENCY_KEY_REQUIRED",
        f"HTTP {status} {body.get('code')}",
    )

    # 缺 If-Match --------------------------------------------------------
    status, _h, body = client.request(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {"modality": "text", "text": "缺 If-Match。"},
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": ApiClient.new_key()},
    )
    check("缺 If-Match → 428", status == 428, f"HTTP {status} {body.get('code')}")

    # 旧 revision -------------------------------------------------------
    status, _h, body = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {"modality": "text", "text": "旧版本号。"},
        if_match=int(session["revision"]) - 1,
        idempotency_key=ApiClient.new_key(),
        csrf_token=csrf,
    )
    check("stale revision → 412", status == 412, f"HTTP {status} {body.get('code')}")

    # 同键不同内容 -------------------------------------------------------
    key = ApiClient.new_key()
    _s, _h, _b = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {"modality": "text", "text": "同键第一次。"},
        if_match=int(session["revision"]),
        idempotency_key=key,
        csrf_token=csrf,
    )
    status, _h, body = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {"modality": "text", "text": "同键不同内容。"},
        if_match=int(session["revision"]) + 1,
        idempotency_key=key,
        csrf_token=csrf,
    )
    check(
        "同 Idempotency-Key 不同内容 → 409 IDEMPOTENCY_CONFLICT",
        status == 409 and body.get("code") == "IDEMPOTENCY_CONFLICT",
        f"HTTP {status} {body.get('code')}",
    )

    # 语音/模态校验：空体（缺 modality/text）→ 422 ---------------------------
    status, _h, body = client.request(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {},
        headers={
            "X-CSRF-Token": csrf,
            "Idempotency-Key": ApiClient.new_key(),
            "If-Match": str(session["revision"]),
        },
    )
    check(
        "空体轮次创建 → 422（模态与文字必填）",
        status == 422,
        f"HTTP {status}",
    )

    # 错误体形状 ---------------------------------------------------------
    status, _h, body = client.request("GET", "/api/v1/sessions/00000000-0000-0000-0000-000000000000")
    check(
        "统一错误体 ErrorEnvelope{code,message,requestId,retryable}",
        status == 404 and {"code", "message", "requestId", "retryable"} <= set(body),
        f"HTTP {status} keys={sorted(body)}",
    )


def main(argv: list[str] | None = None) -> int:
    parser = SafeArgumentParser(
        description="QA 联调与首个联合验收（仅专用、可丢弃的本机 QA 环境）",
        allow_abbrev=False,
        epilog="确认开关是调用方的人工声明；脚本不能自动证明 API 与数据库对应或环境隔离。"
               "连接串凭据不回显，查询参数全部拒绝；目标选择类 PG 环境变量须清除。",
    )
    parser.add_argument(
        "--base", action=SingleTarget,
        help="单一 loopback HTTP(S) origin，须含端口；默认 http://127.0.0.1:8010",
    )
    parser.add_argument(
        "--database-url", required=True, action=SingleTarget,
        help="显式本机 PostgreSQL URL，须含端口和库名；不读取 PLATFORM_DATABASE_URL，禁止查询参数",
    )
    parser.add_argument(
        "--confirm-disposable-qa", required=True, action="store_true",
        help="人工确认 API 与所选数据库对应，且二者仅用于专用、可丢弃 QA 环境，无真实用户数据",
    )
    parser.add_argument(
        "--skip-full-chain", action="store_true",
        help="仅跳过健康全链路、双人隔离、单报告和护栏；仍启动故障 Worker 并访问 API/数据库，不跳过目标校验",
    )
    args = parser.parse_args(argv)
    try:
        args.base = local_target("http://127.0.0.1:8010" if args.base is None else args.base)
        args.database_url = local_target(args.database_url, database=True)
        if any(os.environ.get(name) for name in DESTINATION_ENV):
            raise ValueError("不能继承 libpq 目标选择环境变量")
    except ValueError:
        parser.error("无效或存在歧义的目标")

    print(f"base={args.base}")
    print(f"database={database_label(args.database_url)}")
    info("隔离与 API/数据库对应关系仅由调用方人工确认，脚本未自动证明。")

    try:
        if not args.skip_full_chain:
            section("全链路：注册 → 目录 → C01 练习 → 提交 → 评分 → 报告 → 历史 → 退出 → 删除")
            worker = WorkerProcess(args.database_url, judge="healthy")
            try:
                worker.start()
                info("已拉起健康 Worker（mock actor/judge/asr）")
                tester_a = run_full_chain(
                    args.base, f"qa-a-{uuid.uuid4().hex[:6]}", keep_account=True
                )
                try:
                    tester_b = run_full_chain(
                        args.base, f"qa-b-{uuid.uuid4().hex[:6]}", keep_account=True
                    )
                except Exception:
                    check("测试者 B 准备异常", False, "原始异常已隐藏")
                    try:
                        cleanup_tester(tester_a)
                    except Exception:
                        check("测试者 A 补偿清理异常", False, "原始异常已隐藏")
                    # B 尚未交回资源；A 清理失败也不能覆盖原准备异常。
                    raise
                run_isolation(args.base, tester_a, tester_b)
                run_single_report(args.base, args.database_url)
                run_guardrails(args.base)
            finally:
                worker.stop()
                info("已停止健康 Worker")
        run_timeout(args.base, args.database_url)
        run_misquote(args.base, args.database_url)
        return summarize()
    except Exception:
        # 驱动/网络异常及其 traceback 可能回显连接串；CLI 只给受控诊断和非零退出码。
        print("联合验收执行失败；原始异常已隐藏以保护连接凭据，请检查专用 QA 环境。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
