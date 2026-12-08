/**
 * 格式化出口。金额与时间只有这一处实现（契约 §7 / ux §11）。
 *
 * - 金额：整数分进，`¥12,480.00` 出。组件里出现 `/100` 即违规。
 * - 时间：**不解时区**。后端返回的就是本地（+08:00）ISO 串，直接切字符串；
 *   一旦在前端做 `toLocaleString` / 时区换算，投屏上就会出现"17:32" 与 "15:32" 的
 *   两套时间，讲解时无法对齐。
 */

/** 空值与 0 的区别很重要：0 是真实金额，null 是"还没到这一步"。 */
const DASH = '—'

/** `128000` → `¥1,280.00`；`null/undefined` → `—` */
export function formatCents(cents: number | null | undefined): string {
  if (cents === null || cents === undefined || Number.isNaN(cents)) return DASH
  return `¥${formatYuan(cents / 100)}`
}

/** 金额输入的显示形式（不带符号）：`128000` → `1,280.00` */
export function formatYuan(yuan: number): string {
  return yuan.toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
    useGrouping: true,
  })
}

/** 差额角标：`-25600` → `−¥256.00`（用真正的减号，和 `-` 区分） */
export function formatDeltaCents(cents: number): string {
  const sign = cents < 0 ? '−' : '+'
  return `${sign}${formatCents(Math.abs(cents))}`
}

/**
 * 元字符串 → 整数分。只接受 `^\d+(\.\d{1,2})?$`（ux §2.8 的金额输入规则）。
 * 合法返回分，非法或空返回 `null`，由调用方决定提示什么。
 */
export function toCents(input: string): number | null {
  const text = input.trim()
  if (!/^\d+(\.\d{1,2})?$/.test(text)) return null
  // 用字符串拆分而非浮点乘 100：`12.28 * 100 = 1227.9999…`
  const [intPart, decPart = ''] = text.split('.')
  const decimals = (decPart + '00').slice(0, 2)
  return Number(intPart) * 100 + Number(decimals)
}

/** 分 → 输入框里的元字符串（不带千分位，便于继续编辑） */
export function centsToInput(cents: number | null | undefined): string {
  if (cents === null || cents === undefined) return ''
  return (cents / 100).toFixed(2)
}

/* ─────────────────────────── 时间 ─────────────────────────── */

interface IsoParts {
  date: string
  time: string
  valid: boolean
}

/** 切 ISO 串：`2026-12-07T15:32:07+08:00` → date `2026-12-07`, time `15:32:07` */
function splitIso(iso: string): IsoParts {
  if (!iso) return { date: '', time: '', valid: false }
  const [date, rest = ''] = iso.split('T')
  // 时区偏移要剪掉：后端有的时间只到分（`18:20+08:00`），直接 slice(0,8) 会把
  // `+08` 当成秒显示成 `18:20+08`。秒缺失时补 `:00`，保证 `HH:mm:ss` 固定 8 字符。
  const bare = rest.replace(/(?:Z|[+-]\d{2}:?\d{2})$/, '')
  const parts = bare.split(':')
  const time =
    parts.length >= 3
      ? `${parts[0]}:${parts[1]}:${(parts[2] ?? '00').slice(0, 2)}`
      : bare.length >= 5
        ? `${bare.slice(0, 5)}:00`
        : bare
  return { date, time, valid: Boolean(date) }
}

/** `2026-12-07 15:32` —— 时间线主行右侧、列表「更新」列 */
export function formatDateTime(iso: string): string {
  const { date, time, valid } = splitIso(iso)
  if (!valid) return DASH
  return `${date.slice(5)} ${time.slice(0, 5)}`
}

/** `15:32:07` —— 轨迹行时间戳（只显示时分秒） */
export function formatClock(iso: string): string {
  const { time } = splitIso(iso)
  return time ? time.slice(0, 8) : DASH
}

/** `2026-12-07` —— 完整日期，用于 `<time datetime>` 的可见文本 */
export function formatDate(iso: string): string {
  const { date } = splitIso(iso)
  return date || DASH
}

/**
 * 等待时长（P3 唯一需要紧迫感的地方）。阈值取 ux §3-P3：
 * <30min 刚刚到 / <24h 等了 N 小时 / ≥24h 等了 N 天。
 */
export function formatWait(waitingSince: string): string {
  const from = Date.parse(waitingSince)
  if (Number.isNaN(from)) return ''
  const minutes = Math.max(0, Math.floor((Date.now() - from) / 60000))
  if (minutes < 30) return '刚刚到'
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `等了 ${hours} 小时`
  return `等了 ${Math.floor(hours / 24)} 天`
}

/** 等待超过 3 天用 warning 色标出来（ux §3-P3） */
export function isOverdue(waitingSince: string): boolean {
  const from = Date.parse(waitingSince)
  if (Number.isNaN(from)) return false
  return Date.now() - from > 3 * 24 * 3600 * 1000
}

/* ─────────────────────────── 杂项 ─────────────────────────── */

/** 条件类名。只接受真值，避免 `clsx` 这类额外依赖。 */
export function cn(...values: Array<string | false | null | undefined>): string {
  return values.filter(Boolean).join(' ')
}

/** 任意值 → 可渲染的一行文本。用于 `payload` 的值（可能是数字、数组、对象）。 */
export function toLine(value: unknown): string {
  if (value === null || value === undefined || value === '') return DASH
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) return value.map((item) => toLine(item)).join('、')
  if (typeof value === 'object') {
    // 对象值（如未决事项）不 stringify 成 JSON：挑出可读字段拼一句
    const rec = value as Record<string, unknown>
    const parts = ['issue', 'owner_role', 'owner_id', 'gap_basis']
      .map((key) => rec[key])
      .filter((item): item is string => typeof item === 'string' && item.length > 0)
    if (parts.length > 0) return parts.join(' · ')
    return Object.entries(rec)
      .map(([key, item]) => `${key}: ${toLine(item)}`)
      .join('；')
  }
  return DASH
}
