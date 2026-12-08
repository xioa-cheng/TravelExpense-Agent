/**
 * 中栏：模型判定轨迹（视觉 §5.3 / ux §2.6）。
 *
 * 目标是让技术评审 3 秒内扫完并抓到"**它调了几轮、自己收了尾**"。
 *
 * 四条从实测数据反推出来的硬规则：
 * 1. **删掉参数列**：`args` 全库 83/83 是 `{}`。渲染出来等于在投屏正中间放一列空括号，
 *    而评审会以为数据没加载完。
 * 2. **只渲染 `result_summary.text`**：它永远是单键中文句，`JSON.stringify` 会把一句
 *    人话包成机器噪声——这是这块屏最容易翻车的地方。
 * 3. **`FINISH` 是「结束判定」不是第 5 个工具**：它的 text 是空串，结果列改显示
 *    「主动收尾 · 模型自判」。这一行是台词 1"它自己判的"最直接的落点。
 * 4. 只渲染**最近一批**（`ToolTrace` 没有 node 字段，多批次混排会让"3 轮"数不清）。
 */

import type { ToolTrace } from '../../api/types'
import { cn, formatClock, formatDateTime } from '../../lib/format'
import {
  isFailed,
  isFinish,
  isToolError,
  resultSummaryLine,
  resultText,
  summarizeBatch,
  toolLabel,
  type TraceBatch,
} from '../../lib/traces'
import { EmptyBlock, Reading, SectionTitle } from '../ui/States'

const GRID = 'grid grid-cols-[32px_132px_8px_minmax(0,1fr)_76px] items-center gap-2'

export function ToolTraces({
  batch,
  batchCount,
  loading,
  errorText,
  pausedBeforeN3 = false,
}: {
  batch: TraceBatch | null
  batchCount: number
  loading: boolean
  errorText?: string
  /**
   * 单据在 N1 就被拦下（暂停且事件里没有任何 `N3.*`）→ 轨迹**永远不会**产生。
   * 这个布尔值只能由页面按数据算出来（见 `CaseDetailPage`），组件里禁止用
   * `status === '暂停'` 自己推——暂停于 N6 追加未批准的单是有轨迹的。
   */
  pausedBeforeN3?: boolean
}) {
  const summary = summarizeBatch(batch)
  const rows = batch?.rows ?? []

  return (
    <section className="flex min-h-0 flex-col" aria-label="模型判定轨迹">
      <SectionTitle aside={batchCount > 1 ? `共 ${batchCount} 次判定` : undefined}>模型判定轨迹</SectionTitle>

      {/* 判定摘要条：三枚 chip 平铺。第一、二枚靠 round/行数直接算得，第三枚取末行工具名 */}
      {rows.length > 0 ? (
        <div className="mt-3 flex h-9 items-center gap-2 border-y border-line-subtle">
          <Chip>{summary.roundsText}</Chip>
          <Chip>{summary.toolCalls} 次工具调用</Chip>
          <Chip tone={summary.lastIsFinish ? 'muted' : 'strong'}>
            {summary.lastIsFinish ? '末轮 FINISH' : `末轮 ${summary.lastTool}`}
          </Chip>
          {/* 轮次进度标：空心格说明"最后一轮什么都没调"，这件事自己会说话 */}
          <div className="ml-auto flex items-center gap-1" aria-hidden="true">
            {summary.roundMarks.map((mark) => (
              <span
                key={mark.round}
                title={`R${mark.round}${mark.used ? ' 调用了工具' : ' 未调用工具'}`}
                className={cn(
                  'mono inline-flex h-[18px] w-6 items-center justify-center rounded-sm text-mono',
                  mark.used
                    ? 'bg-status-pending-proj text-ink-inverse'
                    : 'border border-line bg-surface text-ink-tertiary',
                )}
              >
                R{mark.round}
              </span>
            ))}
          </div>
        </div>
      ) : null}

      <div className="scroll-region mt-3 min-h-0 flex-1 pr-2" tabIndex={0} role="region" aria-label="模型判定轨迹">
        {loading ? <Reading active /> : null}
        {errorText ? <p className="text-caption text-feedback-danger">{errorText}</p> : null}

        {!loading && rows.length === 0 ? (
          pausedBeforeN3 ? (
            <EmptyBlock
              title="这个节点没有经过 N3"
              description="单据在 N1 行程就被拦下了，工具调用永远不会发生在这张单上。"
            />
          ) : (
            <EmptyBlock
              title="还没有工具轨迹"
              description="N3 财务初检才会调用工具。这张单还没走到那一步。"
            />
          )
        ) : null}

        {batch ? (
          <>
            <p className="mono mb-1 text-mono text-ink-tertiary">
              {batchCount > 1 ? `第 ${batchCount} 次判定 · ` : ''}
              {formatDateTime(batch.startedAt)}
            </p>
            <div className="rounded-sm bg-sunken px-3 py-1.5">
              {rows.map((row, index) => {
                const previous = index > 0 ? rows[index - 1] : null
                const showRound = !previous || previous.round !== row.round
                const newRound = previous ? previous.round !== row.round : false
                const lastRound = row.round === summary.roundMarks[summary.roundMarks.length - 1]?.round
                const failed = isFailed(row)
                const toolError = isToolError(row)
                const finish = isFinish(row)

                return (
                  <div
                    key={`${row.round}-${row.tool_name}-${index}`}
                    className={cn(
                      'grid min-h-[32px] items-center',
                      GRID,
                      newRound && index > 0 && 'mt-2 border-t border-line pt-2',
                      lastRound && 'border-l-2 border-accent pl-2',
                      failed && 'bg-feedback-danger-bg',
                    )}
                  >
                    <span className="mono text-mono text-ink-tertiary">{showRound ? `R${row.round}` : ''}</span>
                    <span
                      className={cn('mono truncate-1 text-mono text-ink-primary', failed && 'text-feedback-danger')}
                      title={`${row.tool_name} · ${toolLabel(row.tool_name)}`}
                    >
                      {row.tool_name}
                    </span>
                    <span aria-hidden="true" className="mono text-mono text-ink-disabled">
                      →
                    </span>

                    {finish && !resultText(row) ? (
                      <span className="mono truncate-1 text-mono font-bold text-ink-tertiary">主动收尾 · 模型自判</span>
                    ) : (
                      <span
                        className={cn(
                          'truncate-1 text-caption',
                          failed || toolError ? 'text-feedback-danger' : 'text-ink-secondary',
                        )}
                        title={resultText(row) || undefined}
                      >
                        {resultSummaryLine(row, 34) || '—'}
                      </span>
                    )}

                    <time
                      dateTime={row.created_at}
                      title={row.created_at}
                      className={cn(
                        'mono text-right text-mono',
                        failed ? 'text-ink-tertiary' : 'text-ink-tertiary',
                      )}
                    >
                      {formatClock(row.created_at)}
                    </time>
                  </div>
                )
              })}
            </div>
          </>
        ) : null}
      </div>
    </section>
  )
}

function Chip({ children, tone = 'muted' }: { children: React.ReactNode; tone?: 'muted' | 'strong' }) {
  return (
    <span
      className={cn(
        'mono inline-flex h-[18px] items-center rounded-sm border px-1 text-mono',
        tone === 'strong'
          ? 'border-line bg-surface text-ink-primary font-bold'
          : 'border-line-subtle bg-surface-2 text-ink-tertiary',
      )}
    >
      {children}
    </span>
  )
}

export type { ToolTrace }
