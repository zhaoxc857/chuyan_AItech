/** 浏览器下载验收工具；离线替身测试不构成 live 验收。 */
import assert from 'node:assert/strict'
import { existsSync, lstatSync, readFileSync, readdirSync, realpathSync } from 'node:fs'
import { dirname, isAbsolute, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const COPY_ROOT = realpathSync(fileURLToPath(new URL('../', import.meta.url)))

function inside(root, target) {
  const path = relative(root, target)
  return path !== '' && !isAbsolute(path) && path !== '..' && !path.startsWith(`..${process.platform === 'win32' ? '\\' : '/'}`)
}

/** 在创建目录前同时核对词法路径和已存在祖先，拒绝符号链接逃逸。 */
export function resolveCopyPath(path) {
  const target = resolve(COPY_ROOT, path)
  assert(inside(COPY_ROOT, target), '路径必须位于当前源码副本内')
  let ancestor = target
  while (true) {
    try {
      lstatSync(ancestor)
      break
    } catch (error) {
      if (error.code !== 'ENOENT') throw error
      ancestor = dirname(ancestor)
    }
  }
  // lstat 能看见悬空链接；realpath 随后失败，而不是把它当成可安全创建的目录。
  const actual = realpathSync(ancestor)
  assert(actual === COPY_ROOT || inside(COPY_ROOT, actual), '路径祖先越出当前源码副本')
  return target
}

export function parseJsonBytes(bytes) {
  const text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes)
  const value = JSON.parse(text)
  assert(value !== null && typeof value === 'object' && !Array.isArray(value), 'JSON 顶层必须为对象')
  // JSON.parse 已校验语法；再扫描原文，避免重复键覆盖内容后绕过脱敏/一致性检查。
  // 字符串整体跳过，数组使用独立栈帧；仅在各对象自己的键位置比较解码后的名称。
  const stack = []
  for (const [token] of text.matchAll(/"(?:\\.|[^"\\])*"|[{}\[\],]/g)) {
    if (token === '{') stack.push({ keys: new Set(), expectingKey: true })
    else if (token === '[') stack.push(null)
    else if (token === '}' || token === ']') stack.pop()
    else {
      const object = stack.at(-1)
      if (!object) continue
      if (token === ',') object.expectingKey = true
      else if (object.expectingKey) {
        const key = JSON.parse(token)
        assert(!object.keys.has(key), 'JSON 对象包含重复键')
        object.keys.add(key)
        object.expectingKey = false
      }
    }
  }
  return value
}

/** Browser 域客户端必须提供可退订的 on()，并在断连时发出 Disconnected。 */
export async function downloadJson(cdp, { directory, filename, click, timeout = 30000 }) {
  const path = resolveCopyPath(directory)
  assert(lstatSync(path).isDirectory() && !lstatSync(path).isSymbolicLink(), '下载目标必须为真实目录')
  assert.equal(readdirSync(path).length, 0, '下载目录必须为空，不能复用旧文件')
  assert(Number.isFinite(timeout) && timeout > 0, '下载超时必须为正数')
  return new Promise((resolveDownload, reject) => {
    let settled = false
    let guid
    let completed = false
    let clicked = false
    const subscriptions = []
    const finish = (error, value) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      for (const unsubscribe of subscriptions) unsubscribe()
      if (error) reject(error)
      else resolveDownload(value)
    }
    const fail = (error) => finish(error instanceof Error ? error : new Error(String(error)))
    const maybeFinish = () => {
      if (!completed || !clicked || settled) return
      try {
        // allowAndName 将完整文件保存为 GUID；不信任事件中任意 filePath 或建议文件名。
        const file = join(path, guid)
        assert(existsSync(file), '下载完成事件后缺少实际文件')
        const stat = lstatSync(file)
        assert(stat.isFile() && !stat.isSymbolicLink(), '下载产物必须为实际普通文件')
        assert(inside(realpathSync(path), realpathSync(file)), '下载文件越出目标目录')
        assert(stat.size > 0 && stat.size <= 16 * 1024 * 1024, '下载文件为空或超过 16 MiB')
        const payload = parseJsonBytes(readFileSync(file))
        finish(null, { payload, file, guid, filename, completed: true })
      } catch (error) {
        fail(error)
      }
    }
    const timer = setTimeout(() => fail(new Error('等待真实下载完成超时')), timeout)
    try {
      subscriptions.push(cdp.on('Browser.downloadWillBegin', (event) => {
        if (event.suggestedFilename !== filename || settled) return
        if (guid) return fail(new Error('同一按钮触发多个匹配下载'))
        if (!/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(event.guid ?? '')) {
          return fail(new Error('下载 GUID 非法'))
        }
        guid = event.guid
      }))
      subscriptions.push(cdp.on('Browser.downloadProgress', (event) => {
        if (!guid || event.guid !== guid || settled) return
        if (event.state === 'canceled') return fail(new Error('浏览器下载已取消'))
        if (event.state === 'completed') {
          completed = true
          maybeFinish()
        }
      }))
      subscriptions.push(cdp.on('Disconnected', () => fail(new Error('下载期间 CDP 已断连'))))
      Promise.resolve().then(async () => {
        await cdp.send('Browser.setDownloadBehavior', {
          behavior: 'allowAndName', downloadPath: path, eventsEnabled: true,
        })
        if (settled) return
        assert.equal(await click(), true, '未点击到真实下载按钮')
        clicked = true
        maybeFinish()
      }).catch(fail)
    } catch (error) {
      fail(error)
    }
  })
}

/** 只观察页面真实网络响应；总超时与订阅持续至响应体、触发动作均完成。 */
export async function captureApiJson(cdp, { url, trigger, timeout = 30000 }) {
  return new Promise((resolveCapture, reject) => {
    let settled = false
    let requestId
    let bodyRequested = false
    let responseReady = false
    let triggerCompleted = false
    let json, triggerResult
    const subscriptions = []
    const finish = (ok, value) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      for (const unsubscribe of subscriptions) unsubscribe()
      if (ok) resolveCapture(value)
      else reject(value)
    }
    const fail = (error) => finish(false, error)
    const maybeFinish = () => {
      if (responseReady && triggerCompleted) finish(true, { json, triggerResult })
    }
    const timer = setTimeout(() => fail(new Error('等待真实 API 响应或触发动作完成超时')), timeout)
    try {
      subscriptions.push(cdp.on('Network.responseReceived', (event) => {
        if (event.response?.url !== url || settled) return
        if (requestId) return fail(new Error('观察到多个匹配 API 响应，无法确定页面数据'))
        if (event.response.status !== 200) return fail(new Error(`真实 API 状态不是 200: ${event.response.status}`))
        requestId = event.requestId
      }))
      subscriptions.push(cdp.on('Network.loadingFinished', (event) => {
        if (!requestId || event.requestId !== requestId || bodyRequested || settled) return
        bodyRequested = true
        Promise.resolve().then(() => {
          if (!settled) return cdp.send('Network.getResponseBody', { requestId })
        }).then((body) => {
          if (settled) return
          const bytes = body.base64Encoded ? Buffer.from(body.body, 'base64') : Buffer.from(body.body, 'utf8')
          // Buffer 会宽松忽略非法字符/填充；观察器要求规范原文，且错误中不回显响应体。
          // 非 base64 编码也须保留原文，不能静默替换孤立代理项。
          if (body.base64Encoded) assert(bytes.toString('base64') === body.body, '真实 API 响应体不是规范 base64')
          else assert(bytes.toString('utf8') === body.body, '真实 API 响应体不能无损编码为 UTF-8')
          json = parseJsonBytes(bytes)
          responseReady = true
          maybeFinish()
        }).catch(fail)
      }))
      subscriptions.push(cdp.on('Network.loadingFailed', (event) => {
        if (requestId && event.requestId === requestId) fail(new Error('真实 API 响应读取失败'))
      }))
      subscriptions.push(cdp.on('Disconnected', () => fail(new Error('读取真实 API 时 CDP 已断连'))))
      Promise.resolve().then(() => {
        if (!settled) return trigger()
      }).then((value) => {
        if (settled) return
        triggerResult = value
        triggerCompleted = true
        maybeFinish()
      }).catch(fail)
    } catch (error) {
      fail(error)
    }
  })
}

function timestamp(value, label, { startedAt, finishedAt }) {
  const match = typeof value === 'string' && /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|[+-](\d{2}):(\d{2}))$/.exec(value)
  assert(match && match[0] === value, `${label} 不是 ISO 时间`)
  const [year, month, day, hour, minute, second] = match.slice(1, 7).map(Number)
  const fraction = match[7] ?? ''
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0)
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
  // Date.parse 会归一化部分非法日历和 24:00，必须先核对原始本地分量。
  assert(month >= 1 && month <= 12 && day >= 1 && day <= days[month - 1]
    && hour <= 23 && minute <= 59 && second <= 59
    && Number(match[9] ?? 0) <= 23 && Number(match[10] ?? 0) <= 59, `${label} 无效`)
  const time = Date.parse(`${value.slice(0, 19)}.${fraction.slice(0, 3).padEnd(3, '0')}${match[8]}`)
  assert(Number.isFinite(time), `${label} 无效`)
  assert(Number.isSafeInteger(startedAt) && Number.isSafeInteger(finishedAt) && finishedAt >= startedAt, '缺少本次下载时间窗口')
  // 窗口是整数毫秒；上界恰好命中时，不能丢弃亚毫秒的非零尾数。
  const upperDelta = time - finishedAt
  assert(time - startedAt >= -1000
    && (upperDelta < 1000 || (upperDelta === 1000 && !/[1-9]/.test(fraction.slice(3)))), `${label} 不属于本次下载`)
}

const EXPORT_NOTICE = '本导出为个人脱敏副本，仅用于培训用途自查。'
const EXPORT_EXCLUDES = ['internal_job_ids', 'provider_raw_outputs', 'assessment_samples', 'other_party_authorized_data']

export function validateReportDownload(payload, { report, exportResponse, session, turns, expectedAnswers, startedAt, finishedAt }) {
  assert(Array.isArray(expectedAnswers) && expectedAnswers.length === 6, '缺少本次 UI 六轮作答基准')
  assert.equal(session.progress.completedTurns, expectedAnswers.length, '本次会话并未完成六轮')
  assert.equal(report.coverage.completedTurns, expectedAnswers.length, '报告覆盖轮数不符')
  const publicKeys = new Set([
    'schemaVersion', 'reportId', 'sessionId', 'scenarioStableKey', 'scenarioTitle', 'state', 'quality',
    'overallScore', 'overallScoreDisplay', 'summary', 'dimensions', 'criteria', 'coverage',
    'comparisonKey', 'generatedBy', 'generatedAt', 'notice', 'export',
  ])
  assert(Object.keys(payload).every((key) => publicKeys.has(key)), '报告存在未授权或未脱敏字段')
  const forbidden = /^(?:hiddenReferences|snapshotId|releaseId|internal_?job_?ids|provider_?raw_?outputs|assessment_?samples|other_?party_?authorized_?data)$/i
  const inspect = (value) => {
    if (!value || typeof value !== 'object') return
    for (const [key, child] of Object.entries(value)) {
      assert(!forbidden.test(key), `报告包含禁止导出字段: ${key}`)
      inspect(child)
    }
  }
  inspect(payload)
  assert.equal(session.state, 'REPORT_READY', '本次会话尚无就绪报告')
  assert.equal(report.sessionId, session.sessionId, '报告不属于本次会话')
  assert.equal(report.reportId, session.report?.reportId, '报告 ID 与会话不符')
  assert.equal(report.releaseId, session.releaseId, '报告发布版本与会话不符')
  assert.equal(report.scenarioStableKey, session.scenarioStableKey, '报告任务与会话不符')
  assert.equal(report.state, 'REPORT_READY', '报告状态错误')
  assert.equal(typeof report.reportId, 'string', '报告缺少身份')
  assert(report.reportId.length > 0 && typeof report.snapshotId === 'string' && report.snapshotId.length > 0, '报告缺少冻结身份')
  assert(Array.isArray(report.dimensions) && report.dimensions.length > 0, '报告缺少维度分数')
  assert(Array.isArray(report.criteria) && report.criteria.length > 0, '报告缺少指标')
  const { snapshotId, releaseId, ...publicReport } = report
  const { export: metadata, ...downloadedReport } = payload
  assert.deepStrictEqual(downloadedReport, publicReport, '下载报告与本次真实报告不符（含身份、分数、版本、证据或多余字段）')
  assert.deepStrictEqual(payload, exportResponse, '下载文件与按钮请求的真实导出响应不符')
  assert(metadata && typeof metadata === 'object', '缺少脱敏元数据')
  timestamp(metadata.exportedAt, '报告 exportedAt', { startedAt, finishedAt })
  assert.deepStrictEqual(metadata, {
    deidentified: true, notice: EXPORT_NOTICE, exportedAt: metadata.exportedAt, excludes: EXPORT_EXCLUDES,
  }, '报告脱敏声明或排除字段错误')

  assert(Array.isArray(turns) && turns.length === expectedAnswers.length, '未读取本次全部六轮真实作答')
  const recent = new Map(session.recentTurns.map((turn) => [turn.turnId, turn]))
  assert.equal(new Set(turns.map((turn) => turn.turnId)).size, turns.length, '重复读取轮次')
  assert.deepStrictEqual(turns.map((turn) => turn.ordinal).sort((a, b) => a - b), [1, 2, 3, 4, 5, 6], '真实轮次序号不符')
  const sources = new Map()
  for (const turn of turns) {
    assert.equal(turn.sessionId, session.sessionId, '作答轮次属于其他会话')
    const summary = recent.get(turn.turnId)
    assert(summary, '作答轮次不属于当前会话摘要')
    assert.equal(turn.ordinal, summary.ordinal, '轮次序号与会话摘要不符')
    for (const utterance of turn.utterances) {
      if (utterance.role !== 'student') continue
      assert.equal(utterance.confirmed, true, '作答未经确认')
      assert.equal(utterance.utteranceId, summary.studentAnswer?.utteranceId, '作答身份与会话不符')
      assert.equal(utterance.text, summary.studentAnswer.text, '原文与会话摘要不符')
      assert.equal(utterance.text, expectedAnswers[turn.ordinal - 1], '真实作答与本次 UI 输入不符')
      assert.deepStrictEqual((utterance.segments ?? []).map(({ segmentId, text }) => ({ segmentId, text })), summary.studentAnswer.segments, '真实句段与会话摘要不符')
      assert(!sources.has(utterance.utteranceId), '重复作答身份')
      sources.set(utterance.utteranceId, utterance)
    }
  }
  assert.equal(sources.size, expectedAnswers.length, '缺少本次学生已确认原文')
  let evidenceCount = 0
  for (const criterion of payload.criteria) {
    for (const evidence of criterion.evidence ?? []) {
      evidenceCount += 1
      const utterance = sources.get(evidence.utteranceId)
      assert(utterance, '证据不属于本次已确认作答')
      const segments = (utterance.segments ?? []).filter((segment) => segment.segmentId === evidence.segmentId)
      assert.equal(segments.length, 1, '证据句段不存在或不唯一')
      const points = Array.from(segments[0].text)
      const { startCp, endCp, quote } = evidence
      assert(Number.isInteger(startCp) && Number.isInteger(endCp) && startCp >= 0 && endCp > startCp && endCp <= points.length, '证据码点区间非法')
      assert.equal(typeof quote, 'string', '证据短引缺失')
      assert.equal(points.slice(startCp, endCp).join(''), quote, '证据与原文码点区间不符')
      const quotePoints = Array.from(quote)
      const occurrences = points.filter((_, index) => points.slice(index, index + quotePoints.length).join('') === quote).length
      assert.equal(occurrences, 1, '证据短引在句段内不唯一')
      assert(utterance.text.includes(segments[0].text), '句段不属于本次作答原文')
      const segment = segments[0]
      if (segment.startCp !== undefined || segment.endCp !== undefined) {
        const original = Array.from(utterance.text)
        assert(Number.isInteger(segment.startCp) && Number.isInteger(segment.endCp) && segment.startCp >= 0 && segment.endCp > segment.startCp && segment.endCp <= original.length, '句段原文码点区间非法')
        assert.equal(original.slice(segment.startCp, segment.endCp).join(''), segment.text, '句段与作答原文区间不符')
      }
    }
  }
  assert(evidenceCount > 0, '六轮练习报告没有可核对原文的证据')
  return { reportId: report.reportId, evidenceCount }
}

export function validateHistoryDownload(payload, { page, sessionId, startedAt, finishedAt }) {
  assert(Array.isArray(page.items) && page.items.length > 0, '历史页未加载记录')
  assert(page.items.some((row) => row.sessionId === sessionId && row.state === 'REPORT_READY' && row.hasReport), '已加载历史不含本次就绪会话')
  assert.equal(new Set(page.items.map((row) => row.sessionId)).size, page.items.length, '已加载历史存在重复会话')
  timestamp(payload.exportedAt, '历史 exportedAt', { startedAt, finishedAt })
  assert.deepStrictEqual(payload, {
    exportedAt: payload.exportedAt,
    scope: 'loaded_records',
    hasMore: Boolean(page.nextCursor),
    records: page.items.map((row) => ({
      scenario: row.scenarioTitle,
      startedAt: row.createdAt,
      state: row.state,
      quality: row.quality ?? null,
      overallScore: row.overallScore ?? null,
    })),
  }, '历史下载与页面真实已加载记录的数量、顺序、字段或脱敏范围不符')
  return { recordCount: page.items.length, hasMore: Boolean(page.nextCursor) }
}
