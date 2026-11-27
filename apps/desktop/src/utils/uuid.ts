/** 幂等键 / 本地 ID：优先 crypto.randomUUID，旧环境退回随机串。 */
export function randomId(): string {
  const cryptoObj = globalThis.crypto
  if (cryptoObj && typeof cryptoObj.randomUUID === 'function') {
    return cryptoObj.randomUUID()
  }
  const bytes = new Uint8Array(16)
  if (cryptoObj && typeof cryptoObj.getRandomValues === 'function') {
    cryptoObj.getRandomValues(bytes)
  } else {
    for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256)
  }
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}

/** Idempotency-Key：长度 8–128，契约见 contracts/openapi/v1.json 参数 IdempotencyKey。 */
export function newIdempotencyKey(scope: string): string {
  return `${scope}-${randomId()}`.slice(0, 128)
}
