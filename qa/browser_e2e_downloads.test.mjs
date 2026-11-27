/** node:test 离线回归：受控 CDP 替身 + 副本内临时文件，不是 live 下载验收。 */
import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import test from 'node:test'
import {
  COPY_ROOT, captureApiJson, downloadJson, parseJsonBytes, resolveCopyPath,
  validateHistoryDownload, validateReportDownload,
} from './browser_e2e_downloads.mjs'

const GUID = '12345678-1234-4234-8234-123456789abc'
const OTHER_GUID = '12345678-1234-4234-8234-123456789def'
const FILENAME = '职业情境练习报告-2026-11-26.json'
const API_URL = 'http://127.0.0.1:48080/api/v1/sessions'
const NOW = Date.parse('2026-11-26T10:00:00.400Z')
const WINDOW = { startedAt: NOW, finishedAt: NOW + 1200 }

class FakeCdp {
  handlers = new Map()
  calls = []
  body = { body: '{"items":[],"nextCursor":null}', base64Encoded: false }
  error

  on(method, handler) {
    const handlers = this.handlers.get(method) ?? new Set()
    handlers.add(handler)
    this.handlers.set(method, handlers)
    return () => {
      handlers.delete(handler)
      if (handlers.size === 0) this.handlers.delete(method)
    }
  }

  emit(method, event = {}) {
    for (const handler of [...(this.handlers.get(method) ?? [])]) handler(event)
  }

  async send(method, params) {
    this.calls.push({ method, params })
    if (this.error) throw new Error(this.error)
    if (method === 'Network.getResponseBody') return this.body
    return {}
  }
}

function temporary(t) {
  const directory = mkdtempSync(join(COPY_ROOT, 'qa', '.browser-download-test-'))
  t.after(() => {
    rmSync(directory, { recursive: true, force: true, maxRetries: 3 })
    assert.equal(existsSync(directory), false, '离线临时目录必须清理')
  })
  return directory
}

function begin(cdp, filename = FILENAME, guid = GUID) {
  cdp.emit('Browser.downloadWillBegin', { guid, suggestedFilename: filename, url: 'blob:http://127.0.0.1/offline-fixture' })
}

function complete(cdp, directory, bytes = '{"中文":"确认😀计划"}') {
  writeFileSync(join(directory, GUID), bytes)
  cdp.emit('Browser.downloadProgress', { guid: GUID, state: 'completed' })
}

async function runDownload(t, action, options = {}) {
  const directory = temporary(t)
  const cdp = new FakeCdp()
  const result = downloadJson(cdp, {
    directory, filename: FILENAME, timeout: 50,
    click: () => action(cdp, directory), ...options,
  })
  return { result, cdp, directory }
}

function reportFixture() {
  const expectedAnswers = Array.from({ length: 6 }, (_, index) => `第${index + 1}轮：确认😀计划。`)
  const turns = expectedAnswers.map((text, index) => ({
    sessionId: 'session-current', turnId: `turn-${index + 1}`, ordinal: index + 1,
    utterances: [{
      utteranceId: `answer-${index + 1}`, role: 'student', confirmed: true, text,
      segments: [{ segmentId: `segment-${index + 1}`, text: '确认😀计划。', startCp: 4, endCp: 10 }],
    }],
  }))
  const session = {
    sessionId: 'session-current', state: 'REPORT_READY', scenarioStableKey: 'c01', releaseId: 'release-current',
    progress: { completedTurns: 6 }, report: { available: true, reportId: 'report-current' },
    recentTurns: turns.map((turn) => ({
      turnId: turn.turnId, ordinal: turn.ordinal,
      studentAnswer: {
        utteranceId: turn.utterances[0].utteranceId, text: turn.utterances[0].text,
        segments: turn.utterances[0].segments.map(({ segmentId, text }) => ({ segmentId, text })),
      },
    })),
  }
  const report = {
    schemaVersion: '1.0.0', reportId: 'report-current', sessionId: session.sessionId,
    snapshotId: 'snapshot-current', releaseId: session.releaseId,
    scenarioStableKey: session.scenarioStableKey, scenarioTitle: '向客户解释项目延期',
    state: 'REPORT_READY', quality: 'partial', overallScore: null, overallScoreDisplay: null,
    dimensions: [{ code: 'D1', name: '沟通', status: 'observed', score: 75, weight: 1, criteria: ['D1.1'], observedCriteria: 1 }],
    criteria: [{ code: 'D1.1', status: 'observed', level: 4, evidence: [{ utteranceId: 'answer-1', segmentId: 'segment-1', quote: '😀计划', startCp: 2, endCp: 5 }] }],
    coverage: { completedTurns: 6, maxCompletedTurns: 6, observedCriteria: 1 },
    comparisonKey: { comparable: true, language: 'zh-CN' },
    generatedBy: { pipeline: 'actor_judge_separated', samples: 1 },
    generatedAt: new Date(NOW - 5000).toISOString(),
    notice: '本报告仅描述本次任务中的可观察行为，不推断人格、潜力、健康状态或岗位录用概率。',
  }
  const { snapshotId, releaseId, ...publicReport } = structuredClone(report)
  const payload = {
    ...publicReport,
    export: {
      deidentified: true, notice: '本导出为个人脱敏副本，仅用于培训用途自查。',
      exportedAt: '2026-11-26T10:00:00Z',
      excludes: ['internal_job_ids', 'provider_raw_outputs', 'assessment_samples', 'other_party_authorized_data'],
    },
  }
  return { payload, report, exportResponse: structuredClone(payload), session, turns, expectedAnswers, ...WINDOW }
}

function historyFixture() {
  const page = {
    nextCursor: 'cursor-next',
    items: [
      { sessionId: 'session-current', scenarioTitle: '向客户解释项目延期', createdAt: '2026-11-26T09:50:00Z', state: 'REPORT_READY', hasReport: true, quality: 'complete', overallScore: 0 },
      { sessionId: 'session-older', scenarioTitle: '同名任务也必须保序', createdAt: '2026-11-25T09:50:00Z', state: 'ABANDONED', hasReport: false },
    ],
  }
  return {
    page, sessionId: 'session-current', ...WINDOW,
    payload: {
      exportedAt: '2026-11-26T10:00:01.000Z', scope: 'loaded_records', hasMore: true,
      records: [
        { scenario: '向客户解释项目延期', startedAt: '2026-11-26T09:50:00Z', state: 'REPORT_READY', quality: 'complete', overallScore: 0 },
        { scenario: '同名任务也必须保序', startedAt: '2026-11-25T09:50:00Z', state: 'ABANDONED', quality: null, overallScore: null },
      ],
    },
  }
}

test('离线：点击前已订阅，实际文件 + 匹配 GUID 完成事件才成功', async (t) => {
  const { result, cdp, directory } = await runDownload(t, (client, path) => {
    assert(client.handlers.has('Browser.downloadWillBegin'))
    assert(client.handlers.has('Browser.downloadProgress'))
    assert(client.handlers.has('Disconnected'))
    assert.deepStrictEqual(client.calls[0], {
      method: 'Browser.setDownloadBehavior',
      params: { behavior: 'allowAndName', downloadPath: path, eventsEnabled: true },
    })
    begin(client)
    complete(client, path)
    return true
  })
  const downloaded = await result
  assert.deepStrictEqual(downloaded.payload, { 中文: '确认😀计划' })
  assert.equal(downloaded.file, join(directory, GUID))
  assert.equal(downloaded.completed, true)
  assert.equal(cdp.handlers.size, 0)
})

const downloadFailures = [
  ['浏览器取消', (cdp) => { begin(cdp); cdp.emit('Browser.downloadProgress', { guid: GUID, state: 'canceled' }); return true }, /取消/],
  ['无下载事件超时', () => true, /超时/],
  ['下载前断连', (cdp) => { cdp.emit('Disconnected'); return true }, /断连/],
  ['下载中断连', (cdp) => { begin(cdp); cdp.emit('Disconnected'); return true }, /断连/],
  ['completed 但缺少文件', (cdp) => { begin(cdp); cdp.emit('Browser.downloadProgress', { guid: GUID, state: 'completed' }); return true }, /缺少实际文件/],
  ['只有文件，没有 completed', (cdp, path) => { begin(cdp); writeFileSync(join(path, GUID), '{}'); return true }, /超时/],
  ['其他 GUID 的完成事件', (cdp, path) => { begin(cdp); writeFileSync(join(path, GUID), '{}'); cdp.emit('Browser.downloadProgress', { guid: OTHER_GUID, state: 'completed' }); return true }, /超时/],
  ['错误文件名的开始事件', (cdp, path) => { begin(cdp, '其他文件.json'); complete(cdp, path); return true }, /超时/],
  ['只有建议文件名的文件，不是 GUID 文件', (cdp, path) => { begin(cdp); writeFileSync(join(path, FILENAME), '{}'); cdp.emit('Browser.downloadProgress', { guid: GUID, state: 'completed' }); return true }, /缺少实际文件/],
  ['路径穿越 GUID', (cdp) => { begin(cdp, FILENAME, '../escape'); return true }, /GUID 非法/],
  ['多个匹配下载', (cdp) => { begin(cdp); begin(cdp, FILENAME, OTHER_GUID); return true }, /多个/],
  ['产物是目录', (cdp, path) => { begin(cdp); mkdirSync(join(path, GUID)); cdp.emit('Browser.downloadProgress', { guid: GUID, state: 'completed' }); return true }, /普通文件/],
  ['空文件', (cdp, path) => { begin(cdp); complete(cdp, path, ''); return true }, /文件为空/],
  ['非法 UTF-8', (cdp, path) => { begin(cdp); complete(cdp, path, Buffer.from([0xc3, 0x28])); return true }, /encoded data|encoding/i],
  ['非法 JSON', (cdp, path) => { begin(cdp); complete(cdp, path, '{broken'); return true }, /JSON|property/i],
  ['JSON 为 null', (cdp, path) => { begin(cdp); complete(cdp, path, 'null'); return true }, /顶层/],
  ['JSON 为数组', (cdp, path) => { begin(cdp); complete(cdp, path, '[]'); return true }, /顶层/],
  ['未找到按钮', () => false, /未点击到/],
  ['点击抛错', () => { throw new Error('点击失败') }, /点击失败/],
]

for (const [name, action, expected] of downloadFailures) {
  test(`离线下载失败关闭：${name}`, async (t) => {
    const { result, cdp } = await runDownload(t, action)
    await assert.rejects(result, expected)
    assert.equal(cdp.handlers.size, 0, '失败也必须退订')
  })
}

for (const failureAt of [1, 2, 3]) {
  test(`离线下载订阅：第 ${failureAt} 个订阅失败须立即清理且不得设置下载或点击`, async (t) => {
    const directory = temporary(t)
    const cdp = new FakeCdp()
    const subscribe = cdp.on.bind(cdp)
    const methods = ['Browser.downloadWillBegin', 'Browser.downloadProgress', 'Disconnected']
    const attempted = []
    const unsubscribed = []
    const timers = new Set()
    const created = []
    const cleared = []
    const failure = new Error(`第 ${failureAt} 个事件订阅失败`)
    let clicks = 0
    t.after(() => cdp.handlers.clear())
    t.mock.method(globalThis, 'setTimeout', (callback, delay) => {
      const timer = { callback, delay }
      timers.add(timer)
      created.push(timer)
      return timer
    })
    t.mock.method(globalThis, 'clearTimeout', (timer) => {
      timers.delete(timer)
      cleared.push(timer)
    })
    cdp.on = (method, handler) => {
      attempted.push(method)
      if (attempted.length === failureAt) throw failure
      const unsubscribe = subscribe(method, handler)
      return () => {
        unsubscribed.push(method)
        unsubscribe()
      }
    }
    await assert.rejects(downloadJson(cdp, {
      directory, filename: FILENAME, timeout: 1379,
      click: () => { clicks += 1; return true },
    }), (error) => error === failure)
    await new Promise(setImmediate)
    assert.deepStrictEqual({
      attempted, unsubscribed, handlers: cdp.handlers.size, timers: timers.size,
      cleared: cleared.length, calls: cdp.calls, clicks,
    }, {
      attempted: methods.slice(0, failureAt), unsubscribed: methods.slice(0, failureAt - 1),
      handlers: 0, timers: 0, cleared: 1, calls: [], clicks: 0,
    })
    assert.equal(created.length, 1, '仍须建立下载总超时')
    assert.equal(created[0].delay, 1379)
    assert.deepStrictEqual(cleared, created, '必须清除本次建立的计时器')
    created[0].callback()
    cdp.emit('Disconnected')
    begin(cdp)
    cdp.emit('Browser.downloadProgress', { guid: GUID, state: 'completed' })
    await new Promise(setImmediate)
    assert.deepStrictEqual(unsubscribed, methods.slice(0, failureAt - 1), '迟到事件不得重复清理')
    assert.deepStrictEqual(cleared, created, '迟到超时不得重复清理')
    assert.equal(cdp.calls.length, 0)
    assert.equal(clicks, 0)
  })
}

for (const [ending, expected] of [['超时', /等待真实下载完成超时/], ['断连', /下载期间 CDP 已断连/]]) {
  for (const late of ['resolve', 'reject']) {
    test(`离线下载设置等待：${ending}后命令迟到 ${late} 不点击且保持清理`, async (t) => {
      const directory = temporary(t)
      const cdp = new FakeCdp()
      const setup = deferred()
      const subscribe = cdp.on.bind(cdp)
      const methods = ['Browser.downloadWillBegin', 'Browser.downloadProgress', 'Disconnected']
      const unsubscribed = []
      const timers = new Set()
      const created = []
      const cleared = []
      const outcomes = []
      let clicks = 0
      t.after(() => { setup.resolve({}); cdp.handlers.clear() })
      t.mock.method(globalThis, 'setTimeout', (callback, delay) => {
        const timer = { callback, delay }
        timers.add(timer)
        created.push(timer)
        return timer
      })
      t.mock.method(globalThis, 'clearTimeout', (timer) => {
        timers.delete(timer)
        cleared.push(timer)
      })
      cdp.on = (method, handler) => {
        const unsubscribe = subscribe(method, handler)
        return () => {
          unsubscribed.push(method)
          unsubscribe()
        }
      }
      cdp.send = (method, params) => {
        cdp.calls.push({ method, params })
        return setup.promise
      }
      const result = downloadJson(cdp, {
        directory, filename: FILENAME, timeout: 1379,
        click: () => { clicks += 1; return true },
      })
      const observed = result.then(
        (value) => outcomes.push({ value }),
        (error) => outcomes.push({ error }),
      )
      await new Promise(setImmediate)
      const calls = [{
        method: 'Browser.setDownloadBehavior',
        params: { behavior: 'allowAndName', downloadPath: directory, eventsEnabled: true },
      }]
      assert.deepStrictEqual(cdp.calls, calls, '必须在设置命令未决时触发终态')
      assert.deepStrictEqual([...cdp.handlers.keys()], methods)
      assert.equal(created.length, 1)
      assert.equal(created[0].delay, 1379)
      assert.equal(timers.size, 1)
      assert.deepStrictEqual(cleared, [])
      assert.deepStrictEqual(outcomes, [], '命令尚未返回时应继续等待')
      assert.equal(clicks, 0, '设置命令未成功前不得点击')

      if (ending === '超时') created[0].callback()
      else cdp.emit('Disconnected')
      await new Promise(setImmediate)
      assert.equal(outcomes.length, 1, '总超时或断连必须独立结束未决设置等待')
      const failure = outcomes[0].error
      assert(failure instanceof Error)
      assert.match(failure.message, expected)
      await observed
      assert.equal(cdp.handlers.size, 0, '设置未决时也须立即退订')
      assert.equal(timers.size, 0)
      assert.deepStrictEqual(cleared, created, '必须清除本次计时器')
      assert.deepStrictEqual(unsubscribed, methods, '三个订阅均须恰好清理一次')

      setup[late](late === 'reject' ? new Error('迟到设置失败') : {})
      // 让 await / catch 和未处理拒绝检查均有机会执行，不能只断言同步状态。
      await new Promise(setImmediate)
      created[0].callback()
      cdp.emit('Disconnected')
      begin(cdp)
      cdp.emit('Browser.downloadProgress', { guid: GUID, state: 'completed' })
      await new Promise(setImmediate)
      assert.deepStrictEqual(outcomes, [{ error: failure }], '迟到结果不得覆盖最先终态')
      assert.equal(outcomes[0].error, failure)
      assert.equal(clicks, 0, '终态后设置成功也不得点击')
      assert.deepStrictEqual(cdp.calls, calls, '不得重发下载设置命令')
      assert.equal(cdp.handlers.size, 0)
      assert.equal(timers.size, 0)
      assert.deepStrictEqual(cleared, created, '迟到回调不得重复清理计时器')
      assert.deepStrictEqual(unsubscribed, methods, '迟到回调不得重复退订')
    })
  }
}

const pendingClickCases = [
  ['点击成功', 'resolve', true, null],
  ['点击未命中', 'resolve', false, /未点击到真实下载按钮/],
  ['点击拒绝', 'reject', null, /点击命令失败/],
  ...[['超时', /等待真实下载完成超时/], ['断连', /下载期间 CDP 已断连/]].flatMap(([ending, expected]) => (
    ['resolve', 'reject'].map((late) => [ending, late, true, expected])
  )),
]

for (const [ending, late, value, expected] of pendingClickCases) {
  const earlyFailure = ending === '超时' || ending === '断连'
  test(`离线下载点击等待：完成事件先到，${ending}${earlyFailure ? `后点击迟到 ${late}` : ''}`, async (t) => {
    const directory = temporary(t)
    const cdp = new FakeCdp()
    const click = deferred()
    const clickFailure = new Error('点击命令失败')
    const subscribe = cdp.on.bind(cdp)
    const methods = ['Browser.downloadWillBegin', 'Browser.downloadProgress', 'Disconnected']
    const unsubscribed = []
    const timers = new Set()
    const created = []
    const cleared = []
    const outcomes = []
    let clicks = 0
    t.after(() => { click.resolve(true); cdp.handlers.clear() })
    t.mock.method(globalThis, 'setTimeout', (callback, delay) => {
      const timer = { callback, delay }
      timers.add(timer)
      created.push(timer)
      return timer
    })
    t.mock.method(globalThis, 'clearTimeout', (timer) => {
      timers.delete(timer)
      cleared.push(timer)
    })
    cdp.on = (method, handler) => {
      const unsubscribe = subscribe(method, handler)
      return () => {
        unsubscribed.push(method)
        unsubscribe()
      }
    }
    const result = downloadJson(cdp, {
      directory, filename: FILENAME, timeout: 1379,
      click: () => { clicks += 1; return click.promise },
    })
    const observed = result.then(
      (downloaded) => outcomes.push({ value: downloaded }),
      (error) => outcomes.push({ error }),
    )
    await new Promise(setImmediate)
    const calls = [{
      method: 'Browser.setDownloadBehavior',
      params: { behavior: 'allowAndName', downloadPath: directory, eventsEnabled: true },
    }]
    assert.deepStrictEqual(cdp.calls, calls)
    assert.equal(clicks, 1, '下载设置完成后点击必须已开始且仅调用一次')
    begin(cdp)
    complete(cdp, directory)
    await new Promise(setImmediate)
    assert.deepStrictEqual(outcomes, [], '实际文件与完成事件均已到达也不能代替点击结果')
    assert.deepStrictEqual([...cdp.handlers.keys()], methods, '点击未决时仍须保留全部订阅')
    assert.deepStrictEqual(unsubscribed, [])
    assert.equal(created.length, 1)
    assert.equal(created[0].delay, 1379)
    assert.equal(timers.size, 1, '下载完成事件不能取消点击未决阶段的总超时')
    assert.deepStrictEqual(cleared, [])

    if (earlyFailure) {
      if (ending === '超时') created[0].callback()
      else cdp.emit('Disconnected')
    } else {
      click[late](late === 'reject' ? clickFailure : value)
    }
    await new Promise(setImmediate)
    // 先确认入口独立终结再等待观察器，避免回归实现把测试卡在未决点击上。
    assert.equal(outcomes.length, 1, '点击结果或总超时/断连必须结束入口')
    if (expected) {
      assert(outcomes[0].error instanceof Error)
      assert.match(outcomes[0].error.message, expected)
      if (ending === '点击拒绝') assert.equal(outcomes[0].error, clickFailure)
    } else {
      assert.deepStrictEqual(outcomes[0], { value: {
        payload: { 中文: '确认😀计划' }, file: join(directory, GUID),
        guid: GUID, filename: FILENAME, completed: true,
      } })
    }
    await observed
    const firstOutcome = outcomes[0]
    assert.equal(cdp.handlers.size, 0)
    assert.equal(timers.size, 0)
    assert.deepStrictEqual(cleared, created, '终态必须恰好清除本次计时器')
    assert.deepStrictEqual(unsubscribed, methods, '终态必须恰好清理三个订阅')

    if (earlyFailure) click[late](late === 'reject' ? clickFailure : value)
    await new Promise(setImmediate)
    created[0].callback()
    cdp.emit('Disconnected')
    begin(cdp)
    cdp.emit('Browser.downloadProgress', { guid: GUID, state: 'completed' })
    await new Promise(setImmediate)
    assert.deepStrictEqual(outcomes, [firstOutcome], '迟到点击与事件不得改变最先终态')
    assert.equal(outcomes[0], firstOutcome)
    assert.equal(clicks, 1, '不得重试 UI 点击')
    assert.deepStrictEqual(cdp.calls, calls, '不得重发下载设置命令')
    assert.equal(cdp.handlers.size, 0)
    assert.equal(timers.size, 0)
    assert.deepStrictEqual(cleared, created, '迟到回调不得重复清理计时器')
    assert.deepStrictEqual(unsubscribed, methods, '迟到回调不得重复退订')
  })
}

test('离线：CDP 设置失败不会点击 UI', async (t) => {
  const directory = temporary(t)
  const cdp = new FakeCdp()
  cdp.error = '设置失败'
  await assert.rejects(downloadJson(cdp, { directory, filename: FILENAME, click: () => assert.fail('不得点击') }), /设置失败/)
  assert.equal(cdp.handlers.size, 0)
})

test('离线：旧文件不能冒充本次产物', async (t) => {
  const directory = temporary(t)
  writeFileSync(join(directory, GUID), '{}')
  await assert.rejects(downloadJson(new FakeCdp(), { directory, filename: FILENAME, click: () => true }), /必须为空/)
})

test('离线：拒绝副本外路径及副本根目录', () => {
  assert.throws(() => resolveCopyPath(dirname(COPY_ROOT)), /副本内/)
  assert.throws(() => resolveCopyPath(COPY_ROOT), /副本内/)
  assert.equal(resolveCopyPath('qa/browser_e2e.mjs'), join(COPY_ROOT, 'qa', 'browser_e2e.mjs'))
})

test('离线：严格解析器拒绝尾随 JSON 和截断编码', () => {
  assert.throws(() => parseJsonBytes(Buffer.from('{} {}')), SyntaxError)
  assert.throws(() => parseJsonBytes(Buffer.from([0xf0, 0x9f, 0x98])), TypeError)
})

const duplicateKeyJson = [
  ['顶层不同值', '{"score":0,"score":75}'],
  ['相同值也有歧义', '{"ok":true,"ok":true}'],
  ['数组内嵌套对象', '{"criteria":[{"evidence":{"quote":"synthetic-only-secret","quote":"safe"}}]}'],
  ['转义后的同名键', String.raw`{"export":null,"\u0065xport":{}}`],
  ['非 BMP 同名键', String.raw`{"😀":0,"\ud83d\ude00":1}`],
  ['含引号与反斜杠的同名键', String.raw`{"a\"\\":0,"a\u0022\u005c":1}`],
  ['空键', '{"":0,"":1}'],
  ['原型名', '{"nested":{"__proto__":0,"__proto__":1}}'],
]

for (const [name, source] of duplicateKeyJson) {
  test(`离线重复键解析：拒绝${name}且错误不回显内容`, () => {
    assert.throws(() => parseJsonBytes(Buffer.from(source)), (error) => {
      assert.match(error.message, /重复键/)
      assert(!error.message.includes('synthetic-only-secret'))
      return true
    })
  })
}

test('离线重复键解析：允许不同对象复用键且不把字符串内容当结构', () => {
  const expected = {
    text: '字符串中的 {"quote":1,"quote":2}, [ ]、反斜杠 \\ 和引号 " 不是结构',
    rows: [{ code: 'D1', score: 0 }, { code: 'D2', score: null }],
    nested: [[], [{ quote: '确认😀计划', children: [{ quote: '不同对象' }] }]],
    empty: {},
  }
  assert.deepStrictEqual(parseJsonBytes(Buffer.from(JSON.stringify(expected))), expected)
})

test('离线重复键解析：保留特殊键及不同 Unicode 拼写，不归一化键名', () => {
  const source = String.raw`{"":0,"__proto__":{"constructor":1},"constructor":{"__proto__":2},"é":3,"é":4,"a":{"a":5},"b":{"a":6}}`
  const parsed = parseJsonBytes(Buffer.from(source))
  assert.deepStrictEqual(parsed, JSON.parse(source))
  assert.equal(Object.getPrototypeOf(parsed), Object.prototype)
  assert(Object.hasOwn(parsed, '__proto__'))
})

for (const [name, fixtureFor, field, validate] of [
  ['报告', reportFixture, 'export', validateReportDownload],
  ['历史', historyFixture, 'records', validateHistoryDownload],
]) {
  test(`离线重复键下载：${name}文件不得用后值覆盖隐藏未脱敏内容`, async (t) => {
    const fixture = fixtureFor()
    const source = `{"${field}":{"provider_raw_outputs":"synthetic-only-secret"},${JSON.stringify(fixture.payload).slice(1)}`
    assert.deepStrictEqual(JSON.parse(source), fixture.payload, '原始文件的额外内容会被普通 JSON.parse 覆盖')
    assert.doesNotThrow(() => validate(JSON.parse(source), fixture), '仅检查解析后对象无法发现原始文件泄漏')
    const { result, cdp } = await runDownload(t, (client, path) => {
      begin(client)
      complete(client, path, source)
      return true
    })
    await assert.rejects(result, /重复键/)
    assert.equal(cdp.handlers.size, 0, '重复键拒绝也须退订全部下载事件')
  })
}

for (const base64Encoded of [false, true]) {
  test(`离线重复键 API：${base64Encoded ? 'base64' : 'UTF-8'}响应不得覆盖前值`, async () => {
    const cdp = new FakeCdp()
    const source = '{"export":{"provider_raw_outputs":"synthetic-only-secret"},"export":{"deidentified":true}}'
    cdp.body = { body: base64Encoded ? Buffer.from(source).toString('base64') : source, base64Encoded }
    await assert.rejects(captureApiJson(cdp, { url: API_URL, trigger: () => {
      responseEvents(cdp)
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
    } }), /重复键/)
    assert.equal(cdp.calls.filter(({ method }) => method === 'Network.getResponseBody').length, 1)
    assert.equal(cdp.handlers.size, 0, '重复键拒绝也须退订全部 API 事件')
  })
}

function responseEvents(cdp, status = 200, url = API_URL) {
  cdp.emit('Network.responseReceived', { requestId: 'request-current', response: { url, status } })
}

test('离线 API 观察：等待 loadingFinished 后读取真实响应体并返回触发结果', async () => {
  const cdp = new FakeCdp()
  const observed = await captureApiJson(cdp, { url: API_URL, trigger: () => {
    assert(cdp.handlers.has('Network.responseReceived'))
    responseEvents(cdp)
    assert.equal(cdp.calls.length, 0)
    cdp.emit('Network.loadingFinished', { requestId: 'unrelated' })
    assert.equal(cdp.calls.length, 0)
    cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
    return '导航完成'
  } })
  assert.deepStrictEqual(observed, { json: { items: [], nextCursor: null }, triggerResult: '导航完成' })
  assert.deepStrictEqual(cdp.calls, [{ method: 'Network.getResponseBody', params: { requestId: 'request-current' } }])
  assert.equal(cdp.handlers.size, 0)
})

test('离线 API 观察：支持 base64 响应体', async () => {
  const cdp = new FakeCdp()
  cdp.body = { body: Buffer.from('{"中文":"真实体的离线替身"}').toString('base64'), base64Encoded: true }
  const { json } = await captureApiJson(cdp, { url: API_URL, trigger: () => {
    responseEvents(cdp)
    cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
  } })
  assert.equal(json.中文, '真实体的离线替身')
})

const base64Symbols = Buffer.from('{"text":">>>???"}').toString('base64')

for (const [name, body, expected] of [
  ['非法字符', 'e!30=', {}],
  ['空格', 'e 30=', {}],
  ['换行', 'e3\r\n0=', {}],
  ['缺少填充', 'e30', {}],
  ['多余填充', 'e30==', {}],
  ['填充后追加编码', 'e30=e30=', {}],
  ['一字节尾组非零填充位', 'eyJhIjowfR==', { a: 0 }],
  ['二字节尾组非零填充位', 'e31=', {}],
  ['URL 安全短横', base64Symbols.replace('+', '-'), { text: '>>>???' }],
  ['URL 安全下划线', base64Symbols.replace('/', '_'), { text: '>>>???' }],
]) {
  test(`离线 API base64 编码拒绝：${name}`, async () => {
    // 这些非规范原文均能被 Buffer 宽松解码为合法 JSON；不能只检查解码后的内容。
    assert.deepStrictEqual(parseJsonBytes(Buffer.from(body, 'base64')), expected)
    assert.notEqual(Buffer.from(body, 'base64').toString('base64'), body)
    const cdp = new FakeCdp()
    cdp.body = { body, base64Encoded: true }
    await assert.rejects(captureApiJson(cdp, { url: API_URL, trigger: () => {
      responseEvents(cdp)
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
    } }), (error) => {
      assert.equal(error.message, '真实 API 响应体不是规范 base64')
      return true
    })
    assert.deepStrictEqual(cdp.calls, [{ method: 'Network.getResponseBody', params: { requestId: 'request-current' } }])
    assert.equal(cdp.handlers.size, 0)
  })
}

for (const [name, source] of [
  ['无填充', '{"a":123}'],
  ['单填充', '{}'],
  ['双填充', '{"a":0}'],
  ['标准加号与斜线', '{"text":">>>???"}'],
]) {
  test(`离线 API base64 规范响应：${name}`, async () => {
    const cdp = new FakeCdp()
    cdp.body = { body: Buffer.from(source).toString('base64'), base64Encoded: true }
    const observed = await captureApiJson(cdp, { url: API_URL, trigger: () => {
      responseEvents(cdp)
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
      return '合成触发完成'
    } })
    assert.deepStrictEqual(observed, { json: JSON.parse(source), triggerResult: '合成触发完成' })
    assert.deepStrictEqual(cdp.calls, [{ method: 'Network.getResponseBody', params: { requestId: 'request-current' } }])
    assert.equal(cdp.handlers.size, 0)
  })
}

for (const [name, bytes] of [
  ['截断多字节字符', Buffer.from([0x7b, 0x22, 0x61, 0x22, 0x3a, 0x22, 0xf0, 0x9f, 0x98])],
  ['非法 UTF-8 字节', Buffer.from([0x7b, 0x22, 0x61, 0x22, 0x3a, 0x22, 0xff, 0x22, 0x7d])],
]) {
  test(`离线 API base64 严格 UTF-8：${name}`, async () => {
    const cdp = new FakeCdp()
    cdp.body = { body: bytes.toString('base64'), base64Encoded: true }
    await assert.rejects(captureApiJson(cdp, { url: API_URL, trigger: () => {
      responseEvents(cdp)
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
    } }), TypeError)
    assert.equal(cdp.calls.length, 1)
    assert.equal(cdp.handlers.size, 0)
  })
}

for (const [name, body] of [
  ['值中的孤立高代理项', '{"text":"synthetic-only-secret\ud800"}'],
  ['值中的孤立低代理项', '{"text":"synthetic-only-secret\udc00"}'],
  ['键中的孤立高代理项', '{"synthetic-only-secret\udbff":0}'],
  ['键中的孤立低代理项', '{"synthetic-only-secret\udfff":0}'],
  ['连续高代理项', '{"text":"synthetic-only-secret\ud800\ud801"}'],
  ['连续低代理项', '{"text":"synthetic-only-secret\udc00\udc01"}'],
  ['反序代理项', '{"text":"synthetic-only-secret\udc00\ud800"}'],
  ['合法代理对旁的孤立代理项', '{"text":"synthetic-only-secret😀\ud800😀"}'],
]) {
  test(`离线 API 文本无损编码拒绝：${name}`, async () => {
    const cdp = new FakeCdp()
    // 模拟 Cdp 对外层消息 JSON.parse；外层转义不会修复响应体字符串内的孤立代理项。
    cdp.body = JSON.parse(JSON.stringify({ body, base64Encoded: false }))
    assert.equal(cdp.body.body, body)
    const bytes = Buffer.from(body, 'utf8')
    const replaced = bytes.toString('utf8')
    assert.notEqual(replaced, body)
    assert(replaced.includes('�'))
    assert.notDeepStrictEqual(parseJsonBytes(bytes), JSON.parse(body), '旧转换路径会成功解析已被替换的键或值')
    await assert.rejects(captureApiJson(cdp, { url: API_URL, trigger: () => {
      responseEvents(cdp)
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
    } }), (error) => {
      assert.equal(error.message, '真实 API 响应体不能无损编码为 UTF-8')
      return true
    })
    assert.deepStrictEqual(cdp.calls, [{ method: 'Network.getResponseBody', params: { requestId: 'request-current' } }])
    assert.equal(cdp.handlers.size, 0)
    assert.equal(cdp.body.body, body, '拒绝不得修改原响应体')
  })
}

for (const [name, source] of [
  ['正常非 BMP 与边界代理对', '{"𐀀":"确认😀计划👩‍💻􏿿"}'],
  ['真实替换字符', '{"�":"允许�保留"}'],
  ['JSON 转义的孤立代理项', String.raw`{"\ud800":"\udfff","text":"\udbff|\udc00"}`],
  ['JSON 转义的正常代理对', '{"\\ud83d\\ude00":"\\ud800\\udc00|\\udbff\\udfff"}'],
  ['字面反斜杠转义序列', String.raw`{"text":"\\ud800|\\udc00"}`],
  ['普通多字节与不同 Unicode 拼写', '{"é":"中文","é":"确认计划"}'],
]) {
  test(`离线 API 文本无损编码正例：${name}`, async () => {
    const cdp = new FakeCdp()
    cdp.body = JSON.parse(JSON.stringify({ body: source, base64Encoded: false }))
    assert.equal(Buffer.from(source, 'utf8').toString('utf8'), source)
    const observed = await captureApiJson(cdp, { url: API_URL, trigger: () => {
      responseEvents(cdp)
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
      return '合成触发完成'
    } })
    assert.deepStrictEqual(observed, { json: JSON.parse(source), triggerResult: '合成触发完成' })
    assert.deepStrictEqual(cdp.calls, [{ method: 'Network.getResponseBody', params: { requestId: 'request-current' } }])
    assert.equal(cdp.handlers.size, 0)
    assert.equal(cdp.body.body, source)
  })
}

test('离线 API 生命周期：响应体先完成，仍须等待触发动作并保留观察', async () => {
  const cdp = new FakeCdp()
  const observed = await captureApiJson(cdp, { url: API_URL, trigger: async () => {
    responseEvents(cdp)
    cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
    await new Promise(setImmediate)
    cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
    await new Promise(setImmediate)
    assert.equal(cdp.calls.length, 1, '等待触发动作期间不能重复读取响应体')
    assert(cdp.handlers.has('Disconnected'), '触发动作未完成时不能提前退订')
    assert(cdp.handlers.has('Network.responseReceived'), '仍须观察歧义响应')
    return '下载完成'
  } })
  assert.deepStrictEqual(observed, { json: { items: [], nextCursor: null }, triggerResult: '下载完成' })
  assert.equal(cdp.handlers.size, 0)
})

for (const [name, action, expected] of [
  ['响应体完成后断连', (cdp) => cdp.emit('Disconnected'), /断连/],
  ['响应体完成后又收到匹配响应', (cdp) => responseEvents(cdp), /多个/],
  ['响应体完成后触发动作失败', () => { throw new Error('下载后续失败') }, /下载后续失败/],
]) {
  test(`离线 API 生命周期失败关闭：${name}`, async () => {
    const cdp = new FakeCdp()
    await assert.rejects(captureApiJson(cdp, { url: API_URL, trigger: async () => {
      responseEvents(cdp)
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
      await new Promise(setImmediate)
      action(cdp)
      return '触发结束'
    } }), expected)
    assert.equal(cdp.handlers.size, 0)
  })
}

function deferred() {
  let resolve, reject
  const promise = new Promise((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, resolve, reject }
}

test('离线 API 生命周期：响应体成功不能取消卡住触发动作的总超时', async () => {
  const cdp = new FakeCdp()
  const trigger = deferred()
  // 外部限时只防回归测试自身挂死，不能替代被测入口的超时。
  const watchdog = setTimeout(() => trigger.resolve('外部解除卡住'), 200)
  try {
    await assert.rejects(captureApiJson(cdp, { url: API_URL, timeout: 30, trigger: () => {
      responseEvents(cdp)
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
      return trigger.promise
    } }), /超时/)
    assert.equal(cdp.handlers.size, 0)
  } finally {
    clearTimeout(watchdog)
    trigger.resolve('测试清理')
  }
})

for (const late of ['resolve', 'reject']) {
  test(`离线 API 生命周期：超时后触发动作迟到 ${late} 不恢复订阅或产生未处理拒绝`, async () => {
    const cdp = new FakeCdp()
    const trigger = deferred()
    try {
      await assert.rejects(captureApiJson(cdp, { url: API_URL, timeout: 20, trigger: () => trigger.promise }), /超时/)
      assert.equal(cdp.handlers.size, 0)
      trigger[late](late === 'reject' ? new Error('迟到触发失败') : '迟到完成')
      await new Promise(setImmediate)
      responseEvents(cdp)
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
      assert.equal(cdp.calls.length, 0, '结束后不能再读取响应体')
      assert.equal(cdp.handlers.size, 0)
    } finally {
      trigger.resolve('测试清理')
    }
  })
}

test('离线 API 生命周期：触发动作先完成仍须等待响应体', async () => {
  const cdp = new FakeCdp()
  const body = deferred()
  cdp.send = async (method, params) => {
    cdp.calls.push({ method, params })
    return body.promise
  }
  const result = captureApiJson(cdp, { url: API_URL, trigger: () => {
    responseEvents(cdp)
    cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
    return '导航完成'
  } })
  let settled = false
  result.then(() => { settled = true }, () => { settled = true })
  await new Promise(setImmediate)
  assert.equal(settled, false)
  assert(cdp.handlers.has('Disconnected'))
  body.resolve(cdp.body)
  assert.deepStrictEqual(await result, { json: { items: [], nextCursor: null }, triggerResult: '导航完成' })
  assert.equal(cdp.handlers.size, 0)
})

test('离线 API 生命周期：响应体读取超时后迟到的失败仍被接住', async () => {
  const cdp = new FakeCdp()
  const body = deferred()
  cdp.send = () => body.promise
  try {
    await assert.rejects(captureApiJson(cdp, { url: API_URL, timeout: 20, trigger: () => {
      responseEvents(cdp)
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
    } }), /超时/)
    assert.equal(cdp.handlers.size, 0)
    body.reject(new Error('迟到响应体失败'))
    await new Promise(setImmediate)
    assert.equal(cdp.handlers.size, 0)
  } finally {
    body.resolve(cdp.body)
  }
})

for (const late of ['resolve', 'reject']) {
  test(`离线 API 响应体等待：断连后响应体迟到 ${late} 不改写终态或恢复读取`, async (t) => {
    const cdp = new FakeCdp()
    const body = deferred()
    const subscribe = cdp.on.bind(cdp)
    const methods = ['Network.responseReceived', 'Network.loadingFinished', 'Network.loadingFailed', 'Disconnected']
    const unsubscribed = []
    const timers = new Set()
    const created = []
    const cleared = []
    const outcomes = []
    let triggers = 0
    let bodyReads = 0
    t.after(() => { body.resolve(cdp.body); cdp.handlers.clear() })
    t.mock.method(globalThis, 'setTimeout', (callback, delay) => {
      const timer = { callback, delay }
      timers.add(timer)
      created.push(timer)
      return timer
    })
    t.mock.method(globalThis, 'clearTimeout', (timer) => {
      timers.delete(timer)
      cleared.push(timer)
    })
    cdp.on = (method, handler) => {
      const unsubscribe = subscribe(method, handler)
      return () => {
        unsubscribed.push(method)
        unsubscribe()
      }
    }
    cdp.send = (method, params) => {
      cdp.calls.push({ method, params })
      return body.promise
    }
    const result = captureApiJson(cdp, { url: API_URL, timeout: 1379, trigger: () => {
      triggers += 1
      responseEvents(cdp)
      cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
      return '导航完成'
    } })
    const observed = result.then(
      (value) => outcomes.push({ value }),
      (error) => outcomes.push({ error }),
    )
    await new Promise(setImmediate)
    const calls = [{ method: 'Network.getResponseBody', params: { requestId: 'request-current' } }]
    assert.equal(triggers, 1)
    assert.deepStrictEqual(cdp.calls, calls, '必须在响应体命令已调用且未决时断连')
    assert.deepStrictEqual(outcomes, [], '触发完成不能替代未决响应体')
    assert.deepStrictEqual([...cdp.handlers.keys()], methods)
    assert.deepStrictEqual(unsubscribed, [])
    assert.equal(created.length, 1)
    assert.equal(created[0].delay, 1379)
    assert.equal(timers.size, 1)
    assert.deepStrictEqual(cleared, [])

    cdp.emit('Disconnected')
    await new Promise(setImmediate)
    assert.equal(outcomes.length, 1, '断连必须独立结束等待，不能等待响应体返回')
    const failure = outcomes[0].error
    assert(failure instanceof Error)
    assert.match(failure.message, /读取真实 API 时 CDP 已断连/)
    await observed
    assert.equal(cdp.handlers.size, 0)
    assert.equal(timers.size, 0)
    assert.deepStrictEqual(cleared, created)
    assert.deepStrictEqual(unsubscribed, methods, '四个订阅须恰好清理一次')

    body[late](late === 'reject' ? new Error('断连后迟到响应体失败') : {
      base64Encoded: false,
      get body() { bodyReads += 1; return cdp.body.body },
    })
    // 让响应体 Promise 链及严格未处理拒绝检查完成，之后再回放迟到事件。
    await new Promise(setImmediate)
    created[0].callback()
    responseEvents(cdp)
    cdp.emit('Network.loadingFinished', { requestId: 'request-current' })
    cdp.emit('Network.loadingFailed', { requestId: 'request-current' })
    cdp.emit('Disconnected')
    await new Promise(setImmediate)
    assert.deepStrictEqual(outcomes, [{ error: failure }], '迟到结果和事件不得覆盖首个断连终态')
    assert.equal(outcomes[0].error, failure)
    assert.equal(bodyReads, 0, '断连后迟到成功也不得读取或解析响应体')
    assert.equal(triggers, 1, '不得重试触发动作')
    assert.deepStrictEqual(cdp.calls, calls, '不得重复请求响应体')
    assert.equal(cdp.handlers.size, 0)
    assert.equal(timers.size, 0)
    assert.deepStrictEqual(cleared, created, '迟到回调不得重复清理计时器')
    assert.deepStrictEqual(unsubscribed, methods, '迟到回调不得重复退订')
  })
}

test('离线 API 生命周期：部分订阅失败须清理已有订阅且不得触发 UI', async () => {
  for (const failureAt of [2, 3, 4]) {
    const cdp = new FakeCdp()
    const subscribe = cdp.on.bind(cdp)
    let subscriptions = 0
    cdp.on = (method, handler) => {
      subscriptions += 1
      if (subscriptions === failureAt) throw new Error('事件订阅失败')
      return subscribe(method, handler)
    }
    await assert.rejects(captureApiJson(cdp, { url: API_URL, trigger: () => assert.fail('不得触发 UI') }), /事件订阅失败/)
    assert.equal(cdp.handlers.size, 0)
    assert.equal(cdp.calls.length, 0)
  }
})

for (const [name, action, expected] of [
  ['HTTP 500', (cdp) => responseEvents(cdp, 500), /不是 200/],
  ['断连', (cdp) => cdp.emit('Disconnected'), /断连/],
  ['超时', () => {}, /超时/],
  ['错误 URL 不能当作当前响应', (cdp) => { responseEvents(cdp, 200, `${API_URL}?cursor=other`); cdp.emit('Network.loadingFinished', { requestId: 'request-current' }) }, /超时/],
  ['网络失败', (cdp) => { responseEvents(cdp); cdp.emit('Network.loadingFailed', { requestId: 'request-current' }) }, /读取失败/],
  ['两个匹配响应', (cdp) => { responseEvents(cdp); responseEvents(cdp) }, /多个/],
  ['响应 JSON 非法', (cdp) => { cdp.body.body = 'not-json'; responseEvents(cdp); cdp.emit('Network.loadingFinished', { requestId: 'request-current' }) }, /JSON|Unexpected/],
  ['响应体 CDP 读取失败', (cdp) => { cdp.error = 'body 不可用'; responseEvents(cdp); cdp.emit('Network.loadingFinished', { requestId: 'request-current' }) }, /body 不可用/],
  ['触发动作失败', () => { throw new Error('导航失败') }, /导航失败/],
]) {
  test(`离线 API 观察失败关闭：${name}`, async () => {
    const cdp = new FakeCdp()
    await assert.rejects(captureApiJson(cdp, { url: API_URL, timeout: 50, trigger: () => action(cdp) }), expected)
    assert.equal(cdp.handlers.size, 0)
  })
}

test('离线报告：核对六轮、脱敏、null 分数和非 BMP 原文证据', () => {
  const fixture = reportFixture()
  assert.deepStrictEqual(validateReportDownload(fixture.payload, fixture), { reportId: 'report-current', evidenceCount: 1 })
})

for (const [kind, makeFixture, validate] of [
  ['报告', reportFixture, validateReportDownload],
  ['历史', historyFixture, validateHistoryDownload],
]) {
  const timeFixture = (value, window = WINDOW) => {
    const fixture = makeFixture()
    if (kind === '报告') {
      fixture.payload.export.exportedAt = value
      fixture.exportResponse = structuredClone(fixture.payload)
    } else fixture.payload.exportedAt = value
    return Object.assign(fixture, window)
  }
  const rejectTime = (value, window = WINDOW, expected = /不是 ISO 时间|无效/) => {
    const fixture = timeFixture(value, window)
    assert.throws(() => validate(fixture.payload, fixture), expected, String(value))
  }
  const acceptTime = (value, window = WINDOW) => {
    const fixture = timeFixture(value, window)
    assert.doesNotThrow(() => validate(fixture.payload, fixture), value)
  }

  test(`离线${kind}时间：拒绝非法日历，不接受自动归一化`, () => {
    const window = { startedAt: Date.UTC(1800, 0, 1), finishedAt: Date.UTC(2401, 0, 1) }
    for (const date of ['1900-02-29', '2100-02-29', '2026-02-29', '2026-02-30', '2026-02-31', '2024-02-30', '2026-04-31', '2026-06-31', '2026-09-31', '2026-11-31', '2026-00-01', '2026-13-01', '2026-01-00', '2026-01-32']) {
      rejectTime(`${date}T10:00:00Z`, window)
    }
  })

  test(`离线${kind}时间：拒绝越界时分秒与闰秒`, () => {
    const window = { startedAt: Date.UTC(2026, 10, 25), finishedAt: Date.UTC(2026, 10, 28) }
    for (const time of ['24:00:00', '24:00:00.000', '24:00:00.000001', '25:00:00', '23:60:00', '23:59:60']) {
      rejectTime(`2026-11-26T${time}Z`, window)
    }
  })

  test(`离线${kind}时间：拒绝非法时区偏移`, () => {
    const window = { startedAt: Date.UTC(2026, 10, 24), finishedAt: Date.UTC(2026, 10, 29) }
    for (const zone of ['+24:00', '-24:00', '+00:60', '-00:60', '+23:60', '-23:60']) {
      rejectTime(`2026-11-26T10:00:00${zone}`, window)
    }
  })

  test(`离线${kind}时间：保留严格类型和带秒大写 ISO 语法`, () => {
    for (const value of [null, false, 0, {}, [], ['2026-11-26T10:00:00Z'], '', '2026-11-26', '2026-11-26 10:00:00Z', '2026-11-26t10:00:00z', '2026-11-26T10:00Z', '2026-11-26T10:00:00', '2026-11-26T10:00:00.Z', '2026-11-26T10:00:00,400Z', '2026-11-26T10:00:00+0800', '2026-11-26T10:00:00Z\n', ' 2026-11-26T10:00:00Z']) {
      rejectTime(value)
    }
  })

  test(`离线${kind}时间：合法闰年与四位年份仍通过`, () => {
    const window = { startedAt: -62167219200000, finishedAt: 253402300799999 }
    for (const date of ['0000-02-29', '0001-01-01', '1900-02-28', '2000-02-29', '2024-02-29', '2100-02-28', '2400-02-29', '9999-12-31']) {
      acceptTime(`${date}T10:00:00Z`, window)
    }
  })

  test(`离线${kind}时间：等价时区和任意小数精度不改变瞬间`, () => {
    for (const value of ['2026-11-26T10:00:00+00:00', '2026-11-26T10:00:00-00:00', '2026-11-26T15:45:00+05:45', '2026-11-26T06:30:00-03:30', '2026-11-27T09:59:00+23:59', '2026-11-25T10:01:00-23:59', '2026-11-26T10:00:00.1Z', '2026-11-26T10:00:00.123456Z', '2026-11-26T10:00:00.123456789123456789Z']) {
      acceptTime(value)
    }
    const window = { startedAt: Date.UTC(2026, 0, 1), finishedAt: Date.UTC(2026, 0, 1) }
    acceptTime('2025-12-31T20:30:00-03:30', window)
    acceptTime('2026-01-01T05:45:00+05:45', window)
  })

  test(`离线${kind}时间：闭区间保留亚毫秒精度，不放过上界外尾数`, () => {
    for (const value of ['2026-11-26T09:59:59.400Z', '2026-11-26T09:59:59.400000000000000000Z', '2026-11-26T09:59:59.400000000000000001Z', '2026-11-26T10:00:02.599999999999999999Z', '2026-11-26T10:00:02.600Z', '2026-11-26T10:00:02.600000000000000000Z', '2026-11-26T15:45:02.600+05:45']) {
      acceptTime(value)
    }
    for (const value of ['2026-11-26T09:59:59.399999999999999999Z', '2026-11-26T10:00:02.600001Z', '2026-11-26T10:00:02.600000000000000001Z', '2026-11-26T15:45:02.600000000000000001+05:45']) {
      rejectTime(value, WINDOW, /不属于本次下载/)
    }
    const window = { startedAt: 0, finishedAt: 0 }
    acceptTime('1969-12-31T23:59:59.000000000Z', window)
    acceptTime('1970-01-01T00:00:01.000000000Z', window)
    rejectTime('1969-12-31T23:59:58.999999999Z', window, /不属于本次下载/)
    rejectTime('1970-01-01T00:00:01.000000001Z', window, /不属于本次下载/)
  })

  test(`离线${kind}时间：窗口必须为有序安全整数毫秒`, () => {
    for (const window of [
      { startedAt: undefined, finishedAt: NOW }, { startedAt: NOW, finishedAt: undefined },
      { startedAt: NaN, finishedAt: NOW }, { startedAt: NOW, finishedAt: NaN },
      { startedAt: -Infinity, finishedAt: NOW }, { startedAt: NOW, finishedAt: Infinity },
      { startedAt: NOW + 1, finishedAt: NOW }, { startedAt: String(NOW), finishedAt: NOW },
      { startedAt: NOW, finishedAt: String(NOW) }, { startedAt: NOW + 0.5, finishedAt: NOW + 1 },
      { startedAt: NOW, finishedAt: NOW + 0.5 },
      { startedAt: -Number.MAX_SAFE_INTEGER - 1, finishedAt: NOW },
      { startedAt: NOW, finishedAt: Number.MAX_SAFE_INTEGER + 1 },
    ]) {
      rejectTime('2026-11-26T10:00:00Z', window, /缺少本次下载时间窗口/)
    }
  })
}

const reportFailures = [
  ['其他会话', (f) => { f.payload.sessionId = 'other' }],
  ['其他报告', (f) => { f.payload.reportId = 'other' }],
  ['会话报告身份错误', (f) => { f.session.report.reportId = 'other' }],
  ['其他发布版本', (f) => { f.session.releaseId = 'other' }],
  ['其他任务', (f) => { f.session.scenarioStableKey = 'other' }],
  ['未脱敏 snapshotId', (f) => { f.payload.snapshotId = 'secret' }],
  ['未脱敏 releaseId', (f) => { f.payload.releaseId = 'secret' }],
  ['未知顶层字段', (f) => { f.payload.unexpected = true }],
  ['嵌套内部原始输出，即使 API 也包含', (f) => { f.payload.generatedBy.providerRawOutputs = 'secret'; f.report.generatedBy.providerRawOutputs = 'secret'; f.exportResponse = structuredClone(f.payload) }],
  ['伪造脱敏声明', (f) => { f.payload.export.deidentified = false; f.exportResponse = structuredClone(f.payload) }],
  ['缺少脱敏排除字段', (f) => { f.payload.export.excludes.pop(); f.exportResponse = structuredClone(f.payload) }],
  ['脱敏元数据额外字段', (f) => { f.payload.export.secret = true; f.exportResponse = structuredClone(f.payload) }],
  ['导出用途声明错误', (f) => { f.payload.export.notice = '可用于录用'; f.exportResponse = structuredClone(f.payload) }],
  ['旧导出时间', (f) => { f.payload.export.exportedAt = '2026-11-25T10:00:00Z'; f.exportResponse = structuredClone(f.payload) }],
  ['非法导出时间', (f) => { f.payload.export.exportedAt = 'not-a-date'; f.exportResponse = structuredClone(f.payload) }],
  ['综合分 null 被改成 0', (f) => { f.payload.overallScore = 0 }],
  ['维度分数错误', (f) => { f.payload.dimensions[0].score = 100 }],
  ['指标等级错误', (f) => { f.payload.criteria[0].level = 5 }],
  ['覆盖字段错误', (f) => { f.payload.coverage.observedCriteria = 3 }],
  ['下载与导出 API 不同', (f) => { f.exportResponse.quality = 'complete' }],
  ['五轮不能冒称六轮', (f) => { f.session.progress.completedTurns = 5 }],
  ['报告覆盖不是六轮', (f) => { f.report.coverage.completedTurns = 5 }],
  ['只取部分作答', (f) => { f.turns.pop() }],
  ['重复轮次', (f) => { f.turns[1] = structuredClone(f.turns[0]) }],
  ['轮次属于其他会话', (f) => { f.turns[0].sessionId = 'other' }],
  ['轮次不在会话摘要', (f) => { f.turns[0].turnId = 'other' }],
  ['原文未经确认', (f) => { f.turns[0].utterances[0].confirmed = false }],
  ['角色原文不是学生作答', (f) => { f.turns[0].utterances[0].role = 'role' }],
  ['原文与会话摘要不同', (f) => { f.turns[0].utterances[0].text = '其他原文' }],
  ['摘要与原文一致但并非本次 UI 输入', (f) => { f.turns[0].utterances[0].text = '其他原文'; f.session.recentTurns[0].studentAnswer.text = '其他原文' }],
  ['句段与摘要不同', (f) => { f.turns[0].utterances[0].segments[0].text = '其他句段' }],
  ['证据身份错误，即使两个 API 一致', (f) => { f.payload.criteria[0].evidence[0].utteranceId = 'other'; f.report.criteria = structuredClone(f.payload.criteria); f.exportResponse = structuredClone(f.payload) }],
  ['证据句段错误，即使两个 API 一致', (f) => { f.payload.criteria[0].evidence[0].segmentId = 'other'; f.report.criteria = structuredClone(f.payload.criteria); f.exportResponse = structuredClone(f.payload) }],
  ['证据错引，即使两个 API 一致', (f) => { f.payload.criteria[0].evidence[0].quote = '伪造'; f.report.criteria = structuredClone(f.payload.criteria); f.exportResponse = structuredClone(f.payload) }],
  ['证据码点越界', (f) => { f.payload.criteria[0].evidence[0].endCp = 999; f.report.criteria = structuredClone(f.payload.criteria); f.exportResponse = structuredClone(f.payload) }],
  ['误用 UTF-16 区间', (f) => { f.payload.criteria[0].evidence[0].endCp = 6; f.report.criteria = structuredClone(f.payload.criteria); f.exportResponse = structuredClone(f.payload) }],
  ['证据负数区间', (f) => { f.payload.criteria[0].evidence[0].startCp = -1; f.report.criteria = structuredClone(f.payload.criteria); f.exportResponse = structuredClone(f.payload) }],
  ['证据非整数区间', (f) => { f.payload.criteria[0].evidence[0].startCp = 0.5; f.report.criteria = structuredClone(f.payload.criteria); f.exportResponse = structuredClone(f.payload) }],
  ['无证据报告不能通过', (f) => { f.payload.criteria[0].evidence = []; f.report.criteria = structuredClone(f.payload.criteria); f.exportResponse = structuredClone(f.payload) }],
]
for (const [name, change] of reportFailures) {
  test(`离线报告拒绝：${name}`, () => {
    const fixture = reportFixture()
    change(fixture)
    assert.throws(() => validateReportDownload(fixture.payload, fixture))
  })
}

test('离线历史：保留已加载记录的顺序、0 和 null', () => {
  const fixture = historyFixture()
  assert.deepStrictEqual(validateHistoryDownload(fixture.payload, fixture), { recordCount: 2, hasMore: true })
})

test('离线历史：没有下一页时 hasMore 为 false', () => {
  const fixture = historyFixture()
  fixture.page.nextCursor = null
  fixture.payload.hasMore = false
  validateHistoryDownload(fixture.payload, fixture)
})

for (const [name, change] of [
  ['缺少记录', (f) => { f.payload.records.pop() }],
  ['多余记录', (f) => { f.payload.records.push(structuredClone(f.payload.records[0])) }],
  ['顺序错误', (f) => { f.payload.records.reverse() }],
  ['名称错误', (f) => { f.payload.records[0].scenario = '其他' }],
  ['时间错误', (f) => { f.payload.records[0].startedAt = '2026-11-25T00:00:00Z' }],
  ['状态错误', (f) => { f.payload.records[0].state = 'ABANDONED' }],
  ['质量错误', (f) => { f.payload.records[0].quality = 'partial' }],
  ['0 分变成 null', (f) => { f.payload.records[0].overallScore = null }],
  ['null 分变成 0', (f) => { f.payload.records[1].overallScore = 0 }],
  ['记录额外身份字段', (f) => { f.payload.records[0].sessionId = 'secret' }],
  ['顶层额外字段', (f) => { f.payload.secret = true }],
  ['错误分页标记', (f) => { f.payload.hasMore = false }],
  ['冒称全部历史', (f) => { f.payload.scope = 'all_records' }],
  ['本次会话未加载', (f) => { f.page.items[0].sessionId = 'other' }],
  ['本次会话无就绪报告', (f) => { f.page.items[0].hasReport = false }],
  ['重复加载会话', (f) => { f.page.items[1].sessionId = 'session-current' }],
  ['空历史', (f) => { f.page.items = [] }],
  ['旧导出文件', (f) => { f.payload.exportedAt = '2026-11-25T10:00:01Z' }],
  ['非法导出时间', (f) => { f.payload.exportedAt = 'invalid' }],
]) {
  test(`离线历史拒绝：${name}`, () => {
    const fixture = historyFixture()
    change(fixture)
    assert.throws(() => validateHistoryDownload(fixture.payload, fixture))
  })
}

test('离线：点击返回后异步到达的完成事件仍须等待', async (t) => {
  const { result, cdp } = await runDownload(t, (client, directory) => {
    setImmediate(() => { begin(client); complete(client, directory) })
    return true
  }, { timeout: 1000 })
  assert.equal((await result).completed, true)
  assert.equal(cdp.handlers.size, 0)
})

test('离线报告：句段原文范围与实际内容不符必须拒绝', () => {
  const fixture = reportFixture()
  fixture.turns[0].utterances[0].segments[0].endCp -= 1
  assert.throws(() => validateReportDownload(fixture.payload, fixture), /原文区间不符/)
})

test('离线报告：DTO 未提供句段范围时仍按句段内码点校验', () => {
  const fixture = reportFixture()
  for (const turn of fixture.turns) {
    delete turn.utterances[0].segments[0].startCp
    delete turn.utterances[0].segments[0].endCp
  }
  validateReportDownload(fixture.payload, fixture)
})

test('离线报告：即使真实数据基准一致，重复短引也不能唯一定位', () => {
  const fixture = reportFixture()
  const text = '第1轮：确认😀计划😀计划。'
  fixture.expectedAnswers[0] = text
  fixture.turns[0].utterances[0].text = text
  fixture.session.recentTurns[0].studentAnswer.text = text
  fixture.turns[0].utterances[0].segments[0].text = '确认😀计划😀计划。'
  fixture.turns[0].utterances[0].segments[0].endCp = Array.from(text).length
  fixture.session.recentTurns[0].studentAnswer.segments[0].text = '确认😀计划😀计划。'
  assert.throws(() => validateReportDownload(fixture.payload, fixture), /不唯一/)
})

test('离线接线静态防回退：保留真实六轮 UI，不注入壳或伪 invoke', () => {
  const source = readFileSync(join(COPY_ROOT, 'qa', 'browser_e2e.mjs'), 'utf8')
  assert.doesNotMatch(source, /window\.__TAURI\w*\s*=|Fetch\.fulfillRequest|Fetch\.enable|save_json_file/)
  for (const text of ['round <= 6', "'提交本轮'", "'提交封存并评分'", "'定位证据'", "'下载脱敏报告'", "'下载已加载记录'", 'Page.addScriptToEvaluateOnNewDocument', "mode: 'live'", 'captureApiJson', 'validateReportDownload', 'validateHistoryDownload']) {
    assert(source.includes(text), `缺少真实接线: ${text}`)
  }
})
