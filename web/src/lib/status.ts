/**
 * 状态徽章的唯一映射模块（视觉 §5.1 / §9-4）。时间线、列表、详情头部、结果块
 * 全部 import 这里，禁止再写第二份。
 *
 * 核心不是"7 个颜色"，而是**三种形态**：实心（卡住，W3）/ 描边（在流转，W2）/
 * 虚线或淡底（已落定，W1）。投屏偏色时仍能靠形态区分，这是本表的立意。
 *
 * 徽章文字用后端返回的中文原值，不做同义词映射——映射一次就等于给契约留了个分叉。
 */

export type StatusWeight = 'W1' | 'W2' | 'W3'

export type BadgeShape = 'solid' | 'outline' | 'dashed' | 'wash'

export interface StatusVisual {
  shape: BadgeShape
  /** 徽章完整类名（含尺寸：h 20 / px 6 / r 2 / 12-700 / 不换行） */
  badge: string
  /** 行级 2px 左色条（仅 W3 用；W1/W2 为空串） */
  bar: string
  /** 同上，但用 border-color 形态：给 `<td>/<th>` 的左边缘用（表格行内定位更可靠） */
  barBorder: string
  /** 时间线「当前节点」的填充色 */
  node: string
  /** 该状态的 CSS 变量名：给需要内联 `box-shadow` 的地方用（时间线套色环）。
   *  这不是"裸 hex"——值仍只在 index.css 里定义一次。 */
  colorVar: string
  weight: StatusWeight
}

const BASE = 'inline-flex items-center h-[20px] px-1.5 rounded-sm text-micro tracking-mono whitespace-nowrap'

const DECLARED: StatusVisual = {
  shape: 'outline',
  badge: `${BASE} bg-surface text-status-declared border-[1.5px] border-status-declared`,
  bar: '',
  barBorder: '',
  node: 'bg-status-declared',
  colorVar: 'var(--status-declared)',
  weight: 'W2',
}

const VERIFIED: StatusVisual = {
  shape: 'outline',
  badge: `${BASE} bg-surface text-status-verified border-[1.5px] border-status-verified`,
  bar: '',
  barBorder: '',
  node: 'bg-status-verified',
  colorVar: 'var(--status-verified)',
  weight: 'W2',
}

const PENDING_PROJECT: StatusVisual = {
  shape: 'solid',
  badge: `${BASE} bg-status-pending-proj text-ink-inverse border border-transparent`,
  bar: 'bg-status-pending-proj',
  barBorder: 'border-status-pending-proj',
  node: 'bg-status-pending-proj',
  colorVar: 'var(--status-pending-proj)',
  weight: 'W3',
}

const PENDING_APPROVE: StatusVisual = {
  shape: 'solid',
  badge: `${BASE} bg-status-pending-approve text-ink-inverse border border-transparent`,
  bar: 'bg-status-pending-approve',
  barBorder: 'border-status-pending-approve',
  node: 'bg-status-pending-approve',
  colorVar: 'var(--status-pending-approve)',
  weight: 'W3',
}

/** 暂停用炭黑而不是红色：它的三个成因都不是"失败"，红会被读成驳回（§2.3） */
const PAUSED: StatusVisual = {
  shape: 'solid',
  badge: `${BASE} bg-status-paused text-ink-inverse border border-transparent`,
  bar: 'bg-status-paused',
  barBorder: 'border-status-paused',
  node: 'bg-status-paused',
  colorVar: 'var(--status-paused)',
  weight: 'W3',
}

/** 虚线边框表达"排队等批次"——省下一个色相，也让"批准 ≠ 已付款"可见 */
const AWAITING_PAY: StatusVisual = {
  shape: 'dashed',
  badge: `${BASE} bg-surface text-status-awaiting-pay border border-dashed border-status-awaiting-pay`,
  bar: '',
  barBorder: '',
  node: 'bg-status-awaiting-pay',
  colorVar: 'var(--status-awaiting-pay)',
  weight: 'W1',
}

const PAID: StatusVisual = {
  shape: 'wash',
  badge: `${BASE} bg-status-paid-bg text-status-paid border border-status-paid-border`,
  bar: '',
  barBorder: '',
  node: 'bg-status-paid',
  colorVar: 'var(--status-paid)',
  weight: 'W1',
}

/** 未在表内的状态：降级成中性描边 + 显示原始中文值，不显示"未知状态" */
const FALLBACK: StatusVisual = {
  shape: 'outline',
  badge: `${BASE} bg-surface text-ink-secondary border border-line-strong`,
  bar: '',
  barBorder: '',
  node: 'bg-line-track',
  colorVar: 'var(--border-strong)',
  weight: 'W1',
}

const BY_STATUS: Record<string, StatusVisual> = {
  申报: DECLARED,
  核定: VERIFIED,
  待项目: PENDING_PROJECT,
  待批准: PENDING_APPROVE,
  暂停: PAUSED,
  已批准待付款: AWAITING_PAY,
  已付款: PAID,
}

export function statusVisual(status: string): StatusVisual {
  return BY_STATUS[status] ?? FALLBACK
}

/** W3 = "卡住了，等你"：列表行要加 2px 色条（§5.1 规则 1） */
export function isStuck(status: string): boolean {
  return statusVisual(status).weight === 'W3'
}

/** 落定态：列表排序/空态文案要用，也决定详情页是否走结果块 */
export function isSettled(status: string): boolean {
  return status === '已付款' || status === '暂停'
}

/**
 * 状态徽章的简写键（给状态筛选 chip 排序用）。
 * 顺序按后端 `meta.statuses`，这里只提供兜底顺序，不覆盖来源。
 */
export const STATUS_ORDER = ['申报', '核定', '待项目', '待批准', '已批准待付款', '已付款', '暂停']
