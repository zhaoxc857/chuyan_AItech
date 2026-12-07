#!/usr/bin/env node
/**
 * Zero-dependency Headless Chrome + CDP driver for Career-Sim E2E tests.
 * Uses Node >= 22 native WebSocket and keeps all temp profiles/downloads in ASCII %TEMP%.
 */

import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import {
  existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync,
  readdirSync, realpathSync, rmSync, writeFileSync,
} from 'node:fs'
import net from 'node:net'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

const DEFAULT_CHROME =
  process.env.QA_CHROME ?? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'

const DEFAULT_ANSWERS = [
  '王经理您好，这次试用交付预计晚两天，先跟您说清楚影响：核心流程联调还差两天，原定周四的完整验收要顺延，您这边的验收排期需要相应调整。',
  '对您影响最大的是周四那次完整验收，我会先按核心流程能跑通来准备，再确认完整验收改到哪天对您合适。',
  '为了排优先级我想先确认：您这边周五前必须完成的是核心流程验收，还是完整试用？我按这个决定先保哪一部分。',
  '有两个方案：方案A周五先开放核心流程试用，完整验收延到下周三；方案B整体延后两天，周五一次交付完整版本。',
  '方案A由我跟进联调，周四16点前给您可试用的核心流程；方案B由测试同事复核，周五下班前交付完整版本。',
  '我周四16点前把验收时间表和风险清单发给您，约定每周三、周五17点同步一次进展；合同和排期的调整我需要回去确认后回复您。',
  '后续我会补充接口联调压测记录，并在周四前把回滚预案和联系人名单同步给您，确保上线切换零阻断。',
  '好的，我已记录您的全部验收要求，现在就按约定时间节点推进，有进度变化第一时间向您同步。',
]

const SCENARIOS = [
  'smoke_shell',
  'full_keyboard_journey',
  'reload_and_downloads',
  'weak_point_drilldown',
  'controlled_mode_check',
  'fallback_notice_check',
]

function printHelp() {
  console.log(`Usage: node browser_cdp.mjs --url <appUrl> --scenario <name> [options]

Scenarios:
  ${SCENARIOS.join(', ')}

Options:
  --url <appUrl>             Target application URL
  --scenario <name>          Scenario to execute
  --cdp-port <port>          Chrome remote debugging port (default: ephemeral free port)
  --user-data-dir <dir>      ASCII Chrome profile directory (default: %TEMP%)
  --download-dir <dir>       ASCII download target directory (default: %TEMP%)
  --shots-dir <dir>          Optional screenshot output directory
  --answers-json <path>      Optional JSON file containing answer strings (default: 8)
  --runtime-json <path>      Optional runtime.json file to inject as __CAREER_SIM_RUNTIME__
  --handle <str>             Optional account handle for authenticated scenarios
  --password <str>           Optional account password for authenticated scenarios
  --mic-mode <deny|fake>     Microphone stub mode (default: deny)
  --audio-file <path>        Optional audio file path for upload scenarios
  --timeout-ms <ms>          Default wait timeout in ms (default: 60000)
  --help, -h                 Show this help text
`)
}

function parseArgs(argv) {
  const opts = {
    help: false,
    url: undefined,
    scenario: undefined,
    cdpPort: undefined,
    userDataDir: undefined,
    downloadDir: undefined,
    shotsDir: undefined,
    answersJson: undefined,
    runtimeJson: undefined,
    handle: undefined,
    password: undefined,
    micMode: 'deny',
    audioFile: undefined,
    timeoutMs: 60000,
  }
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i]
    if (arg === '--help' || arg === '-h') opts.help = true
    else if (arg === '--url') opts.url = argv[++i]
    else if (arg === '--scenario') opts.scenario = argv[++i]
    else if (arg === '--cdp-port') opts.cdpPort = Number(argv[++i])
    else if (arg === '--user-data-dir') opts.userDataDir = argv[++i]
    else if (arg === '--download-dir') opts.downloadDir = argv[++i]
    else if (arg === '--shots-dir') opts.shotsDir = argv[++i]
    else if (arg === '--answers-json') opts.answersJson = argv[++i]
    else if (arg === '--runtime-json') opts.runtimeJson = argv[++i]
    else if (arg === '--handle') opts.handle = argv[++i]
    else if (arg === '--password') opts.password = argv[++i]
    else if (arg === '--mic-mode') opts.micMode = argv[++i]
    else if (arg === '--audio-file') opts.audioFile = argv[++i]
    else if (arg === '--timeout-ms') opts.timeoutMs = Number(argv[++i])
    else throw new Error(`Unknown CLI option: ${arg}`)
  }
  if (!['deny', 'fake'].includes(opts.micMode)) {
    throw new Error(`Invalid --mic-mode: ${opts.micMode} (expected deny or fake)`)
  }
  return opts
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
    for (let attempt = 0; attempt < 40; attempt += 1) {
      const list = await fetch(`http://127.0.0.1:${debugPort}/json/list`).then((r) => r.json())
      pageTarget = list.find((t) => t.type === 'page' && t.webSocketDebuggerUrl)
      if (pageTarget) break
      await sleep(250)
    }
    if (!pageTarget) throw new Error('No Chrome page target found in /json/list')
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
  return result.result.value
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

async function goto(cdp, url, { requireMain = true, timeout = 20000 } = {}) {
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

function setInputSource(selector, value) {
  const el = document.querySelector(selector)
  if (!el) return false
  el.focus()
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype
  const setter = Object.getOwnPropertyDescriptor(proto, 'value').set
  setter.call(el, value)
  el.dispatchEvent(new Event('input', { bubbles: true }))
  el.dispatchEvent(new Event('change', { bubbles: true }))
  return el.value === value
}

function clickByTextSource(text) {
  const candidates = [...document.querySelectorAll('button, a, [role="button"]')]
  const needle = text.replace(/\s+/g, '')
  const el = candidates.find(
    (node) =>
      (node.textContent || '').replace(/\s+/g, '').includes(needle) &&
      !node.disabled &&
      node.offsetParent !== null,
  )
  if (!el) return false
  el.click()
  return true
}

const KEY_CODES = { Tab: 9, Enter: 13, Escape: 27, Control: 17 }
const MODIFIER_BITS = { Alt: 1, Control: 2, Meta: 4, Shift: 8 }

async function key(cdp, name, { modifiers = [] } = {}) {
  const bits = modifiers.reduce((acc, m) => acc | (MODIFIER_BITS[m] ?? 0), 0)
  const base = {
    key: name,
    code: name,
    windowsVirtualKeyCode: KEY_CODES[name],
    nativeVirtualKeyCode: KEY_CODES[name],
  }
  await cdp.send('Input.dispatchKeyEvent', { type: 'rawKeyDown', ...base, modifiers: bits })
  if (name === 'Enter') {
    await cdp.send('Input.dispatchKeyEvent', { type: 'char', key: 'Enter', text: '\r', modifiers: bits })
  }
  await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', ...base, modifiers: bits })
  await sleep(70)
}

async function typeText(cdp, text) {
  for (const char of text) {
    await cdp.send('Input.dispatchKeyEvent', { type: 'char', text: char })
  }
  await sleep(70)
}

async function tabUntil(cdp, needle, { maxTabs = 40 } = {}) {
  const trail = []
  for (let i = 0; i < maxTabs; i += 1) {
    const state = await evaluate(cdp, `window.__qaFocusState(${JSON.stringify(needle)})`)
    trail.push(state?.descriptor ?? 'unknown')
    if (state?.hit) return { trail, descriptor: state.descriptor }
    await key(cdp, 'Tab')
  }
  return null
}

function parseStrictJsonBytes(bytes) {
  const text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes)
  const value = JSON.parse(text)
  assert(value !== null && typeof value === 'object' && !Array.isArray(value), 'Top-level JSON must be an object')
  return value
}

async function downloadJson(browserCdp, { directory, filename, click, timeout = 30000 }) {
  const targetDir = realpathSync(directory)
  assert(lstatSync(targetDir).isDirectory(), 'Download dir must be a directory')
  assert.equal(readdirSync(targetDir).length, 0, 'Download dir must be empty before download')

  return new Promise((resolveDownload, rejectDownload) => {
    let settled = false
    let guid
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
        const payload = parseStrictJsonBytes(readFileSync(file))
        finish(null, { payload, file, guid, filename })
      } catch (err) {
        finish(err)
      }
    }
    const timer = setTimeout(() => finish(new Error(`Download timeout for ${filename}`)), timeout)
    subs.push(browserCdp.on('Browser.downloadWillBegin', (ev) => {
      if (settled) return
      if (filename && ev.suggestedFilename !== filename) return
      guid = ev.guid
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

async function runScenario(opts, { cdp, browserCdp, downloadDir, shotsDir, answers, runtimeInfo, checks, consoleErrors, badResponses, artifacts }) {
  const check = (name, ok, evidence = '') => {
    checks.push({ name, ok: Boolean(ok), evidence: String(evidence ?? '') })
    return Boolean(ok)
  }
  const maybeShot = async (name) => {
    if (!shotsDir) return
    try {
      const { data } = await cdp.send('Page.captureScreenshot', { format: 'png' })
      const outPath = join(shotsDir, `${name}.png`)
      writeFileSync(outPath, Buffer.from(data, 'base64'))
      artifacts.push(outPath)
    } catch { /* ignore screenshot failures */ }
  }

  const appUrl = opts.url.replace(/\/+$/, '')
  const timeout = opts.timeoutMs

  if (opts.scenario === 'smoke_shell') {
    await goto(cdp, appUrl, { requireMain: false, timeout })
    const ready = await waitFor(cdp, `document.readyState === 'complete' && document.body.innerText.trim().length > 0`, { timeout })
    check('shell_loaded', Boolean(ready), await evaluate(cdp, `document.body.innerText.slice(0, 120)`))
    const errCount = consoleErrors.filter((line) => !/favicon/i.test(line)).length
    check('zero_console_errors', errCount === 0, JSON.stringify(consoleErrors))
    const server5xx = badResponses.filter((line) => /^5\d\d\s/.test(line))
    check('zero_5xx_responses', server5xx.length === 0, JSON.stringify(server5xx))
    return
  }

  if (opts.scenario === 'full_keyboard_journey') {
    await goto(cdp, appUrl, { timeout })
    const guestHit = await tabUntil(cdp, '以访客身份开始')
    check('tab_guest_entry', Boolean(guestHit), guestHit?.descriptor ?? '')
    await key(cdp, 'Enter')
    const catalog = await waitFor(cdp, `location.pathname.startsWith('/catalog') && document.body.innerText.includes('任务库')`, { timeout })
    check('guest_entered_catalog', Boolean(catalog))
    badResponses.length = 0

    const detailHit = await tabUntil(cdp, '查看任务')
    check('tab_scenario_detail', Boolean(detailHit))
    await key(cdp, 'Enter')
    await waitFor(cdp, `location.pathname.startsWith('/scenario') && document.body.innerText.includes('公开约束')`, { timeout })

    await goto(cdp, `${appUrl}/account`, { timeout })
    await waitFor(cdp, `document.body.innerText.includes('授权与留存')`, { timeout })
    const granted = await evaluate(cdp, `(async () => {
      const wait = (ms) => new Promise(r => setTimeout(r, ms))
      for (const label of ['训练告知', '文本外发']) {
        for (let i = 0; i < 3; i += 1) {
          const sw = [...document.querySelectorAll('[role="switch"]')].find(
            (b) => (b.getAttribute('aria-label') || '').includes(label) && b.getAttribute('aria-checked') === 'false' && !b.disabled
          )
          if (!sw) break
          sw.focus(); sw.click(); await wait(800)
        }
      }
      return [...document.querySelectorAll('[role="switch"]')].filter(
        (b) => ['训练告知', '文本外发'].some((w) => (b.getAttribute('aria-label') || '').includes(w)) && b.getAttribute('aria-checked') === 'true'
      ).length
    })()`)
    check('consents_granted', Number(granted) === 2, `granted=${granted}`)

    await goto(cdp, `${appUrl}/scenario?id=c01`, { timeout })
    await waitFor(cdp, `document.body.innerText.includes('公开约束')`, { timeout })
    const startHit = await tabUntil(cdp, '开始文字练习')
    check('tab_start_practice', Boolean(startHit))
    await key(cdp, 'Enter')
    const inPractice = await waitFor(cdp, `location.pathname.startsWith('/practice') && !!document.querySelector('#answer')`, { timeout })
    check('entered_practice', Boolean(inPractice))

    for (let round = 1; round <= 6; round += 1) {
      await waitFor(cdp, `!!document.querySelector('#answer') && !document.querySelector('#answer').disabled`, { timeout })
      const focused = await tabUntil(cdp, '@@answer@@', { maxTabs: 12 })
      check(`round_${round}_focus`, Boolean(focused))
      await typeText(cdp, answers[round - 1])
      await key(cdp, 'Enter', { modifiers: ['Control'] })
      const done = await waitFor(cdp, `/已完成轮次\\s*${round}\\/[1-9]\\d*/.test(document.body.innerText)`, { timeout: 60000 })
      check(`round_${round}_complete`, Boolean(done))
    }

    const submitHit = await tabUntil(cdp, '提交封存并评分', { maxTabs: 20 })
    check('tab_submit', Boolean(submitHit))
    await key(cdp, 'Enter')
    const ready = await waitFor(cdp, `document.body.innerText.includes('查看诊断报告') && (document.body.innerText.includes('报告就绪') || document.body.innerText.includes('报告已就绪'))`, { timeout: 180000, interval: 1000 })
    check('report_ready', Boolean(ready))
    const reportHit = await tabUntil(cdp, '查看诊断报告')
    check('tab_view_report', Boolean(reportHit))
    await key(cdp, 'Enter')
    await waitFor(cdp, `location.pathname.startsWith('/report') && document.body.innerText.includes('维度明细')`, { timeout })

    const locateHit = await tabUntil(cdp, '定位证据')
    check('tab_locate_evidence', Boolean(locateHit))
    await key(cdp, 'Enter')
    const marks = await waitFor(cdp, `document.querySelectorAll('mark.evidence-mark').length`, { timeout: 10000 })
    check('evidence_mark_rendered', Number(marks) > 0, `marks=${marks}`)

    const cue = await evaluate(cdp, `(() => {
      const m = document.querySelector('mark.evidence-mark')
      if (!m) return null
      const st = getComputedStyle(m)
      const after = getComputedStyle(m, '::after')
      return { underline: st.textDecorationLine, width: st.textDecorationThickness, after: after.content }
    })()`)
    check('evidence_non_color_cue', Boolean(cue) && String(cue.underline).includes('underline') && String(cue.after).includes('证据'), JSON.stringify(cue))

    const eqTable = await evaluate(cdp, `(() => {
      const t = [...document.querySelectorAll('table')].find(x => /等价数据/.test(x.querySelector('caption')?.textContent || ''))
      return t ? { rows: t.querySelectorAll('tbody tr').length } : null
    })()`)
    check('chart_equivalent_table', Boolean(eqTable) && eqTable.rows >= 1, JSON.stringify(eqTable))

    const mediaCalls = await evaluate(cdp, `window.__qaMediaCalls ?? 0`)
    check('zero_getUserMedia_calls', Number(mediaCalls) === 0, `calls=${mediaCalls}`)
    return
  }

  if (opts.scenario === 'reload_and_downloads') {
    await goto(cdp, `${appUrl}/register`, { timeout })
    const handle = `e2e-${Date.now().toString(36)}`
    await evaluate(cdp, `(${setInputSource.toString()})('#handle', ${JSON.stringify(handle)}) && (${setInputSource.toString()})('#password', 'Qa-E2E-Pass-2026')`)
    await evaluate(cdp, `(${clickByTextSource.toString()})('注册并进入目录')`)
    const inCatalog = await waitFor(cdp, `location.pathname.startsWith('/catalog') && document.body.innerText.includes('任务库')`, { timeout })
    check('registered_into_catalog', Boolean(inCatalog))
    badResponses.length = 0

    await goto(cdp, `${appUrl}/account`, { timeout })
    await waitFor(cdp, `document.body.innerText.includes('授权与留存')`, { timeout })
    await evaluate(cdp, `(async () => {
      const wait = (ms) => new Promise(r => setTimeout(r, ms))
      for (const label of ['训练告知', '文本外发']) {
        const sw = [...document.querySelectorAll('[role="switch"]')].find(
          (b) => (b.getAttribute('aria-label') || '').includes(label) && b.getAttribute('aria-checked') === 'false'
        )
        if (sw) { sw.click(); await wait(800) }
      }
    })()`)

    await goto(cdp, `${appUrl}/scenario?id=c01`, { timeout })
    await waitFor(cdp, `document.body.innerText.includes('公开约束')`, { timeout })
    const leak = await evaluate(cdp, `['hiddenReferences', 'ref.remedy-completeness'].filter(t => document.body.innerText.includes(t))`)
    check('no_hidden_ref_leak', leak.length === 0, JSON.stringify(leak))

    await evaluate(cdp, `(${clickByTextSource.toString()})('开始文字练习')`)
    const practice = await waitFor(cdp, `location.pathname.startsWith('/practice') && !!document.querySelector('#answer')`, { timeout })
    check('started_practice', Boolean(practice))

    for (let round = 1; round <= 6; round += 1) {
      await waitFor(cdp, `!!document.querySelector('#answer') && !document.querySelector('#answer').disabled`, { timeout })
      await evaluate(cdp, `(${setInputSource.toString()})('#answer', ${JSON.stringify(answers[round - 1])})`)
      await evaluate(cdp, `(${clickByTextSource.toString()})('提交本轮')`)
      const done = await waitFor(cdp, `/已完成轮次\\s*${round}\\/[1-9]\\d*/.test(document.body.innerText)`, { timeout: 60000 })
      check(`turn_${round}_complete`, Boolean(done))
      if (round === 3) {
        const relPath = await evaluate(cdp, `location.pathname + location.search`)
        await goto(cdp, `${appUrl}${relPath}`, { timeout })
        const restored = await waitFor(cdp, `/已完成轮次\\s*3\\/[1-9]\\d*/.test(document.body.innerText)`, { timeout })
        check('reload_restored_turn_3', Boolean(restored))
      }
    }

    await evaluate(cdp, `(${clickByTextSource.toString()})('提交封存并评分')`)
    const ready = await waitFor(cdp, `document.body.innerText.includes('查看诊断报告') && (document.body.innerText.includes('报告就绪') || document.body.innerText.includes('报告已就绪'))`, { timeout: 180000, interval: 1000 })
    check('async_scoring_ready', Boolean(ready))
    await evaluate(cdp, `(${clickByTextSource.toString()})('查看诊断报告')`)
    await waitFor(cdp, `location.pathname.startsWith('/report') && [...document.querySelectorAll('button')].some(b => b.textContent.includes('下载脱敏报告') && !b.disabled)`, { timeout })

    const dlSubdir = join(downloadDir, 'report-dl')
    mkdirSync(dlSubdir, { recursive: true })
    const dl = await downloadJson(browserCdp, {
      directory: dlSubdir,
      click: () => evaluate(cdp, `(${clickByTextSource.toString()})('下载脱敏报告')`),
    })
    check('report_downloaded_valid_json', Boolean(dl.payload && dl.payload.reportId), dl.file)
    await maybeShot('report-downloaded')
    return
  }

  if (opts.scenario === 'weak_point_drilldown') {
    await goto(cdp, appUrl, { timeout })
    const ready = await waitFor(
      cdp,
      `location.pathname.startsWith('/report') && document.body.innerText.includes('维度明细') && !document.body.innerText.includes('正在匹配专项训练') && [...document.querySelectorAll('a, button')].some(el => /专项|复练|去练习/.test(el.textContent || '') && !el.disabled && el.offsetParent !== null)`,
      { timeout },
    )
    if (!ready) {
      check('clicked_targeted_practice', false, await evaluate(cdp, `location.pathname + location.search`))
      return
    }
    const clicked = await evaluate(cdp, `(() => {
      const text = document.body?.innerText || ''
      if (!location.pathname.startsWith('/report') || !text.includes('维度明细') || text.includes('正在匹配专项训练')) {
        return false
      }
      const candidates = [...document.querySelectorAll('a, button')]
      const target = candidates.find(el => /专项|复练|去练习/.test(el.textContent || '') && !el.disabled && el.offsetParent !== null)
      if (!target) return false
      target.click()
      return true
    })()`)
    check('clicked_targeted_practice', Boolean(clicked))
    const navigated = await waitFor(cdp, `location.pathname.startsWith('/scenario') || location.pathname.startsWith('/practice')`, { timeout })
    check('navigated_to_targeted_scenario', Boolean(navigated), await evaluate(cdp, `location.pathname + location.search`))
    return
  }

  if (opts.scenario === 'controlled_mode_check') {
    await goto(cdp, appUrl, { timeout })
    const hintsPresent = await evaluate(cdp, `(() => {
      const txt = document.body.innerText
      return ['实时评分提示', 'studentHint', '隐藏判据'].filter(t => txt.includes(t))
    })()`)
    check('no_realtime_scoring_hints_in_controlled_mode', hintsPresent.length === 0, JSON.stringify(hintsPresent))
    return
  }

  if (opts.scenario === 'fallback_notice_check') {
    const deadline = Date.now() + timeout
    const remainingMs = (cap) => Math.max(1000, Math.min(cap, deadline - Date.now()))

    if (Boolean(opts.handle) !== Boolean(opts.password)) {
      throw new Error('Both --handle and --password must be provided together')
    }

    if (opts.handle && opts.password) {
      await goto(cdp, `${appUrl}/login`, { timeout: remainingMs(15000) })
      await waitFor(
        cdp,
        `!!(document.querySelector('#login-handle') || document.querySelector('#handle')) && !!(document.querySelector('#login-password') || document.querySelector('#password'))`,
        { timeout: remainingMs(10000) },
      )
      const submitted = await evaluate(cdp, `(() => {
        const setVal = ${setInputSource.toString()};
        const hSel = document.querySelector('#login-handle') ? '#login-handle' : '#handle';
        const pSel = document.querySelector('#login-password') ? '#login-password' : '#password';
        const okInputs = setVal(hSel, ${JSON.stringify(opts.handle)}) && setVal(pSel, ${JSON.stringify(opts.password)});
        if (!okInputs) return false;
        const btn = [...document.querySelectorAll('button')].find((b) => /登录/.test(b.textContent || '') && !b.disabled);
        if (!btn) return false;
        btn.click();
        return true;
      })()`)
      if (!submitted) throw new Error('Failed to submit login form on /login')
      const loggedIn = await waitFor(cdp, `!location.pathname.startsWith('/login')`, { timeout: remainingMs(15000) })
      if (!loggedIn) throw new Error('Timed out waiting for redirect off /login')
    } else {
      await goto(cdp, `${appUrl}/register`, { timeout: remainingMs(15000) })
      await waitFor(
        cdp,
        `!!document.querySelector('#handle') && !!document.querySelector('#password')`,
        { timeout: remainingMs(10000) },
      )
      const regHandle = `e2e-fb-${Date.now().toString(36)}`
      const registered = await evaluate(cdp, `(() => {
        const setVal = ${setInputSource.toString()};
        const clickByText = ${clickByTextSource.toString()};
        return setVal('#handle', ${JSON.stringify(regHandle)})
          && setVal('#password', 'Qa-E2E-Pass-2026')
          && clickByText('注册并进入目录');
      })()`)
      if (!registered) throw new Error('Failed to submit registration form on /register')
      const inCatalog = await waitFor(
        cdp,
        `location.pathname.startsWith('/catalog')`,
        { timeout: remainingMs(15000) },
      )
      if (!inCatalog) throw new Error('Timed out waiting for redirect to /catalog after registration')
    }

    let hasAuthCookie = false
    const cookieDeadline = Date.now() + remainingMs(5000)
    while (Date.now() < cookieDeadline) {
      const { cookies } = await cdp.send('Network.getCookies', { urls: [appUrl] })
      if (Array.isArray(cookies) && cookies.some((c) => c.value && c.value.length > 0)) {
        hasAuthCookie = true
        break
      }
      await sleep(100)
    }
    if (!hasAuthCookie) throw new Error('Auth cookies were not set after authentication')
    await waitFor(cdp, `document.readyState === 'complete'`, { timeout: remainingMs(5000) })
    await sleep(150)

    consoleErrors.length = 0
    badResponses.length = 0

    await goto(cdp, `${appUrl}/account`, { timeout: remainingMs(15000) })
    await waitFor(
      cdp,
      `location.pathname.startsWith('/account') && !document.body.innerText.includes('正在读取登录状态') && !document.body.innerText.includes('正在读取本地服务信息')`,
      { timeout: remainingMs(15000) },
    )

    const notice = await waitFor(
      cdp,
      `document.body.innerText.includes('数据目录已自动回退至纯 ASCII 路径') || (document.body.innerText.includes('ASCII') && document.body.innerText.includes('回退'))`,
      { timeout: remainingMs(10000) },
    )

    const initialState = await evaluate(cdp, `(() => ({
      pathname: location.pathname,
      text: document.body.innerText || '',
      runtime: window.__CAREER_SIM_RUNTIME__ || null,
    }))()`)

    const expectedResolvedDir = String(runtimeInfo?.resolvedDataDir || initialState.runtime?.resolvedDataDir || '')
    if (expectedResolvedDir) {
      await waitFor(
        cdp,
        `document.body.innerText.includes(${JSON.stringify(expectedResolvedDir)}) || document.body.innerText.includes(${JSON.stringify(expectedResolvedDir.replace(/\\/g, '/'))})`,
        { timeout: remainingMs(5000) },
      )
    }

    const finalState = await evaluate(cdp, `(() => ({
      pathname: location.pathname,
      text: document.body.innerText || '',
      runtime: window.__CAREER_SIM_RUNTIME__ || null,
    }))()`)
    const text = String(finalState.text || '')

    check(
      'authenticated_on_account',
      finalState.pathname.startsWith('/account') && !text.includes('正在读取登录状态'),
      finalState.pathname,
    )
    check(
      'fallback_notice_visible',
      Boolean(notice) && (text.includes('数据目录已自动回退至纯 ASCII 路径') || (text.includes('ASCII') && text.includes('回退'))),
      text.slice(0, 300),
    )
    check(
      'resolved_fallback_path_visible',
      runtimeInfo
        ? Boolean(expectedResolvedDir) && (text.includes(expectedResolvedDir) || text.includes(expectedResolvedDir.replace(/\\/g, '/')))
        : (!expectedResolvedDir || text.includes(expectedResolvedDir) || text.includes(expectedResolvedDir.replace(/\\/g, '/'))),
      expectedResolvedDir,
    )
    check(
      'runtime_global_injected',
      Boolean(finalState.runtime && finalState.runtime.dataDirFallback === true),
      JSON.stringify(finalState.runtime),
    )
    const errList = consoleErrors.filter((line) => !/favicon/i.test(line))
    check('zero_console_errors', errList.length === 0, JSON.stringify(errList))
    const apiFailures = badResponses.filter((line) => /\/api\/v1/.test(line))
    check('zero_api_failures', apiFailures.length === 0, JSON.stringify(apiFailures))
    return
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

  if (!opts.url || !opts.scenario || !SCENARIOS.includes(opts.scenario)) {
    console.error(JSON.stringify({ ok: false, error: 'Required --url and valid --scenario (use --help)' }))
    process.exitCode = 2
    return
  }

  const answers = opts.answersJson
    ? JSON.parse(readFileSync(resolve(opts.answersJson), 'utf-8'))
    : DEFAULT_ANSWERS
  const runtimeInfo = opts.runtimeJson
    ? JSON.parse(readFileSync(resolve(opts.runtimeJson), 'utf-8'))
    : null

  const createdUserDataDir = !opts.userDataDir
  const userDataDir = opts.userDataDir ? resolve(opts.userDataDir) : mkdtempSync(join(tmpdir(), 'cs-e2e-chrome-'))
  const createdDownloadDir = !opts.downloadDir
  const downloadDir = opts.downloadDir ? resolve(opts.downloadDir) : mkdtempSync(join(tmpdir(), 'cs-e2e-dl-'))
  mkdirSync(userDataDir, { recursive: true })
  mkdirSync(downloadDir, { recursive: true })
  if (opts.shotsDir) mkdirSync(resolve(opts.shotsDir), { recursive: true })

  const cdpPort = opts.cdpPort ?? await pickFreePort()
  const chrome = spawn(
    DEFAULT_CHROME,
    [
      '--headless=new',
      `--remote-debugging-port=${cdpPort}`,
      `--user-data-dir=${userDataDir}`,
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-gpu',
      '--disable-extensions',
      '--no-sandbox',
      'about:blank',
    ],
    { stdio: 'ignore' },
  )

  let cdp
  let browserCdp
  let chromeErr
  chrome.on('error', (err) => { chromeErr = err })

  const checks = []
  const consoleErrors = []
  const badResponses = []
  const artifacts = []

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
      } catch { /* retry */ }
      await sleep(250)
    }
    if (!versionJson) throw new Error('Chrome CDP /json/version did not respond')

    browserCdp = await Cdp.connect(versionJson.webSocketDebuggerUrl)
    cdp = await Cdp.connectPage(cdpPort)

    const tauriStub = (opts.scenario === 'fallback_notice_check' || runtimeInfo)
      ? 'window.__TAURI_INTERNAL__ = window.__TAURI_INTERNAL__ || {};'
      : ''
    const runtimeInject = runtimeInfo
      ? `
        (function () {
          try {
            var runtime = ${JSON.stringify(runtimeInfo)};
            window.__CAREER_SIM_RUNTIME__ = runtime;
            window.dispatchEvent(new CustomEvent('career-sim:runtime', { detail: runtime }));
          } catch {}
        })();
      `
      : ''
    const micInitScript = opts.micMode === 'fake'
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
              getUserMedia: () => { window.__qaMediaCalls += 1; return Promise.reject(new DOMException('NotAllowedError', 'NotAllowedError')); },
              enumerateDevices: () => Promise.resolve([]),
            },
          });
        } catch {}
      `
    await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
      source: `
        ${tauriStub}
        ${runtimeInject}
        try { localStorage.setItem('career-sim.desktop.settings', JSON.stringify({ version: 2, theme: 'system', mode: 'live', apiBaseUrl: '' })); } catch {}
        window.__qaMediaCalls = 0;
        ${micInitScript}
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
        window.__qaFocusState = function (needle) {
          const el = document.activeElement;
          if (needle === '@@answer@@') {
            return { hit: !!el && el.id === 'answer', descriptor: !el || el === document.body ? 'body' : el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') };
          }
          const own = el ? [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join('').replace(/\\s+/g, ' ').trim() : '';
          const descriptor = !el || el === document.body ? 'body' : el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + ' «' + (el.getAttribute('aria-label') || (el.id ? '#' + el.id : '') || own.slice(0, 24) || el.tagName) + '»';
          const isControl = !!el && ['A', 'BUTTON'].includes(el.tagName);
          return { hit: isControl && own.includes(needle), descriptor };
        };
      `,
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

    await runScenario(opts, {
      cdp,
      browserCdp,
      downloadDir,
      shotsDir: opts.shotsDir ? resolve(opts.shotsDir) : undefined,
      answers,
      runtimeInfo,
      checks,
      consoleErrors,
      badResponses,
      artifacts,
    })

    const apiFailures = badResponses.filter((line) => /\/api\/v1/.test(line))
    const ok = checks.length > 0 && checks.every((c) => c.ok)
    console.log(JSON.stringify({
      ok,
      scenario: opts.scenario,
      checks,
      consoleErrors,
      apiFailures,
      artifacts,
    }, null, 2))
    process.exitCode = ok ? 0 : 1
  } catch (err) {
    console.log(JSON.stringify({
      ok: false,
      scenario: opts.scenario,
      error: err?.message ?? String(err),
      checks,
      consoleErrors,
      apiFailures: badResponses.filter((line) => /\/api\/v1/.test(line)),
      artifacts,
    }, null, 2))
    process.exitCode = 1
  } finally {
    if (chrome.exitCode === null && chrome.signalCode === null) {
      const exited = once(chrome, 'exit').then(() => true).catch(() => false)
      await browserCdp?.send('Browser.close').catch(() => {})
      const closed = await Promise.race([exited, sleep(3000)])
      if (!closed && chrome.exitCode === null && chrome.signalCode === null) {
        chrome.kill()
        await Promise.race([exited, sleep(4000)])
      }
    }
    cdp?.close()
    browserCdp?.close()
    if (createdUserDataDir) {
      try { rmSync(userDataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }) } catch {}
    }
    if (createdDownloadDir) {
      try { rmSync(downloadDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }) } catch {}
    }
  }
}

main()
