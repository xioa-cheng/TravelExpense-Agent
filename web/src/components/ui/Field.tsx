/**
 * 表单字段（视觉 §5.5 的输入框规格）：bg 白、1px border-default、r 2px、
 * padding 8/12、focus 时 border 变 accent 并加一层 1px 实线（不发光）。
 *
 * 错误写在字段下方 12px `--feedback-danger`，并与输入框用 `aria-describedby` 关联；
 * 焦点跳转由页面负责（校验失败聚焦第一个错误字段，ux §8.1）。
 */

import { useId, type ReactNode } from 'react'

import { cn } from '../../lib/format'

export const INPUT_CLASS =
  'w-full rounded-sm border border-line bg-surface px-3 py-2 text-body text-ink-primary placeholder:text-ink-tertiary focus:border-accent focus:shadow-[0_0_0_1px_var(--accent)] focus:outline-none disabled:bg-surface-2 disabled:text-ink-disabled'

interface FieldProps {
  label: string
  /** 必填标记 */
  required?: boolean
  error?: string
  hint?: ReactNode
  children: (ids: { inputId: string; describedBy: string | undefined }) => ReactNode
  /** 只读展示（工号锁定值）用 */
  className?: string
}

export function Field({ label, required, error, hint, children, className }: FieldProps) {
  const inputId = useId()
  const errorId = `${inputId}-error`
  const hintId = `${inputId}-hint`
  const describedBy = [error ? errorId : null, hint ? hintId : null].filter(Boolean).join(' ') || undefined

  return (
    <div className={cn('flex flex-col gap-1', className)}>
      <label htmlFor={inputId} className="text-micro text-ink-primary">
        {label}
        {required ? (
          <span className="ml-1 text-feedback-danger" aria-hidden="true">
            *
          </span>
        ) : null}
      </label>
      {children({ inputId, describedBy })}
      {hint ? (
        <p id={hintId} className="text-mono mono text-ink-tertiary">
          {hint}
        </p>
      ) : null}
      {error ? (
        <p id={errorId} role="alert" className="text-micro font-normal text-feedback-danger">
          {error}
        </p>
      ) : null}
    </div>
  )
}
