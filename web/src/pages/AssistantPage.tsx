/**
 * P5 客服对话 `/assistant`（ux §3-P5）。
 *
 * 要表达"这是另一个智能体"而不喧宾夺主，只靠三处**文字**，不加任何视觉装饰：
 * 页头 `agent: check · project: kefu`、每轮元信息里的 `RUN-` 前缀（审批页永远是
 * `case.xxx`，两个前缀不同就是"两套 trace"最省字的证据）、以及顶栏观测条的 `trace: kefu`。
 *
 * 客服与审批页视觉上必须**完全同族**，否则观众会以为是两个产品：所以这里没有头像、
 * 没有气泡、没有渐变——回答卡的排版与 P4 的「判据」块同源。
 */

import { useEffect, useRef, useState } from 'react'

import { askCheck } from '../api/client'
import type { AskResponse } from '../api/types'
import { ApiError } from '../api/client'
import { cn } from '../lib/format'
import { recordKefuTurn } from '../lib/observability'
import { useSession } from '../hooks/useSession'
import { RichText } from '../components/case/RichText'
import { Button, TextLink } from '../components/ui/Button'
import { INPUT_CLASS } from '../components/ui/Field'
import { InlineNote } from '../components/ui/InlineNote'
import { FlowPage } from '../components/shell/AppShell'

const EXAMPLES = ['C001 现在卡在哪一步？', '这张单还差什么材料？', '超标了能按标准报销吗？', '未决事项要谁处理？']

interface Turn {
  id: string
  question: string
  answer?: AskResponse
  pending?: boolean
}

interface Marker {
  id: string
  text: string
}

export function AssistantPage() {
  const { identity, requestIdentity, identitySig } = useSession()
  const [turns, setTurns] = useState<Turn[]>([])
  const [markers, setMarkers] = useState<Marker[]>([])
  const [draft, setDraft] = useState('')
  const [sessionId, setSessionId] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [inline, setInline] = useState<string | null>(null)
  const [contextCase, setContextCase] = useState<string[]>([])
  const listRef = useRef<HTMLDivElement>(null)
  const lastIdentity = useRef(identitySig)

  // 切换身份：会话记忆按 owner + session 隔离，切人等于换人 → 会话重置，
  // 但历史消息**保留在屏幕上**，只加一条标记（ux §3-P5-8）
  useEffect(() => {
    if (lastIdentity.current === identitySig) return
    lastIdentity.current = identitySig
    setSessionId(null)
    setContextCase([])
    setMarkers((prev) => [
      ...prev,
      { id: `switch-${Date.now()}`, text: `已切换到 ${identity?.name ?? '新身份'}，客服会话已重置` },
    ])
  }, [identitySig, identity])

  const send = async (raw?: string) => {
    const question = (raw ?? draft).trim()
    if (!question || busy || !requestIdentity) return
    const id = `turn-${Date.now()}`
    setTurns((prev) => [...prev, { id, question, pending: true }])
    setDraft('')
    setBusy(true)
    setInline(null)
    try {
      const response = await askCheck(
        { question, session_id: sessionId },
        { identity: requestIdentity },
      )
      setSessionId(response.session_id)
      setTurns((prev) => prev.map((turn) => (turn.id === id ? { ...turn, answer: response, pending: false } : turn)))
      recordKefuTurn(response.tool_calls, response.elapsed_ms, response.run_id)
      const cases = response.cases.length > 0
        ? response.cases
        : Array.isArray(response.entities.case_nos)
          ? (response.entities.case_nos as string[])
          : []
      setContextCase(cases.slice(0, 2))
      window.setTimeout(() => listRef.current?.scrollTo({ top: listRef.current.scrollHeight }), 30)
    } catch (err) {
      const apiError = err instanceof ApiError ? err : null
      // 客服的 409 **没有 code 字段**（后端直接 HTTPException，body 只有 detail）→ 只能按 status 判
      if (apiError && apiError.status === 409) {
        setInline('上一轮还在处理，等它说完')
        setTurns((prev) => prev.filter((turn) => turn.id !== id))
        window.setTimeout(() => setInline(null), 700)
      } else {
        setInline(apiError ? `${apiError.detail || apiError.code}` : '这一问没走完，可以再问一次')
        setTurns((prev) => prev.filter((turn) => turn.id !== id))
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <FlowPage>
      <div className="mx-auto max-w-[840px]">
        <div className="flex items-baseline justify-between">
          <h1 tabIndex={-1} className="text-title text-ink-primary">客服对话</h1>
          <span className="mono text-mono text-ink-tertiary">
            agent: check · project: kefu · 会话 {sessionId ?? '新会话'}
          </span>
        </div>
        <p className="mt-2 text-caption text-ink-secondary">
          我是客服核查助手，只读不改单。可以说单号让我查状态、查卡点、查缺件，也可以直接问制度。
        </p>

        {contextCase.length > 0 ? (
          <p className="mono mt-2 text-mono text-ink-tertiary">上下文：{contextCase.join('、')}</p>
        ) : null}

        <div className="mt-3 flex flex-wrap gap-2">
          {EXAMPLES.map((example) => (
            <button
              key={example}
              type="button"
              onClick={() => setDraft(example)}
              className="h-8 rounded-sm border border-line bg-surface px-2 text-caption text-ink-secondary hover:bg-hover"
            >
              {example}
            </button>
          ))}
        </div>

        <div
          ref={listRef}
          className="scroll-region mt-4 max-h-[52vh] min-h-[200px] overflow-y-auto border-y border-line-subtle py-3"
          tabIndex={0}
          role="region"
          aria-label="对话记录"
        >
          {turns.length === 0 && markers.length === 0 ? (
            <p className="text-caption text-ink-tertiary">还没有提问。点上面的示例问题，或直接输入。</p>
          ) : null}

          {turns.map((turn) => (
            <div key={turn.id} className="mb-4">
              {/* 用户问题先上屏 */}
              <div className="flex items-baseline gap-2">
                <span className="mono text-mono text-ink-tertiary">问</span>
                <p className="text-body text-ink-primary">{turn.question}</p>
              </div>

              {turn.pending ? (
                <p className="mono mt-2 text-mono text-ink-tertiary">正在核查…</p>
              ) : turn.answer ? (
                <div className="mt-2 border-l-2 border-quote-bar bg-paper px-3 py-2">
                  <RichText text={turn.answer.answer || '（这一轮没有给出正文）'} />
                  <p className="mono mt-2 text-mono text-ink-tertiary">
                    {turn.answer.run_id} · {turn.answer.tool_calls} 次工具 ·{' '}
                    {(turn.answer.elapsed_ms / 1000).toFixed(1)}s · {turn.answer.evidence_ids.length} 条依据
                    {turn.answer.cases.length > 0 ? ` · cases: ${turn.answer.cases.join('、')}` : ''}
                  </p>
                </div>
              ) : null}
            </div>
          ))}

          {markers.map((marker) => (
            <p key={marker.id} className="mono mb-3 text-mono text-feedback-warning">
              {marker.text}
            </p>
          ))}
        </div>

        {inline ? (
          <div className="mt-3">
            <InlineNote tone="warn" message={inline} />
          </div>
        ) : null}

        <form
          className="mt-3 flex items-start gap-2"
          aria-busy={busy}
          onSubmit={(event) => {
            event.preventDefault()
            void send()
          }}
        >
          <input
            className={cn(INPUT_CLASS, 'flex-1')}
            value={draft}
            disabled={busy}
            placeholder="问一句：C001 现在卡在哪一步？"
            aria-label="向客服提问"
            onChange={(event) => setDraft(event.target.value)}
          />
          <Button variant="primary" type="submit" disabled={busy || !draft.trim()}>
            {busy ? '核查中…' : '发送'}
          </Button>
        </form>

        <p className="mt-2 text-mono mono text-ink-tertiary">
          连续追问会沿用同一会话（session_id）。两轮之间至少间隔 2 秒，否则后端会返回"上一轮还在处理"。
        </p>
        <div className="mt-2">
          <TextLink onClick={() => { setTurns([]); setMarkers([]); setSessionId(null); setContextCase([]) }}>
            新会话
          </TextLink>
        </div>
      </div>
    </FlowPage>
  )
}
