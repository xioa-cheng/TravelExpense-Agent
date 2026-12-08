/**
 * 节点 / 动作的唯一映射模块。被时间线（事件码反查）、作答面板（按钮）、
 * 列表（`该你答 · N3`）共用。
 *
 * 两条纪律：
 * 1. **动作白名单不在这里**。按钮能点什么由 `GET /meta/options` 的 `actions` 决定，
 *    这里只提供"动作码 → 中文 + 视觉变体"。猜白名单会直接吃到 409/400。
 * 2. 映射不到的动作码降级显示**原始 mono 码**，不显示"未知动作"——与事件码同一条纪律。
 */

export const NODE_LABEL: Record<string, string> = {
  N1: '行程及预计支出',
  N2: '补充材料',
  N3: '财务初检',
  N4: '项目承担',
  N5: '金额核对',
  N6: '正式批准',
  N7: '付款批次',
  N8: '付款归档',
}

export function nodeLabel(node: string): string {
  return NODE_LABEL[node] ?? node
}

export const ACTION_LABEL: Record<string, string> = {
  approved: '通过',
  rejected: '不通过',
  submitted: '提交材料',
  pass: '通过',
  return: '退回补件',
  adjust: '核减',
  confirm: '确认承担',
  pending: '暂不确认',
  blocked: '挂起未决',
  ready: '生成可审批版本',
  paid: '确认已付款',
}

export function actionLabel(action: string): string {
  return ACTION_LABEL[action] ?? action
}

export type ButtonVariant = 'primary' | 'secondary' | 'danger'

export interface ActionButton {
  action: string
  label: string
  variant: ButtonVariant
}

/**
 * 动作 → 按钮文案与变体（抄自 ux §2.8，这是前端照抄表的唯一出处）。
 * `order` 决定从左到右：终止类在最左、推进类在最右（视觉 §5.5）。
 */
const BUTTONS: Record<string, ActionButton[]> = {
  N1: [
    { action: 'rejected', label: '不通过行程', variant: 'danger' },
    { action: 'approved', label: '通过行程', variant: 'primary' },
  ],
  N2: [{ action: 'submitted', label: '提交材料', variant: 'primary' }],
  N3: [
    { action: 'return', label: '退回补件', variant: 'danger' },
    { action: 'adjust', label: '核减后通过', variant: 'secondary' },
    { action: 'pass', label: '按标准通过', variant: 'primary' },
  ],
  N4: [
    { action: 'rejected', label: '不承担', variant: 'danger' },
    { action: 'pending', label: '暂不确认', variant: 'secondary' },
    { action: 'confirm', label: '确认承担', variant: 'primary' },
  ],
  N5: [
    { action: 'blocked', label: '挂起未决', variant: 'secondary' },
    { action: 'ready', label: '生成可审批版本', variant: 'secondary' },
    { action: 'pass', label: '核对通过', variant: 'primary' },
  ],
  N6: [
    { action: 'rejected', label: '驳回', variant: 'danger' },
    { action: 'approved', label: '批准', variant: 'primary' },
  ],
  N8: [
    { action: 'rejected', label: '付款失败', variant: 'danger' },
    { action: 'paid', label: '确认已付款', variant: 'primary' },
  ],
}

/** 未在表内的动作：降级为原始码（mono），当作 secondary 处理，排在最右 */
const FALLBACK_BUTTON: ActionButton = { action: '', label: '', variant: 'secondary' }

/**
 * 按 order 渲染按钮：以本地表为顺序基准，只保留 `allowed`（来自 meta）里的动作。
 * 本地表里没有、但白名单里有的动作追加到末尾（降级显示原始码），保证"能点的都能看见"。
 */
export function buttonsFor(node: string, allowed: string[]): ActionButton[] {
  const known = BUTTONS[node] ?? []
  const kept = known.filter((button) => allowed.includes(button.action))
  const extra = allowed
    .filter((action) => !known.some((button) => button.action === action))
    .map<ActionButton>((action) => ({ ...FALLBACK_BUTTON, action, label: action }))
  return [...kept, ...extra]
}

/** 「推进类」动作：用于 Ctrl+Enter 与提交中禁用判定 */
export const PRIMARY_ACTION: Record<string, string> = {
  N1: 'approved',
  N2: 'submitted',
  N3: 'pass',
  N4: 'confirm',
  N5: 'pass',
  N6: 'approved',
  N8: 'paid',
}

/* ───────────────────── pending.payload 的字段标签 ───────────────────── */

/** 各节点的 payload 键不同，标签表覆盖实测出现过的全部键，未命中原样显示键名 */
export const PAYLOAD_LABEL: Record<string, string> = {
  ai_precheck_summary: 'AI 预检摘要',
  ai_review_summary: '财务核对摘要',
  pending_issues: '未决事项',
  项目: '项目',
  承办人: '承办人',
  规则: '判定规则',
  节点类型: '节点类型',
  核对项: '核对项',
  固定文案: '固定文案',
  '费用类型→附件映射': '费用类型 → 附件映射',
  amount_cents: '申报金额',
  calculated_cents: '核算金额',
  adjust_cents: '核减金额',
  approved_amount_cents: '批准金额',
}

/** payload 里需要按「分」渲染的金额键（避免把 5600 显示成 5600.00 元） */
export const PAYLOAD_CENTS_KEYS = new Set([
  'amount_cents',
  'calculated_cents',
  'adjust_cents',
  'approved_amount_cents',
])

export function payloadLabel(key: string): string {
  return PAYLOAD_LABEL[key] ?? key
}

/**
 * 「当前在」列的渲染规则（ux §3-P2）。
 *
 * 库里的 `current_pending_role` 有四种形态：标准角色名（`部门负责人`）、带后缀
 * （`项目负责人（承担待确认）`）、**人名**（`唐映秋`）、占位（`无（排下一批）`）。
 * 只有第一类能加「待」前缀；给其余三类加前缀会读成"待 无（排下一批）"、"待 唐映秋"，
 * 反而是错句。所以这里返回 `prefixed` 让调用方决定样式（原样渲染用 12px mono-ish 灰）。
 */
export function pendingRoleText(
  raw: string,
  roleNames: ReadonlySet<string>,
): { text: string; prefixed: boolean; empty: boolean } {
  const value = (raw ?? '').trim()
  if (!value) return { text: '—', prefixed: false, empty: true }
  if (roleNames.has(value)) return { text: `待 ${value}`, prefixed: true, empty: false }
  return { text: value, prefixed: false, empty: false }
}
