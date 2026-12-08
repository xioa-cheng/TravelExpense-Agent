/**
 * 右栏上部：命中条款（证据区，视觉 §5.4 / ux §2.7）。
 *
 * 顺序固定 **判据 → 原文证据**：人先要结论，再要出处。
 *
 * 三处"诚实优先"的设计：
 * 1. **命中 ≠ 采纳要可见**：`basis.includes(clause_no)` 判采纳（没有别的数据源）。
 *    被采纳的卡是 bronze 竖条 + 「依据」标签，仅命中的是灰竖条、无标签。
 *    不用 opacity 弱化未采纳卡——正文还得能核对，弱化的是"身份"不是"可读性"。
 * 2. **`score === 0` 显示 `—`**，不画进度条、不显示 `0.00`：它不是"数据缺失"
 *    （缺失可标 `—`），而是"这一版没记录这个量"。画空条会被读成"极不相关"。
 * 3. **`score` 是 RRF 融合分，不是百分比**（实测 0.9~1.3，可超过 1）。
 *    因此进度条只能表达"在本批命中里的相对位置"，绝不画成 0~100%。
 */

import { useState } from 'react'

import type { RagHit, RagTrace } from '../../api/types'
import { cn } from '../../lib/format'
import { EmptyBlock, Reading, SectionTitle } from '../ui/States'
import { RichText } from './RichText'

/** 采纳判定：唯一可用的信号是 `basis` 文本里是否回指了这个出处标签 */
export function isAdopted(hit: RagHit, basis: string): boolean {
  return Boolean(hit.clause_no) && basis.includes(hit.clause_no)
}

function scoreText(score: number): string {
  return score > 0 ? score.toFixed(2) : '—'
}

function ClauseCard({ hit, adopted, maxScore }: { hit: RagHit; adopted: boolean; maxScore: number }) {
  return (
    <article
      className={cn(
        'rounded-sm border border-line-subtle border-l-[3px] bg-paper py-3 pl-[15px] pr-3',
        adopted ? 'border-l-evidence-adopted' : 'border-l-evidence-only',
      )}
    >
      <div className="flex items-baseline gap-2">
        {/* 中文出处标签用中文栈 700（不是等宽：混排后基线错位，视觉 §3.4） */}
        <span className="cjk-label max-w-[120px] truncate-1 text-caption text-ink-primary" title={hit.clause_no}>
          {hit.clause_no || '—'}
        </span>
        <span className="mono shrink-0 text-mono font-bold text-ink-tertiary uppercase">{hit.doc_type || '—'}</span>

        <span className="ml-auto flex shrink-0 items-center gap-1">
          {hit.score > 0 && maxScore > 0 ? (
            <span aria-hidden="true" className="h-[2px] w-10 bg-line-subtle">
              <span
                className="block h-full bg-evidence-adopted"
                style={{ width: `${Math.max(6, Math.round((hit.score / maxScore) * 100))}%` }}
              />
            </span>
          ) : null}
          <span
            className={cn('mono text-mono font-bold', hit.score > 0 ? 'text-ink-secondary' : 'text-ink-disabled')}
            title={hit.score > 0 ? 'RRF 融合分，不是百分比；越大越贴题' : '历史记录未保存分数'}
          >
            {scoreText(hit.score)}
          </span>
          {adopted ? (
            <span className="inline-flex h-[18px] items-center rounded-sm bg-evidence-adopted px-1 text-mono font-bold text-ink-inverse">
              依据
            </span>
          ) : null}
        </span>
      </div>

      <p className="mt-0.5 truncate-1 text-mono mono text-ink-tertiary">《{hit.doc_title || '—'}》</p>
      <p className="clamp-2 mt-1 text-caption text-ink-secondary">{hit.preview || '—'}</p>
    </article>
  )
}

function TraceBlock({ trace }: { trace: RagTrace }) {
  const [expanded, setExpanded] = useState(false)
  const basis = trace.basis ?? ''
  const hits = trace.hits ?? []
  const adoptedCount = hits.filter((hit) => isAdopted(hit, basis)).length
  const maxScore = hits.reduce((max, hit) => Math.max(max, hit.score), 0)
  const hasScore = hits.some((hit) => hit.score > 0)

  const summary = hits.length === 0
    ? '未命中条款'
    : hasScore
      ? `命中 ${hits.length} 条 · 最高 ${maxScore.toFixed(2)} · 采纳 ${adoptedCount} 条`
      : `命中 ${hits.length} 条 · 分数未记录（历史数据）· 采纳 ${adoptedCount} 条`

  return (
    <div className="mt-3">
      <p className="mono text-mono text-ink-tertiary">
        {trace.node || '—'} · {trace.location || '—'} · {summary}
      </p>

      {/* 判据块：人话结论在前 */}
      {basis ? (
        <div className="mt-2 border-l-2 border-line-strong bg-surface-2 px-3 py-2">
          <button
            type="button"
            aria-expanded={expanded}
            onClick={() => setExpanded((value) => !value)}
            className="flex w-full items-baseline justify-between gap-2"
          >
            <span className="text-subhead text-ink-primary">判据</span>
            <span className="mono text-mono text-ink-tertiary">{expanded ? '收起 ▴' : '展开 ▾'}</span>
          </button>
          <RichText text={basis} className={cn('mt-1', expanded ? '' : 'clamp-4')} />
        </div>
      ) : null}

      {hits.length === 0 ? (
        <p className="mt-2 text-caption text-ink-tertiary">
          这一步没有检索记录，判定只依据表单字段。
        </p>
      ) : (
        <div className="mt-2 flex flex-col gap-2">
          {hits.map((hit, index) => (
            <ClauseCard
              key={`${hit.clause_no}-${index}`}
              hit={hit}
              adopted={isAdopted(hit, basis)}
              maxScore={maxScore}
            />
          ))}
        </div>
      )}
    </div>
  )
}

export function RagEvidence({
  traces,
  loading,
  errorText,
  pausedBeforeN3 = false,
}: {
  traces: RagTrace[]
  loading: boolean
  errorText?: string
  /**
   * 单据在 N1 就被拦下（暂停且事件里没有任何 `N3.*`）→ 制度检索**永远不会**发生。
   * 只能由页面按数据算出来（见 `CaseDetailPage`），组件里禁止自己推。
   */
  pausedBeforeN3?: boolean
}) {
  return (
    <section className="flex min-h-0 flex-col" aria-label="命中条款">
      <SectionTitle aside={traces.length > 0 ? `${traces.length} 次检索` : undefined}>命中条款</SectionTitle>

      <div className="scroll-region mt-1 min-h-0 flex-1 pr-2" tabIndex={0} role="region" aria-label="命中条款">
        {loading ? <Reading active /> : null}
        {errorText ? <p className="text-caption text-feedback-danger">{errorText}</p> : null}

        {!loading && traces.length === 0 ? (
          <div className="mt-2">
            {pausedBeforeN3 ? (
              <EmptyBlock
                title="这个节点没有检索过条款"
                description="单据在 N1 行程就被拦下了，制度检索永远不会发生在这张单上。"
              />
            ) : (
              <EmptyBlock
                title="还没有检索记录"
                description="N3 调用 explain_rule 时才会检索制度条款。这张单还没走到那一步。"
              />
            )}
          </div>
        ) : null}

        {traces.map((trace, index) => (
          <TraceBlock key={`${trace.node}-${trace.created_at}-${index}`} trace={trace} />
        ))}
      </div>
    </section>
  )
}
