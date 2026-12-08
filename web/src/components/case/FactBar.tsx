/**
 * P4 事实条：通栏、不滚、四个信息块（ux §2.1）。
 *
 * 「一眼层」的内容加起来不能超过 7 个视觉块——这里是 徽章 1 + 三金额 3。
 *
 * **超标角标刻意不渲染**：它需要"住宿标准（按职级）"，而该数据不在任何响应里
 * （视觉 §5.6 / §10：`over_standard` 只存在于图 state）。宁缺勿造——这一格是整页
 * 最容易被现场追问的数字，估一个假的差额比空着更糟。
 */

import type { CaseDetail, CaseListItem } from '../../api/types'
import { cn, formatCents, formatDeltaCents } from '../../lib/format'
import { StatusBadge } from '../ui/StatusBadge'

interface FactBarProps {
  /** 详情接口的权威数据（可能还没到） */
  detail: CaseDetail | null
  /** 从列表/待办带过来的行数据：详情未到时的首帧来源 */
  fallback?: CaseListItem | null
  flash?: boolean
}

function MoneyColumn({
  label,
  cents,
  tone,
  note,
}: {
  label: string
  cents: number | null | undefined
  tone?: 'normal' | 'warning'
  note?: string
}) {
  const empty = cents === null || cents === undefined
  return (
    <div className="flex min-w-[112px] flex-col">
      <span className="text-micro font-normal text-ink-tertiary">{label}</span>
      <span
        className={cn(
          'mono tnum text-metric',
          empty ? 'text-ink-disabled' : tone === 'warning' ? 'text-feedback-warning' : 'text-ink-primary',
        )}
      >
        {formatCents(cents)}
      </span>
      {note ? <span className="mono text-mono text-ink-tertiary">{note}</span> : null}
    </div>
  )
}

export function FactBar({ detail, fallback, flash }: FactBarProps) {
  const source = detail ?? fallback
  const status = detail?.status ?? fallback?.status ?? ''
  const estimated = source?.estimated_cost_cents ?? null
  const calculated = detail ? detail.calculated_cents : (fallback?.calculated_cents ?? null)
  const approved = detail ? detail.approved_amount_cents : (fallback?.approved_amount_cents ?? null)

  const underStandard =
    calculated !== null && estimated !== null && calculated < estimated ? estimated - calculated : null
  const corrected = approved !== null && calculated !== null && approved !== calculated

  return (
    <div className="flex min-h-[104px] items-center gap-8 border-b border-line-subtle py-4">
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline gap-3">
          <h1 tabIndex={-1} className="mono text-heading text-ink-primary">
            {source?.case_id ?? '—'}
          </h1>
          {status ? <StatusBadge status={status} flash={flash} /> : null}
          {detail?.current_pending_role ? (
            <span className="text-mono mono text-ink-tertiary">当前在：{detail.current_pending_role}</span>
          ) : null}
        </div>
        <div className="mt-1 flex items-baseline gap-2 text-caption text-ink-secondary">
          <span className="truncate-1" title={source?.trip_task}>
            {source?.trip_task || '—'}
          </span>
          <span aria-hidden="true" className="text-ink-disabled">
            ·
          </span>
          <span className="mono text-mono text-ink-tertiary">{source?.trip_location || '—'}</span>
          <span aria-hidden="true" className="text-ink-disabled">
            ·
          </span>
          <span className="mono text-mono text-ink-tertiary">{source?.trip_time || '—'}</span>
          <span aria-hidden="true" className="text-ink-disabled">
            ·
          </span>
          <span className="mono text-mono text-ink-tertiary">{source?.employee_id || '—'}</span>
        </div>
      </div>

      <div className="flex shrink-0 items-start gap-8">
        <MoneyColumn label="估算" cents={estimated} />
        <MoneyColumn
          label="核算"
          cents={calculated}
          tone={underStandard !== null ? 'warning' : 'normal'}
          note={underStandard !== null ? formatDeltaCents(-underStandard) : undefined}
        />
        <MoneyColumn label="批准" cents={approved} note={corrected ? '已更正' : undefined} />
      </div>
    </div>
  )
}
