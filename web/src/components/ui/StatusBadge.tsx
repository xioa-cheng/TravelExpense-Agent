/**
 * 状态徽章：7 个状态三种形态，视觉规格见视觉 §5.1。
 * 形态差异（实心 / 描边 / 虚线 / 淡底）才是语义载体，颜色只是辅助——
 * 投屏偏色时仍能区分，这是本组件存在的理由。
 */

import type { ReactNode } from 'react'

import { statusVisual } from '../../lib/status'
import { cn } from '../../lib/format'

interface StatusBadgeProps {
  status: string
  /** 暂停态允许跟一段成因（12px tertiary，最多 12 字） */
  note?: string
  /** 状态刚变过：播一次 120ms 描边闪（唯一允许的动效） */
  flash?: boolean
  className?: string
}

export function StatusBadge({ status, note, flash, className }: StatusBadgeProps) {
  const visual = statusVisual(status)
  return (
    <span className={cn('inline-flex items-baseline gap-2', className)}>
      <span className={cn(visual.badge, flash && 'badge-flash')}>{status}</span>
      {note ? (
        <span className="text-micro font-normal text-ink-tertiary truncate-1 max-w-[12ch]" title={note}>
          {note}
        </span>
      ) : null}
    </span>
  )
}

/** W3（卡住了，等你）行级 2px 左色条：打印 / 色弱 / 投影偏色时仍能定位这张单 */
export function StatusRowBar({ status }: { status: string }) {
  const visual = statusVisual(status)
  if (!visual.bar) return null
  return <span aria-hidden="true" className={cn('absolute left-0 top-0 h-full w-[2px]', visual.bar)} />
}

/** 时间线 / 结果块里的小徽章位置（用于把状态色当填充色，而不是做按钮） */
export function StatusDot({ status, children }: { status: string; children?: ReactNode }) {
  const visual = statusVisual(status)
  return <span className={cn('inline-block h-2 w-2 rounded-sm', visual.node)}>{children}</span>
}
