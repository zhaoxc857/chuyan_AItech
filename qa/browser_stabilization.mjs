#!/usr/bin/env node
/**
 * 从 v0.1.1 起保留的端到端回归。使用真实 Chrome 和 CDP，不启动服务器。
 * node qa/browser_stabilization.mjs http://127.0.0.1:3000 [--shots dir] [--out file]
 * API 在 CDP Fetch 层确定性模拟。原生保存桥使用替身，不替代真实 Tauri 验收。
 */
import { spawn } from 'node:child_process'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { basename, dirname, join } from 'node:path'

const args = process.argv.slice(2)
const appUrl = (args.find((arg) => arg.startsWith('http')) ?? 'http://127.0.0.1:3000').replace(/\/$/, '')
const origin = new URL(appUrl).origin
const chromeExe = process.env.QA_CHROME ?? 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const debugPort = Number(process.env.QA_CDP_PORT ?? 9338)
const flag = (name) => args.includes(name) ? args[args.indexOf(name) + 1] : undefined
const shots = flag('--shots')
const output = flag('--out')
const results = []
const errors = []
const requests = []
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const fixture = (name) => JSON.parse(readFileSync(new URL(`../contracts/fixtures/${name}`, import.meta.url), 'utf8'))
const clone = (value) => structuredClone(value)
function check(name, ok, evidence = '') {
  results.push({ name, ok: Boolean(ok), evidence })
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${name}${evidence ? ` — ${evidence}` : ''}`)
  return Boolean(ok)
}
function requireCheck(name, ok, evidence = '') {
  if (!check(name, ok, evidence)) throw new Error(`关键步骤失败：${name}`)
}

class Cdp {
  constructor(ws) {
    this.ws = ws
    this.id = 0
    this.pending = new Map()
    this.handlers = new Map()
    ws.addEventListener('message', (event) => {
      const message = JSON.parse(event.data)
      if (message.id) {
        const pending = this.pending.get(message.id)
        if (!pending) return
        this.pending.delete(message.id)
        clearTimeout(pending.timer)
        if (message.error) pending.reject(new Error(message.error.message))
        else pending.resolve(message.result)
      } else {
        for (const handler of this.handlers.get(message.method) ?? []) {
          Promise.resolve(handler(message.params ?? {})).catch((error) => errors.push(error.stack ?? String(error)))
        }
      }
    })
  }
  static async connect() {
    let target
    for (let i = 0; i < 60; i += 1) {
      try {
        const list = await fetch(`http://127.0.0.1:${debugPort}/json/list`).then((res) => res.json())
        target = list.find((item) => item.type === 'page' && item.webSocketDebuggerUrl)
        if (target) break
      } catch { /* Chrome warming up */ }
      await sleep(200)
    }
    if (!target) throw new Error('Chrome CDP 页面未就绪')
    const ws = new WebSocket(target.webSocketDebuggerUrl)
    await new Promise((resolve, reject) => {
      ws.addEventListener('open', resolve, { once: true })
      ws.addEventListener('error', reject, { once: true })
    })
    return new Cdp(ws)
  }
  send(method, params = {}) {
    const id = ++this.id
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { this.pending.delete(id); reject(new Error(`CDP 超时: ${method}`)) }, 30000)
      this.pending.set(id, { resolve, reject, timer })
      this.ws.send(JSON.stringify({ id, method, params }))
    })
  }
  on(method, handler) {
    const handlers = this.handlers.get(method) ?? []
    handlers.push(handler)
    this.handlers.set(method, handlers)
  }
  close() {
    for (const pending of this.pending.values()) clearTimeout(pending.timer)
    this.ws.close()
  }
}
async function evaluate(cdp, expression) {
  const result = await cdp.send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true })
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description ?? '页面脚本异常')
  return result.result.value
}
async function waitFor(cdp, expression, timeout = 15000) {
  const deadline = Date.now() + timeout
  while (Date.now() < deadline) {
    try {
      if (await evaluate(cdp, `(() => { try { return Boolean(${expression}) } catch { return false } })()`)) return true
    } catch (error) {
      if (!/context.*(?:destroyed|not found)|Cannot find context/i.test(error.message)) throw error
    }
    await sleep(120)
  }
  return false
}
async function goto(cdp, path) {
  const url = `${appUrl}${path}`
  const target = new URL(url)
  const pathname = target.pathname.replace(/\/$/, '')
  await cdp.send('Page.navigate', { url })
  if (!await waitFor(cdp, `location.origin === ${JSON.stringify(target.origin)} && (location.pathname === ${JSON.stringify(pathname)} || location.pathname === ${JSON.stringify(`${pathname}/`)}) && location.search === ${JSON.stringify(target.search)} && document.readyState === 'complete'`)) {
    throw new Error(`页面导航超时: ${url}`)
  }
}
async function click(cdp, text) {
  return evaluate(cdp, `(() => {
    const node = [...document.querySelectorAll('button,a')].find((item) => item.textContent.trim() === ${JSON.stringify(text)} && !item.disabled && item.getClientRects().length);
    if (!node) return false;
    node.click(); return true;
  })()`)
}
async function key(cdp, key, modifiers = 0) {
  const virtualKey = { Tab: 9, Escape: 27, Enter: 13 }[key]
  await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', key, code: key, modifiers, windowsVirtualKeyCode: virtualKey,
    ...(key === 'Enter' ? { text: '\r', unmodifiedText: '\r' } : {}),
  })
  await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', key, code: key, modifiers, windowsVirtualKeyCode: virtualKey })
}
async function requireCharts(cdp, name, kind = 'canvas') {
  requireCheck(name, await waitFor(cdp, `(() => {
    const mounts = [...document.querySelectorAll('[data-chart-ready]')];
    return mounts.length > 0 && mounts.every((mount) => {
      const chart = mount.querySelector(${JSON.stringify(kind)});
      return mount.dataset.chartReady === 'true' && chart &&
        chart.getBoundingClientRect().width > 0 && chart.getBoundingClientRect().height >= 320;
    });
  })()`))
}
async function shot(cdp, name) {
  if (!shots) return
  mkdirSync(shots, { recursive: true })
  const { data } = await cdp.send('Page.captureScreenshot', { format: 'png' })
  writeFileSync(join(shots, `${name}.png`), Buffer.from(data, 'base64'))
}

const baseSession = fixture('session-detail-sample.json')
const baseTurn = fixture('turn-detail-sample.json')
const baseReport = fixture('report-receipt-sample.json')
const sessionId = baseSession.sessionId
const turnA = baseTurn.turnId
const turnB = '7c7d6e5f-4a3b-4c2d-8e9f-0a1b2c3d4e5f'
const textA = '开场🙂仅是前言。第二段😀：先核实风险，再约定周五交付。'
const textB = '另一轮𠮷同学补充。计划🧭：周四16点反馈，并在次日确认。'
function makeUtterance(id, text, split) {
  const index = text.indexOf(split)
  const segments = [text.slice(0, index), text.slice(index)]
  let offset = 0
  return {
    utteranceId: id, role: 'student', source: 'typed', text, confirmed: true,
    confirmedAt: '2026-11-24T08:00:00Z', createdAt: '2026-11-24T07:59:00Z',
    segments: segments.map((value, i) => {
      const startCp = offset
      offset += Array.from(value).length
      return { segmentId: `s${i + 1}`, text: value, startCp, endCp: offset }
    }),
  }
}
const sourceA = makeUtterance('answer-multi-a', textA, '第二段')
const sourceB = makeUtterance('answer-multi-b', textB, '计划')
function evidence(source, quote) {
  const segment = source.segments[1]
  const startCp = Array.from(segment.text.slice(0, segment.text.indexOf(quote))).length
  return { utteranceId: source.utteranceId, segmentId: segment.segmentId, quote, startCp, endCp: startCp + Array.from(quote).length }
}
const quoteA = '先核实风险'
const quoteB = '周四16点反馈'
const report = clone(baseReport)
report.criteria = [{
  ...baseReport.criteria[0],
  evidence: [evidence(sourceA, quoteA), evidence(sourceB, quoteB)],
  example: '先核实风险，再给出有负责人和截止时间的承诺。',
}]
const exportPayload = { ...clone(report), export: {
  deidentified: true, notice: '仅用于个人训练自查', exportedAt: '2026-11-24T09:00:00Z',
  excludes: ['snapshotId', 'releaseId', 'provider_raw_outputs'],
} }
delete exportPayload.snapshotId
delete exportPayload.releaseId

const session = clone(baseSession)
session.recentTurns = [sourceA, sourceB].map((source, index) => ({
  ...clone(baseSession.recentTurns[0]), turnId: index ? turnB : turnA,
  ordinal: index + 1, studentAnswer: { ...source },
}))
const turns = new Map([[turnA, sourceA], [turnB, sourceB]].map(([id, source], index) => [id, {
  ...clone(baseTurn), turnId: id, ordinal: index + 1, utterances: [source],
}]))
const historyRow = {
  sessionId, scenarioStableKey: 'c01', scenarioTitle: report.scenarioTitle,
  createdAt: baseSession.createdAt, updatedAt: baseSession.updatedAt,
  state: 'REPORT_READY', revision: 11, hasReport: true, quality: 'complete', overallScore: 80,
}
const times = ['2026-11-20T08:15:00Z', '2026-11-21T09:30:00Z', '2026-11-22T10:45:00Z', '2026-11-23T11:00:00Z']
function point(id, measuredAt, score, dimensionScores) {
  return { sessionId: id, measuredAt, quality: 'complete', overallScore: score, dimensionScores, releaseId: report.releaseId }
}
const progress = {
  baseline: { sessionId, reportId: report.reportId, measuredAt: times[0], quality: 'complete' },
  series: [
    { seriesId: 'policy-a', scenarioStableKey: 'c01', comparisonGroup: '同名口径', points: [
      point('series-a-1', times[0], 70, { D1: 50, D2: null }),
      point('series-a-2', times[2], 80, { D1: 75, D2: 65 }),
    ] },
    { seriesId: 'policy-b', scenarioStableKey: 'c01', comparisonGroup: '同名口径', points: [
      point('series-b-1', times[1], 90, { D1: 100, D2: 80 }),
      point('series-b-2', times[3], 95, { D1: 87.5, D2: null }),
    ] },
  ],
  incomparable: [{ sessionId: 'partial-report', scenarioStableKey: 'c01', reason: 'quality_not_complete', detail: '部分报告不可拼入趋势' }],
  recommendations: [], notice: '测试数据：相同显示名称、不同冻结口径必须分组。', nextCursor: null,
}
const state = { sessionState: 'REPORT_READY', networkFailures: 0, sessionReads: 0, retries: 0, afterRetryReads: 0, exportFails: false, invalidEvidence: false, progress }

async function route(cdp, params) {
  const path = new URL(params.request.url).pathname.replace('/api/v1', '')
  const method = params.request.method
  requests.push({ path, method, ifMatch: params.request.headers['If-Match'] ?? params.request.headers['if-match'] })
  const fulfill = (body, responseCode = 200) => cdp.send('Fetch.fulfillRequest', {
    requestId: params.requestId, responseCode,
    responseHeaders: [{ name: 'Content-Type', value: 'application/json; charset=utf-8' }],
    body: Buffer.from(JSON.stringify(body)).toString('base64'),
  })
  if (path === '/me') return fulfill({
    id: '11111111-1111-4111-8111-111111111111', kind: 'account', handle: 'qa-stabilization',
    state: 'active', statusUrl: '/api/v1/me', consents: [],
    retention: { profileDays: 180, guestHours: 24, noticeVersion: '1.0.0' },
    deletion: { requested: false, state: null, requestedAt: null },
  })
  if (path === '/auth/csrf') return fulfill({ csrfToken: 'qa-csrf', headerName: 'X-CSRF-Token', expiresAt: '2099-01-01T00:00:00Z' })
  if (path === '/me/progress') return fulfill(state.progress)
  if (path === '/sessions') return fulfill({ items: [historyRow], nextCursor: null })
  if (path.endsWith('/report/export')) {
    if (state.exportFails) return fulfill({ code: 'INTERNAL_ERROR', message: '模拟导出服务不可用', requestId: 'qa-export-fail', retryable: true }, 503)
    return fulfill(exportPayload)
  }
  if (path.endsWith('/report')) {
    const payload = clone(report)
    if (state.invalidEvidence) payload.criteria[0].evidence[0].endCp += 1
    return fulfill(payload)
  }
  if (path.endsWith('/retry-score')) {
    state.retries += 1
    state.sessionState = 'SUBMITTED'
    state.afterRetryReads = 0
    return fulfill({ sessionId, id: sessionId, state: 'SUBMITTED', revision: 12, statusUrl: `/api/v1/sessions/${sessionId}` }, 202)
  }
  const turnMatch = path.match(/\/turns\/([^/]+)$/)
  if (turnMatch) return fulfill(turns.get(turnMatch[1]))
  if (path === `/sessions/${sessionId}`) {
    state.sessionReads += 1
    if (state.networkFailures > 0) {
      state.networkFailures -= 1
      return cdp.send('Fetch.failRequest', { requestId: params.requestId, errorReason: 'InternetDisconnected' })
    }
    if (state.sessionState === 'SUBMITTED') {
      state.afterRetryReads += 1
      if (state.afterRetryReads >= 3) state.sessionState = 'REPORT_READY'
    }
    const value = { ...clone(session), state: state.sessionState }
    value.revision = state.sessionState === 'SCORE_FAILED' ? 11 : state.sessionState === 'SUBMITTED' ? 12 : 13
    value.allowedActions = state.sessionState === 'SCORE_FAILED' ? ['view_status', 'retry_score', 'delete_session'] : ['view_status', 'view_report', 'export_report', 'delete_session']
    return fulfill(value)
  }
  errors.push(`未处理 API: ${method} ${path}`)
  return fulfill({ code: 'NOT_FOUND', message: 'QA route missing', requestId: 'qa-route', retryable: false }, 404)
}

async function waitNode(predicate, timeout = 15000) {
  const deadline = Date.now() + timeout
  while (Date.now() < deadline) {
    const value = predicate()
    if (value) return value
    await sleep(100)
  }
  return null
}

async function main() {
  const profile = mkdtempSync(join(tmpdir(), 'qa-stabilization-chrome-'))
  const downloads = mkdtempSync(join(tmpdir(), 'qa-stabilization-downloads-'))
  const chrome = spawn(chromeExe, [
    '--headless=new', `--remote-debugging-port=${debugPort}`, `--user-data-dir=${profile}`,
    '--no-first-run', '--no-default-browser-check', '--disable-gpu', '--disable-extensions', 'about:blank',
  ], { stdio: 'ignore' })
  chrome.on('error', (error) => errors.push(`Chrome 启动失败: ${error.message}`))
  let cdp
  const downloadEvents = []
  const completedDownloads = new Set()
  try {
    cdp = await Cdp.connect()
    await cdp.send('Page.enable')
    await cdp.send('Runtime.enable')
    await cdp.send('Network.enable')
    await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false })
    await cdp.send('Emulation.setTimezoneOverride', { timezoneId: 'Asia/Shanghai' })
    cdp.on('Runtime.exceptionThrown', (event) => errors.push(event.exceptionDetails?.exception?.description ?? '页面未捕获异常'))
    cdp.on('Fetch.requestPaused', (event) => route(cdp, event))
    await cdp.send('Fetch.enable', { patterns: [{ urlPattern: `${origin}/api/v1/*` }] })
    await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
      source: `try { localStorage.setItem('career-sim.desktop.settings', JSON.stringify({ version: 2, theme: 'light', mode: 'live', apiBaseUrl: '' })) } catch {}`,
    })
    cdp.on('Browser.downloadWillBegin', (event) => downloadEvents.push(event))
    cdp.on('Browser.downloadProgress', (event) => { if (event.state === 'completed') completedDownloads.add(event.guid) })
    await cdp.send('Browser.setDownloadBehavior', { behavior: 'allowAndName', downloadPath: downloads, eventsEnabled: true })

    await goto(cdp, `/report?session=${sessionId}`)
    requireCheck('报告拉取真实 turn 原文并展示两条证据', await waitFor(cdp, "document.querySelectorAll('mark.evidence-mark').length === 2"))
    const marks = await evaluate(cdp, `Array.from(document.querySelectorAll('mark.evidence-mark')).map((mark) => ({ text: mark.textContent, answer: mark.parentElement.textContent }))`)
    check('非零偏移、emoji 与扩展字符不拆分，且完整原文在场',
      marks[0]?.text === quoteA && marks[0]?.answer === textA && marks[1]?.text === quoteB && marks[1]?.answer === textB,
      JSON.stringify(marks))
    check('两个 utterance 均通过 turn API 取得', requests.some((item) => item.path.endsWith(`/turns/${turnA}`)) && requests.some((item) => item.path.endsWith(`/turns/${turnB}`)))
    for (let index = 0; index < 2; index += 1) {
      await evaluate(cdp, `Array.from(document.querySelectorAll('button')).filter((item) => item.textContent.trim() === '定位证据')[${index}].click()`)
      check(`第 ${index + 1} 条证据定位后焦点落在对应高亮`, await evaluate(cdp, `document.activeElement?.matches('mark.evidence-mark') && document.activeElement.textContent === ${JSON.stringify(index ? quoteB : quoteA)}`))
    }
    check('指标卡显示本项的改写参考', await evaluate(cdp, `(() => {
      const section = document.querySelector('section[aria-labelledby="report-evidence"]')
      return [...section.querySelectorAll('p')].some(el => el.innerText === '改写参考' &&
        el.nextElementSibling?.innerText === ${JSON.stringify(report.criteria[0].example)})
    })()`))
    // D2 的 50 分是该样例的最低分，进度响应没有指定推荐题。
    check('无匹配推荐时可按薄弱维度 D2 到任务库专项练习', await waitFor(cdp, `[...document.querySelectorAll('a')].some(a =>
      a.innerText.trim() === '去任务库专项练习' && a.getBoundingClientRect().width > 0 &&
      new URL(a.href).pathname.replace(/\\/$/, '') === '/catalog' && new URL(a.href).searchParams.get('dimension') === 'D2')`))
    await requireCharts(cdp, '报告雷达就绪后仍有非零宽高', 'svg')
    const plotted = await evaluate(cdp, "Array.from(document.querySelectorAll('[data-chart-ready] svg circle[data-code]'), dot => dot.dataset.code)")
    const observed = report.dimensions.filter(d => d.score !== null).map(d => d.code)
    requireCheck('雷达只绘制实际计分维度', JSON.stringify(plotted) === JSON.stringify(observed))
    await shot(cdp, '01-evidence')

    async function download(text) {
      const before = downloadEvents.length
      requireCheck(`点击${text}`, await click(cdp, text))
      const event = await waitNode(() => downloadEvents[before])
      requireCheck(`${text}触发真实下载事件`, event)
      requireCheck(`${text}文件下载完成`, await waitNode(() => completedDownloads.has(event.guid)))
      const contents = readFileSync(join(downloads, event.guid), 'utf8')
      let evidencePath
      if (output) {
        const directory = join(dirname(output), 'downloads')
        mkdirSync(directory, { recursive: true })
        evidencePath = join(directory, `${before + 1}-${basename(event.suggestedFilename)}`)
        writeFileSync(evidencePath, contents)
      }
      return { filename: event.suggestedFilename, evidencePath, payload: JSON.parse(contents) }
    }
    const reportFile = await download('下载脱敏报告')
    check('脱敏报告文件内容与 DTO 一致，移除内部发布/快照 ID',
      reportFile.payload.reportId === report.reportId && reportFile.payload.export.deidentified === true &&
      !('snapshotId' in reportFile.payload) && !('releaseId' in reportFile.payload) &&
      JSON.stringify(reportFile.payload.criteria) === JSON.stringify(exportPayload.criteria), reportFile.evidencePath ?? reportFile.filename)
    state.exportFails = true
    await click(cdp, '下载脱敏报告')
    check('API 导出失败有可见反馈且不制造下载', await waitFor(cdp, "document.body.innerText.includes('报告导出失败') && document.body.innerText.includes('模拟导出服务不可用')"))
    state.exportFails = false
    await goto(cdp, '/history')
    requireCheck('历史记录可见', await waitFor(cdp, "document.querySelector('tbody tr')"))
    const historyFile = await download('下载已加载记录')
    check('历史文件包含实际清单和加载范围，不冒充完整导出', historyFile.payload.scope === 'loaded_records' && historyFile.payload.records.length === 1 && historyFile.payload.records[0].overallScore === 80 && historyFile.payload.hasMore === false, historyFile.evidencePath ?? historyFile.filename)

    await evaluate(cdp, `window.__qaNativeCalls = []; window.__qaNativeMode = 'cancel'; window.__TAURI__ = { core: { invoke: async (command, args) => {
      window.__qaNativeCalls.push({ command, ...args });
      if (window.__qaNativeMode === 'fail') throw '模拟目录不可写';
      return window.__qaNativeMode === 'save';
    } } }`)
    await click(cdp, '下载已加载记录')
    check('原生取消保存不播报假成功', await waitFor(cdp, "document.body.innerText.includes('已取消保存，未导出文件')"))
    await evaluate(cdp, "window.__qaNativeMode = 'fail'")
    await click(cdp, '下载已加载记录')
    check('原生写入错误有可见重试反馈', await waitFor(cdp, "document.body.innerText.includes('历史记录导出失败') && document.body.innerText.includes('模拟目录不可写')"))
    await evaluate(cdp, "window.__qaNativeMode = 'save'")
    await click(cdp, '下载已加载记录')
    check('原生保存成功仅在桥接回执成功后显示', await waitFor(cdp, "document.body.innerText.includes('文件已保存。')"))
    const nativeCalls = await evaluate(cdp, 'window.__qaNativeCalls')
    check('原生命令接到实际 JSON 内容与文件名', nativeCalls.length === 3 && nativeCalls.every((item) => item.command === 'save_json_file' && item.filename.endsWith('.json') && JSON.parse(item.contents).records.length === 1))
    await evaluate(cdp, 'delete window.__TAURI__')

    state.invalidEvidence = true
    await goto(cdp, `/report?session=${sessionId}`)
    requireCheck('错误码点引用给出可见校验失败', await waitFor(cdp, "document.body.innerText.includes('证据短引与句段码点位置不一致')"))
    check('拒绝错位高亮但保留其短引与其他有效证据', await evaluate(cdp, `document.querySelectorAll('mark.evidence-mark').length === 1 && document.querySelector('mark.evidence-mark').textContent === ${JSON.stringify(quoteB)} && [...document.querySelectorAll('blockquote')].some((node) => node.textContent.includes(${JSON.stringify(quoteA)}))`))
    state.invalidEvidence = false

    state.sessionState = 'SCORE_FAILED'
    state.retries = 0
    await goto(cdp, `/practice?session=${sessionId}`)
    requireCheck('SCORE_FAILED 到达终态停止轮询', await waitFor(cdp, "[...document.querySelectorAll('button')].some((item) => item.textContent.trim() === '重试评分' && !item.disabled)"))
    const stoppedReads = state.sessionReads
    await sleep(1800)
    check('失败终态不继续请求', state.sessionReads === stoppedReads)
    requireCheck('发起同一快照重试', await click(cdp, '重试评分'))
    requireCheck('重试后自动恢复轮询并到报告就绪', await waitFor(cdp, "document.body.innerText.includes('查看诊断报告')", 20000))
    check('重试只提交一次且 If-Match 为最新 revision', state.retries === 1 && requests.filter((item) => item.path.endsWith('/retry-score')).every((item) => item.ifMatch === '"11"'))
    check('重试后确有多个新的状态请求而非单次刷新', state.afterRetryReads >= 3, `new polls=${state.afterRetryReads}`)
    await shot(cdp, '02-score-recovered')

    state.networkFailures = 8
    await goto(cdp, `/practice?session=${sessionId}`)
    requireCheck('连续八次网络错误后出现恢复入口而非永久骨架', await waitFor(cdp, "document.body.innerText.includes('会话状态暂不可用') && document.body.innerText.includes('恢复自动刷新')", 60000))
    const readsAfterFailure = state.sessionReads
    requireCheck('恢复自动刷新按钮可点击', await click(cdp, '恢复自动刷新'))
    check('网络恢复后无需刷新页面即可取得终态', await waitFor(cdp, "document.body.innerText.includes('查看诊断报告')", 10000) && state.sessionReads > readsAfterFailure)

    await cdp.send('Emulation.setDeviceMetricsOverride', { width: 375, height: 812, deviceScaleFactor: 1, mobile: true })
    await goto(cdp, '/history')
    requireCheck('手机历史页完成水合并加载数据', await waitFor(cdp, "document.querySelector('tbody tr')"))
    requireCheck('375px 断点菜单按钮可见', await waitFor(cdp, `(() => { const node = document.querySelector('button[aria-label="打开导航菜单"]'); return node && node.getBoundingClientRect().width > 0 && getComputedStyle(node).display !== 'none' })()`))
    await evaluate(cdp, `document.querySelector('button[aria-label="打开导航菜单"]').focus()`)
    await key(cdp, 'Enter')
    requireCheck('键盘打开抽屉，焦点进入对话框', await waitFor(cdp, `document.querySelector('[role="dialog"][aria-label="导航菜单"]')?.contains(document.activeElement)`))
    check('抽屉展示导航文字和可访问关闭按钮', await evaluate(cdp, `(() => { const panel = document.querySelector('[role="dialog"]'); return panel.innerText.includes('历史记录') && panel.querySelector('button[aria-label="关闭导航菜单"]') && document.querySelector('.app-main').inert })()`))
    const focusInfo = await evaluate(cdp, `(() => { const panel = document.querySelector('[role="dialog"]'); const nodes = [...panel.querySelectorAll('a[href],button:not([disabled])')].filter((node) => node.getClientRects().length); nodes[nodes.length - 1].focus(); return nodes.length })()`)
    await key(cdp, 'Tab')
    check('Tab 在抽屉最后一项回到第一项', await evaluate(cdp, `document.activeElement === document.querySelector('[role="dialog"] button[aria-label="关闭导航菜单"]')`), `focusables=${focusInfo}`)
    await key(cdp, 'Tab', 8)
    check('Shift+Tab 在抽屉第一项回到最后一项', await evaluate(cdp, `(() => { const nodes = [...document.querySelector('[role="dialog"]').querySelectorAll('a[href],button:not([disabled])')].filter((node) => node.getClientRects().length); return document.activeElement === nodes[nodes.length - 1] })()`))
    await shot(cdp, '03-mobile-menu')
    await key(cdp, 'Escape')
    check('Escape 关闭后焦点返回菜单，背景解除 inert', await waitFor(cdp, `!document.querySelector('[role="dialog"][aria-label="导航菜单"]') && document.activeElement === document.querySelector('button[aria-label="打开导航菜单"]') && !document.querySelector('.app-main').inert`))
    check('手机页头没有水平溢出', await evaluate(cdp, 'document.documentElement.scrollWidth <= window.innerWidth'))
    await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false })
    check('宽屏永久导航存在时菜单隐藏', await waitFor(cdp, `getComputedStyle(document.querySelector('button[aria-label="打开导航菜单"]')).display === 'none'`))

    await goto(cdp, '/progress')
    requireCheck('多比较组页面加载', await waitFor(cdp, "document.body.innerText.includes('共 4 个测量时间点，2 个比较组')"))
    const trendSelector = "[...document.querySelectorAll('figure table')].find(node => node.caption?.textContent.includes('趋势图等价数据'))"
    requireCheck('打开综合分趋势的等价数据表', await evaluate(cdp, `(() => {
      const table = ${trendSelector}
      const panel = table?.closest('details')
      if (!panel) return false
      if (!panel.open) panel.querySelector('summary').click()
      return panel.open && table.getBoundingClientRect().height > 0
    })()`))
    const trendTable = await evaluate(cdp, `(() => {
      const table = ${trendSelector}
      return { rows: [...table.querySelectorAll('tbody tr')].map(row => row.innerText), text: table.innerText }
    })()`)
    check('同名不同 seriesId 不合并，等价表包含两组四个测量点', trendTable.rows.length === 4 && trendTable.text.includes('组 1') && trendTable.text.includes('组 2'), JSON.stringify(trendTable.rows))
    for (const date of times) {
      const label = date.slice(0, 10).replaceAll('-', '/')
      check(`各组保留自己的测量日期 ${label}`, trendTable.text.includes(label))
    }
    const dimensions = await evaluate(cdp, `(() => { const table = [...document.querySelectorAll('table')].find((node) => node.caption?.textContent.includes('维度等价数据表')); return { headers: [...table.querySelectorAll('thead th')].map((node) => node.innerText), rows: [...table.querySelectorAll('tbody tr')].map((row) => [...row.querySelectorAll('td')].map((node) => node.innerText)) } })()`)
    check('维度表与时间排序一致，覆盖两组而非只有第一组', JSON.stringify(dimensions.rows[0]) === JSON.stringify(['D1 表达结构', '50.0', '100.0', '75.0', '87.5']), JSON.stringify(dimensions))
    check('缺失维度显示未观察到，不补为零', JSON.stringify(dimensions.rows[1]) === JSON.stringify(['D2 理解需求', '未观察到', '80.0', '65.0', '未观察到']))
    check('维度表头标明所属组与实际测量时间', dimensions.headers.length === 5 && dimensions.headers[1].includes('组 1') && dimensions.headers[2].includes('组 2') && dimensions.headers.slice(1).every((text) => /2026\/11\//.test(text)))
    check('部分报告保留不可比说明', await evaluate(cdp, "document.body.innerText.includes('部分报告不可拼入趋势')"))
    await requireCharts(cdp, '成长图画布就绪后仍有非零宽高')
    await shot(cdp, '04-multi-series')
    state.progress = { ...progress, series: [], baseline: null }
    await goto(cdp, '/progress')
    check('只有 partial 报告时仍显示不可比原因', await waitFor(cdp, "document.body.innerText.includes('部分报告不可拼入趋势') && document.body.innerText.includes('暂无可比测量点')"))
    check('无未捕获页面异常或未处理测试路由', errors.length === 0, JSON.stringify(errors))
  } catch (error) {
    if (cdp) {
      await shot(cdp, '99-failure').catch(() => {})
      if (output) {
        const page = await evaluate(cdp, `({ url: location.href, activeElement: document.activeElement?.outerHTML, body: document.body.innerText, dialog: document.querySelector('[role="dialog"]')?.outerHTML, menu: document.querySelector('button[aria-label="打开导航菜单"]')?.outerHTML, viewport: { width: innerWidth, height: innerHeight }, errors: ${JSON.stringify(errors)} })`).catch((cause) => ({ inspectionError: cause.message }))
        mkdirSync(dirname(output), { recursive: true })
        writeFileSync(join(dirname(output), 'failure-page.json'), JSON.stringify(page, null, 2))
      }
    }
    throw error
  } finally {
    if (cdp) {
      await cdp.send('Emulation.clearDeviceMetricsOverride').catch(() => {})
      await cdp.send('Browser.close').catch(() => {})
      cdp.close()
    }
    chrome.kill()
    await sleep(500)
    for (const path of [profile, downloads]) {
      try { rmSync(path, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }) } catch { /* Chrome exit handles */ }
    }
  }
}

try {
  await main()
} catch (error) {
  check('浏览器回归脚本完成', false, error.stack ?? String(error))
}
const summary = { appUrl, passed: results.filter((item) => item.ok).length, failed: results.filter((item) => !item.ok).length, results, errors }
console.log(`\n${summary.passed} passed, ${summary.failed} failed`)
if (output) {
  mkdirSync(dirname(output), { recursive: true })
  writeFileSync(output, JSON.stringify(summary, null, 2))
}
process.exitCode = summary.failed ? 1 : 0
