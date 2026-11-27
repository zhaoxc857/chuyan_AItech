#!/usr/bin/env node
/**
 * 浏览器级联调（真实 Chrome headless + CDP，零第三方依赖）。
 *
 * 目的：证明桌面端（apps/desktop，Next.js 静态导出 + 本地同源后端）在 **live 模式**
 * 下能对着真实 FastAPI + PostgreSQL + Worker 跑通「开放注册 → 目录 → C01 文字练习 →
 * 提交 → 异步评分 → 带证据报告 → 历史」，并且「刷新恢复当前阶段」在真实浏览器里成立
 * （服务端状态为准）。
 *
 * 前置：
 *   1. 桌面应用已启动（Tauri 壳起 supervisor，同源服务 UI 与 /api/v1）；
 *      开发期也可用 `pnpm --dir apps/desktop tauri dev` 的全栈模式；
 *   2. Worker 由 supervisor 托管（脚本会通过 --worker 参数自行拉起/停止，
 *      见 qa/e2e_joint_acceptance.py；桌面模式下 supervisor 已起 Worker，无需再拉）。
 *
 * 用法：
 *   node qa/browser_e2e.mjs [appUrl] [--shots dir]
 *
 * 退出码 0 = 全部通过。
 */

import { spawn } from 'node:child_process'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import assert from 'node:assert/strict'
import { once } from 'node:events'
import { join } from 'node:path'
import {
  COPY_ROOT, captureApiJson, downloadJson, resolveCopyPath,
  validateHistoryDownload, validateReportDownload,
} from './browser_e2e_downloads.mjs'

const CHROME =
  process.env.QA_CHROME ?? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
// 桌面应用默认同源端口（supervisor 从 48080 起顺序扫描，最终端口以 runtime.json 为准；
// 直接用已安装应用的地址时传第一个参数覆盖）。
const DEFAULT_APP = 'http://127.0.0.1:48080'
const DEBUG_PORT = Number(process.env.QA_CDP_PORT ?? 9333)

const args = process.argv.slice(2)
const appUrl = args.find((a) => a.startsWith('http')) ?? DEFAULT_APP
const shotsDir = resolveCopyPath(readFlag('--shots') ?? '.local/verification/qa/shots')
mkdirSync(shotsDir, { recursive: true })

function readFlag(name) {
  const index = args.indexOf(name)
  return index >= 0 ? args[index + 1] : undefined
}

/* ------------------------------------------------------------------ */
/* 结果记录                                                            */
/* ------------------------------------------------------------------ */
const results = []
function check(name, ok, evidence = '') {
  results.push({ name, ok: Boolean(ok), evidence })
  console.log(`  [${ok ? 'PASS' : 'FAIL'}] ${name}${evidence ? ` — ${evidence}` : ''}`)
  return Boolean(ok)
}
function info(text) {
  console.log(`  .. ${text}`)
}
function section(title) {
  console.log(`\n===== ${title} =====`)
}

/* ------------------------------------------------------------------ */
/* CDP 客户端（Node 22+ 自带全局 WebSocket）                            */
/* ------------------------------------------------------------------ */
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
        const { resolve, reject, timer } = this.pending.get(message.id)
        this.pending.delete(message.id)
        clearTimeout(timer)
        if (message.error) reject(new Error(message.error.message))
        else resolve(message.result)
        return
      }
      for (const handler of [...(this.handlers.get(message.method) ?? [])]) handler(message.params ?? {})
    })
    ws.addEventListener('close', () => this.disconnect())
    ws.addEventListener('error', () => this.disconnect())
  }

  static async connect(url) {
    const ws = new WebSocket(url)
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => { ws.close(); reject(new Error('CDP WebSocket 连接超时')) }, 10000)
      ws.addEventListener('open', () => { clearTimeout(timer); resolve() }, { once: true })
      ws.addEventListener('error', () => {
        clearTimeout(timer)
        reject(new Error('CDP WebSocket 连接失败'))
      }, { once: true })
    })
    return new Cdp(ws)
  }

  static async launch() {
    // Page/Runtime/Network 使用页面连接；Browser 下载事件另用浏览器级连接。
    let pageTarget
    for (let attempt = 0; attempt < 40; attempt += 1) {
      const list = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/list`).then((r) => r.json())
      pageTarget = list.find((target) => target.type === 'page' && target.webSocketDebuggerUrl)
      if (pageTarget) break
      await sleep(250)
    }
    if (!pageTarget) throw new Error('找不到可用的 Chrome 页面目标（/json/list）')
    const cdp = await Cdp.connect(pageTarget.webSocketDebuggerUrl)
    try {
      await cdp.send('Page.enable')
      await cdp.send('Runtime.enable')
      await cdp.send('Network.enable')
      return cdp
    } catch (error) {
      cdp.close()
      throw error
    }
  }

  send(method, params = {}) {
    if (this.disconnected) return Promise.reject(new Error(`CDP 已断连: ${method}`))
    const id = ++this.id
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id)
        reject(new Error(`CDP 超时: ${method}`))
      }, 60000)
      this.pending.set(id, { resolve, reject, timer })
      try {
        this.ws.send(JSON.stringify({ id, method, params }))
      } catch (error) {
        clearTimeout(timer)
        this.pending.delete(id)
        reject(error)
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
    for (const { reject, timer } of this.pending.values()) {
      clearTimeout(timer)
      reject(new Error('CDP 已断连'))
    }
    this.pending.clear()
    for (const handler of [...(this.handlers.get('Disconnected') ?? [])]) handler({})
  }

  close() {
    this.disconnect()
    this.ws.close()
  }
}

/* ------------------------------------------------------------------ */
/* 页面操作                                                            */
/* ------------------------------------------------------------------ */
const consoleErrors = []
const failedRequests = []
const badResponses = []

async function evaluate(cdp, expression, awaitPromise = true) {
  const result = await cdp.send('Runtime.evaluate', {
    expression,
    awaitPromise,
    returnByValue: true,
  })
  if (result.exceptionDetails) {
    throw new Error(
      `页面脚本异常: ${result.exceptionDetails.exception?.description ?? 'unknown'}`
    )
  }
  return result.result.value
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

async function waitFor(cdp, expression, { timeout = 30000, interval = 300 } = {}) {
  const deadline = Date.now() + timeout
  let last
  while (Date.now() < deadline) {
    last = await evaluate(cdp, `(() => { try { return (${expression}) } catch (e) { return undefined } })()`)
    if (last) return last
    await sleep(interval)
  }
  return last
}

async function goto(cdp, url) {
  await cdp.send('Page.navigate', { url })
  await waitFor(cdp, `document.readyState === 'complete'`, { timeout: 20000 })
  await sleep(400)
}

async function shot(cdp, name) {
  try {
    const { data } = await cdp.send('Page.captureScreenshot', { format: 'png' })
    writeFileSync(join(shotsDir, `${name}.png`), Buffer.from(data, 'base64'))
    info(`截图 ${shotsDir}/${name}.png`)
  } catch (error) {
    info(`截图失败: ${error.message}`)
  }
}

function setInput(selector, value) {
  const el = document.querySelector(selector)
  if (!el) return false
  el.focus()
  // React 受控输入：必须走原生 value setter，否则 React 的 value tracker 认为
  // 「值没变」而丢弃 change 事件（直接 el.value = x 对 Vue 有效、对 React 无效）。
  const proto =
    el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype
  const setter = Object.getOwnPropertyDescriptor(proto, 'value').set
  setter.call(el, value)
  el.dispatchEvent(new Event('input', { bubbles: true }))
  el.dispatchEvent(new Event('change', { bubbles: true }))
  return el.value === value
}

function clickByText(text) {
  const candidates = [...document.querySelectorAll('button, a, [role="button"]')]
  const el = candidates.find(
    (node) =>
      node.textContent.replace(/\s+/g, '').includes(text.replace(/\s+/g, '')) &&
      !node.disabled &&
      node.offsetParent !== null
  )
  if (!el) return false
  el.click()
  return true
}

const ANSWERS = [
  '王经理您好，这次试用交付预计晚两天，先跟您说清楚影响：核心流程联调还差两天，原定周四的完整验收要顺延，您这边的验收排期需要相应调整。',
  '对您影响最大的是周四那次完整验收，我会先按核心流程能跑通来准备，再确认完整验收改到哪天对您合适。',
  '为了排优先级我想先确认：您这边周五前必须完成的是核心流程验收，还是完整试用？我按这个决定先保哪一部分。',
  '有两个方案：方案A周五先开放核心流程试用，完整验收延到下周三；方案B整体延后两天，周五一次交付完整版本。',
  '方案A由我跟进联调，周四16点前给您可试用的核心流程；方案B由测试同事复核，周五下班前交付完整版本。',
  '我周四16点前把验收时间表和风险清单发给您，约定每周三、周五17点同步一次进展；合同和排期的调整我需要回去确认后回复您。',
]

/* ------------------------------------------------------------------ */
/* 主流程                                                              */
/* ------------------------------------------------------------------ */
// 仅发起本次已认证会话的只读 GET，返回真实服务端数据，不绕过 UI 写流程。
async function apiJson(cdp, path) {
  assert(path.startsWith('/api/v1/'), '只允许同源真实 API')
  return evaluate(cdp, `(async () => {
    const response = await fetch(${JSON.stringify(path)}, { credentials: 'same-origin', cache: 'no-store' })
    if (!response.ok) throw new Error('真实 API GET 失败: ' + response.status)
    return response.json()
  })()`)
}

async function main() {
  const runDir = mkdtempSync(join(COPY_ROOT, 'qa', '.browser-e2e-'))
  const userDataDir = join(runDir, 'chrome-profile')
  const chrome = spawn(
    CHROME,
    [
      '--headless=new',
      `--remote-debugging-port=${DEBUG_PORT}`,
      `--user-data-dir=${userDataDir}`,
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-gpu',
      '--disable-extensions',
      '--no-sandbox',
      'about:blank',
    ],
    { stdio: 'ignore' }
  )

  let cdp
  let browserCdp
  let chromeError
  chrome.on('error', (error) => { chromeError = error })
  try {
    // 等 CDP 端口就绪
    for (let attempt = 0; attempt < 40; attempt += 1) {
      try {
        const response = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/version`)
        if (response.ok) break
      } catch {
        /* retry */
      }
      await sleep(250)
    }
    if (chromeError) throw chromeError
    cdp = await Cdp.launch()
    const version = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/version`).then((r) => r.json())
    browserCdp = await Cdp.connect(version.webSocketDebuggerUrl)

    // settings.ts 在模块加载时 readSettings()；只设置正式 live 配置，不注入任何壳标记。
    // 若冷加载仍失败，应检查 AuthGuard → auth.init() → api.me() → apiMode()/getSettings()，
    // 不能用伪造 invoke 或 API 返回绕过；此链路需要另行授权的在线实测确认。
    await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
      source: `localStorage.setItem('career-sim.desktop.settings', JSON.stringify({ version: 2, theme: 'system', mode: 'live', apiBaseUrl: '' }))`,
    })

    cdp.on('Runtime.consoleAPICalled', (params) => {
      if (params.type === 'error') {
        consoleErrors.push(
          (params.args ?? []).map((arg) => arg.value ?? arg.description).join(' ')
        )
      }
    })
    cdp.on('Runtime.exceptionThrown', (params) => {
      consoleErrors.push(
        params.exceptionDetails?.exception?.description ?? 'uncaught exception'
      )
    })
    cdp.on('Network.loadingFailed', (params) => {
      failedRequests.push(params.errorText ?? 'unknown')
    })
    cdp.on('Network.responseReceived', (params) => {
      if (params.response.status >= 400) {
        badResponses.push(`${params.response.status} ${params.response.url}`)
      }
    })

    section('浏览器联调：真实 Chrome + 桌面应用（live 模式，UI 与 /api/v1 同源）')
    await goto(cdp, appUrl)
    const rootText = await evaluate(cdp, `document.body.innerText.slice(0, 200)`)
    check('应用外壳可加载（欢迎页 200）', /开始练习|职业情境|欢迎/.test(rootText ?? ''), String(rootText).slice(0, 80))

    // --- 认证（开放注册：handle + 口令，无邀请码）------------------------
    section('认证（开放注册）')
    await goto(cdp, `${appUrl}/register`)
    check(
      '注册表单可填（无邀请码字段）',
      await evaluate(
        cdp,
        `!document.querySelector('#inviteCode') &&
         (${setInput.toString()})('#handle', ${JSON.stringify('qa-browser-' + Date.now().toString(36))}) &&
         (${setInput.toString()})('#password', 'Qa-Browser-Pass-2026')`
      ),
    )
    check('提交注册', await evaluate(cdp, `(${clickByText.toString()})('注册并进入目录')`))
    const landed = await waitFor(
      cdp,
      `location.pathname === '/catalog/' && document.body.innerText.includes('任务库')`,
      { timeout: 20000 }
    )
    check('认证后进入任务库', Boolean(landed), `path=${await evaluate(cdp, 'location.pathname')}`)

    // --- 同意（新应用：授权入口在账号页的 role="switch"，练习页不再弹同意门）--
    section('账号页授予「训练告知」与「文本外发同意」')
    await goto(cdp, `${appUrl}/account`)
    const consentPage = await waitFor(
      cdp,
      `document.body.innerText.includes('授权与留存') && document.querySelectorAll('[role="switch"]').length > 0`,
      { timeout: 25000 }
    )
    check('账号页渲染「授权与留存」（role=switch）', Boolean(consentPage))
    const granted = await evaluate(cdp, `(async () => {
      const sleep = (ms) => new Promise(r => setTimeout(r, ms))
      const wanted = ['训练告知', '文本外发']
      for (const label of wanted) {
        for (let attempt = 0; attempt < 3; attempt += 1) {
          const sw = [...document.querySelectorAll('[role="switch"]')].find(
            (b) => (b.getAttribute('aria-label') || '').includes(label) &&
                   b.getAttribute('aria-checked') === 'false' && !b.disabled
          )
          if (!sw) break
          sw.click()
          await sleep(1200)
        }
      }
      return [...document.querySelectorAll('[role="switch"]')].filter(
        (b) => wanted.some((w) => (b.getAttribute('aria-label') || '').includes(w)) &&
               b.getAttribute('aria-checked') === 'true'
      ).length
    })()`)
    check('训练告知 + 文本外发同意已授予', Number(granted) === 2, `granted=${granted}`)

    // --- 目录 -------------------------------------------------------
    section('目录 → 任务详情')
    await goto(cdp, `${appUrl}/catalog`)
    const catalogReady = await waitFor(
      cdp,
      `location.pathname === '/catalog/' && document.body.innerText.includes('向客户解释项目延期')`,
      { timeout: 25000 }
    )
    check('目录展示已发布 C01', Boolean(catalogReady))
    check('打开 C01 详情', await evaluate(cdp, `(${clickByText.toString()})('查看任务')`))
    const detailOk = await waitFor(
      cdp,
      `location.pathname.startsWith('/scenario/') && document.body.innerText.includes('公开约束')`,
      { timeout: 25000 }
    )
    check('详情页渲染（角色/目标/公开约束）', Boolean(detailOk))
    const hiddenLeak = await evaluate(
      cdp,
      `['hiddenReferences','ref.remedy-completeness','ref.fabrication-check','D6.2 的 5 分锚点'].filter(t => document.body.innerText.includes(t))`
    )
    check('详情页不展示隐藏判据/参考答案', (hiddenLeak ?? []).length === 0, JSON.stringify(hiddenLeak))
    await shot(cdp, '01-scenario-detail')

    // --- 开始练习（live 模式 CSRF 关键路径）----------------------------
    section('开始练习（POST /sessions：CSRF + Idempotency-Key）')
    // 新应用的同意入口在账号页（role="switch"），已在上面授予；详情页不再渲染同意门。
    // 若服务端仍返回 403 CONSENT_REQUIRED，练习页会给出「无法创建练习会话」与指引。
    const consentNeeded = await waitFor(
      cdp,
      `document.body.innerText.includes('开始前需要你的同意')`,
      { timeout: 3000 }
    )
    if (consentNeeded) {
      info('检测到同意门（兼容旧形态）：逐项登记训练告知 / 文本外发同意')
      const grantAll = `
        (async () => {
          const sleep = (ms) => new Promise(r => setTimeout(r, ms))
          for (let i = 0; i < 4; i += 1) {
            const btn = [...document.querySelectorAll('button')].find(
              (b) => b.textContent.trim().startsWith('同意「') && !b.disabled && b.offsetParent !== null
            )
            if (!btn) break
            btn.click()
            await sleep(1200)
          }
          return true
        })()
      `
      await evaluate(cdp, grantAll)
    }
    // 认证前的 /me 401 是预期（未登录探测），之后不应再有 4xx/5xx
    badResponses.length = 0
    const startButton = await waitFor(
      cdp,
      `[...document.querySelectorAll('button')].some(b => b.textContent.includes('开始文字练习') && !b.disabled)`,
      { timeout: 25000 }
    )
    check('「开始文字练习」按钮可用（同意已登记）', Boolean(startButton))
    check('点击「开始文字练习」', await evaluate(cdp, `(${clickByText.toString()})('开始文字练习')`))
    const practice = await waitFor(
      cdp,
      `location.pathname.startsWith('/practice/') && document.body.innerText.includes('当前阶段')`,
      { timeout: 25000 }
    )
    check('进入练习播放器（live 模式创建会话成功）', Boolean(practice))
    if (!practice) {
      const bodyText = await evaluate(cdp, `document.body.innerText.slice(0, 400)`)
      info(`页面内容: ${String(bodyText).replace(/\s+/g, ' ')}`)
      info(`4xx/5xx 响应: ${JSON.stringify(badResponses.slice(-6))}`)
    }
    await shot(cdp, '02-practice')

    if (practice) {
      const sessionId = await waitFor(cdp, `(() => {
        const id = new URLSearchParams(location.search).get('session')
        return id && id !== 'new' ? id : false
      })()`)
      assert(sessionId, '未取得 UI 本次创建的会话身份')
      // --- 6 轮作答 + 刷新恢复 --------------------------------------
      section('文字练习：6 轮作答，中途刷新恢复当前阶段')
      for (let round = 1; round <= 6; round += 1) {
        const composer = await waitFor(
          cdp,
          `!!document.querySelector('#answer') && !document.querySelector('#answer').disabled`,
          { timeout: 30000 }
        )
        if (!composer) {
          check(`第 ${round} 轮：作答框可用`, false, '未出现可用的 #answer')
          break
        }
        const typed = await evaluate(
          cdp,
          `(${setInput.toString()})('#answer', ${JSON.stringify(ANSWERS[round - 1])})`
        )
        check(`第 ${round} 轮：填入作答`, typed)
        check(`第 ${round} 轮：提交本轮`, await evaluate(cdp, `(${clickByText.toString()})('提交本轮')`))
        const done = await waitFor(
          cdp,
          `document.body.innerText.replace(/\\s+/g, ' ').includes('已完成轮次 ' + ${round} + '/6')`,
          { timeout: 60000 }
        )
        check(`第 ${round} 轮：进入终态并刷新计数`, Boolean(done))

        if (round === 3) {
          // 刷新恢复：整页重载，阶段/进度必须来自服务端
          const before = await evaluate(
            cdp,
            `document.body.innerText.replace(/\\s+/g, ' ').match(/已完成轮次 (\\d+)\\/6/)?.[1]`
          )
          await goto(cdp, `${appUrl}${await evaluate(cdp, 'location.pathname + location.search')}`)
          const restored = await waitFor(
            cdp,
            `document.body.innerText.replace(/\\s+/g, ' ').includes('已完成轮次 ' + ${round} + '/6')`,
            { timeout: 25000 }
          )
          const phase = await evaluate(
            cdp,
            `document.body.innerText.match(/当前阶段\\s*([^\\n]+)/)?.[1]?.trim()`
          )
          check(
            `刷新后恢复第 ${round} 轮进度（服务端为准）`,
            Boolean(restored) && String(before) === String(round),
            `before=${before} phase=${phase}`
          )
          await shot(cdp, '03-after-refresh')
        }
      }

      // --- 提交 + 异步评分 ------------------------------------------
      section('提交封存 → 异步评分 → 报告')
      const submitBtn = await waitFor(
        cdp,
        `[...document.querySelectorAll('button')].some(b => b.textContent.includes('提交封存并评分') && !b.disabled)`,
        { timeout: 20000 }
      )
      check('提交按钮由服务端 allowedActions 呈现', Boolean(submitBtn))
      if (submitBtn) {
        check('点击提交', await evaluate(cdp, `(${clickByText.toString()})('提交封存并评分')`))
        const waiting = await waitFor(
          cdp,
          `document.body.innerText.includes('评分进行中') || document.body.innerText.includes('报告已就绪')`,
          { timeout: 20000 }
        )
        check('提交后进入评分等待态', Boolean(waiting))
        const ready = await waitFor(
          cdp,
          `document.body.innerText.includes('报告已就绪')`,
          { timeout: 180000, interval: 1500 }
        )
        check('异步评分完成（REPORT_READY）', Boolean(ready))
        await shot(cdp, '04-report-ready')
        if (ready) {
          check('打开报告', await evaluate(cdp, `(${clickByText.toString()})('查看诊断报告')`))
          const reportOk = await waitFor(
            cdp,
            `location.pathname.startsWith('/report/') && [...document.querySelectorAll('button')].some(b => b.textContent.includes('下载脱敏报告') && !b.disabled)`,
            { timeout: 25000 }
          )
          check('报告页渲染', Boolean(reportOk))
          // 证据定位：点第一条「定位证据」，句段内应出现 <mark class="evidence-mark">
          const locateClicked = await evaluate(
            cdp,
            `(${clickByText.toString()})('定位证据')`
          )
          check('点击「定位证据」', Boolean(locateClicked))
          const marks = await waitFor(
            cdp,
            `document.querySelectorAll('mark.evidence-mark').length`,
            { timeout: 10000 }
          )
          check(
            '证据高亮落在作答句段内（mark.evidence-mark）',
            Number(marks) > 0,
            `marks=${marks}`
          )
          const reportText = await evaluate(cdp, `document.body.innerText`)
          check(
            '报告不出现隐藏判据/内部标识',
            !/hiddenReferences|snapshotId|releaseId/.test(String(reportText)),
          )
          await shot(cdp, '05-report')

          section('报告下载：真实 API、完成事件与实际文件三方核对')
          assert.equal(await evaluate(cdp, `new URLSearchParams(location.search).get('session')`), sessionId, '报告页不是本次会话')
          const sessionPath = `/api/v1/sessions/${encodeURIComponent(sessionId)}`
          const session = await apiJson(cdp, sessionPath)
          const report = await apiJson(cdp, `${sessionPath}/report`)
          const turns = await Promise.all(session.recentTurns.filter((turn) => turn.studentAnswer).map(
            (turn) => apiJson(cdp, `${sessionPath}/turns/${encodeURIComponent(turn.turnId)}`)
          ))
          const directory = join(runDir, 'report-download')
          mkdirSync(directory)
          const startedAt = Date.now()
          const { json: exportResponse, triggerResult: downloaded } = await captureApiJson(cdp, {
            url: new URL(`${sessionPath}/report/export`, appUrl).href,
            trigger: () => downloadJson(browserCdp, {
              directory,
              filename: `职业情境练习报告-${report.generatedAt.slice(0, 10)}.json`,
              click: () => evaluate(cdp, `(${clickByText.toString()})('下载脱敏报告')`),
            }),
          })
          const verified = validateReportDownload(downloaded.payload, {
            report, exportResponse, session, turns, expectedAnswers: ANSWERS,
            startedAt, finishedAt: Date.now(),
          })
          check('报告下载已完成、实际文件严格解析且内容与本次真实数据一致', true,
            `reportId=${verified.reportId} evidence=${verified.evidenceCount}`)
        }
      }

      // --- 历史 ------------------------------------------------------
      section('历史')
      // 必须先订阅再导航，捕获的就是页面加载那一批，而不是额外请求的另一页。
      const { json: historyPage } = await captureApiJson(cdp, {
        url: new URL('/api/v1/sessions', appUrl).href,
        trigger: () => goto(cdp, `${appUrl}/history`),
      })
      const historyOk = await waitFor(
        cdp,
        `document.body.innerText.includes('向客户解释项目延期') && [...document.querySelectorAll('button')].some(b => b.textContent.includes('下载已加载记录') && !b.disabled)`,
        { timeout: 20000 }
      )
      check('历史页出现本次练习', Boolean(historyOk) && historyPage.items.some((row) => row.sessionId === sessionId))
      await shot(cdp, '06-history')
      const directory = join(runDir, 'history-download')
      mkdirSync(directory)
      const startedAt = Date.now()
      const today = await evaluate(cdp, `new Date().toISOString().slice(0, 10)`)
      const historyDownload = await downloadJson(browserCdp, {
        directory,
        filename: `职业情境练习历史-${today}.json`,
        click: () => evaluate(cdp, `(${clickByText.toString()})('下载已加载记录')`),
      })
      const verifiedHistory = validateHistoryDownload(historyDownload.payload, {
        page: historyPage, sessionId, startedAt, finishedAt: Date.now(),
      })
      check('历史下载完成且数量、顺序、每个字段与页面已加载记录一致', true,
        `records=${verifiedHistory.recordCount} hasMore=${verifiedHistory.hasMore}`)
    }

    // --- 韧性：断网不当成提交失败 ------------------------------------
    section('韧性与卫生检查')
    check(
      '无未捕获页面异常',
      consoleErrors.filter((line) => !/favicon|ERR_FAILED.*favicon/i.test(line)).length === 0,
      JSON.stringify(consoleErrors.slice(0, 3))
    )
    const apiFailures = badResponses.filter((line) => /\/api\/v1/.test(line))
    check('live 模式无 4xx/5xx API 响应', apiFailures.length === 0, JSON.stringify(apiFailures.slice(0, 5)))
  } finally {
    cdp?.close()
    browserCdp?.close()
    if (!chromeError && chrome.exitCode === null && chrome.signalCode === null) {
      let timer
      const stopped = once(chrome, 'exit').then(() => true).catch(() => false)
      chrome.kill()
      const exited = await Promise.race([
        stopped,
        new Promise((resolve) => { timer = setTimeout(() => resolve(false), 5000) }),
      ])
      clearTimeout(timer)
      check('Chrome 子进程已退出', exited)
    }
    try {
      rmSync(runDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
      check('副本内 profile 与下载临时目录已清理', true)
    } catch (error) {
      check('副本内临时目录清理', false, `${runDir}: ${error.message}`)
    }
  }

  const failed = results.filter((item) => !item.ok)
  console.log(`\n===== 汇总：${results.length - failed.length}/${results.length} 项通过 =====`)
  for (const item of failed) console.log(`  FAIL ${item.name} — ${item.evidence}`)
  return failed.length === 0 ? 0 : 1
}

// 注意：不要用 process.exit()——管道/stdout 是异步的，退出会丢掉已打印的验收记录。
main()
  .then((code) => {
    process.exitCode = code
  })
  .catch((error) => {
    console.error('浏览器联调异常:', error)
    process.exitCode = 1
  })
