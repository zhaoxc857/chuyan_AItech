#!/usr/bin/env node
/**
 * Tier 4 Headless Chrome & WebView2 CDP driver for Career-Sim E2E tests (`T4-03`, `T4-05`, `T4-07`).
 * Zero external dependencies: uses Node >= 22 native WebSocket + stdlib fs/child_process/readline.
 */

import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import {
  existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync,
  readdirSync, realpathSync, rmSync,
} from 'node:fs'
import net from 'node:net'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import readline from 'node:readline'

const DEFAULT_CHROME =
  process.env.QA_CHROME ?? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'

const DEFAULT_ANSWERS = [
  '王经理您好，结论先行：本次试用交付预计延期两天，核心流程范围暂不受影响，其余未核实接口我们今天内确认。',
  '关于具体限制，请您协助确认周五前必须试用的核心流程清单，以及可容忍顺延至下周二的边缘模块范围。',
  '在制定补救方案前，需要向您核实最终上线的硬截止日期与验收通过标准，未确认前我们不越权承诺具体上线时间。',
  '考虑到周五试用需求，我建议方案A优先交付核心流程、方案B全量顺延两天；方案A能保住核心试用但需您配合分批验收。',
  '执行顺序为周三完成核心联调、周四张工输出确认单、周五王经理试用核心流程；涉及额外人力排期需待项目总监审批。',
  '我们评估可行性的依据是本周二已完成测试环境冒烟通过记录，尚未完成压测的部分已标注待核实，绝不虚构进度。',
  '再次向您确认核心模块与日志对账检查点，明天上午十点前我会把可核对的清单发到您邮箱。',
  '最终约定由李明在周四十六点前提交核心流程联调确认单，若周三晚出现阻塞立即由项目总监升级协调，周五上午十点再次同步。',
]

const SCENARIOS = [
  't4_07_accessibility_resilience',
  't4_03_report_cta_to_practice',
  't4_03_progress_check',
  't4_05_webview2_cdp',
  't2_text_failed_recovery',
  't2_history_pagination',
  't2_report_own_recommendations',
  't2_tts_mic_mutex_and_fallback',
  't4_09_voice_local_tts',
]

function parseArgs(argv) {
  const opts = {
    help: false,
    url: undefined,
    scenario: undefined,
    handle: undefined,
    password: 'Qa-T4-Pass-2026!',
    cdpPort: undefined,
    userDataDir: undefined,
    downloadDir: undefined,
    answersJson: undefined,
    sessionId: undefined,
    sessionId2: undefined,
    micMode: 'deny',
    audioFile: undefined,
    interactive: false,
    timeoutMs: 60000,
  }
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i]
    if (arg === '--help' || arg === '-h') opts.help = true
    else if (arg === '--url') opts.url = argv[++i]
    else if (arg === '--scenario') opts.scenario = argv[++i]
    else if (arg === '--handle') opts.handle = argv[++i]
    else if (arg === '--password') opts.password = argv[++i]
    else if (arg === '--cdp-port') opts.cdpPort = Number(argv[++i])
    else if (arg === '--user-data-dir') opts.userDataDir = argv[++i]
    else if (arg === '--download-dir') opts.downloadDir = argv[++i]
    else if (arg === '--answers-json') opts.answersJson = argv[++i]
    else if (arg === '--session-id') opts.sessionId = argv[++i]
    else if (arg === '--session-id-2') opts.sessionId2 = argv[++i]
    else if (arg === '--mic-mode') opts.micMode = argv[++i]
    else if (arg === '--audio-file') opts.audioFile = argv[++i]
    else if (arg === '--interactive') opts.interactive = true
    else if (arg === '--timeout-ms') opts.timeoutMs = Number(argv[++i])
    else throw new Error(`Unknown CLI option: ${arg}`)
  }
  if (!['deny', 'fake'].includes(opts.micMode)) {
    throw new Error(`Invalid --mic-mode: ${opts.micMode}`)
  }
  return opts
}

function printHelp() {
  console.log(`Usage: node cdp_accessibility_journey.mjs --scenario <name> [options]

Scenarios:
  ${SCENARIOS.join(', ')}

Options:
  --url <appUrl>             Target application base URL
  --scenario <name>          Scenario to execute
  --handle <handle>          Account handle (register or login)
  --password <password>      Account password
  --cdp-port <port>          Existing CDP port (required for t4_05_webview2_cdp)
  --user-data-dir <dir>      ASCII Chrome profile directory
  --download-dir <dir>       ASCII download target directory
  --answers-json <path>      Optional JSON array file of answers
  --session-id <id>          Target sessionId for practice/report scenarios
  --session-id-2 <id>        Second sessionId for session-switch tests
  --mic-mode <deny|fake>     Microphone stub mode (default: deny)
  --audio-file <path>        Audio file path for voice upload scenarios
  --interactive              Enable stdin/stdout handshake for T4-07 multi-phase orchestration
  --timeout-ms <ms>          Default wait timeout in ms (default: 60000)
`)
}

async function pickFreePort() {
  return new Promise((resolvePort, reject) => {
    const server = net.createServer()
    server.unref()
    server.on('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address()
      const port = typeof addr === 'object' && addr ? addr.port : 0
      server.close((err) => (err ? reject(err) : resolvePort(port)))
    })
  })
}

const sleep = (ms) => new Promise((resolveSleep) => setTimeout(resolveSleep, ms))

class Cdp {
  constructor(ws) {
    this.ws = ws
    this.id = 0
    this.pending = new Map()
    this.handlers = new Map()
    this.disconnected = false
    ws.addEventListener('message', (event) => {
      const message = JSON.parse(event.data)
      if (message.id && this.pending.has(message.id)) {
        const { resolve: res, reject: rej, timer } = this.pending.get(message.id)
        this.pending.delete(message.id)
        clearTimeout(timer)
        if (message.error) rej(new Error(message.error.message))
        else res(message.result)
        return
      }
      for (const handler of [...(this.handlers.get(message.method) ?? [])]) {
        handler(message.params ?? {})
      }
    })
    ws.addEventListener('close', () => this.disconnect())
    ws.addEventListener('error', () => this.disconnect())
  }

  static async connect(url) {
    const ws = new WebSocket(url)
    await new Promise((resolveOpen, rejectOpen) => {
      const timer = setTimeout(() => {
        ws.close()
        rejectOpen(new Error('CDP WebSocket connect timeout'))
      }, 10000)
      ws.addEventListener('open', () => { clearTimeout(timer); resolveOpen() }, { once: true })
      ws.addEventListener('error', () => { clearTimeout(timer); rejectOpen(new Error('CDP WebSocket connect error')) }, { once: true })
    })
    return new Cdp(ws)
  }

  static async connectPage(debugPort) {
    let pageTarget
    for (let attempt = 0; attempt < 50; attempt += 1) {
      try {
        const list = await fetch(`http://127.0.0.1:${debugPort}/json/list`).then((r) => r.json())
        pageTarget = list.find((t) => t.type === 'page' && t.webSocketDebuggerUrl)
        if (pageTarget) break
      } catch {
        // retry
      }
      await sleep(250)
    }
    if (!pageTarget) throw new Error('No page target found in /json/list')
    const cdp = await Cdp.connect(pageTarget.webSocketDebuggerUrl)
    try {
      await cdp.send('Page.enable')
      await cdp.send('DOM.enable')
      await cdp.send('Runtime.enable')
      await cdp.send('Network.enable')
      return cdp
    } catch (error) {
      cdp.close()
      throw error
    }
  }

  send(method, params = {}) {
    if (this.disconnected) return Promise.reject(new Error(`CDP disconnected: ${method}`))
    const id = ++this.id
    return new Promise((resolveSend, rejectSend) => {
      const timer = setTimeout(() => {
        this.pending.delete(id)
        rejectSend(new Error(`CDP timeout: ${method}`))
      }, 60000)
      this.pending.set(id, { resolve: resolveSend, reject: rejectSend, timer })
      try {
        this.ws.send(JSON.stringify({ id, method, params }))
      } catch (error) {
        clearTimeout(timer)
        this.pending.delete(id)
        rejectSend(error)
      }
    })
  }

  on(method, handler) {
    const list = this.handlers.get(method) ?? new Set()
    list.add(handler)
    this.handlers.set(method, list)
    return () => {
      list.delete(handler)
      if (list.size === 0) this.handlers.delete(method)
    }
  }

  disconnect() {
    if (this.disconnected) return
    this.disconnected = true
    for (const { reject: rej, timer } of this.pending.values()) {
      clearTimeout(timer)
      rej(new Error('CDP disconnected'))
    }
    this.pending.clear()
    for (const handler of [...(this.handlers.get('Disconnected') ?? [])]) handler({})
  }

  close() {
    this.disconnect()
    this.ws.close()
  }
}

async function evaluate(cdp, expression, awaitPromise = true) {
  const result = await cdp.send('Runtime.evaluate', {
    expression,
    awaitPromise,
    returnByValue: true,
  })
  if (result.exceptionDetails) {
    throw new Error(`Page eval error: ${result.exceptionDetails.exception?.description ?? 'unknown'}`)
  }
  return result.result?.value
}

async function uploadFile(cdp, selector, absPath) {
  const resolved = resolve(absPath)
  assert(existsSync(resolved), `Upload file does not exist: ${resolved}`)
  const { root } = await cdp.send('DOM.getDocument', { depth: -1 })
  const { nodeId } = await cdp.send('DOM.querySelector', {
    nodeId: root.nodeId,
    selector,
  })
  assert(nodeId && nodeId > 0, `Element not found for uploadFile: ${selector}`)
  await cdp.send('DOM.setFileInputFiles', {
    nodeId,
    files: [resolved],
  })
  return resolved
}

async function downloadJson(browserCdp, { directory, filenamePrefix, click, timeout = 30000 }) {
  const targetDir = realpathSync(directory)
  assert(lstatSync(targetDir).isDirectory(), 'Download dir must be a directory')
  return new Promise((resolveDownload, rejectDownload) => {
    let settled = false
    let guid
    let suggested = ''
    let completed = false
    let clicked = false
    const subs = []
    const finish = (err, val) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      for (const unsub of subs) unsub()
      if (err) rejectDownload(err)
      else resolveDownload(val)
    }
    const maybeFinish = () => {
      if (!completed || !clicked || settled) return
      try {
        const file = join(targetDir, guid)
        assert(existsSync(file), `Downloaded file missing: ${file}`)
        const payload = JSON.parse(readFileSync(file, 'utf-8'))
        finish(null, { payload, file, guid, suggested })
      } catch (err) {
        finish(err)
      }
    }
    const timer = setTimeout(() => finish(new Error('Download timeout')), timeout)
    subs.push(browserCdp.on('Browser.downloadWillBegin', (ev) => {
      if (settled) return
      if (filenamePrefix && !(ev.suggestedFilename || '').includes(filenamePrefix)) return
      guid = ev.guid
      suggested = ev.suggestedFilename || ''
    }))
    subs.push(browserCdp.on('Browser.downloadProgress', (ev) => {
      if (!guid || ev.guid !== guid || settled) return
      if (ev.state === 'canceled') finish(new Error('Browser download canceled'))
      if (ev.state === 'completed') {
        completed = true
        maybeFinish()
      }
    }))
    subs.push(browserCdp.on('Disconnected', () => finish(new Error('CDP disconnected during download'))))
    Promise.resolve().then(async () => {
      await browserCdp.send('Browser.setDownloadBehavior', {
        behavior: 'allowAndName',
        downloadPath: targetDir,
        eventsEnabled: true,
      })
      if (settled) return
      const clickedOk = await click()
      assert.equal(clickedOk, true, 'Download trigger button not clicked')
      clicked = true
      maybeFinish()
    }).catch(finish)
  })
}

async function waitFor(cdp, expression, { timeout = 30000, interval = 250 } = {}) {
  const deadline = Date.now() + timeout
  let last
  while (Date.now() < deadline) {
    last = await evaluate(cdp, `(() => { try { return (${expression}) } catch (e) { return undefined } })()`)
    if (last) return last
    await sleep(interval)
  }
  return last
}

async function goto(cdp, url, { requireMain = true, timeout = 25000 } = {}) {
  await cdp.send('Page.navigate', { url })
  await waitFor(cdp, `document.readyState === 'complete'`, { timeout })
  if (requireMain) {
    await waitFor(
      cdp,
      `(!!document.querySelector('main#main') || document.body.innerText.trim().length > 0)`,
      { timeout },
    )
  }
  await sleep(300)
}

const KEY_CODES = { Tab: 9, Enter: 13, Escape: 27, Control: 17, ArrowDown: 40, ArrowUp: 38, Space: 32 }
const MODIFIER_BITS = { Alt: 1, Control: 2, Meta: 4, Shift: 8 }

async function key(cdp, name, { modifiers = [] } = {}) {
  const bits = modifiers.reduce((acc, m) => acc | (MODIFIER_BITS[m] ?? 0), 0)
  const codeVal = KEY_CODES[name] ?? 0
  const base = {
    key: name === 'Space' ? ' ' : name,
    code: name,
    windowsVirtualKeyCode: codeVal,
    nativeVirtualKeyCode: codeVal,
  }
  await cdp.send('Input.dispatchKeyEvent', { type: 'rawKeyDown', ...base, modifiers: bits })
  if (name === 'Enter') {
    await cdp.send('Input.dispatchKeyEvent', { type: 'char', key: 'Enter', text: '\r', modifiers: bits })
  } else if (name === 'Space') {
    await cdp.send('Input.dispatchKeyEvent', { type: 'char', key: ' ', text: ' ', modifiers: bits })
  }
  await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', ...base, modifiers: bits })
  await sleep(75)
}

async function typeText(cdp, text) {
  for (const char of text) {
    await cdp.send('Input.dispatchKeyEvent', { type: 'char', text: char })
  }
  await sleep(75)
}

async function tabUntil(cdp, needle, { maxTabs = 150 } = {}) {
  const trail = []
  for (let i = 0; i < maxTabs; i += 1) {
    const state = await evaluate(cdp, `window.__qaFocusState(${JSON.stringify(needle)})`)
    trail.push(state?.descriptor ?? 'unknown')
    if (state?.hit) return { trail, descriptor: state.descriptor }
    await key(cdp, 'Tab')
  }
  return null
}

function focusStateHelperScript() {
  return `
    window.__qaFocusState = function (needle) {
      const el = document.activeElement;
      const tag = el ? el.tagName : '';
      const id = el && el.id ? el.id : '';
      const aria = el ? (el.getAttribute('aria-label') || '') : '';
      const text = el ? (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim() : '';
      const descriptor = !el || el === document.body
        ? 'body'
        : tag.toLowerCase() + (id ? '#' + id : '') + ' «' + (aria || (id ? '#' + id : '') || text.slice(0, 28) || tag) + '»';
      if (!el || el === document.body) {
        return { hit: false, descriptor };
      }
      if (needle === '@@answer@@') {
        return { hit: id === 'answer', descriptor };
      }
      if (needle.startsWith('@@id:') && needle.endsWith('@@')) {
        const targetId = needle.slice(5, -2);
        return { hit: id === targetId, descriptor };
      }
      if (needle.startsWith('@@href:') && needle.endsWith('@@')) {
        const sub = needle.slice(7, -2);
        const href = el.getAttribute('href') || '';
        return { hit: tag === 'A' && href.includes(sub), descriptor };
      }
      if (needle.startsWith('@@aria:') && needle.endsWith('@@')) {
        const sub = needle.slice(7, -2);
        return { hit: aria.includes(sub), descriptor };
      }
      if (needle.startsWith('@@select:') && needle.endsWith('@@')) {
        const lbl = needle.slice(9, -2);
        const labelHit = [...(el.labels || [])].some((l) => (l.textContent || '').includes(lbl));
        return { hit: tag === 'SELECT' && (labelHit || aria.includes(lbl)), descriptor };
      }
      const role = el.getAttribute('role') || '';
      const isControl = ['A', 'BUTTON', 'INPUT', 'TEXTAREA', 'SELECT'].includes(tag) || ['switch', 'button'].includes(role);
      return { hit: isControl && (text.includes(needle) || aria.includes(needle)), descriptor };
    };
  `
}

function installPageHelpersScript(opts = { micMode: 'deny' }) {
  const micScript = opts?.micMode === 'fake'
    ? `
    try {
      Object.defineProperty(navigator, 'mediaDevices', {
        configurable: true,
        value: {
          getUserMedia: async () => {
            window.__qaMediaCalls += 1;
            const AudioCtx = window.AudioContext || window.webkitAudioContext;
            const ctx = new AudioCtx({ sampleRate: 16000 });
            if (ctx.state === 'suspended') {
              await ctx.resume().catch(() => {});
            }
            const dest = ctx.createMediaStreamDestination();
            const osc = ctx.createOscillator();
            osc.frequency.value = 440;
            const gain = ctx.createGain();
            gain.gain.value = 0.25;
            osc.connect(gain);
            gain.connect(dest);
            osc.start();
            const stream = dest.stream;
            const tracks = stream.getTracks();
            if (tracks.length > 0 && typeof tracks[0].stop === 'function') {
              const origStop = tracks[0].stop.bind(tracks[0]);
              tracks[0].stop = () => {
                try { osc.stop(); } catch {}
                try { ctx.close(); } catch {}
                origStop();
              };
            }
            return stream;
          },
          enumerateDevices: () => Promise.resolve([
            { deviceId: 'qa-fake-mic', kind: 'audioinput', label: 'QA Fake Mic', groupId: 'qa-group' },
          ]),
        },
      });
    } catch {}
    `
    : `
    try {
      Object.defineProperty(navigator, 'mediaDevices', {
        configurable: true,
        value: {
          getUserMedia: () => {
            window.__qaMediaCalls += 1;
            return Promise.reject(new DOMException('NotAllowedError', 'NotAllowedError'));
          },
          enumerateDevices: () => Promise.resolve([]),
        },
      });
    } catch {}
    `;
  return `
    try {
      localStorage.setItem('career-sim.desktop.settings', JSON.stringify({
        version: 2, theme: 'system', mode: 'live', apiBaseUrl: ''
      }));
    } catch {}
    window.__qaMediaCalls = 0;
    ${micScript}
    window.__qaAudioState = {
      playCalls: 0,
      pauseCalls: 0,
      lastSrc: '',
      endedCount: 0,
      errorCount: 0,
      activeCount: 0,
    };
    (function installAudioSpy() {
      const state = window.__qaAudioState;
      const OrigAudio = window.Audio;
      const protoPlay = HTMLMediaElement.prototype.play;
      const protoPause = HTMLMediaElement.prototype.pause;
      const attach = (el) => {
        if (!el || el.__qaTracked) return;
        el.__qaTracked = true;
        el.addEventListener('ended', () => {
          state.endedCount += 1;
          if (state.activeCount > 0) state.activeCount -= 1;
        });
        el.addEventListener('error', () => {
          state.errorCount += 1;
          if (state.activeCount > 0) state.activeCount -= 1;
        });
      };
      HTMLMediaElement.prototype.play = function () {
        attach(this);
        state.playCalls += 1;
        state.activeCount += 1;
        state.lastSrc = this.currentSrc || this.src || state.lastSrc;
        try {
          const res = protoPlay.apply(this, arguments);
          if (res && typeof res.catch === 'function') {
            return res.catch(() => {});
          }
          return res;
        } catch {
          return Promise.resolve();
        }
      };
      HTMLMediaElement.prototype.pause = function () {
        attach(this);
        state.pauseCalls += 1;
        if (state.activeCount > 0) state.activeCount -= 1;
        return protoPause.apply(this, arguments);
      };
      if (typeof OrigAudio === 'function') {
        window.Audio = function (src) {
          const el = new OrigAudio(src);
          attach(el);
          if (src) state.lastSrc = String(src);
          return el;
        };
        window.Audio.prototype = OrigAudio.prototype;
      }
    })();
    (function installStatusObserver() {
      const record = (text) => {
        const clean = String(text || '').replace(/\\s+/g, ' ').trim();
        if (!clean) return;
        try {
          const prev = JSON.parse(sessionStorage.getItem('__qaStatusLog') || '[]');
          if (!prev.length || prev[prev.length - 1] !== clean) {
            prev.push(clean);
            sessionStorage.setItem('__qaStatusLog', JSON.stringify(prev));
          }
        } catch {}
      };
      const scan = () => {
        for (const node of document.querySelectorAll('[role="status"], [aria-live]')) {
          record(node.textContent);
        }
      };
      const obs = new MutationObserver(() => scan());
      const start = () => {
        if (!document.body) return;
        scan();
        obs.observe(document.body, { childList: true, subtree: true, characterData: true });
      };
      if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', start, { once: true });
      } else {
        start();
      }
    })();
    ${focusStateHelperScript()}
  `
}

async function loginViaUi(cdp, appUrl, handle, password, timeout) {
  await goto(cdp, `${appUrl}/login`, { timeout })
  const hHit = await tabUntil(cdp, '@@id:login-handle@@', { maxTabs: 40 })
  assert(hHit, 'Could not Tab to #login-handle on /login')
  await typeText(cdp, handle)
  const pHit = await tabUntil(cdp, '@@id:login-password@@', { maxTabs: 15 })
  assert(pHit, 'Could not Tab to #login-password on /login')
  await typeText(cdp, password)
  const submitHit = await tabUntil(cdp, '登录', { maxTabs: 20 })
  assert(submitHit, 'Could not Tab to 登录 button')
  await key(cdp, 'Enter')
  const ok = await waitFor(cdp, `!location.pathname.startsWith('/login') && document.body.innerText.includes('任务库')`, { timeout })
  assert(ok, 'Login redirect failed')
}

async function runT407(opts, { cdp, answers, checks, consoleErrors, badResponses, extra }) {
  const appUrl = opts.url.replace(/\/+$/, '')
  const timeout = opts.timeoutMs
  const check = (name, ok, evidence = '') => {
    checks.push({ name, ok: Boolean(ok), evidence: String(evidence ?? '') })
    return Boolean(ok)
  }

  let rl = null
  const nextLine = () => {
    if (!rl) {
      rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
    }
    return new Promise((res) => rl.once('line', res))
  }

  try {
    // 1. Keyboard-only registration on /register
  const handle = opts.handle || `t407_${Date.now().toString(36)}`
  const password = opts.password || 'Qa-T4-Pass-2026!'
  await goto(cdp, `${appUrl}/register`, { timeout })
  const hHit = await tabUntil(cdp, '@@id:handle@@', { maxTabs: 40 })
  check('register_tab_handle', Boolean(hHit), hHit?.descriptor ?? '')
  await typeText(cdp, handle)

  const pHit = await tabUntil(cdp, '@@id:password@@', { maxTabs: 15 })
  check('register_tab_password', Boolean(pHit), pHit?.descriptor ?? '')
  await typeText(cdp, password)

  const submitReg = await tabUntil(cdp, '注册并进入目录', { maxTabs: 20 })
  check('register_tab_submit', Boolean(submitReg), submitReg?.descriptor ?? '')
  await key(cdp, 'Enter')

  const inCatalog = await waitFor(
    cdp,
    `location.pathname.startsWith('/catalog') && document.body.innerText.includes('共 22 个已发布任务')`,
    { timeout },
  )
  check('registered_landed_catalog_22', Boolean(inCatalog))
  badResponses.length = 0

  // 2. Keyboard-only consent switches on /account
  const accHit = await tabUntil(cdp, '账号与模式', { maxTabs: 60 })
  check('tab_nav_account', Boolean(accHit), accHit?.descriptor ?? '')
  await key(cdp, 'Enter')
  await waitFor(cdp, `location.pathname.startsWith('/account') && document.body.innerText.includes('授权与留存')`, { timeout })

  for (const [keyName, ariaTarget] of [
    ['consent_training_notice', '训练告知授权'],
    ['consent_text_egress', '文本外发授权'],
  ]) {
    const swHit = await tabUntil(cdp, `@@aria:${ariaTarget}@@`, { maxTabs: 80 })
    check(`tab_${keyName}`, Boolean(swHit), swHit?.descriptor ?? '')
    await key(cdp, 'Enter')
    const switched = await waitFor(
      cdp,
      `(() => {
        const sw = [...document.querySelectorAll('[role="switch"]')].find((b) => (b.getAttribute('aria-label') || '').includes(${JSON.stringify(ariaTarget)}));
        return !!sw && sw.getAttribute('aria-checked') === 'true' && !sw.disabled;
      })()`,
      { timeout },
    )
    check(`${keyName}_granted`, Boolean(switched))
  }

  // Handshake 1: let Python configure BYOK slots for this registered user
  if (opts.interactive) {
    const { cookies } = await cdp.send('Network.getCookies', { urls: [appUrl] })
    const sessionCookie = cookies.find((c) => c.name === 'session')?.value || ''
    assert(sessionCookie, 'Missing Chrome session cookie at handshake 1')
    process.stdout.write(`${JSON.stringify({ event: 'registered_and_consented', handle, sessionCookie })}\n`)
    const line = await nextLine()
    const cmd = JSON.parse(line)
    assert.equal(cmd.action, 'continue_to_catalog', `Unexpected handshake 1 cmd: ${line}`)
  }

  // 3. Keyboard browse 22-scenario catalog + role filter + role="status" announcement
  const catNavHit = await tabUntil(cdp, '任务库', { maxTabs: 80 })
  check('tab_nav_catalog', Boolean(catNavHit), catNavHit?.descriptor ?? '')
  await key(cdp, 'Enter')
  await waitFor(cdp, `location.pathname.startsWith('/catalog') && document.body.innerText.includes('共 22 个已发布任务')`, { timeout })

  const liCount = await evaluate(cdp, `document.querySelectorAll('main ul > li').length`)
  check('catalog_22_cards_rendered', Number(liCount) === 22, `count=${liCount}`)

  const selHit = await tabUntil(cdp, '@@select:按角色筛选@@', { maxTabs: 40 })
  check('tab_role_filter_select', Boolean(selHit), selHit?.descriptor ?? '')
  const roleCounts = { 面试官: 9, 客户方对接人: 7, 项目经理: 6 }
  const roles = await evaluate(cdp, `Array.from(document.activeElement.options).slice(1).map(o => o.value)`)
  assert.deepEqual([...roles].sort(), Object.keys(roleCounts).sort())
  for (const role of roles) {
    await key(cdp, 'ArrowDown')
    const filtered = await waitFor(
      cdp,
      `document.activeElement.value === ${JSON.stringify(role)} &&
       document.querySelectorAll('main ul > li').length === ${roleCounts[role]}`,
      { timeout: 10000 },
    )
    check(`role_filter_narrowed_to_${roleCounts[role]}`, Boolean(filtered), role)
  }
  for (const _role of roles) await key(cdp, 'ArrowUp')
  const resetAll = await waitFor(
    cdp,
    `(() => {
      const sel = document.querySelector('select');
      return !!sel && sel.value === 'all' && document.querySelectorAll('main ul > li').length === 22;
    })()`,
    { timeout: 10000 },
  )
  check('role_filter_reset_to_22', Boolean(resetAll))

  const filterLog = await evaluate(cdp, `JSON.parse(sessionStorage.getItem('__qaStatusLog') || '[]')`)
  check(
    'catalog_filter_live_region_announced',
    Array.isArray(filterLog) && filterLog.some((t) => t.includes('已筛选角色')) && filterLog.some((t) => t.includes('已显示全部角色的任务')),
    JSON.stringify(filterLog),
  )

  // 4. Open C01-v4 detail -> Start text practice
  const c01Hit = await tabUntil(cdp, '@@href:id=c01@@', { maxTabs: 120 })
  check('tab_c01_card_link', Boolean(c01Hit), c01Hit?.descriptor ?? '')
  await key(cdp, 'Enter')
  await waitFor(cdp, `location.pathname.startsWith('/scenario') && document.body.innerText.includes('公开约束')`, { timeout })
  const leak = await evaluate(cdp, `['hiddenReferences', 'ref.remedy-completeness'].filter((t) => document.body.innerText.includes(t))`)
  check('scenario_no_hidden_ref_leak', leak.length === 0, JSON.stringify(leak))

  const startHit = await tabUntil(cdp, '开始文字练习', { maxTabs: 40 })
  check('tab_start_text_practice', Boolean(startHit), startHit?.descriptor ?? '')
  await key(cdp, 'Enter')
  const inPractice = await waitFor(
    cdp,
    `location.pathname.startsWith('/practice') && !location.search.includes('session=new') && !!document.querySelector('#answer')`,
    { timeout },
  )
  check('entered_practice_session', Boolean(inPractice))
  const sessionId = await evaluate(cdp, `new URLSearchParams(location.search).get('session')`)
  assert(sessionId, 'Missing sessionId in /practice URL')
  extra.sessionId = sessionId

  // 5. Complete turns 1..3 via Ctrl+Enter
  for (let round = 1; round <= 3; round += 1) {
    await waitFor(
      cdp,
      `!!document.querySelector('#answer') && !document.querySelector('#answer').disabled && document.querySelector('#answer').value === '' && !document.body.innerText.includes('正在等待扮演回应')`,
      { timeout },
    )
    const ansHit = await tabUntil(cdp, '@@answer@@', { maxTabs: 25 })
    check(`turn_${round}_focus_answer`, Boolean(ansHit))
    await typeText(cdp, answers[round - 1])
    await key(cdp, 'Enter', { modifiers: ['Control'] })
    const done = await waitFor(cdp, `/已完成轮次\\s*${round}\\/8/.test(document.body.innerText)`, { timeout: 60000 })
    check(`turn_${round}_complete`, Boolean(done))
  }

  // 6. Abandon dialog -> Escape -> focus return check
  const abandonHit = await tabUntil(cdp, '放弃练习', { maxTabs: 30 })
  check('tab_abandon_button', Boolean(abandonHit), abandonHit?.descriptor ?? '')
  await key(cdp, 'Enter')
  const dialogFocusedCancel = await waitFor(
    cdp,
    `(() => {
      const dlg = document.querySelector('[role="dialog"]');
      const ae = document.activeElement;
      return !!dlg && !!ae && ae.matches('button[data-autofocus="cancel"]');
    })()`,
    { timeout: 10000 },
  )
  check('abandon_dialog_initial_focus_cancel', Boolean(dialogFocusedCancel))
  await key(cdp, 'Escape')
  const dialogClosedFocusReturned = await waitFor(
    cdp,
    `(() => {
      const dlg = document.querySelector('[role="dialog"]');
      const ae = document.activeElement;
      return !dlg && !!ae && ae.tagName === 'BUTTON' && (ae.textContent || '').includes('放弃练习');
    })()`,
    { timeout: 10000 },
  )
  check('abandon_dialog_escape_returns_focus', Boolean(dialogClosedFocusReturned))

  // 7. Capture phase & server state before location.reload(), then reload and verify restoration
  const beforeReload = await evaluate(cdp, `(async () => {
    const resp = await fetch('/api/v1/sessions/' + encodeURIComponent(${JSON.stringify(sessionId)}));
    const data = await resp.json();
    const dts = [...document.querySelectorAll('dt')];
    const phaseDt = dts.find((n) => n.textContent.includes('当前阶段'));
    const phaseUi = phaseDt?.nextElementSibling?.textContent?.trim() || '';
    return { phaseUi, phaseCode: data.phaseCode, completedTurns: data.progress?.completedTurns, allowedActions: data.allowedActions };
  })()`)
  check('before_reload_3_turns', beforeReload?.completedTurns === 3, JSON.stringify(beforeReload))

  const oldOrigin = await evaluate(cdp, 'performance.timeOrigin')
  await cdp.send('Page.reload')
  const rendered = await waitFor(cdp, `performance.timeOrigin !== ${oldOrigin} &&
    document.readyState === 'complete' && !!document.querySelector('#answer') &&
    [...document.querySelectorAll('dt')].some(d => d.textContent.includes('当前阶段')) &&
    /已完成轮次\\s*3\\/8/.test(document.body.innerText)`, { timeout })
  assert(rendered, 'Reloaded practice page did not render turn 3, phase and answer control')
  const afterReload = await evaluate(cdp, `(async () => {
    const resp = await fetch('/api/v1/sessions/' + encodeURIComponent(${JSON.stringify(sessionId)}));
    const data = await resp.json();
    const dts = [...document.querySelectorAll('dt')];
    const phaseDt = dts.find((n) => n.textContent.includes('当前阶段'));
    const phaseUi = phaseDt?.nextElementSibling?.textContent?.trim() || '';
    const answerEl = document.querySelector('#answer');
    const submitBtn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').includes('结束并评分'));
    return {
      phaseUi,
      phaseCode: data.phaseCode,
      completedTurns: data.progress?.completedTurns,
      allowedActions: data.allowedActions,
      answerEnabled: !!answerEl && !answerEl.disabled,
      submitEnabled: !!submitBtn && !submitBtn.disabled,
    };
  })()`)
  const reloadOk = (
    afterReload?.completedTurns === 3 &&
    afterReload?.phaseCode === beforeReload?.phaseCode &&
    afterReload?.phaseUi === beforeReload?.phaseUi &&
    JSON.stringify(afterReload?.allowedActions) === JSON.stringify(beforeReload?.allowedActions) &&
    afterReload?.answerEnabled &&
    afterReload?.submitEnabled
  )
  check('reload_restored_phase_turns_actions', Boolean(reloadOk), JSON.stringify({ beforeReload, afterReload }))

  // 8. Complete turns 4..8 via Ctrl+Enter and verify turn limit reached
  for (let round = 4; round <= 8; round += 1) {
    await waitFor(
      cdp,
      `!!document.querySelector('#answer') && !document.querySelector('#answer').disabled && document.querySelector('#answer').value === '' && !document.body.innerText.includes('正在等待扮演回应')`,
      { timeout },
    )
    const ansHit = await tabUntil(cdp, '@@answer@@', { maxTabs: 25 })
    check(`turn_${round}_focus_answer`, Boolean(ansHit))
    await typeText(cdp, answers[round - 1])
    await key(cdp, 'Enter', { modifiers: ['Control'] })
    const done = await waitFor(cdp, `/已完成轮次\\s*${round}\\/8/.test(document.body.innerText)`, { timeout: 60000 })
    check(`turn_${round}_complete`, Boolean(done))
  }

  const limitState = await evaluate(cdp, `(() => {
    const txt = document.body.innerText;
    const turnBtn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').includes('发送回答'));
    const submitBtn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').includes('结束并评分'));
    return {
      hasLimitNotice: txt.includes('已达到轮次上限'),
      turnBtnDisabled: !!turnBtn && turnBtn.disabled,
      submitBtnEnabled: !!submitBtn && !submitBtn.disabled,
    };
  })()`)
  check(
    'turn_8_limit_enforced',
    Boolean(limitState?.hasLimitNotice && limitState?.turnBtnDisabled && limitState?.submitBtnEnabled),
    JSON.stringify(limitState),
  )

  // 9. Submit -> wait REPORT_READY -> verify status announcements -> /report evidence focus jump & tables
  const submitHit = await tabUntil(cdp, '结束并评分', { maxTabs: 25 })
  check('tab_submit_session', Boolean(submitHit), submitHit?.descriptor ?? '')
  await key(cdp, 'Enter')

  const ready = await waitFor(
    cdp,
    `document.body.innerText.includes('查看诊断报告') && (document.body.innerText.includes('报告就绪') || document.body.innerText.includes('报告已就绪'))`,
    { timeout: 180000, interval: 500 },
  )
  check('report_ready', Boolean(ready))

  await waitFor(
    cdp,
    `JSON.parse(sessionStorage.getItem('__qaStatusLog') || '[]').some((s) => s.includes('报告已就绪'))`,
    { timeout: 3000, interval: 50 },
  )
  const statusLog = await evaluate(cdp, `JSON.parse(sessionStorage.getItem('__qaStatusLog') || '[]')`)
  const hasTurnStatus = Array.isArray(statusLog) && statusLog.some((s) => s.includes('作答已固化'))
  const hasPhaseStatus = Array.isArray(statusLog) && statusLog.some((s) => s.includes('阶段'))
  const hasReadyStatus = Array.isArray(statusLog) && statusLog.some((s) => s.includes('报告已就绪'))
  check('live_region_status_announcements', Boolean(hasTurnStatus && hasPhaseStatus && hasReadyStatus), JSON.stringify(statusLog))

  const viewReportHit = await tabUntil(cdp, '查看诊断报告', { maxTabs: 25 })
  check('tab_view_report', Boolean(viewReportHit), viewReportHit?.descriptor ?? '')
  await key(cdp, 'Enter')

  await waitFor(
    cdp,
    `location.pathname.startsWith('/report') && document.body.innerText.includes('维度明细') && document.body.innerText.includes('定位证据')`,
    { timeout },
  )

  const locateHit = await tabUntil(cdp, '定位证据', { maxTabs: 80 })
  check('tab_locate_evidence', Boolean(locateHit), locateHit?.descriptor ?? '')
  await key(cdp, 'Enter')

  const markCheck = await waitFor(
    cdp,
    `(() => {
      const marks = [...document.querySelectorAll('mark.evidence-mark')];
      if (!marks.length) return null;
      const ae = document.activeElement;
      const focusedIsMark = !!ae && ae.tagName === 'MARK' && ae.classList.contains('evidence-mark');
      const m = focusedIsMark ? ae : marks[0];
      const st = getComputedStyle(m);
      const after = getComputedStyle(m, '::after');
      return {
        count: marks.length,
        focusedIsMark,
        markText: m.textContent || '',
        underline: st.textDecorationLine,
        afterContent: after.content,
      };
    })()`,
    { timeout: 10000 },
  )
  check(
    'evidence_mark_focus_and_non_color_cue',
    Boolean(
      markCheck &&
      markCheck.count >= 1 &&
      markCheck.focusedIsMark &&
      String(markCheck.underline).includes('underline') &&
      String(markCheck.afterContent).includes('证据')
    ),
    JSON.stringify(markCheck),
  )

  // Verify [startCp, endCp) code-point slice parity against API report + session turns -> utterance.segments
  const spanMatch = await evaluate(cdp, `(async () => {
    const sid = ${JSON.stringify(sessionId)};
    const rResp = await fetch('/api/v1/sessions/' + encodeURIComponent(sid) + '/report');
    const report = rResp.ok ? await rResp.json() : {};
    const sResp = await fetch('/api/v1/sessions/' + encodeURIComponent(sid));
    const session = sResp.ok ? await sResp.json() : {};

    const referenced = new Set(
      (report.criteria || []).flatMap((c) => (c.evidence || []).map((ev) => ev.utteranceId)),
    );
    const turnIds = [...new Set(
      (session.recentTurns || [])
        .filter((t) => referenced.size === 0 || (t.studentAnswer && referenced.has(t.studentAnswer.utteranceId)))
        .map((t) => t.turnId),
    )];

    const turns = await Promise.all(
      turnIds.map(async (turnId) => {
        const tResp = await fetch(
          '/api/v1/sessions/' + encodeURIComponent(sid) + '/turns/' + encodeURIComponent(turnId),
        );
        return { ok: tResp.ok, status: tResp.status, data: tResp.ok ? await tResp.json() : null };
      }),
    );
    const turnsOk = turns.length > 0 && turns.every((t) => t.ok && Array.isArray(t.data?.utterances));
    const uttItems = turns.flatMap((t) => t.data?.utterances || []);
    const byId = new Map(uttItems.map((u) => [u.utteranceId, u]));
    const marks = [...document.querySelectorAll('mark.evidence-mark')].map((m) => m.textContent || '');
    const expectedSpans = [];
    for (const c of (report.criteria || [])) {
      for (const ev of (c.evidence || [])) {
        const utt = byId.get(ev.utteranceId);
        const seg = (utt?.segments || []).find((s) => s.segmentId === ev.segmentId);
        const segText = seg?.text || '';
        const span = (
          seg &&
          Number.isInteger(ev.startCp) &&
          Number.isInteger(ev.endCp)
        ) ? Array.from(segText).slice(ev.startCp, ev.endCp).join('') : '';
        expectedSpans.push({
          code: c.code,
          utteranceId: ev.utteranceId,
          segmentId: ev.segmentId,
          quote: ev.quote,
          span,
        });
      }
    }
    const firstMark = marks[0] || '';
    const matched = (
      rResp.ok &&
      sResp.ok &&
      turnsOk &&
      firstMark.length > 0 &&
      expectedSpans.some((e) => e.span === firstMark && e.quote === firstMark)
    );
    return {
      rStatus: rResp.status,
      sStatus: sResp.status,
      turnsOk,
      turnCount: turnIds.length,
      matched,
      firstMark,
      sampleSpan: expectedSpans[0] || null,
    };
  })()`)
  check('evidence_codepoint_span_match', Boolean(spanMatch?.matched), JSON.stringify(spanMatch))

  // Verify Radar <figure role="img"> + Radar equivalent table + Criterion table
  const reportTables = await evaluate(cdp, `(() => {
    const fig = document.querySelector('figure');
    const roleImg = fig?.querySelector('[role="img"]');
    const ariaLabel = roleImg?.getAttribute('aria-label') || '';
    const radarTable = [...document.querySelectorAll('table')].find((t) => /雷达图等价数据/.test(t.querySelector('caption')?.textContent || ''));
    const critTable = [...document.querySelectorAll('table')].find((t) => /维度明细等价数据表/.test(t.querySelector('caption')?.textContent || ''));
    return {
      hasRoleImg: Boolean(roleImg && ariaLabel.length > 0),
      radarRows: radarTable ? radarTable.querySelectorAll('tbody tr').length : 0,
      critRows: critTable ? critTable.querySelectorAll('tbody tr').length : 0,
    };
  })()`)
  check(
    'report_radar_and_equivalent_tables',
    Boolean(reportTables?.hasRoleImg && reportTables?.radarRows === 6 && reportTables?.critRows >= 1),
    JSON.stringify(reportTables),
  )

  // Handshake 2: let Python complete 2nd c01 session so /progress has 2 comparable points
  if (opts.interactive) {
    const { cookies } = await cdp.send('Network.getCookies', { urls: [appUrl] })
    const sessionCookie = cookies.find((c) => c.name === 'session')?.value || ''
    assert(sessionCookie, 'Missing Chrome session cookie at handshake 2')
    process.stdout.write(`${JSON.stringify({ event: 'report_verified', sessionId, handle, sessionCookie })}\n`)
    const line = await nextLine()
    const cmd = JSON.parse(line)
    assert.equal(cmd.action, 'continue_to_progress', `Unexpected handshake 2 cmd: ${line}`)
  }

  // 10. Keyboard-navigate to /progress and verify trend + dimension equivalent tables
  const progHit = await tabUntil(cdp, '成长曲线', { maxTabs: 120 })
  check('tab_nav_progress', Boolean(progHit), progHit?.descriptor ?? '')
  await key(cdp, 'Enter')

  const progLoaded = await waitFor(
    cdp,
    `location.pathname.startsWith('/progress') && [...document.querySelectorAll('table')].some((t) => /趋势图等价数据/.test(t.querySelector('caption')?.textContent || ''))`,
    { timeout },
  )
  check('progress_page_loaded', Boolean(progLoaded))

  const progTables = await evaluate(cdp, `(() => {
    const trendTbl = [...document.querySelectorAll('table')].find((t) => /趋势图等价数据/.test(t.querySelector('caption')?.textContent || ''));
    const dimTbl = [...document.querySelectorAll('table')].find((t) => /维度等价数据表/.test(t.querySelector('caption')?.textContent || ''));
    return {
      trendRows: trendTbl ? trendTbl.querySelectorAll('tbody tr').length : 0,
      dimRows: dimTbl ? dimTbl.querySelectorAll('tbody tr').length : 0,
      dimCols: dimTbl ? dimTbl.querySelectorAll('thead th').length : 0,
    };
  })()`)
  check(
    'progress_equivalent_tables_2_points',
    Boolean(progTables?.trendRows >= 2 && progTables?.dimRows === 6 && progTables?.dimCols >= 3),
    JSON.stringify(progTables),
  )

  const mediaCalls = await evaluate(cdp, `window.__qaMediaCalls ?? 0`)
  check('zero_getUserMedia_calls', Number(mediaCalls) === 0, `calls=${mediaCalls}`)
  const errCount = consoleErrors.filter((line) => !/favicon/i.test(line)).length
  check('zero_console_errors', errCount === 0, JSON.stringify(consoleErrors))
  const apiFailures = badResponses.filter((line) => /\/api\/v1/.test(line))
  check('zero_api_failures', apiFailures.length === 0, JSON.stringify(apiFailures))
  } finally {
    rl?.close()
  }
}

async function checkT403Rewrite(cdp, check, timeout, { ordinal, draft }, operations) {
  assert(Number.isInteger(ordinal) && typeof draft === 'string' && draft.length > 0)
  const panel = "document.getElementById('report-rounds')"
  const review = `${panel}.querySelector('[aria-label="AI 复评新稿"]')`
  async function click(label, twice = false) {
    const button = `[...${panel}.querySelectorAll('button')].find(b => b.innerText.trim() === ${JSON.stringify(label)} && !b.disabled && b.offsetParent)`
    assert(await waitFor(cdp, `Boolean(${button})`, { timeout }), `Missing ${label}`)
    await evaluate(cdp, `(() => { const b = ${button}; b.click(); if (${twice}) b.click() })()`)
  }
  await click(`第 ${ordinal} 轮`)
  await click('动手改写')
  assert(await waitFor(cdp, `${panel}.innerText.includes('本轮改写目标 · D4.2')`, { timeout }))
  await evaluate(cdp, `${panel}.querySelector('textarea').focus()`)
  await typeText(cdp, draft)
  await click('查看改动')
  await click('AI 复评新稿')
  const ready = await waitFor(cdp, `${review}.innerText.includes('确认发送并复评')`, { timeout })
  assert(ready, 'No rewrite plan confirmation')
  const preview = await evaluate(cdp, `${review}.innerText`)
  for (const text of ['OpenAI 兼容接口', 'gpt-judge-t403', 'API 费用', '本轮问题', 'D4.2', '新稿']) {
    assert(preview.includes(text), `Missing disclosure: ${text}`)
  }
  const matches = await evaluate(cdp, `(() => {
    const question = [...${panel}.querySelectorAll('h3')].find(h => h.textContent.trim() === '本轮提问').nextElementSibling.textContent
    return !!question && ${review}.querySelector('blockquote')?.textContent === question
  })()`)
  assert(matches, 'Rewrite plan must show the actual question')
  assert.deepEqual(operations, ['GET'])
  check('rewrite_plan_before_dispatch', true)

  // Two synchronous clicks must result in only one billable request.
  await click('确认发送并复评', true)
  const done = await waitFor(cdp, `${review}.innerText.includes('单项练习反馈 · D4.2') || !!${review}.querySelector('[role="alert"]')`, { timeout })
  const feedback = await evaluate(cdp, `${review}.innerText`)
  assert(done && feedback.includes('单项练习反馈 · D4.2'), `Missing rewrite feedback: ${feedback}`)
  check('rewrite_cited_draft', await evaluate(cdp, `${review}.querySelector('blockquote')?.textContent`) === `“${draft}”`)
  check('rewrite_feedback_without_scoring', ['不计分', 'gpt-judge-t403', 'stub judge：D4.2', '补充具体责任人与截止时间节点。'].every(text => feedback.includes(text)))
}

async function runT403ReportCta(opts, { cdp, answers, checks, consoleErrors, badResponses, extra }) {
  const targetUrl = opts.url
  const baseOrigin = new URL(targetUrl).origin
  const timeout = opts.timeoutMs
  const check = (name, ok, evidence = '') => {
    checks.push({ name, ok: Boolean(ok), evidence: String(evidence ?? '') })
    return Boolean(ok)
  }

  if (opts.handle) {
    await loginViaUi(cdp, baseOrigin, opts.handle, opts.password, timeout)
    badResponses.length = 0
  }

  const operations = []
  cdp.on('Network.requestWillBeSent', ({ request }) => {
    if (new URL(request.url).pathname.endsWith('/report/rewrite-review')) operations.push(request.method)
  })
  await goto(cdp, targetUrl, { timeout })
  await waitFor(cdp, `location.pathname.startsWith('/report') && document.body.innerText.includes('维度明细')`, { timeout })
  const placeholderPresent = await evaluate(cdp, `document.body.innerText.includes('专项训练尚未开放')`)
  check('placeholder_button_removed', !placeholderPresent)
  await checkT403Rewrite(cdp, check, timeout, answers[0], operations)

  const clicked = await evaluate(cdp, `(() => {
    const candidates = [...document.querySelectorAll('a, button')];
    const target = candidates.find((el) => /专项|复练|去练习/.test(el.textContent || '') && !el.disabled && el.offsetParent !== null);
    if (!target) return null;
    const text = (target.textContent || '').trim();
    target.click();
    return text;
  })()`)
  check('clicked_targeted_practice_cta', Boolean(clicked), String(clicked ?? ''))

  const navScenario = await waitFor(
    cdp,
    `location.pathname.startsWith('/scenario') || location.pathname.startsWith('/practice')`,
    { timeout },
  )
  check('navigated_to_targeted_page', Boolean(navScenario))

  const curPath = await evaluate(cdp, `location.pathname`)
  if (String(curPath).startsWith('/scenario')) {
    await waitFor(cdp, `document.body.innerText.includes('开始文字练习')`, { timeout })
    const targetKey = await evaluate(cdp, `new URLSearchParams(location.search).get('id')`)
    extra.targetKey = targetKey
    await evaluate(cdp, `(() => {
      const btn = [...document.querySelectorAll('button, a')].find((b) => (b.textContent || '').includes('开始文字练习') && !b.disabled);
      if (btn) btn.click();
    })()`)
    const inPractice = await waitFor(
      cdp,
      `location.pathname.startsWith('/practice') && !location.search.includes('session=new')`,
      { timeout },
    )
    check('started_targeted_practice_session', Boolean(inPractice))
  }

  extra.targetSessionId = await evaluate(cdp, `new URLSearchParams(location.search).get('session')`)
  check('target_session_id_created', Boolean(extra.targetSessionId), String(extra.targetSessionId ?? ''))
  assert.deepEqual(operations, ['GET', 'POST'])
  check('rewrite_single_post', true)
  check('zero_console_errors', consoleErrors.filter((l) => !/favicon/i.test(l)).length === 0, JSON.stringify(consoleErrors))
  check('zero_api_failures', badResponses.filter((l) => /\/api\/v1/.test(l)).length === 0, JSON.stringify(badResponses))
}

async function runT403ProgressCheck(opts, { cdp, checks, consoleErrors, badResponses, extra }) {
  const targetUrl = opts.url
  const baseOrigin = new URL(targetUrl).origin
  const timeout = opts.timeoutMs
  const check = (name, ok, evidence = '') => {
    checks.push({ name, ok: Boolean(ok), evidence: String(evidence ?? '') })
    return Boolean(ok)
  }

  if (opts.handle) {
    await loginViaUi(cdp, baseOrigin, opts.handle, opts.password, timeout)
    badResponses.length = 0
  }

  await goto(cdp, targetUrl, { timeout })
  const loaded = await waitFor(
    cdp,
    `location.pathname.startsWith('/progress') && [...document.querySelectorAll('table')].some((t) => /趋势图等价数据/.test(t.querySelector('caption')?.textContent || ''))`,
    { timeout },
  )
  check('progress_loaded', Boolean(loaded))

  const summary = await evaluate(cdp, `(() => {
    const trendTbl = [...document.querySelectorAll('table')].find((t) => /趋势图等价数据/.test(t.querySelector('caption')?.textContent || ''));
    const dimTbl = [...document.querySelectorAll('table')].find((t) => /维度等价数据表/.test(t.querySelector('caption')?.textContent || ''));
    const dimRows = dimTbl ? [...dimTbl.querySelectorAll('tbody tr')].map((tr) => [...tr.querySelectorAll('th, td')].map((c) => c.textContent.trim())) : [];
    const inclusion = document.getElementById('growth-inclusion');
    const excluded = inclusion ? [...inclusion.querySelectorAll('li a[href*="/report?"]')].map(
      a => new URL(a.href).searchParams.get('session')
    ) : [];
    const hasIncomparable = Boolean(inclusion && (excluded.length
      ? inclusion.querySelector('[aria-label="不可比记录及原因"]')
      : inclusion.innerText.includes('当前没有不可比记录')));
    return {
      trendRows: trendTbl ? trendTbl.querySelectorAll('tbody tr').length : 0,
      dimRows,
      hasIncomparable,
      excluded,
    };
  })()`)
  extra.progressSummary = summary
  check(
    'progress_trend_and_incomparable_verified',
    Boolean(summary?.trendRows >= 2 && summary?.dimRows?.length === 6 && summary?.hasIncomparable),
    JSON.stringify(summary),
  )
  check('zero_console_errors', consoleErrors.filter((l) => !/favicon/i.test(l)).length === 0, JSON.stringify(consoleErrors))
  check('zero_api_failures', badResponses.filter((l) => /\/api\/v1/.test(l)).length === 0, JSON.stringify(badResponses))
}

async function runT2TextFailedRecovery(opts, { cdp, checks, consoleErrors, badResponses }) {
  const baseOrigin = opts.url.replace(/\/+$/, '')
  const timeout = opts.timeoutMs
  const check = (name, ok, evidence = '') => {
    checks.push({ name, ok: Boolean(ok), evidence: String(evidence ?? '') })
    return Boolean(ok)
  }
  assert(opts.handle && opts.sessionId, '--handle and --session-id required')
  await loginViaUi(cdp, baseOrigin, opts.handle, opts.password, timeout)
  badResponses.length = 0

  await goto(cdp, `${baseOrigin}/practice?session=${encodeURIComponent(opts.sessionId)}`, { timeout })
  // The API fixture already verifies FAILED. The desktop renders a localized alert.
  const textFailureAlert = `[...document.querySelectorAll('[role="alert"]')].some(
    (el) => el.getClientRects().length && /扮演服务|本轮处理失败|本轮角色回应失败|原作答已保留/.test(el.innerText),
  )`
  const failedShown = await waitFor(
    cdp,
    `${textFailureAlert} && document.body.innerText.includes('放弃本轮')`,
    { timeout },
  )
  check('text_failed_state_visible', Boolean(failedShown))

  const uiState = await evaluate(cdp, `(() => {
    const txt = document.body.innerText || '';
    return {
      hasVoiceFailureText: txt.includes('本轮语音处理失败'),
      hasRecordBtn: [...document.querySelectorAll('button')].some((b) => (b.textContent || '').includes('开始录音')),
      hasVoiceFileInput: !!document.querySelector('#voice-audio-file'),
      hasDiscardBtn: [...document.querySelectorAll('button')].some((b) => (b.textContent || '').trim() === '放弃本轮'),
    };
  })()`)
  check(
    'voice_panel_absent_for_text_failed',
    Boolean(!uiState?.hasVoiceFailureText && !uiState?.hasRecordBtn && !uiState?.hasVoiceFileInput && uiState?.hasDiscardBtn),
    JSON.stringify(uiState),
  )

  const discarded = await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').trim() === '放弃本轮' && !b.disabled);
    if (!btn) return false;
    btn.click();
    return true;
  })()`)
  check('clicked_discard_on_text_failed', Boolean(discarded))

  const composerRestored = await waitFor(
    cdp,
    `!!document.querySelector('#answer') && !document.querySelector('#answer').disabled && !(${textFailureAlert}) && !document.body.innerText.includes('放弃本轮')`,
    { timeout },
  )
  check('text_composer_restored_after_discard', Boolean(composerRestored))
  check('zero_console_errors', consoleErrors.filter((l) => !/favicon/i.test(l)).length === 0, JSON.stringify(consoleErrors))
  check('zero_api_failures', badResponses.filter((l) => /\/api\/v1/.test(l)).length === 0, JSON.stringify(badResponses))
}

async function runT2HistoryPagination(opts, { cdp, checks, consoleErrors, badResponses }) {
  const baseOrigin = opts.url.replace(/\/+$/, '')
  const timeout = opts.timeoutMs
  const check = (name, ok, evidence = '') => {
    checks.push({ name, ok: Boolean(ok), evidence: String(evidence ?? '') })
    return Boolean(ok)
  }
  assert(opts.handle, '--handle required')
  await loginViaUi(cdp, baseOrigin, opts.handle, opts.password, timeout)
  badResponses.length = 0

  await goto(cdp, `${baseOrigin}/history`, { timeout })
  const page1Loaded = await waitFor(
    cdp,
    `location.pathname.startsWith('/history') && document.querySelectorAll('tbody tr').length === 20`,
    { timeout },
  )
  check('history_initial_20_rows', Boolean(page1Loaded))

  const clickedMore = await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button')].find((b) => /加载更多|显示更多|下一页/.test(b.textContent || '') && !b.disabled);
    if (!btn) return null;
    btn.click();
    return (btn.textContent || '').trim();
  })()`)
  check('history_clicked_load_more', Boolean(clickedMore), String(clickedMore ?? ''))

  const page2Loaded = await waitFor(
    cdp,
    `document.querySelectorAll('tbody tr').length === 23`,
    { timeout },
  )
  check('history_loaded_all_23_rows', Boolean(page2Loaded))
  check('zero_console_errors', consoleErrors.filter((l) => !/favicon/i.test(l)).length === 0, JSON.stringify(consoleErrors))
  check('zero_api_failures', badResponses.filter((l) => /\/api\/v1/.test(l)).length === 0, JSON.stringify(badResponses))
}

async function runT2ReportOwnRecommendations(opts, { cdp, checks, consoleErrors, badResponses }) {
  const baseOrigin = opts.url.replace(/\/+$/, '')
  const timeout = opts.timeoutMs
  const check = (name, ok, evidence = '') => {
    checks.push({ name, ok: Boolean(ok), evidence: String(evidence ?? '') })
    return Boolean(ok)
  }
  assert(opts.handle && opts.sessionId, '--handle and --session-id required')
  await loginViaUi(cdp, baseOrigin, opts.handle, opts.password, timeout)
  badResponses.length = 0

  await goto(cdp, `${baseOrigin}/report?session=${encodeURIComponent(opts.sessionId)}`, { timeout })
  const loaded = await waitFor(
    cdp,
    `location.pathname.startsWith('/report') && document.body.innerText.includes('维度明细') && /专项|复练|薄弱/.test(document.body.innerText)`,
    { timeout },
  )
  check('report_loaded_with_recommendations', Boolean(loaded))

  const recInfo = await evaluate(cdp, `(() => {
    const section = document.querySelector('section[aria-labelledby="report-action"]')
      || [...document.querySelectorAll('section')].find((el) => /下一步练什么|专项复练/.test(el.textContent || ''));
    if (!section) return { hasSection: false, text: '', links: [] };
    const text = section.textContent || '';
    const links = [...section.querySelectorAll('a')].filter((a) => /专项|复练|去练习/.test(a.textContent || '')).map((a) => ({
      text: (a.textContent || '').trim(),
      href: a.getAttribute('href') || '',
    }));
    return { hasSection: true, text: text.slice(0, 800), links };
  })()`)
  const hasD4 = Boolean(
    recInfo?.hasSection && (
      /\bD4(?:\.\d+)?\b/.test(recInfo.text)
      || recInfo.links.some((l) => /\bD4\b|dimension=D4/i.test(`${l.text} ${l.href}`))
    ),
  )
  const leakedD1 = Boolean(
    !recInfo?.hasSection
    || /\bD1(?:\.\d+)?\b/.test(recInfo.text)
    || recInfo.links.some((l) => /\bD1\b|dimension=D1/i.test(`${l.text} ${l.href}`)),
  )
  check('report_targets_own_weak_d4_not_session_a_d1', Boolean(recInfo?.hasSection) && hasD4 && !leakedD1, JSON.stringify(recInfo))
  check('zero_console_errors', consoleErrors.filter((l) => !/favicon/i.test(l)).length === 0, JSON.stringify(consoleErrors))
  check('zero_api_failures', badResponses.filter((l) => /\/api\/v1/.test(l)).length === 0, JSON.stringify(badResponses))
}

async function runT2TtsMicMutexAndFallback(opts, { cdp, checks, consoleErrors, badResponses }) {
  const baseOrigin = opts.url.replace(/\/+$/, '')
  const timeout = opts.timeoutMs
  const check = (name, ok, evidence = '') => {
    checks.push({ name, ok: Boolean(ok), evidence: String(evidence ?? '') })
    return Boolean(ok)
  }
  assert(opts.handle && opts.sessionId && opts.sessionId2, '--handle, --session-id, --session-id-2 required')
  await loginViaUi(cdp, baseOrigin, opts.handle, opts.password, timeout)
  badResponses.length = 0

  await goto(cdp, `${baseOrigin}/practice?session=${encodeURIComponent(opts.sessionId)}`, { timeout })
  await waitFor(
    cdp,
    `[...document.querySelectorAll('button')].some((b) => (b.textContent || '').includes('开始录音'))`,
    { timeout },
  )

  // 1. Rapid double-click on 开始录音 triggers only 1 getUserMedia call
  await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').includes('开始录音'));
    if (btn) { btn.click(); btn.click(); }
  })()`)
  const recStarted = await waitFor(
    cdp,
    `[...document.querySelectorAll('button')].some((b) => (b.textContent || '').includes('停止录音'))`,
    { timeout: 10000 },
  )
  const mediaCalls = await evaluate(cdp, `window.__qaMediaCalls`)
  check('rapid_mic_double_click_single_stream', Boolean(recStarted && Number(mediaCalls) === 1), `calls=${mediaCalls}`)

  // Stop recording cleanly
  await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').includes('停止录音'));
    if (btn) btn.click();
  })()`)
  await waitFor(cdp, `[...document.querySelectorAll('button')].some((b) => (b.textContent || '').includes('开始录音'))`, { timeout: 10000 })

  // 2. Start TTS on opening, then click 开始录音 -> TTS must stop immediately (mutex)
  const ttsClicked = await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button')].find((b) => b.getAttribute('role') !== 'switch' && /朗读开场|朗读回复|播放|语音播报/.test(b.textContent || '') && !b.disabled);
    if (!btn) return false;
    btn.click();
    return true;
  })()`)
  check('tts_play_button_clicked', Boolean(ttsClicked))
  const ttsActiveBeforeMic = await waitFor(
    cdp,
    `(window.__qaAudioState?.playCalls || 0) >= 1 && (window.__qaAudioState?.activeCount || 0) >= 1`,
    { timeout: 15000, interval: 50 },
  )
  check('tts_active_before_mic_start', Boolean(ttsActiveBeforeMic))

  await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').includes('开始录音'));
    if (btn) btn.click();
  })()`)
  const mutexOk = await waitFor(
    cdp,
    `(window.__qaAudioState?.pauseCalls || 0) >= 1 && window.__qaAudioState?.activeCount === 0`,
    { timeout: 10000, interval: 50 },
  )
  const postMutexState = await evaluate(cdp, `({
    playCalls: window.__qaAudioState?.playCalls || 0,
    pauseCalls: window.__qaAudioState?.pauseCalls || 0,
    activeCount: window.__qaAudioState?.activeCount ?? -1,
  })`)
  check(
    'tts_stopped_on_mic_start_mutex',
    Boolean(
      mutexOk
      && Number(postMutexState?.pauseCalls) >= 1
      && Number(postMutexState?.activeCount) === 0
    ),
    JSON.stringify(postMutexState),
  )
  await waitFor(
    cdp,
    `[...document.querySelectorAll('button')].some((b) => (b.textContent || '').includes('停止录音') && !b.disabled)`,
    { timeout: 10000 },
  )
  await sleep(300)
  await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').includes('停止录音'));
    if (btn) btn.click();
  })()`)
  await waitFor(
    cdp,
    `[...document.querySelectorAll('button')].some((b) => (b.textContent || '').includes('开始录音') && !b.disabled)`,
    { timeout: 10000 },
  )

  // 3. Client-side SPA navigation aborts/stops active TTS cleanly before any full reload
  const beforeSwitch = await evaluate(cdp, `(() => {
    window.__qaNavSentinel = 'same_doc';
    return {
      playCalls: window.__qaAudioState?.playCalls || 0,
      pauseCalls: window.__qaAudioState?.pauseCalls || 0,
    };
  })()`)
  await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button')].find((b) => b.getAttribute('role') !== 'switch' && /朗读开场|朗读回复|播放|语音播报/.test(b.textContent || '') && !b.disabled);
    if (btn) btn.click();
  })()`)
  const ttsStartedBeforeSwitch = await waitFor(
    cdp,
    `(window.__qaAudioState?.playCalls || 0) > ${Number(beforeSwitch?.playCalls || 0)} && (window.__qaAudioState?.activeCount || 0) >= 1`,
    { timeout: 15000, interval: 50 },
  )
  check('tts_started_before_spa_switch', Boolean(ttsStartedBeforeSwitch))
  const spaLinkClicked = await evaluate(cdp, `(() => {
    const link = [...document.querySelectorAll('nav[aria-label="主导航"] a')]
      .find((a) => /^\\/(history|catalog)\\/?$/.test(a.getAttribute('href') || '') && a.offsetParent !== null);
    if (!link) return null;
    link.click();
    return link.getAttribute('href');
  })()`)
  assert(spaLinkClicked, 'AppRail client-side navigation link (/history or /catalog) not found')
  const spaNavigated = await waitFor(
    cdp,
    `/^\\/(history|catalog)/.test(location.pathname)`,
    { timeout },
  )
  const postSwitchState = await evaluate(cdp, `({
    sentinel: window.__qaNavSentinel || null,
    pathname: location.pathname,
    playCalls: window.__qaAudioState?.playCalls || 0,
    pauseCalls: window.__qaAudioState?.pauseCalls || 0,
    activeCount: window.__qaAudioState?.activeCount ?? -1,
  })`)
  check(
    'session_switch_stops_tts',
    Boolean(
      spaNavigated
      && postSwitchState?.sentinel === 'same_doc'
      && Number(postSwitchState?.playCalls) > Number(beforeSwitch?.playCalls || 0)
      && Number(postSwitchState?.pauseCalls) > Number(beforeSwitch?.pauseCalls || 0)
      && Number(postSwitchState?.activeCount) === 0
    ),
    JSON.stringify(postSwitchState),
  )
  await goto(cdp, `${baseOrigin}/practice?session=${encodeURIComponent(opts.sessionId2)}`, { timeout })

  // 4. Intercept POST /tts with 503 TTS_UNAVAILABLE -> text stays visible + error alert shown
  await cdp.send('Fetch.enable', { patterns: [{ urlPattern: '*/api/v1/sessions/*/tts', requestStage: 'Request' }] })
  const unsubFetch = cdp.on('Fetch.requestPaused', async (ev) => {
    try {
      await cdp.send('Fetch.fulfillRequest', {
        requestId: ev.requestId,
        responseCode: 503,
        responseHeaders: [{ name: 'Content-Type', value: 'application/json' }],
        body: Buffer.from(JSON.stringify({ code: 'TTS_UNAVAILABLE', message: '本地语音合成暂不可用' }), 'utf-8').toString('base64'),
      })
    } catch {}
  })
  badResponses.length = 0
  await waitFor(
    cdp,
    `[...document.querySelectorAll('button')].some((b) => b.getAttribute('role') !== 'switch' && /朗读开场|朗读回复|播放|语音播报/.test(b.textContent || '') && !b.disabled)`,
    { timeout },
  )
  await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button')].find((b) => b.getAttribute('role') !== 'switch' && /朗读开场|朗读回复|播放|语音播报/.test(b.textContent || '') && !b.disabled);
    if (btn) btn.click();
  })()`)
  const fallbackVisible = await waitFor(
    cdp,
    `document.body.innerText.includes('固定开场') && [...document.querySelectorAll('[role="alert"]')].some((el) => /语音播报暂不可用|暂不可用|仍可正常阅读/.test(el.innerText || el.textContent || ''))`,
    { timeout: 10000 },
  )
  const alertText = await evaluate(cdp, `(() => {
    const el = [...document.querySelectorAll('[role="alert"]')].find((node) => /语音播报暂不可用|暂不可用|仍可正常阅读/.test(node.innerText || node.textContent || ''));
    return el ? (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim() : '';
  })()`)
  check(
    'tts_503_keeps_role_text_and_shows_alert',
    Boolean(fallbackVisible && /语音播报暂不可用|暂不可用|仍可正常阅读/.test(alertText || '')),
    alertText || '',
  )
  unsubFetch()
  await cdp.send('Fetch.disable').catch(() => {})
  check('zero_console_errors', consoleErrors.filter((l) => !/favicon/i.test(l) && !/503/.test(l)).length === 0, JSON.stringify(consoleErrors))
}

async function runT409VoiceLocalTts(opts, { cdp, browserCdp, checks, consoleErrors, badResponses, sentRequests, extra }) {
  const baseOrigin = opts.url.replace(/\/+$/, '')
  const timeout = opts.timeoutMs
  const check = (name, ok, evidence = '') => {
    checks.push({ name, ok: Boolean(ok), evidence: String(evidence ?? '') })
    return Boolean(ok)
  }
  assert(opts.audioFile, '--audio-file is required for t4_09_voice_local_tts')
  const handle = opts.handle || `t409_${Date.now().toString(36)}`
  const password = opts.password || 'Qa-T4-Pass-2026!'

  // 1. Register and grant ONLY training_notice + text_egress (no voice_asr_egress)
  await goto(cdp, `${baseOrigin}/register`, { timeout })
  await evaluate(cdp, `(() => {
    const h = document.querySelector('#handle');
    const p = document.querySelector('#password');
    const setVal = (el, val) => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
      setter.call(el, val);
      el.dispatchEvent(new Event('input', { bubbles: true }));
    };
    if (h) setVal(h, ${JSON.stringify(handle)});
    if (p) setVal(p, ${JSON.stringify(password)});
    const btn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').includes('注册并进入目录'));
    if (btn) btn.click();
  })()`)
  const landed = await waitFor(cdp, `location.pathname.startsWith('/catalog')`, { timeout })
  check('registered_landed_catalog', Boolean(landed))
  badResponses.length = 0

  await goto(cdp, `${baseOrigin}/account`, { timeout })
  await waitFor(cdp, `location.pathname.startsWith('/account') && document.body.innerText.includes('授权与留存')`, { timeout })
  for (const ariaTarget of ['训练告知授权', '文本外发授权']) {
    await evaluate(cdp, `(() => {
      const sw = [...document.querySelectorAll('[role="switch"]')].find((b) => (b.getAttribute('aria-label') || '').includes(${JSON.stringify(ariaTarget)}));
      if (sw && sw.getAttribute('aria-checked') !== 'true') sw.click();
    })()`)
    const ok = await waitFor(
      cdp,
      `(() => {
        const sw = [...document.querySelectorAll('[role="switch"]')].find((b) => (b.getAttribute('aria-label') || '').includes(${JSON.stringify(ariaTarget)}));
        return !!sw && sw.getAttribute('aria-checked') === 'true';
      })()`,
      { timeout },
    )
    check(`consent_${ariaTarget}_granted`, Boolean(ok))
  }

  // 2. Navigate to /scenario?id=c01 and start voice practice without voice_asr_egress
  await goto(cdp, `${baseOrigin}/scenario?id=c01`, { timeout })
  await waitFor(cdp, `location.pathname.startsWith('/scenario') && document.body.innerText.includes('开始语音练习')`, { timeout })
  sentRequests.length = 0
  await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button, a')].find((b) => (b.textContent || '').includes('开始语音练习') && !b.disabled);
    if (btn) btn.click();
  })()`)
  const inVoicePractice = await waitFor(
    cdp,
    `location.pathname.startsWith('/practice') && !location.search.includes('session=new') && !!document.querySelector('#voice-audio-file')`,
    { timeout },
  )
  check('entered_voice_practice_without_egress_consent', Boolean(inVoicePractice))
  const sessionId = await evaluate(cdp, `new URLSearchParams(location.search).get('session')`)
  extra.sessionId = sessionId

  // 3. ttsAutoPlay defaults to false (no /tts request fired on load)
  await sleep(400)
  const autoTtsCount = sentRequests.filter((u) => /\/tts(?:\?|$)/.test(u)).length
  check('tts_autoplay_default_false', autoTtsCount === 0, `autoTtsCount=${autoTtsCount}`)

  // 4. Play opening TTS
  await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button')].find((b) => b.getAttribute('role') !== 'switch' && /朗读开场|朗读回复|播放|语音播报/.test(b.textContent || '') && !b.disabled);
    if (btn) btn.click();
  })()`)
  const openingPlayed = await waitFor(cdp, `(window.__qaAudioState?.playCalls || 0) >= 1`, { timeout: 15000 })
  check('opening_tts_played', Boolean(openingPlayed))

  // 5. Upload spoken Chinese WAV via DOM.setFileInputFiles -> TRANSCRIPT_REVIEW -> confirm
  await uploadFile(cdp, '#voice-audio-file', opts.audioFile)
  await waitFor(
    cdp,
    `[...document.querySelectorAll('button')].some((b) => (b.textContent || '').includes('上传并转写') && !b.disabled)`,
    { timeout: 10000 },
  )
  await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').includes('上传并转写'));
    if (btn) btn.click();
  })()`)

  const inReview = await waitFor(
    cdp,
    `document.body.innerText.includes('待核对转写') && !!document.querySelector('#answer') && document.querySelector('#answer').value.trim().length > 0`,
    { timeout: 45000 },
  )
  check('local_asr_transcript_review_populated', Boolean(inReview))

  await evaluate(cdp, `(() => {
    const el = document.querySelector('#answer');
    if (el) {
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
      setter.call(el, '王经理您好，核心流程本周五前先交付试用，完整验收下周三完成。');
      el.dispatchEvent(new Event('input', { bubbles: true }));
    }
    const btn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').includes('确认并发送作答') && !b.disabled);
    if (btn) btn.click();
  })()`)
  const turnDone = await waitFor(cdp, `/已完成轮次\\s*1\\/8/.test(document.body.innerText)`, { timeout: 45000 })
  check('voice_turn_1_completed', Boolean(turnDone))

  // 6. Play role reply TTS
  const prevPlays = await evaluate(cdp, `window.__qaAudioState?.playCalls || 0`)
  await evaluate(cdp, `(() => {
    const btns = [...document.querySelectorAll('button')].filter((b) => b.getAttribute('role') !== 'switch' && /朗读回复|朗读开场|播放|语音播报/.test(b.textContent || '') && !b.disabled);
    const target = btns[btns.length - 1];
    if (target) target.click();
  })()`)
  const replyPlayed = await waitFor(cdp, `(window.__qaAudioState?.playCalls || 0) > ${Number(prevPlays)}`, { timeout: 15000 })
  check('role_reply_tts_played', Boolean(replyPlayed))

  // 7. Submit -> REPORT_READY -> /report -> AcousticMetricsCard & JSON download
  await evaluate(cdp, `(() => {
    const btn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').includes('结束并评分') && !b.disabled);
    if (btn) btn.click();
  })()`)
  const ready = await waitFor(cdp, `document.body.innerText.includes('查看诊断报告')`, { timeout: 90000, interval: 400 })
  check('session_report_ready', Boolean(ready))

  await evaluate(cdp, `(() => {
    const el = [...document.querySelectorAll('a, button')].find((b) => (b.textContent || '').includes('查看诊断报告'));
    if (el) el.click();
  })()`)
  const reportLoaded = await waitFor(
    cdp,
    `location.pathname.startsWith('/report') && document.body.innerText.includes('维度明细') && document.body.innerText.includes('表达声学参考')`,
    { timeout },
  )
  check('report_acoustic_card_visible', Boolean(reportLoaded))

  if (opts.downloadDir) {
    const dlDir = resolve(opts.downloadDir)
    mkdirSync(dlDir, { recursive: true })
    const dl = await downloadJson(browserCdp, {
      directory: dlDir,
      click: () => evaluate(cdp, `(() => {
        const btn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').includes('下载脱敏报告') && !b.disabled);
        if (!btn) return false;
        btn.click();
        return true;
      })()`),
      timeout: 30000,
    })
    check('report_json_downloaded', Boolean(dl?.payload && dl.payload.reportId), String(dl?.suggested ?? ''))
  }

  check('zero_console_errors', consoleErrors.filter((l) => !/favicon/i.test(l)).length === 0, JSON.stringify(consoleErrors))
  check('zero_api_failures', badResponses.filter((l) => /\/api\/v1/.test(l)).length === 0, JSON.stringify(badResponses))
}

async function runT405WebView2(opts, { checks }) {
  assert(opts.cdpPort, '--cdp-port is required for t4_05_webview2_cdp')
  const check = (name, ok, evidence = '') => {
    checks.push({ name, ok: Boolean(ok), evidence: String(evidence ?? '') })
    return Boolean(ok)
  }

  const cdp = await Cdp.connectPage(opts.cdpPort)
  try {
    const runtime = await waitFor(cdp, `window.__CAREER_SIM_RUNTIME__`, { timeout: opts.timeoutMs })
    check(
      'webview_runtime_fallback_injected',
      Boolean(
        runtime &&
        runtime.dataDirFallback === true &&
        runtime.reason === 'non_ascii_localappdata' &&
        typeof runtime.resolvedDataDir === 'string' &&
        runtime.resolvedDataDir.length > 0 &&
        /^[\x00-\x7F]+$/.test(runtime.resolvedDataDir),
      ),
      JSON.stringify(runtime),
    )

    await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
      source: focusStateHelperScript(),
    })
    await evaluate(cdp, focusStateHelperScript())

    const currentUrl = await evaluate(cdp, `location.href`)
    const baseOrigin = new URL(currentUrl).origin
    if (opts.handle) {
      await loginViaUi(cdp, baseOrigin, opts.handle, opts.password, opts.timeoutMs)
    } else {
      const regHandle = `t405wv_${Date.now().toString(36)}`
      const regPassword = opts.password || 'Qa-T4-Pass-2026!'
      await goto(cdp, `${baseOrigin}/register`, { timeout: opts.timeoutMs })
      const hHit = await tabUntil(cdp, '@@id:handle@@', { maxTabs: 40 })
      assert(hHit, 'Could not Tab to #handle on /register')
      await typeText(cdp, regHandle)
      const pHit = await tabUntil(cdp, '@@id:password@@', { maxTabs: 15 })
      assert(pHit, 'Could not Tab to #password on /register')
      await typeText(cdp, regPassword)
      const subHit = await tabUntil(cdp, '注册并进入目录', { maxTabs: 20 })
      assert(subHit, 'Could not Tab to 注册并进入目录 button')
      await key(cdp, 'Enter')
      const regOk = await waitFor(
        cdp,
        `location.pathname.startsWith('/catalog') && document.body.innerText.includes('任务库')`,
        { timeout: opts.timeoutMs },
      )
      assert(regOk, 'WebView2 registration redirect to /catalog failed')
    }

    await goto(cdp, `${baseOrigin}/account`, { timeout: opts.timeoutMs })
    const accountReady = await waitFor(
      cdp,
      `location.pathname.startsWith('/account') && !document.body.innerText.includes('正在读取登录状态')`,
      { timeout: opts.timeoutMs },
    )
    const accountPath = await evaluate(cdp, `location.pathname`)
    check(
      'account_page_authenticated',
      Boolean(accountReady && String(accountPath).startsWith('/account')),
      String(accountPath),
    )

    const noticeVisible = await waitFor(
      cdp,
      `location.pathname.startsWith('/account') && (document.body.innerText.includes('ASCII') || document.body.innerText.includes('回退') || document.body.innerText.includes('数据目录'))`,
      { timeout: opts.timeoutMs },
    )
    check('account_fallback_notice_visible', Boolean(noticeVisible))

    const saveGuards = await evaluate(cdp, `(async () => {
      const inv = window.__TAURI__?.core?.invoke;
      if (!inv) return { hasInvoke: false };
      let badPathErr = '';
      let badJsonErr = '';
      try {
        await inv('save_json_file', { filename: '../evil.json', contents: '{}' });
      } catch (e) {
        badPathErr = String(e);
      }
      try {
        await inv('save_json_file', { filename: 'ok.json', contents: '{bad json' });
      } catch (e) {
        badJsonErr = String(e);
      }
      return { hasInvoke: true, badPathErr, badJsonErr };
    })()`)
    check(
      'tauri_save_json_file_guards_reject',
      Boolean(saveGuards?.hasInvoke && saveGuards?.badPathErr && saveGuards?.badJsonErr),
      JSON.stringify(saveGuards),
    )
  } finally {
    cdp.close()
  }
}

async function main() {
  let opts
  try {
    opts = parseArgs(process.argv.slice(2))
  } catch (err) {
    console.error(JSON.stringify({ ok: false, error: err.message }))
    process.exitCode = 2
    return
  }

  if (opts.help) {
    printHelp()
    process.exitCode = 0
    return
  }

  if (!opts.scenario || !SCENARIOS.includes(opts.scenario)) {
    console.error(JSON.stringify({ ok: false, error: 'Valid --scenario required (use --help)' }))
    process.exitCode = 2
    return
  }

  const checks = []
  const consoleErrors = []
  const badResponses = []
  const extra = {}

  if (opts.scenario === 't4_05_webview2_cdp') {
    try {
      await runT405WebView2(opts, { checks })
      const ok = checks.length > 0 && checks.every((c) => c.ok)
      console.log(JSON.stringify({ ok, scenario: opts.scenario, checks, extra }, null, 2))
      process.exitCode = ok ? 0 : 1
    } catch (err) {
      console.log(JSON.stringify({ ok: false, scenario: opts.scenario, error: err?.message ?? String(err), checks }))
      process.exitCode = 1
    }
    return
  }

  assert(opts.url, '--url is required')
  if (opts.scenario === 't4_03_report_cta_to_practice') {
    assert(new URL(opts.url).hostname === '127.0.0.1' && /^t403_[a-f0-9]{8}$/.test(opts.handle),
      'T4-03 requires the ephemeral test account and loopback API')
  }
  const answers = opts.answersJson
    ? JSON.parse(readFileSync(resolve(opts.answersJson), 'utf-8'))
    : DEFAULT_ANSWERS

  const createdUserDataDir = !opts.userDataDir
  const userDataDir = opts.userDataDir ? resolve(opts.userDataDir) : mkdtempSync(join(tmpdir(), 'cs-e2e-t4-chrome-'))
  mkdirSync(userDataDir, { recursive: true })

  const cdpPort = opts.cdpPort ?? await pickFreePort()
  const chrome = spawn(
    DEFAULT_CHROME,
    [
      '--headless=new',
      '--window-size=1280,900',
      `--remote-debugging-port=${cdpPort}`,
      `--user-data-dir=${userDataDir}`,
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-gpu',
      '--disable-extensions',
      ...(opts.scenario.startsWith('t4_03_') ? [
        '--disable-background-networking', '--disable-sync', '--no-proxy-server',
        '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
      ] : []),
      '--no-sandbox',
      '--autoplay-policy=no-user-gesture-required',
      'about:blank',
    ],
    { stdio: 'ignore' },
  )

  let cdp
  let browserCdp
  let chromeErr
  chrome.on('error', (err) => { chromeErr = err })

  try {
    let versionJson
    for (let attempt = 0; attempt < 40; attempt += 1) {
      if (chromeErr) throw chromeErr
      try {
        const res = await fetch(`http://127.0.0.1:${cdpPort}/json/version`)
        if (res.ok) {
          versionJson = await res.json()
          break
        }
      } catch {
        // retry
      }
      await sleep(250)
    }
    if (!versionJson) throw new Error('Chrome CDP /json/version did not respond')

    browserCdp = await Cdp.connect(versionJson.webSocketDebuggerUrl)
    cdp = await Cdp.connectPage(cdpPort)

    await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
      source: installPageHelpersScript(opts),
    })

    const sentRequests = []
    cdp.on('Network.requestWillBeSent', (params) => {
      if (params.request?.url) sentRequests.push(params.request.url)
    })
    cdp.on('Runtime.consoleAPICalled', (params) => {
      if (params.type === 'error') {
        consoleErrors.push((params.args ?? []).map((a) => a.value ?? a.description).join(' '))
      }
    })
    cdp.on('Runtime.exceptionThrown', (params) => {
      consoleErrors.push(params.exceptionDetails?.exception?.description ?? 'uncaught exception')
    })
    cdp.on('Network.responseReceived', (params) => {
      if (params.response.status >= 400) {
        badResponses.push(`${params.response.status} ${params.response.url}`)
      }
    })

    if (opts.scenario === 't4_07_accessibility_resilience') {
      await runT407(opts, { cdp, answers, checks, consoleErrors, badResponses, extra })
    } else if (opts.scenario === 't4_03_report_cta_to_practice') {
      await runT403ReportCta(opts, { cdp, answers, checks, consoleErrors, badResponses, extra })
    } else if (opts.scenario === 't4_03_progress_check') {
      await runT403ProgressCheck(opts, { cdp, checks, consoleErrors, badResponses, extra })
    } else if (opts.scenario === 't2_text_failed_recovery') {
      await runT2TextFailedRecovery(opts, { cdp, checks, consoleErrors, badResponses })
    } else if (opts.scenario === 't2_history_pagination') {
      await runT2HistoryPagination(opts, { cdp, checks, consoleErrors, badResponses })
    } else if (opts.scenario === 't2_report_own_recommendations') {
      await runT2ReportOwnRecommendations(opts, { cdp, checks, consoleErrors, badResponses })
    } else if (opts.scenario === 't2_tts_mic_mutex_and_fallback') {
      await runT2TtsMicMutexAndFallback(opts, { cdp, checks, consoleErrors, badResponses })
    } else if (opts.scenario === 't4_09_voice_local_tts') {
      await runT409VoiceLocalTts(opts, { cdp, browserCdp, checks, consoleErrors, badResponses, sentRequests, extra })
    }

    const apiFailures = badResponses.filter((line) => /\/api\/v1/.test(line))
    const ok = checks.length > 0 && checks.every((c) => c.ok)
    console.log(JSON.stringify({
      ok,
      scenario: opts.scenario,
      checks,
      consoleErrors,
      apiFailures,
      extra,
    }))
    process.exitCode = ok ? 0 : 1
  } catch (err) {
    console.log(JSON.stringify({
      ok: false,
      scenario: opts.scenario,
      error: err?.message ?? String(err),
      checks,
      consoleErrors,
      apiFailures: badResponses.filter((line) => /\/api\/v1/.test(line)),
      extra,
    }))
    process.exitCode = 1
  } finally {
    cdp?.close()
    browserCdp?.close()
    if (chrome.exitCode === null && chrome.signalCode === null) {
      const exited = once(chrome, 'exit').then(() => true).catch(() => false)
      chrome.kill()
      await Promise.race([exited, sleep(4000)])
    }
    if (createdUserDataDir) {
      try { rmSync(userDataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }) } catch {}
    }
  }
}

main()
