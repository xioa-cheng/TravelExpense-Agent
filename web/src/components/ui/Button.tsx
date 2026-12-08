/**
 * 按钮：三个变体 + 禁用态（视觉 §5.5）。
 *
 * **危险动作不用红色实心按钮**：驳回在审批系统里是常规业务动作，红底大按钮会让人
 * 不敢点、也让页面长期处于"警报"状态。红色只出现在文字与边框上，用最低面积换最高信号。
 */

import type { ButtonHTMLAttributes, ReactNode } from 'react'

import { cn } from '../../lib/format'

export type ButtonVariant = 'primary' | 'secondary' | 'danger'

const BASE =
  'inline-flex items-center justify-center h-9 px-4 rounded-md text-body font-bold whitespace-nowrap disabled:cursor-not-allowed'

const VARIANT: Record<ButtonVariant, string> = {
  primary: 'bg-accent text-ink-inverse hover:bg-accent-hover active:bg-accent-active border border-transparent',
  secondary: 'bg-surface text-ink-primary border border-line-strong hover:bg-hover',
  danger: 'bg-surface text-feedback-danger border border-feedback-danger hover:bg-hover',
}

const DISABLED = 'bg-surface-2 text-ink-disabled border border-line-subtle'

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant
  children: ReactNode
}

export function Button({ variant = 'secondary', className, disabled, children, ...rest }: ButtonProps) {
  return (
    <button
      type="button"
      disabled={disabled}
      className={cn(BASE, disabled ? DISABLED : VARIANT[variant], className)}
      {...rest}
    >
      {children}
    </button>
  )
}

/** 文字链接（`重试` / `看全部` / `刷新`）：不做按钮化的强视觉 */
export function TextLink({
  children,
  onClick,
  disabled,
}: {
  children: ReactNode
  onClick?: () => void
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={cn(
        'text-body font-bold underline underline-offset-2 disabled:no-underline',
        disabled ? 'text-ink-disabled' : 'text-accent hover:text-accent-hover',
      )}
    >
      {children}
    </button>
  )
}
