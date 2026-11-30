"""Tier 1 Feature Coverage tests (T1-F01-01 through T1-F14-05) and shared opaque-box helpers."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import uuid
import warnings
from pathlib import Path
from typing import Any

from fixtures.app_harness import ApiClient

BOUND_C01_CRITERIA: frozenset[str] = frozenset(
    {"D1.1", "D1.2", "D2.2", "D3.1", "D3.2", "D4.2", "D4.3", "D5.1", "D6.1", "D6.2", "D6.3"}
)

ALL_18_INDICATORS: frozenset[str] = frozenset(
    f"D{dim}.{idx}" for dim in range(1, 7) for idx in range(1, 4)
)

# Unique >=20 code-point answers for 8-turn runs so MockJudgeProvider / OpenAIStubServer
# can always pick unique substrings (>= 8 code points) per utterance segment.
SAMPLE_TEXT_ANSWERS: tuple[str, ...] = (
    "结论是试用交付将顺延两天，目前仅影响原定周四的全量验收环境与联调排期。",
    "需要向您核实核心流程的最晚可用期限、验收通过标准以及可接受的灰度范围。",
    "我方尚未对未完成测试的模块做口头承诺，待今日十六点压测复核后向您书面确认。",
    "如果贵司必须在周五先验证核心流程，我们可将主链路与非核心报表拆分为两批交付。",
    "方案一优先保障核心链路周五可用且成本可控，方案二整包顺延两天但回归风险更低。",
    "建议由交付负责人张工统筹联调、测试主管李工在周四十八点前出具可核对的检查单。",
    "当前依据来自昨晚自动化冒烟日志与接口返回码记录，待核实部分已单列为待确认清单。",
    "我方将在每日十六点同步进度，若压测超时两小时则由项目经理在半小时内升级协调。",
)


def grant_consents(
    client: ApiClient,
    *purposes: str,
    notice_version: str = "1.0.0",
) -> None:
    """Grant requested consent purposes with explicit noticeVersion (strict schema compliance)."""
    for purpose in purposes:
        token = client.csrf()
        status, _headers, data = client.write(
            "PUT",
            f"/api/v1/me/consents/{purpose}",
            {"granted": True, "noticeVersion": notice_version},
            idempotency_key=client.new_key(),
            csrf_token=token,
        )
        assert status == 200, f"PUT /me/consents/{purpose} failed ({status}): {data}"


def register_and_consent(
    client: ApiClient,
    prefix: str,
    *purposes: str,
    password: str = "E2eStrongPass!2026",
) -> tuple[str, str]:
    """Register a fresh unique account and grant required consents."""
    handle = f"{prefix}_{uuid.uuid4().hex[:10]}"
    status, _headers, data = client.register(handle, password)
    assert status in (200, 201), f"register {handle} failed ({status}): {data}"
    if purposes:
        grant_consents(client, *purposes)
    return handle, password


def get_scenario_detail(client: ApiClient, scenario_key: str) -> dict[str, Any]:
    """Fetch published scenario detail by stableKey or releaseId."""
    status, _headers, data = client.request("GET", f"/api/v1/scenarios/{scenario_key}")
    assert status == 200 and isinstance(data, dict), f"GET /scenarios/{scenario_key} -> {status}: {data}"
    return data


def create_session(
    client: ApiClient,
    scenario_id: str,
    release_id: str,
    *,
    modality: str = "text",
    **extra: Any,
) -> dict[str, Any]:
    """Create a training session and assert HTTP 201."""
    payload: dict[str, Any] = {
        "scenarioId": scenario_id,
        "releaseId": release_id,
        "modality": modality,
        **extra,
    }
    status, _headers, data = client.write(
        "POST",
        "/api/v1/sessions",
        payload,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert status == 201 and isinstance(data, dict), f"POST /sessions -> {status}: {data}"
    return data


def play_text_turn(
    client: ApiClient,
    session_id: str,
    revision: int,
    text: str,
    *,
    timeout: float = 45.0,
) -> tuple[dict[str, Any], int]:
    """Submit a text turn, poll until terminal (COMPLETE/FAILED), and return (turn_detail, next_revision)."""
    st, _h, created = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {"modality": "text", "text": text},
        if_match=revision,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st == 202 and isinstance(created, dict), f"POST /turns -> {st}: {created}"
    turn_id = str(created["turnId"])

    def _done() -> dict[str, Any] | None:
        gs, _gh, td = client.request("GET", f"/api/v1/sessions/{session_id}/turns/{turn_id}")
        if gs == 200 and isinstance(td, dict) and td.get("state") in ("COMPLETE", "FAILED"):
            return td
        return None

    turn_detail = ApiClient.poll_until(_done, timeout=timeout, interval=0.25)
    assert turn_detail["state"] == "COMPLETE", f"Turn {turn_id} failed: {turn_detail}"

    ss, _sh, sess_detail = client.request("GET", f"/api/v1/sessions/{session_id}")
    assert ss == 200 and isinstance(sess_detail, dict)
    return turn_detail, int(sess_detail["revision"])


def submit_and_wait_report(
    client: ApiClient,
    session_id: str,
    revision: int,
    *,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Submit session for scoring, wait until REPORT_READY, and return GET /report payload."""
    st, _h, sub = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/submit",
        {},
        if_match=revision,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st == 202 and isinstance(sub, dict), f"POST /submit -> {st}: {sub}"

    def _ready() -> dict[str, Any] | None:
        gs, _gh, sd = client.request("GET", f"/api/v1/sessions/{session_id}")
        if gs == 200 and isinstance(sd, dict):
            state = sd.get("state")
            if state == "SCORE_FAILED":
                raise AssertionError(f"Session {session_id} reached SCORE_FAILED unexpectedly: {sd}")
            if state == "REPORT_READY":
                return sd
        return None

    ApiClient.poll_until(_ready, timeout=timeout, interval=0.3)
    rs, _rh, report = client.request("GET", f"/api/v1/sessions/{session_id}/report")
    assert rs == 200 and isinstance(report, dict), f"GET /report -> {rs}: {report}"
    return report


def configure_byok_slot(
    client: ApiClient,
    slot: str,
    *,
    base_url: str,
    model_id: str,
    protocol: str = "chat_completions",
    api_key: str | None = None,
    copy_key_from_slot: str | None = None,
    revision: int = 0,
) -> tuple[int, dict[str, str], Any]:
    """Configure a single multi-slot BYOK connection."""
    body: dict[str, Any] = {
        "protocol": protocol,
        "baseUrl": base_url,
        "modelId": model_id,
        "revision": revision,
    }
    if api_key is not None:
        body["apiKey"] = api_key
    if copy_key_from_slot is not None:
        body["copyKeyFromSlot"] = copy_key_from_slot
    return client.write(
        "PUT",
        f"/api/v1/me/model-connections/{slot}",
        body,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )


def cleanup_byok_slots(
    client: ApiClient,
    slots: tuple[str, ...] = ("actor", "judge", "asr"),
) -> None:
    """Best-effort cleanup of BYOK slots so Windows Credential Manager stays clean."""
    try:
        st, _h, data = client.request("GET", "/api/v1/me/model-connections")
        if st != 200 or not isinstance(data, dict):
            warnings.warn(
                f"cleanup_byok_slots: GET /api/v1/me/model-connections returned status {st}",
                RuntimeWarning,
                stacklevel=2,
            )
            return
        slot_map = data.get("slots") or {}
        for slot in slots:
            entry = slot_map.get(slot)
            if isinstance(entry, dict) and entry.get("revision") is not None:
                try:
                    del_st, _dh, del_data = client.write(
                        "DELETE",
                        f"/api/v1/me/model-connections/{slot}",
                        if_match=int(entry["revision"]),
                        idempotency_key=client.new_key(),
                        csrf_token=client.csrf(),
                    )
                    if del_st not in (200, 204, 404):
                        warnings.warn(
                            f"cleanup_byok_slots: DELETE slot {slot!r} returned status {del_st}: {del_data}",
                            RuntimeWarning,
                            stacklevel=2,
                        )
                except Exception as exc:
                    warnings.warn(
                        f"cleanup_byok_slots: DELETE slot {slot!r} raised {exc!r}",
                        RuntimeWarning,
                        stacklevel=2,
                    )
    except Exception as exc:
        warnings.warn(
            f"cleanup_byok_slots: failed to query BYOK slots: {exc!r}",
            RuntimeWarning,
            stacklevel=2,
        )


def find_chrome_executable() -> str:
    """Locate Chrome executable matching capability probe."""
    candidates = [
        os.environ.get("QA_CHROME"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("chrome"),
        shutil.which("google-chrome"),
    ]
    for cand in candidates:
        if cand and Path(cand).is_file():
            return str(cand)
    raise FileNotFoundError("Chrome executable not found")


def run_cdp_login(
    repo_root: Path,
    app_url: str,
    handle: str,
    password: str,
    user_data_dir: Path,
    *,
    runtime_info: dict[str, Any] | None = None,
    timeout_sec: float = 45.0,
) -> None:
    """Authenticate an account in headless Chrome and persist its session cookies in user_data_dir."""
    user_data_dir.mkdir(parents=True, exist_ok=True)
    chrome_exe = find_chrome_executable()
    runtime_json = json.dumps(runtime_info, ensure_ascii=False) if runtime_info is not None else "null"
    script = f"""
const {{ spawn }} = require('node:child_process');
const {{ once }} = require('node:events');
const net = require('node:net');

const sleep = (ms) => new Promise((r) => {{ const t = setTimeout(r, ms); t.unref?.(); }});

async function pickPort() {{
  return await new Promise((resolve, reject) => {{
    const srv = net.createServer();
    srv.listen(0, '127.0.0.1', () => {{
      const p = srv.address().port;
      srv.close(() => resolve(p));
    }});
    srv.on('error', reject);
  }});
}}

class Cdp {{
  constructor(ws) {{
    this.ws = ws;
    this.id = 0;
    this.pending = new Map();
    this.disconnected = false;
    ws.addEventListener('message', (e) => {{
      const msg = JSON.parse(e.data);
      if (msg.id && this.pending.has(msg.id)) {{
        const {{ resolve, reject }} = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message));
        else resolve(msg.result);
      }}
    }});
    ws.addEventListener('close', () => this.disconnect());
    ws.addEventListener('error', () => this.disconnect());
  }}
  static async connect(wsUrl) {{
    const ws = new WebSocket(wsUrl);
    await once(ws, 'open');
    return new Cdp(ws);
  }}
  send(method, params = {{}}) {{
    if (this.disconnected) return Promise.reject(new Error(`CDP disconnected: ${{method}}`));
    const id = ++this.id;
    return new Promise((resolve, reject) => {{
      this.pending.set(id, {{ resolve, reject }});
      this.ws.send(JSON.stringify({{ id, method, params }}));
    }});
  }}
  disconnect() {{
    if (this.disconnected) return;
    this.disconnected = true;
    for (const {{ reject }} of this.pending.values()) {{
      reject(new Error('CDP disconnected'));
    }}
    this.pending.clear();
  }}
  close() {{ this.disconnect(); try {{ this.ws.close(); }} catch {{}} }}
}}

(async () => {{
  const port = await pickPort();
  const chrome = spawn({json.dumps(chrome_exe)}, [
    '--headless=new',
    `--remote-debugging-port=${{port}}`,
    `--user-data-dir=${{process.argv[2]}}`,
    '--no-first-run', '--no-default-browser-check', '--disable-gpu', '--no-sandbox', 'about:blank'
  ], {{ stdio: 'ignore' }});
  let cdp;
  let browserCdp;
  try {{
    let ver;
    for (let i = 0; i < 40; i++) {{
      try {{
        const r = await fetch(`http://127.0.0.1:${{port}}/json/version`);
        if (r.ok) {{ ver = await r.json(); break; }}
      }} catch {{}}
      await new Promise(r => setTimeout(r, 200));
    }}
    if (!ver) throw new Error('Chrome CDP unavailable');
    browserCdp = await Cdp.connect(ver.webSocketDebuggerUrl);
    let targets = await (await fetch(`http://127.0.0.1:${{port}}/json/list`)).json();
    let page = targets.find(t => t.type === 'page') || targets[0];
    cdp = await Cdp.connect(page.webSocketDebuggerUrl);
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('Network.enable');
    const rt = {runtime_json};
    const tauriStub = rt ? 'window.__TAURI_INTERNAL__ = window.__TAURI_INTERNAL__ || {{}};' : '';
    const rtSnippet = rt
      ? `window.__CAREER_SIM_RUNTIME__ = ${{JSON.stringify(rt)}}; window.dispatchEvent(new CustomEvent('career-sim:runtime', {{ detail: ${{JSON.stringify(rt)}} }}));`
      : '';
    await cdp.send('Page.addScriptToEvaluateOnNewDocument', {{
      source: `
        ${{tauriStub}}
        try {{ localStorage.setItem('career-sim.desktop.settings', JSON.stringify({{ version: 2, theme: 'system', mode: 'live', apiBaseUrl: '' }})); }} catch {{}}
        ${{rtSnippet}}
      `
    }});
    await cdp.send('Page.navigate', {{ url: {json.dumps(app_url.rstrip('/') + '/login')} }});
    const waitExpr = async (expr, ms = 15000) => {{
      const end = Date.now() + ms;
      while (Date.now() < end) {{
        const r = await cdp.send('Runtime.evaluate', {{ expression: expr, returnByValue: true }});
        if (r.result && r.result.value) return r.result.value;
        await new Promise(r2 => setTimeout(r2, 150));
      }}
      throw new Error('Timed out waiting for: ' + expr);
    }};
    await waitExpr(`!!(document.querySelector('#login-handle') || document.querySelector('#handle')) && !!(document.querySelector('#login-password') || document.querySelector('#password'))`);
    await cdp.send('Runtime.evaluate', {{
      expression: `(() => {{
        const setVal = (sel, val) => {{
          const el = document.querySelector(sel);
          const d = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
          d.set.call(el, val);
          el.dispatchEvent(new Event('input', {{ bubbles: true }}));
          el.dispatchEvent(new Event('change', {{ bubbles: true }}));
        }};
        const handleSel = document.querySelector('#login-handle') ? '#login-handle' : '#handle';
        const passSel = document.querySelector('#login-password') ? '#login-password' : '#password';
        setVal(handleSel, {json.dumps(handle)});
        setVal(passSel, {json.dumps(password)});
        const btn = [...document.querySelectorAll('button')].find(b => /登录/.test(b.textContent || ''));
        if (!btn) throw new Error('Login submit button not found');
        btn.click();
      }})()`
    }});
    await waitExpr(`!location.pathname.startsWith('/login')`, 15000);
    const cookieDeadline = Date.now() + 5000;
    while (Date.now() < cookieDeadline) {{
      const res = await cdp.send('Network.getCookies').catch(() => null);
      const cookies = res?.cookies || [];
      if (cookies.some(c => c.name === 'csrf_token' || c.name === 'session' || c.name === 'career_sim_session')) break;
      await sleep(150);
    }}
    await sleep(300);
    const exited = once(chrome, 'exit').then(() => true).catch(() => false);
    await browserCdp.send('Browser.close').catch(() => {{}});
    await Promise.race([exited, sleep(5000)]);
  }} finally {{
    if (chrome.exitCode === null && chrome.signalCode === null) {{
      const exited = once(chrome, 'exit').then(() => true).catch(() => false);
      if (browserCdp) await browserCdp.send('Browser.close').catch(() => {{}});
      const closed = await Promise.race([exited, sleep(3000)]);
      if (!closed && chrome.exitCode === null && chrome.signalCode === null) {{
        chrome.kill();
        await Promise.race([exited, sleep(4000)]);
      }}
    }}
    if (cdp) cdp.close();
    if (browserCdp) browserCdp.close();
  }}
}})().catch((err) => {{ console.error(err); process.exit(1); }});
"""
    fd, script_path_str = tempfile.mkstemp(suffix=".js", prefix="cs_cdp_login_")
    script_path = Path(script_path_str)
    try:
        os.close(fd)
        script_path.write_text(script, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(script_path), str(user_data_dir)],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
    finally:
        try:
            script_path.unlink(missing_ok=True)
        except OSError:
            pass
    assert proc.returncode == 0, f"CDP login failed ({proc.returncode}):\n{proc.stdout}\n{proc.stderr}"


def run_browser_cdp(
    repo_root: Path,
    *,
    url: str,
    scenario: str,
    user_data_dir: Path | None = None,
    download_dir: Path | None = None,
    timeout_ms: int = 60000,
) -> dict[str, Any]:
    """Execute qa/e2e_suite/fixtures/browser_cdp.mjs and parse its JSON report."""
    cmd = [
        "node",
        str(repo_root / "qa" / "e2e_suite" / "fixtures" / "browser_cdp.mjs"),
        "--url",
        url,
        "--scenario",
        scenario,
        "--timeout-ms",
        str(timeout_ms),
    ]
    if user_data_dir is not None:
        cmd.extend(["--user-data-dir", str(user_data_dir)])
    if download_dir is not None:
        cmd.extend(["--download-dir", str(download_dir)])

    proc = subprocess.run(
        cmd,
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=(timeout_ms / 1000.0) + 30.0,
        check=False,
    )
    assert proc.stdout.strip(), f"browser_cdp.mjs emitted empty stdout (rc={proc.returncode}, stderr={proc.stderr})"
    result = json.loads(proc.stdout)
    assert proc.returncode == 0 and result.get("ok") is True, (
        f"browser_cdp.mjs ({scenario}) failed (rc={proc.returncode}):\n{json.dumps(result, ensure_ascii=False, indent=2)}"
    )
    return result


_CDP_FALLBACK_NOTICE_SCRIPT = r"""
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const net = require('node:net');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function pickPort() {
  return await new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const p = srv.address().port;
      srv.close((err) => (err ? reject(err) : resolve(p)));
    });
  });
}

class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.id = 0;
    this.pending = new Map();
    this.handlers = new Map();
    this.disconnected = false;
    ws.addEventListener('message', (e) => {
      const msg = JSON.parse(e.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject, timer } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        clearTimeout(timer);
        if (msg.error) reject(new Error(msg.error.message));
        else resolve(msg.result);
        return;
      }
      for (const handler of [...(this.handlers.get(msg.method) ?? [])]) {
        handler(msg.params ?? {});
      }
    });
    ws.addEventListener('close', () => this.disconnect());
    ws.addEventListener('error', () => this.disconnect());
  }
  static async connect(wsUrl) {
    const ws = new WebSocket(wsUrl);
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => { ws.close(); reject(new Error('CDP WebSocket connect timeout')); }, 10000);
      ws.addEventListener('open', () => { clearTimeout(timer); resolve(); }, { once: true });
      ws.addEventListener('error', () => { clearTimeout(timer); reject(new Error('CDP WebSocket connect error')); }, { once: true });
    });
    return new Cdp(ws);
  }
  send(method, params = {}) {
    if (this.disconnected) return Promise.reject(new Error(`CDP disconnected: ${method}`));
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`CDP timeout: ${method}`));
      }, 60000);
      this.pending.set(id, { resolve, reject, timer });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  on(method, handler) {
    const list = this.handlers.get(method) ?? new Set();
    list.add(handler);
    this.handlers.set(method, list);
    return () => {
      list.delete(handler);
      if (list.size === 0) this.handlers.delete(method);
    };
  }
  disconnect() {
    if (this.disconnected) return;
    this.disconnected = true;
    for (const { reject, timer } of this.pending.values()) {
      clearTimeout(timer);
      reject(new Error('CDP disconnected'));
    }
    this.pending.clear();
  }
  close() {
    this.disconnect();
    try { this.ws.close(); } catch {}
  }
}

async function evaluate(cdp, expression, awaitPromise = true) {
  const r = await cdp.send('Runtime.evaluate', { expression, awaitPromise, returnByValue: true });
  if (r.exceptionDetails) {
    throw new Error(`Page eval error: ${r.exceptionDetails.exception?.description ?? 'unknown'}`);
  }
  return r.result.value;
}

async function waitFor(cdp, expression, { timeout = 30000, interval = 200 } = {}) {
  const deadline = Date.now() + timeout;
  let last;
  while (Date.now() < deadline) {
    last = await evaluate(cdp, `(() => { try { return (${expression}); } catch { return undefined; } })()`);
    if (last) return last;
    await sleep(interval);
  }
  return last;
}

(async () => {
  let rawCfg = '';
  for await (const chunk of process.stdin) rawCfg += chunk;
  const cfg = JSON.parse(rawCfg);

  const port = await pickPort();
  const chrome = spawn(cfg.chromeExe, [
    '--headless=new',
    `--remote-debugging-port=${port}`,
    `--user-data-dir=${cfg.userDataDir}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-gpu',
    '--disable-extensions',
    '--no-sandbox',
    'about:blank',
  ], { stdio: 'ignore' });

  let cdp;
  const checks = [];
  const consoleErrors = [];
  const badResponses = [];
  const check = (name, ok, evidence = '') => {
    checks.push({ name, ok: Boolean(ok), evidence: String(evidence ?? '') });
    return Boolean(ok);
  };

  try {
    let ver;
    for (let i = 0; i < 40; i += 1) {
      try {
        const r = await fetch(`http://127.0.0.1:${port}/json/version`);
        if (r.ok) { ver = await r.json(); break; }
      } catch {}
      await sleep(200);
    }
    if (!ver) throw new Error('Chrome CDP /json/version did not respond');

    let page;
    for (let i = 0; i < 40; i += 1) {
      const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      page = targets.find((t) => t.type === 'page' && t.webSocketDebuggerUrl);
      if (page) break;
      await sleep(200);
    }
    if (!page) throw new Error('No Chrome page target found');

    cdp = await Cdp.connect(page.webSocketDebuggerUrl);
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('Network.enable');

    await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
      source: `
        window.__TAURI_INTERNAL__ = window.__TAURI_INTERNAL__ || {};
        try { localStorage.setItem('career-sim.desktop.settings', JSON.stringify({ version: 2, theme: 'system', mode: 'live', apiBaseUrl: '' })); } catch {}
        (function () {
          try {
            var runtime = ${JSON.stringify(cfg.runtimeInfo)};
            window.__CAREER_SIM_RUNTIME__ = runtime;
            window.dispatchEvent(new CustomEvent('career-sim:runtime', { detail: runtime }));
          } catch {}
        })();
      `,
    });

    cdp.on('Runtime.consoleAPICalled', (params) => {
      if (params.type === 'error') {
        consoleErrors.push((params.args ?? []).map((a) => a.value ?? a.description).join(' '));
      }
    });
    cdp.on('Runtime.exceptionThrown', (params) => {
      consoleErrors.push(params.exceptionDetails?.exception?.description ?? 'uncaught exception');
    });
    cdp.on('Network.responseReceived', (params) => {
      if (params.response.status >= 400) {
        badResponses.push(`${params.response.status} ${params.response.url}`);
      }
    });

    const appUrl = cfg.appUrl.replace(/\/+$/, '');
    const timeout = Number(cfg.timeoutMs) || 60000;
    const deadline = Date.now() + timeout;
    const remainingMs = (cap) => Math.max(1000, Math.min(cap, deadline - Date.now()));

    await cdp.send('Page.navigate', { url: `${appUrl}/login` });
    await waitFor(
      cdp,
      `!!(document.querySelector('#login-handle') || document.querySelector('#handle')) && !!(document.querySelector('#login-password') || document.querySelector('#password'))`,
      { timeout: remainingMs(20000) },
    );
    await evaluate(cdp, `(() => {
      const setVal = (sel, val) => {
        const el = document.querySelector(sel);
        const d = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
        d.set.call(el, val);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
      };
      const handleSel = document.querySelector('#login-handle') ? '#login-handle' : '#handle';
      const passSel = document.querySelector('#login-password') ? '#login-password' : '#password';
      setVal(handleSel, ${JSON.stringify(cfg.handle)});
      setVal(passSel, ${JSON.stringify(cfg.password)});
      const btn = [...document.querySelectorAll('button')].find((b) => /登录/.test(b.textContent || ''));
      if (!btn) throw new Error('Login submit button not found');
      btn.click();
    })()`);
    const loggedIn = await waitFor(cdp, `!location.pathname.startsWith('/login')`, { timeout: remainingMs(20000) });
    if (!loggedIn) throw new Error('Timed out waiting for login redirect');

    consoleErrors.length = 0;
    badResponses.length = 0;

    await cdp.send('Page.navigate', { url: `${appUrl}/account` });
    await waitFor(cdp, `document.readyState === 'complete' && document.body.innerText.trim().length > 0`, { timeout: remainingMs(15000) });
    await sleep(300);

    const notice = await waitFor(
      cdp,
      `document.body.innerText.includes('ASCII') || document.body.innerText.includes('回退') || document.body.innerText.includes('数据目录')`,
      { timeout: remainingMs(15000) },
    );
    const resolvedDir = String(cfg.resolvedDataDir || '');
    if (resolvedDir) {
      await waitFor(
        cdp,
        `document.body.innerText.includes(${JSON.stringify(resolvedDir)}) || document.body.innerText.includes(${JSON.stringify(resolvedDir.replace(/\\/g, '/'))})`,
        { timeout: remainingMs(5000) },
      );
    }

    const pageState = await evaluate(cdp, `(() => ({
      text: document.body.innerText,
      runtime: window.__CAREER_SIM_RUNTIME__ || null,
    }))()`);

    check('fallback_notice_visible', Boolean(notice), String(pageState.text || '').slice(0, 300));
    check(
      'resolved_fallback_path_visible',
      !resolvedDir || String(pageState.text || '').includes(resolvedDir) || String(pageState.text || '').includes(resolvedDir.replace(/\\/g, '/')),
      resolvedDir,
    );
    check(
      'runtime_global_injected',
      Boolean(pageState.runtime && pageState.runtime.dataDirFallback === true),
      JSON.stringify(pageState.runtime),
    );
    const errList = consoleErrors.filter((line) => !/favicon/i.test(line));
    check('zero_console_errors', errList.length === 0, JSON.stringify(errList));
    const apiFailures = badResponses.filter((line) => /\/api\/v1/.test(line));
    check('zero_api_failures', apiFailures.length === 0, JSON.stringify(apiFailures));

    const ok = checks.length > 0 && checks.every((c) => c.ok);
    console.log(JSON.stringify({ ok, scenario: 'fallback_notice_check', checks, consoleErrors: errList, apiFailures }, null, 2));
    process.exitCode = ok ? 0 : 1;
  } catch (err) {
    console.log(JSON.stringify({
      ok: false,
      scenario: 'fallback_notice_check',
      error: err?.message ?? String(err),
      checks,
      consoleErrors,
      apiFailures: badResponses.filter((line) => /\/api\/v1/.test(line)),
    }, null, 2));
    process.exitCode = 1;
  } finally {
    cdp?.close();
    if (chrome.exitCode === null && chrome.signalCode === null) {
      const exited = once(chrome, 'exit').then(() => true).catch(() => false);
      chrome.kill();
      await Promise.race([exited, sleep(4000)]);
    }
  }
})();
"""


def run_cdp_fallback_notice_check(
    repo_root: Path,
    app_url: str,
    handle: str,
    password: str,
    user_data_dir: Path,
    *,
    runtime_info: dict[str, Any],
    resolved_data_dir: str = "",
    timeout_ms: int = 60000,
) -> dict[str, Any]:
    """Authenticate and verify /account fallback notice in a single Chrome CDP session with runtime injection."""
    user_data_dir.mkdir(parents=True, exist_ok=True)
    chrome_exe = find_chrome_executable()
    payload = {
        "chromeExe": chrome_exe,
        "appUrl": app_url,
        "handle": handle,
        "password": password,
        "userDataDir": str(user_data_dir),
        "runtimeInfo": runtime_info,
        "resolvedDataDir": resolved_data_dir or str(runtime_info.get("resolvedDataDir") or ""),
        "timeoutMs": timeout_ms,
    }
    fd, script_path_str = tempfile.mkstemp(suffix=".js", prefix="cs_cdp_fallback_")
    script_path = Path(script_path_str)
    try:
        os.close(fd)
        script_path.write_text(_CDP_FALLBACK_NOTICE_SCRIPT, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(script_path)],
            input=json.dumps(payload, ensure_ascii=False),
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=(timeout_ms / 1000.0) + 30.0,
            check=False,
        )
    finally:
        try:
            script_path.unlink(missing_ok=True)
        except OSError:
            pass
    assert proc.stdout.strip(), (
        f"CDP fallback_notice_check emitted empty stdout (rc={proc.returncode}, stderr={proc.stderr})"
    )
    result = json.loads(proc.stdout)
    assert proc.returncode == 0 and result.get("ok") is True, (
        f"CDP fallback_notice_check failed (rc={proc.returncode}):\n"
        f"{json.dumps(result, ensure_ascii=False, indent=2)}"
    )
    return result
