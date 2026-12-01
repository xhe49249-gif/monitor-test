export function localDateInput(value: string | null | undefined): string {
  if (!value) return ''
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return ''
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000)
  const localIso = local.toISOString()
  const wallClock = localIso.slice(0, -5)
  const fraction = localIso.slice(-4, -1).replace(/0+$/, '')
  if (fraction) return `${wallClock}.${fraction}`
  return wallClock.endsWith(':00') ? wallClock.slice(0, -3) : wallClock
}

export function accountDatePayload(value: string | null, original: string | null | undefined): string | null {
  // 未改变本地时间输入时，保留接口原值中的精度和时区偏移。
  if ((value ?? '') === localDateInput(original)) return original ?? null
  return value === null ? null : new Date(value).toISOString()
}
