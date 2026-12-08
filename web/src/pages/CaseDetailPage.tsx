/**
 * P4 单据详情 `/cases/:id`（ux §2 栅格、§3-P4）。
 *
 * 栅格：事实条通栏 + 三栏 `280 / 1fr / 400`（≥1600）与 `240 / 1fr / 360`（1280~1599）。
 * 右栏纵向切两段：**证据在上、作答在下**，作答面板常驻栏底——按钮只能放在视线路径的
 * 终点，放在中段会抢走证据的注意力。
 *
 * 三个接口并行发，谁先到谁先渲染；详情没到时先用列表/待办带过来的行数据撑住事实条，
 * 这样首帧不是空白。
 *
 * 作答后的更新**绝不跳页**：事实条徽章换、时间线插新事件、作答面板整体替换、
 * 顶部出 success 条 —— "从 核定 变 待项目"发生在观众刚看过的那一行上。
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'

import { getCase, getCaseEvents, getCaseTraces, submitDecision } from '../api/client'
import type { CaseDetail, CaseListItem, EventItem, TodoItem, TracesResponse } from '../api/types'
import { describeError, type ErrorInfo } from '../lib/errors'
import { formatCents, formatDateTime } from '../lib/format'
import { recordMainchainDecision } from '../lib/observability'
import { nodeLabel } from '../lib/nodes'
import { latestBatch } from '../lib/traces'
import { useResource } from '../hooks/useResource'
import { useSession } from '../hooks/useSession'
import { AnswerPanel, type PanelNotice } from '../components/case/AnswerPanel'
import { FactBar } from '../components/case/FactBar'
import { RagEvidence, isAdopted } from '../components/case/RagEvidence'
import { NoPendingBlock, ResultBlock } from '../components/case/ResultBlock'
import { Timeline } from '../components/case/Timeline'
import { ToolTraces } from '../components/case/ToolTraces'
import { TextLink } from '../components/ui/Button'
import { InlineNote } from '../components/ui/InlineNote'
import { ErrorPage, Reading } from '../components/ui/States'
import { FixedPage } from '../components/shell/AppShell'

interface CarriedState {
  listItem?: CaseListItem
  todoItem?: TodoItem
}

export function CaseDetailPage() {
  const { id = '' } = useParams()
  const [params] = useSearchParams()
  const location = useLocation()
  const navigate = useNavigate()
  const { meta, identity, requestIdentity, identitySig, me } = useSession()

  const from = params.get('from') ?? 'cases'
  const carried = (location.state as CarriedState | null) ?? null
  const fallback = carried?.todoItem ?? carried?.listItem ?? null

  const keySuffix = `${id}:${identitySig}`

  const detail = useResource<CaseDetail>(
    requestIdentity ? `case:${keySuffix}` : null,
    (signal) => getCase(id, { identity: requestIdentity, signal }),
    { enabled: Boolean(requestIdentity) && Boolean(id) },
  )
  const events = useResource<EventItem[]>(
    requestIdentity ? `events:${keySuffix}` : null,
    (signal) => getCaseEvents(id, { identity: requestIdentity, signal }),
    { enabled: Boolean(requestIdentity) && Boolean(id) },
  )
  const traces = useResource<TracesResponse>(
    requestIdentity ? `traces:${keySuffix}` : null,
    (signal) => getCaseTraces(id, { identity: requestIdentity, signal }),
    { enabled: Boolean(requestIdentity) && Boolean(id) },
  )

  const [submitting, setSubmitting] = useState(false)
  const [inlineError, setInlineError] = useState<ErrorInfo | null>(null)
  const [notice, setNotice] = useState<PanelNotice | null>(null)
  const [flash, setFlash] = useState(false)
  const retryRef = useRef(false)

  /** 详情已到 → 以服务端的 pending 为准；没到 → 用待办箱带过来的 pending 先渲染按钮 */
  const pending = detail.data ? detail.data.pending : (carried?.todoItem?.pending ?? null)
  const status = detail.data?.status ?? fallback?.status ?? ''
  const terminal = detail.data ? detail.data.pending === null : false

  /**
   * 暂停**且**事件里没有任何 `N3.*` → 单据在 N1 就被拦下，N3 的轨迹与检索永远不会发生。
   * 空态文案据此把"还没到"改成"永远不会到"。
   *
   * 必须带事件判断：暂停于 N6 追加未批准的单是经过 N3 的（有轨迹，不进空态），
   * 只看 `status === '暂停'` 会把它们一起说成"没经过 N3"。这个值只能由数据算。
   *
   * 第一个条件是"事件请求已经回来过"：`useResource` 的 `data` 初值是 `null`，没回来时
   * 不能把空数组当成"确实没有 N3 事件"，否则慢网上会先闪一下"永远不会到"再变成
   * "还没走到"。放在最前面短路，读代码的人一眼能看到这层前提。
   */
  const pausedBeforeN3 =
    events.data !== null &&
    status === '暂停' &&
    !events.data.some((event) => event.event_type.startsWith('N3.'))

  const roleMismatch = inlineError?.code === 'role_mismatch'

  // 切换身份 / 换单据：清掉上一个单据留下的行内条
  useEffect(() => {
    setInlineError(null)
    setNotice(null)
    retryRef.current = false
  }, [keySuffix])

  const refreshAll = useCallback(() => {
    detail.refresh()
    events.refresh()
    traces.refresh()
  }, [detail, events, traces])

  // Alt+R 重取当前页数据（ux §8.2）；Alt+1..4 跳到三个滚动区与作答面板
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (!event.altKey) return
      const key = event.key.toLowerCase()
      if (key === 'r') {
        event.preventDefault()
        refreshAll()
        return
      }
      const target: Record<string, string> = {
        '1': '[aria-label="审批时间线"]',
        '2': '[aria-label="模型判定轨迹"]',
        '3': '[aria-label="命中条款"]',
        '4': '#answer-panel',
      }
      const selector = target[event.key]
      if (!selector) return
      event.preventDefault()
      const node = document.querySelector<HTMLElement>(selector)
      node?.focus()
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [refreshAll])

  const onSubmit = async (action: string, fields: Record<string, unknown>, note: string) => {
    if (!pending || !requestIdentity) return
    setSubmitting(true)
    setInlineError(null)
    setNotice(null)
    const previousNode = pending.node
    try {
      const next = await submitDecision(
        id,
        { node: pending.node, role: pending.role, action, fields, note },
        { identity: requestIdentity },
      )
      // ① 事实条与面板原地换
      detail.setData(next)
      // ② 时间线 / 轨迹静默重取（不显示 loading）
      events.refresh()
      traces.refresh()
      // ③ 唯一允许的动效：徽章描边闪一次
      setFlash(true)
      window.setTimeout(() => setFlash(false), 150)
      recordMainchainDecision(id, action)

      if (next.pending === null) {
        setNotice({
          tone: 'info',
          message: `这张单已结束：${next.status}${next.approved_amount_cents !== null ? ` ${formatCents(next.approved_amount_cents)}` : ''}`,
          hint: '金额、时间线、判定依据都保留在这一页，可以继续讲。',
        })
      } else if (next.pending.node !== previousNode) {
        setNotice({
          tone: 'info',
          message: `已提交：${nodeLabel(previousNode)} · ${action}。这张单轮到「${next.pending.role}」处理了。`,
          hint: `现在卡在 ${next.pending.node}，问题：${next.pending.question}`,
        })
      } else {
        setNotice({
          tone: 'info',
          message: `已提交。这张单还需要「${next.pending.role}」继续处理。`,
          hint: `同一个节点换了作答岗位：${next.pending.node} · ${next.pending.role}`,
        })
      }
      retryRef.current = false
    } catch (err) {
      const info = describeError(err, { myRoleName: identity?.role_name })
      setInlineError(info)
      if (info.refresh) {
        // 静默重取，不转圈：竞态是正常业务，不是 bug
        detail.refresh()
        events.refresh()
      }
      if (info.retryBusy && !retryRef.current) {
        // case_busy：1.5 秒后自动重试一次
        retryRef.current = true
        window.setTimeout(() => {
          void onSubmit(action, fields, note)
        }, 1500)
      }
    } finally {
      setSubmitting(false)
    }
  }

  /* ── 整页错误态：404 / 503 / 网络 ── */
  const fatal = detail.error
  if (fatal) {
    const info = describeError(fatal, { myRoleName: identity?.role_name })
    if (fatal.status === 404) {
      return (
        <FixedPage>
          <ErrorPage
            title="单据不存在或你无权查看"
            description="如果刚切过身份，这张单可能不在新身份能看到的范围里。"
            footnote={`${id} · code: ${fatal.code}`}
            action={{ label: '回我的单据', onClick: () => navigate('/cases') }}
          />
        </FixedPage>
      )
    }
    return (
      <FixedPage>
        <ErrorPage
          title={info.message}
          description={info.hint ?? '等 3 秒再试。'}
          footnote={`code: ${fatal.code}`}
          action={{ label: '重试', onClick: refreshAll }}
        />
      </FixedPage>
    )
  }

  const tracesData = traces.data
  const { batch, batchCount } = latestBatch(tracesData?.tool_traces ?? [])

  const firstClause = (() => {
    for (const trace of tracesData?.rag_traces ?? []) {
      const hit = trace.hits.find((item) => isAdopted(item, trace.basis ?? ''))
      if (hit) return hit.clause_no
    }
    return null
  })()

  return (
    <FixedPage>
      <div className="pt-4">
        <div className="flex items-center justify-between">
          <TextLink onClick={() => navigate(from === 'inbox' ? '/inbox' : '/cases')}>
            ← {from === 'inbox' ? '待办箱' : '我的单据'}
          </TextLink>
          <span className="mono text-mono text-ink-tertiary">
            GET /cases/{id} · /events · /traces
          </span>
        </div>
        <FactBar detail={detail.data} fallback={fallback} flash={flash} />
      </div>

      {me?.scope.is_empty ? (
        <div className="mt-3">
          <InlineNote
            tone="warn"
            message="这个身份没有配置数据范围。"
            hint={`scope.is_empty = true · role = ${me.role_code || me.role}`}
          />
        </div>
      ) : null}

      <div className="mt-6 grid min-h-0 flex-1 grid-cols-detail-l gap-6 2xl:grid-cols-detail">
        {/* 左栏：审批时间线（按需层，最左且最窄） */}
        <div className="card min-h-0 p-5">
          <Timeline
            events={events.data ?? []}
            pending={pending}
            status={status}
            loading={events.loading}
            errorText={events.error ? `时间线没读出来：${events.error.detail || events.error.code}` : undefined}
          />
        </div>

        {/* 中栏：模型判定轨迹（台词 1 的落点） */}
        <div className="card min-h-0 p-5">
          <ToolTraces
            batch={batch}
            batchCount={batchCount}
            loading={traces.loading}
            pausedBeforeN3={pausedBeforeN3}
            errorText={traces.error ? `轨迹没读出来：${traces.error.detail || traces.error.code}` : undefined}
          />
        </div>

        {/* 右栏：上段证据（唯一常滚的区），下段作答（常驻） */}
        <div className="card grid min-h-0 grid-rows-[minmax(0,1fr)_auto] p-5">
          <RagEvidence
            traces={tracesData?.rag_traces ?? []}
            loading={traces.loading}
            pausedBeforeN3={pausedBeforeN3}
            errorText={undefined}
          />

          {/* 作答面板高度按 ux §2.1 定死：≥1600 时 360~470，1280~1599 时 340~450。
              裁掉按钮是 P4 唯一不可接受的失败，所以这里给 max-height + 内部滚动。 */}
          <div
            className="mt-4 min-h-0 max-h-[min(470px,40vh)] overflow-hidden"
            id="answer-panel"
            tabIndex={-1}
          >
            {pending ? (
              <AnswerPanel
                pending={pending}
                meta={meta}
                status={status}
                myRoleName={identity?.role_name ?? ''}
                firstClause={firstClause}
                estimatedCents={detail.data?.estimated_cost_cents ?? fallback?.estimated_cost_cents ?? null}
                submitting={submitting}
                locked={roleMismatch}
                inlineError={inlineError}
                notice={notice}
                onSubmit={onSubmit}
                onRefresh={refreshAll}
                onOpenInbox={() => navigate('/inbox')}
              />
            ) : detail.loading ? (
              <Reading active />
            ) : terminal && detail.data ? (
              <ResultBlock
                detail={detail.data}
                onBackInbox={() => navigate('/inbox')}
                onNext={() => navigate('/inbox')}
              />
            ) : (
              <NoPendingBlock onRefresh={refreshAll} />
            )}
          </div>
        </div>
      </div>

      <div className="flex items-center justify-between py-3">
        <span className="mono text-mono text-ink-tertiary">
          更新 {formatDateTime(detail.data?.updated_at ?? fallback?.updated_at ?? '')}
        </span>
        <span className="mono text-mono text-ink-tertiary">
          Alt+1 时间线 · Alt+2 轨迹 · Alt+3 条款 · Alt+4 作答 · Alt+R 刷新
        </span>
      </div>
    </FixedPage>
  )
}
