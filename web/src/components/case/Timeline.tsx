/**
 * 左栏：审批时间线（视觉 §5.2）。
 *
 * 三条规格要点：
 * 1. **节点用方块不用圆**：圆形是聊天/社交的语汇，方块对应"流程状态位"，且 12px 圆
 *    在投影上抗锯齿更脏。半径 2px（不是 0，0 会像表格符号）。
 * 2. **连接线是语义**：已过区段实线，当前节点往后的虚线区就是"还没发生的事"。
 * 3. `payload.note` 为空串时**整块不渲染**——实测 246 条事件里 153 条有 note 键，
 *    绝大多数是 `""`，按"有键即渲染"会让时间线插满空白引文块。
 */

import type { EventItem, Pending } from '../../api/types'
import { cn, formatCents, formatDateTime } from '../../lib/format'
import { describeEvent } from '../../lib/eventMap'
import { nodeLabel } from '../../lib/nodes'
import { statusVisual } from '../../lib/status'
import { Reading, SectionTitle } from '../ui/States'

type MarkerState = 'past' | 'current' | 'upcoming'

function Marker({ state, status }: { state: MarkerState; status: string }) {
  const visual = statusVisual(status)
  if (state === 'current') {
    return (
      <span
        aria-hidden="true"
        // 当前节点的外环**不是发光**：中间隔 2px 白，再 1.5px 状态色，形成"印刷套色"
        // 的观感。可读性来自几何而非光晕。色值走 CSS 变量，不在组件里写字面量。
        className={cn('absolute left-[6px] top-[10px] h-3 w-3 rounded-sm', visual.node)}
        style={{ boxShadow: `0 0 0 2px var(--bg-surface), 0 0 0 3.5px ${visual.colorVar}` }}
      />
    )
  }
  if (state === 'upcoming') {
    return (
      <span
        aria-hidden="true"
        className="absolute left-[8px] top-[12px] h-2 w-2 rounded-sm border-[1.5px] border-line-upcoming bg-page"
      />
    )
  }
  return <span aria-hidden="true" className="absolute left-[7px] top-[11px] h-2.5 w-2.5 rounded-sm bg-line-track" />
}

export function Timeline({
  events,
  pending,
  status,
  loading,
  errorText,
}: {
  events: EventItem[]
  pending: Pending | null
  status: string
  loading: boolean
  errorText?: string
}) {
  const lastIndex = events.length - 1

  return (
    <section className="flex min-h-0 flex-col" aria-label="审批时间线">
      <SectionTitle aside={`${events.length} 条`}>审批时间线</SectionTitle>

      <div className="scroll-region mt-3 min-h-0 flex-1 pr-2" tabIndex={0} role="region" aria-label="审批时间线">
        {loading ? <Reading active /> : null}
        {errorText ? <p className="text-caption text-feedback-danger">{errorText}</p> : null}

        {events.length === 0 && !loading ? (
          <p className="text-caption text-ink-tertiary">还没有事件记录。</p>
        ) : (
          <ol className="mt-1">
            {events.map((event, index) => {
              const info = describeEvent(event.event_type)
              const isCurrent = !pending && index === lastIndex
              const markerState: MarkerState = isCurrent ? 'current' : 'past'
              const note = typeof event.payload.note === 'string' ? event.payload.note.trim() : ''
              const estimate = event.payload.estimated_cost_cents

              return (
                <li key={`${event.event_type}-${index}`} className="relative pb-4 pl-6">
                  {index < lastIndex || pending ? (
                    <span
                      aria-hidden="true"
                      className={cn(
                        'absolute bottom-0 left-[11px] top-[22px] w-[1.5px]',
                        isCurrent ? 'border-l border-dashed border-line' : 'bg-line-strong',
                      )}
                    />
                  ) : null}
                  <Marker state={markerState} status={status} />

                  <div className="flex items-baseline justify-between gap-2">
                    <span className={cn('text-subhead', isCurrent ? 'text-ink-primary' : 'text-ink-primary')}>
                      {info.mapped ? info.label : <span className="mono text-mono">{info.label}</span>}
                    </span>
                    <time
                      dateTime={event.created_at}
                      title={event.created_at}
                      className="mono shrink-0 text-mono text-ink-tertiary"
                    >
                      {formatDateTime(event.created_at)}
                    </time>
                  </div>

                  <div className="mt-0.5 flex items-baseline gap-2">
                    {/* actor_role 实测含人名与带项目后缀的写法：原样显示，不归一化 */}
                    <span className="max-w-[160px] truncate-1 text-mono mono text-ink-tertiary" title={event.actor_role}>
                      {event.actor_role || '—'}
                    </span>
                    {event.actor_id ? (
                      <span className="mono text-mono text-ink-tertiary">{event.actor_id}</span>
                    ) : null}
                    <span className="mono text-mono text-ink-disabled">{event.event_type}</span>
                  </div>

                  {typeof estimate === 'number' ? (
                    <p className="mono mt-1 text-mono text-ink-tertiary">估算 {formatCents(estimate)}</p>
                  ) : null}

                  {note ? (
                    <p className="mt-2 border-l-2 border-quote-bar bg-paper px-2 py-2 text-caption text-ink-secondary">
                      {note}
                    </p>
                  ) : null}
                </li>
              )
            })}

            {/* 当前卡点：pending 存在时它是时间线的最后一个节点（虚线以下的"还没发生"） */}
            {pending ? (
              <li className="relative pl-6">
                <Marker state="current" status={status} />
                <div className="flex items-baseline justify-between gap-2">
                  <span className="text-subhead text-ink-primary">
                    等待 {pending.role} 作答
                  </span>
                  <span className="mono shrink-0 text-mono text-ink-tertiary">{pending.node}</span>
                </div>
                <div className="mt-0.5 text-mono mono text-ink-tertiary">
                  {pending.node} {nodeLabel(pending.node)}
                </div>
                <p className="mt-1 text-caption text-ink-secondary">{pending.question}</p>
              </li>
            ) : null}
          </ol>
        )}
      </div>
    </section>
  )
}
