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

/**
 * 会话本地存档（演示用，不动后端）。
 *
 * 后端 cs.db 里 760 条会话一直在，丢的只是前端"看得见"：点新会话直接清空屏幕，
 * 且没有会话列表。这里按 identitySig 分键存 localStorage，做到刷新可恢复、
 * 新会话后能切回旧的。按身份隔离沿用后端"换人看不到别人会话"的语义。
 */
interface SavedConv {
  id: string
  firstQuestion: string
  updatedAt: number
  sessionId: string | null
  turns: Turn[]
  markers: Marker[]
  contextCase: string[]
}

interface KefuStore {
  activeId: string
  conversations: SavedConv[]
}

interface ConvData {
  convId: string
  turns: Turn[]
  markers: Marker[]
  sessionId: string | null
  contextCase: string[]
  history: SavedConv[]
}

const STORE_LIMIT = 20
const storeKey = (sig: string) => `remit.kefu.store.${sig}`
const newConvId = () => `conv-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`

function readStore(sig: string): KefuStore | null {
  if (!sig || sig === 'none') return null
  try {
    const raw = localStorage.getItem(storeKey(sig))
    if (!raw) return null
    const parsed = JSON.parse(raw) as KefuStore
    return Array.isArray(parsed?.conversations) ? parsed : null
  } catch {
    return null
  }
}

function makeActive(d: ConvData): SavedConv {
  return {
    id: d.convId,
    firstQuestion: d.turns.find((t) => !t.pending)?.question ?? '',
    updatedAt: Date.now(),
    sessionId: d.sessionId,
    // 不落"正在核查"的瞬时态，否则刷新后会永远卡在 pending
    turns: d.turns.filter((t) => !t.pending),
    markers: d.markers,
    contextCase: d.contextCase,
  }
}

function persistStore(sig: string, d: ConvData) {
  if (!sig || sig === 'none') return
  const store: KefuStore = {
    activeId: d.convId,
    conversations: [makeActive(d), ...d.history.filter((c) => c.id !== d.convId)].slice(0, STORE_LIMIT),
  }
  try {
    localStorage.setItem(storeKey(sig), JSON.stringify(store))
  } catch {
    // 隐私模式下 localStorage 会抛：不影响本次对话，忽略
  }
}

export function AssistantPage() {
  const { requestIdentity, identitySig } = useSession()
  const [turns, setTurns] = useState<Turn[]>([])
  const [markers, setMarkers] = useState<Marker[]>([])
  const [draft, setDraft] = useState('')
  const [sessionId, setSessionId] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [inline, setInline] = useState<string | null>(null)
  const [contextCase, setContextCase] = useState<string[]>([])
  const [history, setHistory] = useState<SavedConv[]>([])
  const [activeId, setActiveId] = useState<string>(() => newConvId())
  const listRef = useRef<HTMLDivElement>(null)
  // 存档用的最新快照：用 ref 跟着 state 走，避免把 turns 等塞进 effect 依赖导致反复存档
  const snapshot = useRef<ConvData>({ convId: activeId, turns: [], markers: [], sessionId: null, contextCase: [], history: [] })
  snapshot.current = { convId: activeId, turns, markers, sessionId, contextCase, history }
  // 当前屏幕上的会话"属于哪个身份"的存档。用它区分"身份切换"和"数据变化"两种触发。
  const storedSig = useRef<string | null>(null)

  // 一个 effect 管两件事，避免多 effect 竞态：
  //   · 身份变了 → 先把旧会话落盘到旧身份名下，再恢复新身份的会话（按身份隔离）
  //   · 身份没变 → 数据每次变化都自动存档（刷新可恢复）
  useEffect(() => {
    if (storedSig.current !== identitySig) {
      if (storedSig.current && storedSig.current !== 'none') {
        persistStore(storedSig.current, snapshot.current)
      }
      storedSig.current = identitySig
      const store = readStore(identitySig)
      const active = store
        ? (store.conversations.find((c) => c.id === store.activeId) ?? store.conversations[0])
        : null
      if (active) {
        setActiveId(active.id)
        setTurns(active.turns)
        setMarkers(active.markers)
        setSessionId(active.sessionId)
        setContextCase(active.contextCase)
        setHistory(store!.conversations.filter((c) => c.id !== active.id))
      } else {
        setActiveId(newConvId())
        setTurns([])
        setMarkers([])
        setSessionId(null)
        setContextCase([])
        setHistory([])
      }
      return
    }
    persistStore(identitySig, snapshot.current)
  }, [identitySig, turns, markers, sessionId, contextCase, history, activeId]) // eslint-disable-line react-hooks/exhaustive-deps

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

  // 切回一条历史会话：当前会话先落进历史，再把目标会话读到屏幕。
  const openConv = (target: SavedConv) => {
    const current = makeActive(snapshot.current)
    const nextHistory = [current, ...history.filter((c) => c.id !== target.id && c.id !== current.id)]
    setHistory(nextHistory)
    setActiveId(target.id)
    setTurns(target.turns)
    setMarkers(target.markers)
    setSessionId(target.sessionId)
    setContextCase(target.contextCase)
    setInline(null)
    window.setTimeout(() => listRef.current?.scrollTo({ top: 0 }), 30)
  }

  // 新会话：把当前会话存进历史，屏幕清空起一页新的（不再让记录直接消失）
  const startNewConv = () => {
    if (turns.length > 0 || markers.length > 0) {
      const current = makeActive(snapshot.current)
      setHistory([current, ...history.filter((c) => c.id !== current.id)].slice(0, STORE_LIMIT - 1))
    }
    setActiveId(newConvId())
    setTurns([])
    setMarkers([])
    setSessionId(null)
    setContextCase([])
    setInline(null)
  }

  return (
    <FlowPage>
      <div className="mx-auto max-w-[840px]">
        <div className="flex items-baseline justify-between">
          <h1 tabIndex={-1} className="text-title text-ink-primary">客服对话</h1>
          <span className="mono text-mono text-ink-tertiary">
            agent: check · project: kefu · 会话 {sessionId ?? '新会话'}
            {history.length > 0 ? ` · 历史 ${history.length}` : ''}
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
        <div className="mt-2 flex items-center gap-4">
          <TextLink onClick={startNewConv}>新会话</TextLink>
          <span className="text-caption text-ink-tertiary">切新会话后可在下面切回旧的，刷新页面也不会丢</span>
        </div>

        {history.length > 0 ? (
          <div className="mt-4">
            <p className="mono text-mono text-ink-tertiary">历史会话（本机保存，按身份隔离）</p>
            <ul className="mt-2 space-y-1">
              {history.map((conv) => (
                <li key={conv.id}>
                  <button
                    type="button"
                    onClick={() => openConv(conv)}
                    className="flex w-full items-baseline justify-between rounded-sm border border-line-subtle bg-surface px-3 py-2 text-left text-caption text-ink-secondary hover:bg-hover"
                  >
                    <span className="min-w-0 flex-1 truncate">
                      {conv.firstQuestion || '（空会话）'}
                      <span className="mono ml-2 text-mono text-ink-tertiary">
                        {conv.turns.length} 轮 · {conv.sessionId ?? '未开始'}
                      </span>
                    </span>
                    <span className="mono ml-2 shrink-0 text-mono text-ink-tertiary">
                      {new Date(conv.updatedAt).toLocaleString('zh-CN')}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
    </FlowPage>
  )
}
