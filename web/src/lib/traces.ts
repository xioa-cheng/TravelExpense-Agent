/**
 * 工具轨迹的派生逻辑（视觉 §5.3 / ux §2.6）。
 *
 * 三件实测决定的事，全在这一个模块里，避免页面各算一套：
 * 1. `ToolTraceItem` **没有 node 字段**，前端无法区分 N3 与 N5 的行 → 只能按
 *    `created_at` 分批，默认只渲染最近一批（否则"3 轮"这个数字数不清）。
 * 2. `result_summary` 永远是单键 `{text}` → 只取 text，**禁止 JSON.stringify**。
 * 3. `FINISH` 是模型的「结束判定」，不是第 5 个工具；它的 text 是空串。
 */

import type { ToolTrace } from '../api/types'

export interface TraceBatch {
  /** 本批行（按 created_at 升序） */
  rows: ToolTrace[]
  /** 本批开始时间（批次标用） */
  startedAt: string
}

const BATCH_GAP_MS = 60_000

/** 按 `created_at` 分批：相邻行间隔 > 60s，或 `round` 回退到更小值，即开新批 */
export function batchTraces(rows: ToolTrace[]): TraceBatch[] {
  const batches: TraceBatch[] = []
  for (const row of rows) {
    const last = batches[batches.length - 1]
    if (!last) {
      batches.push({ rows: [row], startedAt: row.created_at })
      continue
    }
    const prev = last.rows[last.rows.length - 1]
    const gap = Date.parse(row.created_at) - Date.parse(prev.created_at)
    const roundBack = row.round < prev.round
    if (roundBack || (Number.isFinite(gap) && gap > BATCH_GAP_MS)) {
      batches.push({ rows: [row], startedAt: row.created_at })
    } else {
      last.rows.push(row)
    }
  }
  return batches
}

/** 只渲染最近一批；批次数 > 1 时界面加一枚"共 N 次判定"chip（不可点） */
export function latestBatch(rows: ToolTrace[]): { batch: TraceBatch | null; batchCount: number } {
  const batches = batchTraces(rows)
  return { batch: batches.length > 0 ? batches[batches.length - 1] : null, batchCount: batches.length }
}

/** `result_summary` 的单键 text。取不到时返回空串（不 stringify 整个对象） */
export function resultText(row: ToolTrace): string {
  const text = row.result_summary.text
  return typeof text === 'string' ? text : ''
}

/** 每行展示的摘要：取 text 的第一段，且不超过 `maxChars`（ux §2.6 决策 2） */
export function resultSummaryLine(row: ToolTrace, maxChars = 34): string {
  const text = resultText(row)
  if (!text) return ''
  const first = text.split('\n')[0].trim()
  return first.length > maxChars ? `${first.slice(0, maxChars)}…` : first
}

export const isFinish = (row: ToolTrace): boolean => row.tool_name === 'FINISH'

export const isFailed = (row: ToolTrace): boolean => row.tool_name === 'DECISION_FAILED'

/** 工具执行失败：唯一允许的文本着色（降级路径必须被看见） */
export const isToolError = (row: ToolTrace): boolean => resultText(row).startsWith('工具执行失败')

export interface BatchSummary {
  /** `R1–R3 · 3 轮` */
  roundsText: string
  /** 本轮真正调了工具的次数（行数 − FINISH 行数 − DECISION_FAILED 行数） */
  toolCalls: number
  /** 末行工具名：`FINISH` / `DECISION_FAILED` / 其他 */
  lastTool: string
  /** 末行是否为空结果的结束判定 */
  lastIsFinish: boolean
  /** 轮次进度标：该轮是否真的调了工具（有非空 text 的行） */
  roundMarks: Array<{ round: number; used: boolean }>
}

export function summarizeBatch(batch: TraceBatch | null): BatchSummary {
  if (!batch || batch.rows.length === 0) {
    return { roundsText: '—', toolCalls: 0, lastTool: '', lastIsFinish: false, roundMarks: [] }
  }
  const rows = batch.rows
  const rounds = rows.map((row) => row.round)
  const min = Math.min(...rounds)
  const max = Math.max(...rounds)
  const roundList: number[] = []
  for (let round = min; round <= max; round += 1) roundList.push(round)

  return {
    roundsText: min === max ? `R${min} · ${roundList.length} 轮` : `R${min}–R${max} · ${roundList.length} 轮`,
    // FINISH（结束判定）与 DECISION_FAILED（降级行）都不是工具调用：这个数字印在 chip 上，
    // 观众会逐行数，多算一行就是当场打脸。
    toolCalls: rows.filter((row) => !isFinish(row) && !isFailed(row)).length,
    lastTool: rows[rows.length - 1].tool_name,
    lastIsFinish: isFinish(rows[rows.length - 1]),
    roundMarks: roundList.map((round) => ({
      round,
      // 该轮只要有任意一行带非空 text，就算"真的调了工具"；FINISH 轮必然空心
      used: rows.some((row) => row.round === round && resultText(row).length > 0),
    })),
  }
}

/** 工具名的中文注解；未在表内的**原样显示**，不加"未知" */
export const TOOL_LABEL: Record<string, string> = {
  check_missing: '缺件检查',
  check_project: '项目归属核对',
  check_duplicate: '重复票据比对',
  check_standard: '标准比对',
  explain_rule: '制度解释（RAG）',
  FINISH: '主动收尾',
  DECISION_FAILED: '决策失败（降级）',
}

export function toolLabel(toolName: string): string {
  return TOOL_LABEL[toolName] ?? toolName
}
