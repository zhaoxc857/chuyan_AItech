/**
 * Unicode 码点工具：契约中的 startCp/endCp 均为 Unicode 码点半开区间 [startCp, endCp)，
 * 而 JS 字符串按 UTF-16 索引寻址；定位高亮前必须先做码点 → UTF-16 索引转换，
 * 否则代理对（emoji 等）会错位。见 docs/ai-and-scoring.md §3.3。
 */

/** 按码点切分（代理对不会被拆开）。 */
export function toCodepoints(text: string): string[] {
  return Array.from(text)
}

/** 码点长度（不是 UTF-16 length）。 */
export function codepointLength(text: string): number {
  return Array.from(text).length
}

/** 码点下标 → UTF-16 下标。 */
export function codepointToIndex(text: string, cp: number): number {
  if (cp <= 0) return 0
  const points = toCodepoints(text)
  if (cp >= points.length) return text.length
  let index = 0
  for (let i = 0; i < cp; i += 1) {
    index += points[i].length
  }
  return index
}

export interface TextSlice {
  before: string
  target: string
  after: string
}

/** 按码点区间切分文本，返回可直接渲染的三段。 */
export function sliceByCodepoints(text: string, startCp?: number, endCp?: number): TextSlice {
  if (startCp === undefined || endCp === undefined || endCp <= startCp) {
    return { before: text, target: '', after: '' }
  }
  const start = codepointToIndex(text, startCp)
  const end = codepointToIndex(text, endCp)
  if (start >= text.length) return { before: text, target: '', after: '' }
  return {
    before: text.slice(0, start),
    target: text.slice(start, end),
    after: text.slice(end),
  }
}

/** 严格核对码点区间与短引；不截断越界位置，也不做模糊匹配。 */
export function isExactCodepointRange(
  text: string,
  startCp: number | undefined,
  endCp: number | undefined,
  quote: string,
): boolean {
  if (startCp === undefined || endCp === undefined || !quote) return false
  if (!Number.isInteger(startCp) || !Number.isInteger(endCp)) return false
  const points = toCodepoints(text)
  return startCp >= 0 && endCp > startCp && endCp <= points.length &&
    points.slice(startCp, endCp).join("") === quote
}

/** 是否含代理对（用于测试与提示）。 */
export function hasAstralChars(text: string): boolean {
  return toCodepoints(text).some((point) => point.length > 1)
}
