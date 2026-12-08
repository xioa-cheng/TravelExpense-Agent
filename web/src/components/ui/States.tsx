/**
 * 加载 / 空 / 错误三个基础态。
 *
 * 统一纪律：**不用骨架屏**（视觉 §8），首次加载只给一行 `正在读取…`（mono 12，
 * 延迟 400ms 出现，见 useDelayedFlag）；空态必须带"当前视角"，不能只说"暂无数据"。
 */

import type { ReactNode } from 'react'

import { cn } from '../../lib/format'
import { useDelayedFlag } from '../../hooks/useResource'
import { Button } from './Button'

/** 首次加载的占位文字：与最终内容左对齐，不撑高度 */
export function Reading({ active, text = '正在读取…', className }: { active: boolean; text?: string; className?: string }) {
  const show = useDelayedFlag(active, 400)
  if (!show) return null
  return <p className={cn('mono text-mono text-ink-tertiary', className)} aria-live="polite">{text}</p>
}

/** 静默刷新超时提示：右上角 mono 12，不遮挡内容 */
export function Revalidating({ active }: { active: boolean }) {
  if (!active) return null
  return <span className="mono text-mono text-ink-tertiary">刷新中</span>
}

interface EmptyStateProps {
  title: string
  description: ReactNode
  /** 技术脚注（mono 12），例如 `scope.is_empty = true · role = unknown` */
  footnote?: string
  primary?: { label: string; onClick: () => void }
  secondary?: { label: string; onClick: () => void }
  /** A 态：淡黄底 + 左 3px 竖条，长得像"配置提示"而不是"故障" */
  tone?: 'plain' | 'warn'
  className?: string
}

export function EmptyState({
  title,
  description,
  footnote,
  primary,
  secondary,
  tone = 'plain',
  className,
}: EmptyStateProps) {
  return (
    <div
      className={cn(
        'relative flex flex-col items-center justify-center text-center h-[240px] px-6 rounded-md',
        tone === 'warn' ? 'bg-feedback-warn-bg' : 'bg-surface',
        className,
      )}
    >
      {tone === 'warn' ? (
        <span aria-hidden="true" className="absolute left-0 top-0 h-full w-[3px] rounded-l-md bg-feedback-warning" />
      ) : null}
      <p className="text-subhead text-ink-primary">{title}</p>
      <p className="text-caption text-ink-secondary mt-2 max-w-prose">{description}</p>
      {footnote ? <p className="mono text-mono text-ink-tertiary mt-2">{footnote}</p> : null}
      {primary || secondary ? (
        <div className="flex items-center gap-2 mt-4">
          {secondary ? <Button variant="secondary" onClick={secondary.onClick}>{secondary.label}</Button> : null}
          {primary ? <Button variant="primary" onClick={primary.onClick}>{primary.label}</Button> : null}
        </div>
      ) : null}
    </div>
  )
}

/** 整页错误态（404 / 503）：占满内容区，居中 */
export function ErrorPage({
  title,
  description,
  footnote,
  action,
}: {
  title: string
  description: ReactNode
  footnote?: string
  action?: { label: string; onClick: () => void }
}) {
  return (
    <div className="flex min-h-[320px] flex-col items-center justify-center text-center px-6">
      <h1 tabIndex={-1} className="text-heading text-ink-primary">{title}</h1>
      <p className="text-caption text-ink-secondary mt-2 max-w-prose">{description}</p>
      {footnote ? <p className="mono text-mono text-ink-tertiary mt-2">{footnote}</p> : null}
      {action ? (
        <div className="mt-4">
          <Button variant="primary" onClick={action.onClick}>{action.label}</Button>
        </div>
      ) : null}
    </div>
  )
}

/** 区块标题 + 右侧计数（mono 12）。P4 三栏的四个标题都用它 */
export function SectionTitle({
  children,
  aside,
  className,
}: {
  children: ReactNode
  aside?: ReactNode
  className?: string
}) {
  return (
    <div className={cn('flex items-baseline justify-between gap-3', className)}>
      <h2 className="text-heading text-ink-primary">{children}</h2>
      {aside ? <div className="text-mono mono text-ink-tertiary text-right">{aside}</div> : null}
    </div>
  )
}

/** 空区块（轨迹为空 / 证据为空）：贴在中栏、右栏内部，不占满屏 */
export function EmptyBlock({ title, description }: { title: string; description: string }) {
  return (
    <div className="rounded-md border border-line-subtle bg-surface-2 px-5 py-6">
      <p className="text-subhead text-ink-primary">{title}</p>
      <p className="text-caption text-ink-secondary mt-1">{description}</p>
    </div>
  )
}
