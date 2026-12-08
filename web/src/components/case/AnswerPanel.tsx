/**
 * 右栏下部：作答面板（视觉 §5.5 / ux §2.8）。
 *
 * 五段结构，顺序固定不要重排：卡点标识 → 行内条 → 风险提示条 → 问题 → 字段 / 动作。
 *
 * 三个关键决策：
 * 1. **常驻右栏下段，不是抽屉也不是 modal**。作答是 P4 存在的唯一理由；抽屉要一次点击
 *    才出现（注意力从证据转到 UI 动作），modal 会遮住刚讲完的条款——签字时看不见依据，
 *    是这个系统最不该发生的事。
 * 2. **动作按钮不硬编码**：`meta.actions[pending.node]` 是唯一来源，本地只提供文案与变体。
 *    猜白名单会直接吃 409/400。
 * 3. **`pending.payload` 是全部依据**：`ai_precheck_summary`、`pending_issues`、金额口径、
 *    项目、承办人——没有它就只能显示一句问题、看不到判定依据。各节点键不同，按 node 分派。
 */

import { useEffect, useMemo, useRef, useState } from 'react'

import type { MetaOptions, Pending } from '../../api/types'
import { cn, formatCents, toCents } from '../../lib/format'
import type { ErrorInfo, NoteTone } from '../../lib/errors'
import { buttonsFor, nodeLabel, payloadLabel, PRIMARY_ACTION, PAYLOAD_CENTS_KEYS } from '../../lib/nodes'
import { Button, TextLink } from '../ui/Button'
import { INPUT_CLASS } from '../ui/Field'
import { InlineNote } from '../ui/InlineNote'
import { RichText } from './RichText'

/** 材料字典 meta 里没有 → 前端内置 4 个预设（ux §10-缺口 6） */
const MATERIAL_PRESETS = ['发票', '行程单', '住宿单', '审批单']

export type PanelNotice = { tone: NoteTone; message: string; hint?: string }

interface AnswerPanelProps {
  pending: Pending
  meta: MetaOptions | null
  status: string
  myRoleName: string
  /** 第一个被采纳的条款号：放在确认动作旁边，让人知道自己在依据什么签字 */
  firstClause: string | null
  estimatedCents: number | null
  submitting: boolean
  /** 岗位不符（403）等：面板**不隐藏只禁用**——隐藏会让人以为页面坏了 */
  locked?: boolean
  inlineError: ErrorInfo | null
  notice: PanelNotice | null
  onSubmit: (action: string, fields: Record<string, unknown>, note: string) => void
  onRefresh: () => void
  onOpenInbox: () => void
}

/** `pending.payload` 里是"整段人话"的键：模型输出的内容框进带左侧竖线的引文块 */
const PROSE_KEYS = new Set(['ai_precheck_summary', 'ai_review_summary'])

/**
 * `ai_precheck_summary` / `ai_review_summary`：实测是 5~8 行的多段文本（还带「建议：」长句）。
 * 默认 clamp 4 行 + 「展开」——不折叠会把下面的**核减额输入框挤出作答面板的可见区**，
 * 而那个输入框才是 N3 这一屏真正要人动手的地方。
 */
function ProseField({ label, text }: { label: string; text: string }) {
  const [expanded, setExpanded] = useState(false)
  return (
    <div>
      <div className="flex items-baseline justify-between gap-2">
        <p className="text-micro text-ink-tertiary">{label}</p>
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
          className="mono text-mono text-ink-tertiary hover:text-ink-primary"
        >
          {expanded ? '收起 ▴' : '展开 ▾'}
        </button>
      </div>
      {/* AI 输出与人工决定在纸面上是两种不同的物理对象 */}
      <RichText
        text={text}
        className={cn('mt-1 border-l-2 border-quote-bar bg-paper px-3 py-2', expanded ? '' : 'clamp-4')}
      />
    </div>
  )
}

function PayloadView({ payload }: { payload: Record<string, unknown> }) {
  const entries = Object.entries(payload ?? {})
  if (entries.length === 0) {
    return <p className="text-caption text-ink-tertiary">这一步没有附带判定依据（payload 为空）。</p>
  }

  const prose = entries.filter(([key, value]) => PROSE_KEYS.has(key) && typeof value === 'string')
  const issues = entries.filter(([key, value]) => key === 'pending_issues' && Array.isArray(value))
  const rest = entries.filter(([key]) => !PROSE_KEYS.has(key) && key !== 'pending_issues')

  return (
    <div className="flex flex-col gap-3">
      {prose.map(([key, value]) => (
        <ProseField key={key} label={payloadLabel(key)} text={String(value)} />
      ))}

      {issues.map(([key, value]) => (
        <div key={key}>
          <p className="text-micro text-ink-tertiary">{payloadLabel(key)}</p>
          {(value as unknown[]).length === 0 ? (
            <p className="text-caption text-ink-secondary">无未决事项</p>
          ) : (
            <ul className="mt-1 flex flex-col gap-1">
              {(value as unknown[]).map((item, index) => {
                const rec = (item ?? {}) as Record<string, unknown>
                return (
                  <li key={index} className="border-l-2 border-quote-bar bg-paper px-2 py-1 text-caption text-ink-secondary">
                    {String(rec.issue ?? '—')}
                    <span className="mono ml-2 text-mono text-ink-tertiary">
                      处理人 {String(rec.owner_role ?? '—')}
                      {rec.gap_basis ? ` · 缺口 ${String(rec.gap_basis)}` : ''}
                    </span>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      ))}

      {rest.length > 0 ? (
        <dl className="grid grid-cols-[88px_minmax(0,1fr)] gap-x-2 gap-y-1">
          {rest.map(([key, value]) => (
            <div key={key} className="col-span-2 grid grid-cols-[88px_minmax(0,1fr)] gap-2">
              <dt className="text-micro font-normal text-ink-tertiary">{payloadLabel(key)}</dt>
              <dd className="text-caption text-ink-secondary">
                {PAYLOAD_CENTS_KEYS.has(key) && typeof value === 'number'
                  ? <span className="mono tnum">{formatCents(value)}</span>
                  : typeof value === 'object' && value !== null
                    ? Object.entries(value as Record<string, unknown>)
                        .map(([subKey, subValue]) => `${subKey}: ${String(subValue)}`)
                        .join(' · ')
                    : String(value ?? '—')}
              </dd>
            </div>
          ))}
        </dl>
      ) : null}
    </div>
  )
}

function riskFor(pending: Pending, estimatedCents: number | null, adjustCents: number | null) {
  const issues = Array.isArray(pending.payload.pending_issues) ? pending.payload.pending_issues : []
  const amount = estimatedCents ?? 0

  if (pending.node === 'N6' && amount > 500_000) {
    return {
      level: 'high' as const,
      text: `金额 ${formatCents(amount)} 超过 5000 元：由财务负责人追加批准，批准后金额不可再改。`,
    }
  }
  if (issues.length > 0 || pending.node === 'N5') {
    return {
      level: issues.length > 0 ? ('high' as const) : ('low' as const),
      text: issues.length > 0
        ? `有 ${issues.length} 项未决事项：核对金额 ≠ 整单通过，未决未清不能生成可审批版本。`
        : '金额已核对一致，可生成可审批版本；注意：金额核对完成 ≠ 整单通过。',
    }
  }
  if (pending.node === 'N3') {
    return {
      level: 'mid' as const,
      text: adjustCents
        ? `核减 ${formatCents(adjustCents)} → 批准额 ${formatCents(amount - adjustCents)}。超标与例外是两条互斥路径，不能既核减又例外。`
        : '超标情形有两条互斥路径：按标准核减，或申请特殊审批（特例）。由你判断后提交，模型不替你决定。',
    }
  }
  if (pending.node === 'N4') {
    return {
      level: 'mid' as const,
      text: '项目承担不清属未决事项，须项目负责人确认；承担未确认前，财务不得生成可审批版本。',
    }
  }
  return { level: 'low' as const, text: '规则已核，可直接通过。' }
}

const RISK_CLASS = {
  low: { wrap: 'bg-risk-low-bg text-risk-low-fg', bar: 'bg-risk-low-bar' },
  mid: { wrap: 'bg-risk-mid-bg text-risk-mid-fg', bar: 'bg-risk-mid-bar' },
  high: { wrap: 'bg-risk-high-bg text-risk-high-fg', bar: 'bg-risk-high-bar' },
}

export function AnswerPanel({
  pending,
  meta,
  status,
  myRoleName,
  firstClause,
  estimatedCents,
  submitting,
  locked = false,
  inlineError,
  notice,
  onSubmit,
  onRefresh,
  onOpenInbox,
}: AnswerPanelProps) {
  const [note, setNote] = useState('')
  const [adjustYuan, setAdjustYuan] = useState('')
  const [project, setProject] = useState('')
  const [materials, setMaterials] = useState<string[]>([])
  const [fieldError, setFieldError] = useState<string | null>(null)
  const panelRef = useRef<HTMLDivElement>(null)

  // 面板整体替换（换节点 / 换岗位）时清空字段，避免把上一节点的输入带过去
  useEffect(() => {
    setNote('')
    setAdjustYuan('')
    setProject('')
    setMaterials([])
    setFieldError(null)
  }, [pending.node, pending.role])

  const allowed = meta?.actions[pending.node] ?? []
  const buttons = useMemo(() => buttonsFor(pending.node, allowed), [pending.node, allowed])
  const primaryAction = PRIMARY_ACTION[pending.node]

  const adjustCents = toCents(adjustYuan.trim())
  const risk = riskFor(pending, estimatedCents, adjustCents)

  const submit = (action: string) => {
    if (submitting) return
    setFieldError(null)

    const fields: Record<string, unknown> = {}
    if (pending.node === 'N3') {
      if (action === 'adjust') {
        const cents = toCents(adjustYuan.trim())
        if (cents === null || cents <= 0) {
          setFieldError('填要核减掉的金额，只填数字，最多两位小数；留空表示不核减')
          return
        }
        fields.adjust_cents = cents
      }
    }
    if (pending.node === 'N2') {
      if (project) fields.tentative_project = project
      if (materials.length > 0) fields.materials = materials
    }
    if (pending.node === 'N6') {
      // 批准时间：默认"现在"。不做 datetime 控件（演示不需要，控件越长越像后台系统）
      fields.at = new Date().toISOString()
    }

    onSubmit(action, fields, note.trim())
  }

  // `Ctrl+Enter` 提交主推进动作。危险动作故意不设快捷键（ux §8.2）
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.key !== 'Enter') return
      if (!primaryAction || !allowed.includes(primaryAction)) return
      event.preventDefault()
      submit(primaryAction)
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  })

  return (
    <div ref={panelRef} className="flex h-full min-h-0 flex-col" aria-label="作答面板">
      {/* ① 卡点标识 */}
      <div className="border-b border-line-subtle pb-3">
        <div className="flex items-baseline gap-2">
          <span className="mono text-mono font-bold text-ink-primary">{pending.node}</span>
          <span className="text-subhead text-ink-primary">{nodeLabel(pending.node)}</span>
          <span className="ml-auto text-mono mono text-ink-tertiary">{status}</span>
        </div>
        <p className="mt-0.5 text-mono mono text-ink-tertiary">
          应由 {pending.role} 作答 · 你当前是 {myRoleName || '—'}
        </p>
      </div>

      {/* 中段唯一可滚：面板高度被外层约束（340~470），所以这里必须是 flex-1 + min-h-0，
          不能用百分比 max-height——百分比参照的是 auto 高度，等于没约束 */}
      <div className="scroll-region min-h-0 flex-1 overflow-y-auto pt-3">
        {/* ② 行内条：成功 / 错误都出现在作答的地方，不用全局 toast */}
        {notice ? (
          <div className="mb-2">
            <InlineNote tone={notice.tone} message={notice.message} hint={notice.hint} />
          </div>
        ) : null}
        {inlineError ? (
          <div className="mb-2">
            <InlineNote
              tone={inlineError.tone}
              message={inlineError.message}
              hint={inlineError.hint}
              action={
                inlineError.refresh || inlineError.code === 'role_mismatch' ? (
                  <TextLink onClick={inlineError.code === 'role_mismatch' ? onOpenInbox : onRefresh}>
                    {inlineError.code === 'role_mismatch' ? '去待办箱' : '刷新'}
                  </TextLink>
                ) : undefined
              }
              assertive
            />
          </div>
        ) : null}

        {/* ② 风险提示条 */}
        <div className={cn('relative rounded-sm px-3 py-2', RISK_CLASS[risk.level].wrap)}>
          <span aria-hidden="true" className={cn('absolute left-0 top-0 h-full w-[3px] rounded-sm', RISK_CLASS[risk.level].bar)} />
          <p className="pl-1 text-mono font-normal">{risk.text}</p>
        </div>

        {/* ③ 问题 */}
        <p className="mt-4 text-body font-bold text-ink-primary">{pending.question}</p>

        {/* ④ 字段区 */}
        <div className="mt-3 flex flex-col gap-3">
          <PayloadView payload={pending.payload} />

          {pending.node === 'N3' ? (
            <div className="flex flex-col gap-1">
              <label htmlFor="adjust-input" className="text-micro text-ink-primary">
                核减额（元）
              </label>
              <input
                id="adjust-input"
                className={cn(INPUT_CLASS, 'tnum text-right')}
                inputMode="decimal"
                value={adjustYuan}
                readOnly={submitting || locked}
                placeholder="256.00"
                aria-describedby="adjust-hint"
                onChange={(event) => setAdjustYuan(event.target.value)}
              />
              <p id="adjust-hint" className="text-mono mono text-ink-tertiary">
                填要核减掉的金额；留空表示不核减。只在「核减后通过」时生效。
              </p>
              {fieldError ? (
                <p role="alert" className="text-micro font-normal text-feedback-danger">
                  {fieldError}
                </p>
              ) : null}
            </div>
          ) : null}

          {pending.node === 'N2' ? (
            <div className="flex flex-col gap-2">
              <span className="text-micro text-ink-primary">临时承担项目</span>
              <div className="flex flex-wrap gap-2">
                {(meta?.projects ?? []).map((item) => (
                  <button
                    key={item.code}
                    type="button"
                    aria-pressed={project === item.code}
                    disabled={submitting}
                    onClick={() => setProject(project === item.code ? '' : item.code)}
                    className={cn(
                      'mono h-8 rounded-sm border px-2 text-mono',
                      project === item.code ? 'border-accent bg-accent-wash text-accent' : 'border-line text-ink-secondary',
                    )}
                  >
                    {item.code}
                  </button>
                ))}
              </div>
              <span className="text-micro text-ink-primary">补交材料</span>
              <div className="flex flex-wrap gap-2">
                {MATERIAL_PRESETS.map((item) => {
                  const selected = materials.includes(item)
                  return (
                    <button
                      key={item}
                      type="button"
                      aria-pressed={selected}
                      disabled={submitting}
                      onClick={() => setMaterials(selected ? materials.filter((value) => value !== item) : [...materials, item])}
                      className={cn(
                        'h-8 rounded-sm border px-2 text-caption',
                        selected ? 'border-accent bg-accent-wash text-accent' : 'border-line text-ink-secondary',
                      )}
                    >
                      {item}
                    </button>
                  )
                })}
              </div>
            </div>
          ) : null}

          {pending.node === 'N4' ? (
            <div>
              <p className="text-micro text-ink-tertiary">分摊表</p>
              <p className="text-caption text-ink-secondary">
                {Object.keys(pending.payload).length > 0 && typeof pending.payload['项目'] === 'string'
                  ? `本次提问针对：${String(pending.payload['项目'])}`
                  : '待确认：看 payload 里的「项目」键'}
              </p>
            </div>
          ) : null}
        </div>

        {/* ⑤ 备注 */}
        <div className="mt-3 flex flex-col gap-1">
          <label htmlFor="note-input" className="text-micro text-ink-primary">
            备注
          </label>
          <textarea
            id="note-input"
            className={cn(INPUT_CLASS, 'max-h-[96px] min-h-9 py-1.5')}
            rows={1}
            value={note}
            readOnly={submitting || locked}
            placeholder="写一句决定理由，会进入审批时间线"
            onChange={(event) => setNote(event.target.value)}
          />
        </div>
      </div>

      {/* ⑤ 动作区：sticky 底部 */}
      <div className="mt-auto border-t border-line-subtle pt-4">
        <div className="flex items-baseline justify-between gap-2">
          <span className="text-mono mono text-ink-tertiary">提交后不可撤回</span>
          {firstClause ? <span className="cjk-label text-mono text-ink-secondary">依据 {firstClause}</span> : null}
        </div>

        <div className="mt-2 flex items-center gap-2">
          {buttons.length === 0 ? (
            <span className="text-caption text-ink-tertiary">
              这个节点没有可执行的动作，先<TextLink onClick={onRefresh}>刷新</TextLink>看最新状态。
            </span>
          ) : (
            buttons.map((button) => (
              <Button
                key={button.action}
                variant={button.variant}
                disabled={submitting || locked || !allowed.includes(button.action)}
                onClick={() => submit(button.action)}
                className={buttons.length === 1 ? 'w-full' : button.variant === 'primary' ? 'ml-auto' : ''}
              >
                {submitting ? '提交中…' : button.label}
              </Button>
            ))
          )}
        </div>
        {submitting ? <p className="mono mt-1 text-right text-mono text-ink-tertiary">submitting</p> : null}
      </div>
    </div>
  )
}
