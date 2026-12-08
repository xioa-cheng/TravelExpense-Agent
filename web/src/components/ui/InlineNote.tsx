/**
 * 行内提示条：作答面板的风险条、409/403 家族的错误条都是这一个规格
 * （h 33px，左侧 3px 实色竖条，淡底，12~13px 文字，最多 2 行）。
 *
 * 错误必须出现在**作答的地方**，所以这里不做全局 toast——投屏上讲解者要扭头去找
 * 角落里的浮层，等于把这句解释丢掉了（ux §4.4）。
 */

import type { ReactNode } from 'react'

import { cn } from '../../lib/format'
import { TONE_CLASS, type NoteTone } from '../../lib/errors'

interface InlineNoteProps {
  tone: NoteTone
  /** 正文（一句话说清发生了什么） */
  message: ReactNode
  /** 12px 辅助行（该找谁 / code / 上一次状态） */
  hint?: ReactNode
  /** 右侧动作槽（如 `刷新` / `去待办箱`） */
  action?: ReactNode
  /** 屏幕阅读器播报级别：致命错误用 alert，其余 polite */
  assertive?: boolean
  className?: string
}

export function InlineNote({ tone, message, hint, action, assertive, className }: InlineNoteProps) {
  const palette = TONE_CLASS[tone]
  return (
    <div
      role={assertive ? 'alert' : 'status'}
      aria-live={assertive ? 'assertive' : 'polite'}
      className={cn('relative flex items-start gap-3 rounded-sm px-3 py-2 min-h-[33px]', palette.wrap, className)}
    >
      <span aria-hidden="true" className={cn('absolute left-0 top-0 h-full w-[3px] rounded-sm', palette.bar)} />
      <div className="pl-1 min-w-0 flex-1">
        <div className="text-caption font-bold">{message}</div>
        {hint ? <div className="text-micro font-normal text-ink-tertiary mt-0.5">{hint}</div> : null}
      </div>
      {action ? <div className="shrink-0">{action}</div> : null}
    </div>
  )
}
