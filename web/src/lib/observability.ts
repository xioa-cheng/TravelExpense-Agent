/**
 * 顶栏观测条的共享状态（ux §1.1）。
 *
 * 只做展示、不做深链——契约 §8 台词 4 要表达的正是"两条 trace 各在各的 project 里"，
 * **能跳过去看就说明它们其实混在一起了**。所以这里只有字符串，没有路由。
 * 数据全部来自前端已收到的响应，不需要新接口：
 * - 主链路：最近一次 `POST /decisions` 的 `case_id` + `action`
 * - 客服：最近一轮 `/check/ask` 的 `tool_calls` + `elapsed_ms`
 */

import { useSyncExternalStore } from 'react'

export type TraceDomain = 'mainchain' | 'kefu' | null

interface ObservabilityState {
  mainchain: { caseId: string; action: string } | null
  kefu: { toolCalls: number; elapsedMs: number; runId: string } | null
}

let state: ObservabilityState = { mainchain: null, kefu: null }
const listeners = new Set<() => void>()

function emit() {
  for (const listener of listeners) listener()
}

export function recordMainchainDecision(caseId: string, action: string) {
  state = { ...state, mainchain: { caseId, action } }
  emit()
}

export function recordKefuTurn(toolCalls: number, elapsedMs: number, runId: string) {
  state = { ...state, kefu: { toolCalls, elapsedMs, runId } }
  emit()
}

/** 切身份时客服会话重置，主链路 trace 也一起清（否则会看到上一个身份的痕迹） */
export function resetObservability() {
  state = { mainchain: null, kefu: null }
  emit()
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

function getSnapshot(): ObservabilityState {
  return state
}

/** 观测条文案：域由当前路由决定，内容由该域的最近一次响应决定 */
export function useObservabilityText(domain: TraceDomain): string {
  const snapshot = useSyncExternalStore(subscribe, getSnapshot, getSnapshot)

  if (domain === 'kefu') {
    const turn = snapshot.kefu
    if (!turn) return 'trace: kefu'
    const seconds = (turn.elapsedMs / 1000).toFixed(1)
    return `trace: kefu · 本轮 ${turn.toolCalls} 次工具 · ${seconds}s`
  }

  if (domain === 'mainchain') {
    const last = snapshot.mainchain
    if (!last) return 'trace: mainchain'
    return `trace: mainchain · 最近 case.${last.action}:${last.caseId}`
  }

  return 'trace: —'
}
