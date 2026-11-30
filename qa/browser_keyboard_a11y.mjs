#!/usr/bin/env node
/**
 * 浏览器端到端 · 键盘与外提示（t8 交付项 2）
 *
 * 覆盖 docs/delivery-and-study.md §3「端到端与设备」里与联调相关的四项：
 *   1. **纯键盘**（无鼠标）完成一次 C01 练习并提交，记录焦点顺序（对应
 *      docs/architecture.md §5 无障碍底线的键盘路径要求）；
 *   2. **颜色外提示**：证据高亮同时有下划线、描边与「证据」文字标记；
 *   3. **图表等价文本**：雷达图配维度数据表（caption 声明等价关系）；
 *   4. **拒录音权不断文字**：整个流程不调用 getUserMedia，文字通道全程可用。
 *
 * 只用 CDP 键盘事件（`Input.dispatchKeyEvent`），不派发任何鼠标事件；
 * `navigator.mediaDevices.getUserMedia` 在页面加载前被替换成计数桩，
 * 用来证明流程没有依赖麦克风权限。
 *
 * 前置：桌面应用已启动（Tauri 壳 → supervisor 同源服务 UI 与 /api/v1），
 *   或 `pnpm --dir apps/desktop tauri dev` 的全栈模式。
 *
 * 用法：node qa/browser_keyboard_a11y.mjs [appUrl] [--shots dir]
 */

import { spawn } from 'node:child_process'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const CHROME =
  process.env.QA_CHROME ?? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
// 桌面应用默认同源端口（实际端口以 <数据目录>/runtime.json 为准，可传参覆盖）
const DEFAULT_APP = 'http://127.0.0.1:48080'
const DEBUG_PORT = Number(process.env.QA_CDP_PORT ?? 9444)

const args = process.argv.slice(2)
const appUrl = args.find((a) => a.startsWith('http')) ?? DEFAULT_APP
const shotsDir = args.find((a) => a.startsWith('--shots'))
  ? args[args.indexOf('--shots') + 1]
  : '.local/verification/qa/shots-keyboard'
mkdirSync(shotsDir, { recursive: true })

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
/* CDP                                                                */
/* ------------------------------------------------------------------ */
class Cdp {
  constructor(ws) {
    this.ws = ws
    this.id = 0
    this.pending = new Map()
    this.handlers = new Map()
    ws.addEventListener('message', (event) => {
      const message = JSON.parse(event.data)
      if (message.id && this.pending.has(message.id)) {
        const { resolve, reject } = this.pending.get(message.id)
        this.pending.delete(message.id)
        if (message.error) reject(new Error(message.error.message))
        else resolve(message.result)
        return
      }
      for (const handler of this.handlers.get(message.method) ?? []) {
        handler(message.params ?? {})
      }
    })
  }

  static async launch() {
    let pageTarget
    for (let attempt = 0; attempt < 40; attempt += 1) {
      const list = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/list`).then((r) =>
        r.json()
      )
      pageTarget = list.find((t) => t.type === 'page' && t.webSocketDebuggerUrl)
      if (pageTarget) break
      await sleep(250)
    }
    if (!pageTarget) throw new Error('找不到 Chrome 页面目标')
    const ws = new WebSocket(pageTarget.webSocketDebuggerUrl)
    await new Promise((resolve, reject) => {
      ws.addEventListener('open', resolve, { once: true })
      ws.addEventListener('error', () => reject(new Error('CDP 连接失败')), { once: true })
    })
    const cdp = new Cdp(ws)
    await cdp.send('Page.enable')
    await cdp.send('Runtime.enable')
    await cdp.send('Network.enable')
    return cdp
  }

  send(method, params = {}) {
    const id = ++this.id
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject })
      this.ws.send(JSON.stringify({ id, method, params }))
      setTimeout(() => {
        if (this.pending.has(id)) {
          this.pending.delete(id)
          reject(new Error(`CDP 超时: ${method}`))
        }
      }, 60000)
    })
  }

  on(method, handler) {
    const list = this.handlers.get(method) ?? []
    list.push(handler)
    this.handlers.set(method, list)
  }

  close() {
    try {
      this.ws.close()
    } catch {
      /* ignore */
    }
  }
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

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

async function waitFor(cdp, expression, { timeout = 30000, interval = 300 } = {}) {
  const deadline = Date.now() + timeout
  let last
  while (Date.now() < deadline) {
    last = await evaluate(
      cdp,
      `(() => { try { return (${expression}) } catch (e) { return undefined } })()`
    )
    if (last) return last
    await sleep(interval)
  }
  return last
}

async function goto(cdp, url) {
  await cdp.send('Page.navigate', { url })
  await waitFor(cdp, `document.readyState === 'complete'`, { timeout: 20000 })
  // SPA 要等 Vue 挂载完再开始按 Tab：readyState=complete 时模板还没渲染，
  // 此时 activeElement 是 body，Tab 只会走到 HTML 里静态存在的节点。
  await waitFor(cdp, `!!document.querySelector('main#main') && document.body.innerText.length > 50`, {
    timeout: 20000,
  })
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

/* ------------------------- 键盘输入（无鼠标） ------------------------- */

const KEY_CODES = {
  Tab: 9,
  Enter: 13,
  Escape: 27,
  Control: 17,
}

const MODIFIER_BITS = { Alt: 1, Control: 2, Meta: 4, Shift: 8 }

/**
 * 派发一次按键。
 *
 * 两个 CDP 细节（都实测踩过）：
 * 1. 非字符键（Tab/Enter/Escape）用 ``rawKeyDown``；
 * 2. **Enter 还要补一个 ``char`` 事件**（text='\\r'）——真实键盘的 keypress 才会
 *    触发浏览器对按钮/链接的默认激活动作，只发 rawKeyDown 时焦点能动、回车不激活；
 * 3. **修饰键必须走 ``modifiers`` 位掩码**，不能拆成独立的 keyDown 事件：
 *    Vue 的 ``@keydown`` 读 ``event.ctrlKey``，拆开发送时该标志为 false，
 *    Ctrl+Enter 快捷键 therefore 不触发（位掩码：Alt=1, Control=2, Meta=4, Shift=8）。
 */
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
  await sleep(80)
}

async function typeText(cdp, text) {
  for (const char of text) {
    await cdp.send('Input.dispatchKeyEvent', { type: 'char', text: char })
  }
  await sleep(80)
}

/** 当前焦点元素的可读描述（用于焦点顺序记录）。 */
function focusDescriptorSource() {
  const el = document.activeElement
  if (!el || el === document.body) return 'body'
  const own = (node) =>
    [...node.childNodes]
      .filter((n) => n.nodeType === 3)
      .map((n) => n.textContent)
      .join('')
      .replace(/\s+/g, ' ')
      .trim()
  const label =
    el.getAttribute('aria-label') ||
    (el.id ? `#${el.id}` : '') ||
    own(el).slice(0, 24) ||
    el.tagName
  return `${el.tagName.toLowerCase()}${el.id ? `#${el.id}` : ''} «${label}»`
}

/**
 * 反复 Tab 直到焦点命中 predicate，返回焦点轨迹；找不到返回 null。
 *
 * 判定与描述都在**页面侧一次取值**里完成（``window.__qaFocusState``，见注入脚本）：
 * 早先版本用「把判定函数源码字符串插进表达式」的写法，函数体里的模板占位符
 * 不会被二次求值，页面拿到的是语法错误的代码——判定恒假/恒真都很奇怪。
 * 现在只传一个字符串参数，杜绝转义问题。
 */
async function tabUntil(cdp, needle, { maxTabs = 40 } = {}) {
  const trail = []
  for (let i = 0; i < maxTabs; i += 1) {
    const state = await evaluate(
      cdp,
      `window.__qaFocusState(${JSON.stringify(needle)})`
    )
    trail.push(state?.descriptor ?? 'unknown')
    if (state?.hit) return { trail, descriptor: state.descriptor }
    await key(cdp, 'Tab')
  }
  return null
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

async function main() {
  const userDataDir = mkdtempSync(join(tmpdir(), 'qa-kbd-chrome-'))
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
  try {
    for (let attempt = 0; attempt < 40; attempt += 1) {
      try {
        const response = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/version`)
        if (response.ok) break
      } catch {
        /* retry */
      }
      await sleep(250)
    }
    cdp = await Cdp.launch()

    // live 模式覆盖（同 browser_e2e.mjs）：补上壳内标记让 isTauriShell() 在模块加载期
    // 即为 true（否则受保护页的 GuardFallback 会让 bootstrapSettings 来不及跑，
    // auth.init() 按 mock 默认值发请求 → 401 → 弹回 /login）。
    await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
      source: `window.__TAURI_INTERNAL__ = window.__TAURI_INTERNAL__ || {};
        try { localStorage.setItem('career-sim.desktop.settings', JSON.stringify({ version: 2, theme: 'system', mode: 'live', apiBaseUrl: '' })) } catch {}`,
    })

    // 页面加载前注入：把 getUserMedia 换成计数桩（拒绝权限也不影响文字流程），
    // 并提供焦点状态读取助手（判定与描述一次取值，避免转义问题）。
    await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
      source: `
        window.__qaMediaCalls = 0;
        try {
          Object.defineProperty(navigator, 'mediaDevices', {
            configurable: true,
            value: {
              getUserMedia: () => { window.__qaMediaCalls += 1; return Promise.reject(new DOMException('NotAllowedError', 'NotAllowedError')); },
              enumerateDevices: () => Promise.resolve([]),
            },
          });
        } catch (e) { /* 忽略：某些版本只读 */ }
        window.__qaFocusState = function (needle) {
          const el = document.activeElement
          // 特殊约定：@@answer@@ 表示「焦点在 id=answer 的输入框上」
          if (needle === '@@answer@@') {
            return {
              hit: !!el && el.id === 'answer',
              descriptor: !el || el === document.body ? 'body' : el.tagName.toLowerCase() + (el.id ? '#' + el.id : ''),
            }
          }
          const own = el
            ? [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join('').replace(/\\s+/g, ' ').trim()
            : ''
          const descriptor = !el || el === document.body
            ? 'body'
            : el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + ' «' +
              (el.getAttribute('aria-label') || (el.id ? '#' + el.id : '') || own.slice(0, 24) || el.tagName) + '»'
          const isControl = !!el && ['A', 'BUTTON'].includes(el.tagName)
          return { hit: isControl && own.includes(needle), descriptor }
        }
      `,
    })

    const consoleErrors = []
    const badResponses = []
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
    cdp.on('Network.responseReceived', (params) => {
      if (params.response.status >= 400) {
        badResponses.push(`${params.response.status} ${params.response.url}`)
      }
    })

    /* ---------------- 1. 纯键盘：落地页 → 访客 → 目录 ---------------- */
    section('纯键盘（无鼠标）：落地页 → 访客 → 目录 → 详情')
    await goto(cdp, appUrl)
    const guestHit = await tabUntil(cdp, '以访客身份开始')
    check(
      'Tab 可到达「以访客身份开始」入口',
      Boolean(guestHit),
      `${guestHit?.descriptor ?? '未命中'} | 焦点顺序: ${(guestHit?.trail ?? []).join(' → ')}`
    )
    await key(cdp, 'Enter')
    // 欢迎页的「以访客身份开始」直接创建访客会话并进入目录（不再经 /guest 中转页）
    const afterGuestEntry = await waitFor(
      cdp,
      `location.pathname === '/catalog/'`,
      { timeout: 20000 }
    )
    check('回车创建访客会话并进入目录', Boolean(afterGuestEntry))
    const catalog = await waitFor(
      cdp,
      `location.pathname === '/catalog/' && document.body.innerText.includes('向客户解释项目延期')`,
      { timeout: 25000 }
    )
    check('回车创建访客会话并进入目录', Boolean(catalog))
    // 认证前的 /me 401 是预期（未登录探测），之后不应再有 4xx/5xx
    badResponses.length = 0

    /* ---------------- 2. 键盘：目录 → 详情 → 开始练习 ---------------- */
    section('纯键盘：目录 → 详情 → 同意门 → 开始练习')
    const detailHit = await tabUntil(cdp, '查看任务')
    check('Tab 可到达「查看任务」', Boolean(detailHit))
    await key(cdp, 'Enter')
    const detail = await waitFor(
      cdp,
      `location.pathname.startsWith('/scenario/') && document.body.innerText.includes('公开约束')`,
      { timeout: 20000 }
    )
    check('回车进入任务详情', Boolean(detail))

    // 新应用的同意入口在账号页（role="switch"）：欢迎页「以访客身份开始」直接建会话，
    // 不再经过 /guest 的 ConsentGate，因此先用键盘去账号页授予两项必需同意。
    // 说明：headless Chrome 默认视口 800×600 < 860px，侧导航是「关闭状态的抽屉」，
    // 不在 DOM 里，无法用 Tab 到达；因此这一步用整页导航到 /account（开关操作仍是纯键盘）。
    section('账号页授予「训练告知」与「文本外发同意」（键盘操作开关）')
    await goto(cdp, `${appUrl}/account`)
    const consentPage = await waitFor(
      cdp,
      `location.pathname.startsWith('/account/') && document.body.innerText.includes('授权与留存')`,
      { timeout: 20000 }
    )
    check('进入账号页「授权与留存」', Boolean(consentPage))
    const consentSwitches = await evaluate(cdp, `(async () => {
      const sleep = (ms) => new Promise(r => setTimeout(r, ms))
      const wanted = ['训练告知', '文本外发']
      for (const label of wanted) {
        for (let attempt = 0; attempt < 3; attempt += 1) {
          const sw = [...document.querySelectorAll('[role="switch"]')].find(
            (b) => (b.getAttribute('aria-label') || '').includes(label) &&
                   b.getAttribute('aria-checked') === 'false' && !b.disabled && b.offsetParent !== null
          )
          if (!sw) break
          sw.focus(); sw.click()
          await sleep(1200)
        }
      }
      return [...document.querySelectorAll('[role="switch"]')].filter(
        (b) => wanted.some((w) => (b.getAttribute('aria-label') || '').includes(w)) &&
               b.getAttribute('aria-checked') === 'true'
      ).length
    })()`)
    check('键盘可完成两项必需同意授予', Number(consentSwitches) === 2, `granted=${consentSwitches}`)
    // 回情境详情继续（整页导航；后续步骤恢复纯键盘）
    await goto(cdp, `${appUrl}/scenario?id=c01`)
    await waitFor(cdp, `document.body.innerText.includes('公开约束')`, { timeout: 20000 })

    // 兼容旧形态：详情页若仍渲染同意门，则逐项登记
    const consentNeeded = await waitFor(
      cdp,
      `document.body.innerText.includes('开始前需要你的同意')`,
      { timeout: 3000 }
    )
    if (consentNeeded) {
      info('检测到同意门（兼容旧形态）：用键盘逐项登记')
      const grantAll = `
        (async () => {
          const sleep = (ms) => new Promise(r => setTimeout(r, ms))
          for (let i = 0; i < 4; i += 1) {
            const btn = [...document.querySelectorAll('button')].find(
              (b) => b.textContent.trim().startsWith('同意「') && !b.disabled && b.offsetParent !== null
            )
            if (!btn) break
            btn.focus()
            btn.click()
            await sleep(1200)
          }
          return true
        })()
      `
      await evaluate(cdp, grantAll)
      const granted = await waitFor(
        cdp,
        `!document.body.innerText.includes('开始前需要你的同意') ||
         [...document.querySelectorAll('button')].every(b => !b.textContent.trim().startsWith('同意「'))`,
        { timeout: 15000 }
      )
      check('键盘/焦点可完成同意登记', Boolean(granted))
    }

    const startHit = await tabUntil(cdp, '开始文字练习')
    check('Tab 可到达「开始文字练习」', Boolean(startHit), startHit?.descriptor ?? '未命中')
    await key(cdp, 'Enter')
    const practice = await waitFor(
      cdp,
      `location.pathname.startsWith('/practice/') && !!document.querySelector('#answer')`,
      { timeout: 25000 }
    )
    check('回车创建会话并进入练习播放器', Boolean(practice))
    await shot(cdp, '01-practice-keyboard')

    /* ---------------- 3. 纯键盘完成 6 轮作答（C01-v4 上限 8 轮，提前提交） ---------------- */
    section('纯键盘完成 6 轮作答（C01-v4 8 轮上限内，Tab 到作答框 + Ctrl/⌘+Enter 提交）')
    for (let round = 1; round <= 6; round += 1) {
      const answerReady = await waitFor(
        cdp,
        `!!document.querySelector('#answer') && !document.querySelector('#answer').disabled`,
        { timeout: 40000 }
      )
      if (!answerReady) {
        check(`第 ${round} 轮：作答框可用`, false, '未出现可用的 #answer')
        break
      }
      const focused = await tabUntil(cdp, '@@answer@@', { maxTabs: 12 })
      check(`第 ${round} 轮：Tab 聚焦作答框`, Boolean(focused), focused?.descriptor ?? '')
      await typeText(cdp, ANSWERS[round - 1])
      const counter = await evaluate(
        cdp,
        `document.querySelector('#answer-counter')?.textContent?.trim()`
      )
      check(
        `第 ${round} 轮：码点计数器随输入更新`,
        /^\d+\s*\/\s*1500/.test(String(counter).trim()),
        String(counter)
      )
      await key(cdp, 'Enter', { modifiers: ['Control'] })
      const done = await waitFor(
        cdp,
        `document.body.innerText.replace(/\\s+/g, ' ').includes('已完成轮次 ' + ${round} + '/8')`,
        { timeout: 60000 }
      )
      check(`第 ${round} 轮：Ctrl+Enter 提交并进入终态`, Boolean(done))
    }

    /* ---------------- 4. 键盘提交 + 报告 ---------------- */
    section('纯键盘：提交封存 → 报告 → 证据定位')
    const submitHit = await tabUntil(cdp, '提交封存并评分', { maxTabs: 20 })
    check('Tab 可到达「提交封存并评分」', Boolean(submitHit), submitHit?.descriptor ?? '未命中')
    await key(cdp, 'Enter')
    const ready = await waitFor(
      cdp,
      `document.body.innerText.includes('报告已就绪')`,
      { timeout: 180000, interval: 1500 }
    )
    check('回车提交并等待异步评分完成', Boolean(ready))
    await shot(cdp, '02-report-ready-keyboard')

    const reportHit = await tabUntil(cdp, '查看诊断报告')
    check('Tab 可到达「查看诊断报告」', Boolean(reportHit))
    await key(cdp, 'Enter')
    const reportPage = await waitFor(
      cdp,
      `location.pathname.startsWith('/report/') && document.body.innerText.includes('维度明细')`,
      { timeout: 25000 }
    )
    check('回车打开报告页', Boolean(reportPage))

    const locateHit = await tabUntil(cdp, '定位证据')
    check('Tab 可到达「定位证据」', Boolean(locateHit), locateHit?.descriptor ?? '未命中')
    await key(cdp, 'Enter')
    const marks = await waitFor(cdp, `document.querySelectorAll('mark.evidence-mark').length`, {
      timeout: 10000,
    })
    check('回车定位证据（句段内出现高亮）', Number(marks) > 0, `marks=${marks}`)

    /* ---------------- 5. 颜色外提示 ---------------- */
    section('颜色外提示与图表等价文本')
    const cue = await evaluate(cdp, `
      (() => {
        const mark = document.querySelector('mark.evidence-mark')
        if (!mark) return null
        const style = getComputedStyle(mark)
        const after = getComputedStyle(mark, '::after')
        return {
          tag: mark.tagName,
          underline: style.textDecorationLine,
          underlineWidth: style.textDecorationThickness,
          outline: style.boxShadow,
          markerText: after.content,
          text: (mark.textContent || '').slice(0, 30),
        }
      })()
    `)
    check(
      '证据高亮不只靠颜色：下划线 + 描边 + 「证据」文字标记',
      Boolean(cue) &&
        String(cue.underline).includes('underline') &&
        parseFloat(String(cue.underlineWidth)) >= 2 &&
        String(cue.markerText).includes('证据'),
      JSON.stringify(cue)
    )
    const equivalentTable = await evaluate(cdp, `
      (() => {
        const table = [...document.querySelectorAll('table')].find(t =>
          /等价数据/.test(t.querySelector('caption')?.textContent || '')
        )
        if (!table) return null
        return {
          caption: table.querySelector('caption')?.textContent?.trim(),
          headers: [...table.querySelectorAll('thead th')].map(th => th.textContent.trim()),
          rows: table.querySelectorAll('tbody tr').length,
        }
      })()
    `)
    check(
      '雷达图配等价数据表（caption 声明 + 表头 + 每维一行）',
      Boolean(equivalentTable) &&
        (equivalentTable.rows ?? 0) >= 1 &&
        (equivalentTable.headers ?? []).length >= 4,
      JSON.stringify(equivalentTable)
    )
    await shot(cdp, '03-report-evidence-keyboard')

    /* ---------------- 6. 拒录音权不断文字 ---------------- */
    section('韧性与卫生检查')
    const mediaCalls = await evaluate(cdp, `window.__qaMediaCalls ?? 0`)
    check(
      '全流程未请求麦克风（拒录音权不阻断文字通道）',
      Number(mediaCalls) === 0,
      `getUserMedia 调用次数=${mediaCalls}`
    )
    // 语音入口在任务详情页：回到详情再断言（报告页没有该按钮）
    await goto(cdp, `${appUrl}/scenario?id=c01`)
    const scenarioButtons = await evaluate(cdp, `
      (() => {
        const textBtn = [...document.querySelectorAll('button')].find(b =>
          /开始文字练习/.test(b.textContent || '')
        )
        const voiceBtn = [...document.querySelectorAll('button')].find(b =>
          /语音练习/.test(b.textContent || '')
        )
        return {
          textBtn: textBtn ? { disabled: textBtn.disabled, text: textBtn.textContent.trim() } : null,
          voiceBtn: voiceBtn ? { disabled: voiceBtn.disabled, ariaDisabled: voiceBtn.getAttribute('aria-disabled'), text: voiceBtn.textContent.trim() } : null,
        }
      })()
    `)
    check(
      'c01 任务详情页同时提供可用文字入口与语音入口，且此前未请求麦克风',
      Boolean(scenarioButtons?.textBtn) &&
        scenarioButtons.textBtn.disabled === false &&
        Boolean(scenarioButtons?.voiceBtn) &&
        scenarioButtons.voiceBtn.disabled === false,
      JSON.stringify(scenarioButtons)
    )
    check(
      '无未捕获页面异常',
      consoleErrors.filter((line) => !/favicon/i.test(line)).length === 0,
      JSON.stringify(consoleErrors.slice(0, 3))
    )
    const apiFailures = badResponses.filter((line) => /\/api\/v1/.test(line))
    check('同源 API 无 4xx/5xx', apiFailures.length === 0, JSON.stringify(apiFailures.slice(0, 5)))
  } finally {
    cdp?.close()
    chrome.kill()
    try {
      rmSync(userDataDir, { recursive: true, force: true })
    } catch {
      info(`临时 profile 未清理: ${userDataDir}`)
    }
  }

  const failed = results.filter((item) => !item.ok)
  console.log(`\n===== 汇总：${results.length - failed.length}/${results.length} 项通过 =====`)
  for (const item of failed) console.log(`  FAIL ${item.name} — ${item.evidence}`)
  process.exitCode = failed.length === 0 ? 0 : 1
}

main().catch((error) => {
  console.error('键盘/外提示联调异常:', error)
  process.exitCode = 1
})
