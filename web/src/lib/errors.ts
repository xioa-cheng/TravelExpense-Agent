/**
 * 错误码 → 界面表现的唯一映射模块（契约 §5 / ux §4.3）。
 *
 * 三条硬规则：
 * 1. **code 用真实值**：`role_mismatch` 是 403（不是 409）、`NoActiveAsk` 的码是
 *    `case_closed`、另有 `case_busy` / `already_answered` / `invalid_action` 三个
 *    契约没列但一定会遇到的。
 * 2. **403 不说"重试"**，说"该找谁"——它意味着这个动作不该由你点。
 * 3. **禁用词**：`操作失败`、`请稍后重试`、`系统异常`、`未知错误`、`暂无数据`、
 *    `加载失败`、`网络错误`。每条文案都要说清"发生了什么 + 现在能做什么"。
 */

import { ApiError } from '../api/client'

export type NoteTone = 'danger' | 'warn' | 'info'

export interface ErrorInfo {
  code: string
  tone: NoteTone
  /** 正文：一行说清发生了什么 */
  message: string
  /** 12px 辅助说明（可为空） */
  hint?: string
  /** 静默重取详情（409 家族是正常竞态，不是 bug） */
  refresh?: boolean
  /** case_busy：1.5s 后自动重试一次 */
  retryBusy?: boolean
}

/** 行内条 / 风险条的视觉三档（bar / bg / fg），与 §4.4 表一致 */
export const TONE_CLASS: Record<NoteTone, { wrap: string; bar: string; text: string }> = {
  danger: {
    wrap: 'bg-feedback-danger-bg text-risk-high-fg',
    bar: 'bg-feedback-danger',
    text: 'text-risk-high-fg',
  },
  warn: {
    wrap: 'bg-feedback-warn-bg text-risk-mid-fg',
    bar: 'bg-feedback-warning',
    text: 'text-risk-mid-fg',
  },
  info: {
    wrap: 'bg-accent-wash text-feedback-info',
    bar: 'bg-feedback-info',
    text: 'text-feedback-info',
  },
}

/**
 * 把任意异常翻译成可展示的信息。
 * `myRoleName` 用于 403 的辅助行（"你的角色：财务审核员"）。
 */
export function describeError(err: unknown, ctx: { myRoleName?: string } = {}): ErrorInfo {
  if (!(err instanceof ApiError)) {
    return {
      code: 'unexpected',
      tone: 'danger',
      message: '这次请求没走完，页面状态可能不是最新的。',
      hint: err instanceof Error ? err.message : String(err),
      refresh: true,
    }
  }

  const expected = err.expected

  switch (err.code) {
    case 'network_error':
      return {
        code: err.code,
        tone: 'warn',
        message: '连不上后端（127.0.0.1:8000）。',
        hint: '检查后端是否在跑；这个演示没有做代理，是直连的。',
      }

    case 'missing_identity':
      return {
        code: err.code,
        tone: 'warn',
        message: '先选一个演示身份。所有请求都要带身份头，没身份就查不到任何单据。',
        hint: 'X-Employee-Id / X-User-Id / X-Role',
      }

    case 'case_not_found':
      return {
        code: err.code,
        tone: 'danger',
        message: '单据不存在或你无权查看。',
        hint: '如果刚切过身份，这张单可能不在新身份能看到的范围里。',
      }

    case 'role_mismatch':
      return {
        code: err.code,
        tone: 'danger',
        message: `这张单现在该由「${expected?.role ?? '另一个岗位'}」作答，不在你的待办里。`,
        hint: ctx.myRoleName ? `你的角色：${ctx.myRoleName}` : undefined,
      }

    case 'state_conflict':
      return {
        code: err.code,
        tone: 'danger',
        message: '这张单刚被别人推进了，已经刷新到最新状态。',
        hint: expected ? `现在卡在 ${expected.node} · 该 ${expected.role} 作答` : undefined,
        refresh: true,
      }

    case 'case_closed':
      return {
        code: err.code,
        tone: 'info',
        message: '这张单已经走完了，没有待你作答的问题。',
        refresh: true,
      }

    case 'case_busy':
      return {
        code: err.code,
        tone: 'warn',
        message: '另一个人正在提交这张单。1.5 秒后自动重试一次。',
        hint: '对方还没提交完，可以点「刷新」看最新状态。',
        retryBusy: true,
      }

    case 'already_answered':
      return {
        code: err.code,
        tone: 'warn',
        message: '这张单在你提交之前已经被答过了，已经刷新到最新状态。',
        hint: '同一张单同一个问题只接受一个答案。',
        refresh: true,
      }

    case 'invalid_action':
      return {
        code: err.code,
        tone: 'danger',
        message: '按钮和当前节点对不上了，已经刷新成最新的按钮。',
        hint: '（前端动作白名单比后端旧）',
        refresh: true,
      }

    case 'duplicate_case':
      return {
        code: err.code,
        tone: 'warn',
        message: '这个单号已经被人用过了，换一个。',
        hint: '建议留空，系统会自动取号。',
      }

    case 'runtime_not_ready':
    case 'id_allocation_failed':
      return {
        code: err.code,
        tone: 'danger',
        message: '后端还没就绪。',
        hint: '服务刚启动或正在重启，等 3 秒再试。',
      }

    case 'state_conflict_no_code':
      return {
        code: err.code,
        tone: 'warn',
        message: '上一轮还在处理，等它说完。',
      }

    default:
      // 兜底：把后端的真实 code 与 detail 原样带出来，绝不写"未知错误"。
      // 客服的 409 就落在这一支（后端只返回 detail，没有 code）。
      if (err.status === 409) {
        return {
          code: err.code,
          tone: 'warn',
          message: '上一轮还在处理，等它说完。',
          hint: err.detail,
        }
      }
      return {
        code: err.code,
        tone: 'danger',
        message: err.detail || `后端拒绝了这次请求（HTTP ${err.status}）。`,
        hint: `code: ${err.code}`,
        refresh: err.status >= 500,
      }
  }
}
