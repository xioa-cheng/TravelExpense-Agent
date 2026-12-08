/**
 * 身份切换面板：**一个下拉，不是 5 个 tab**（视觉 §5.7）。
 *
 * 克制是硬要求——它不能抢主内容。切换后行为也照规范：**不做过渡动画**，
 * 整页数据重取。任何 fade/flash 都会削弱"靠一个请求头分流"的可信度。
 *
 * 无障碍：`aria-haspopup="listbox"` / `↑↓` 移动 / `Enter` 确认 / `Esc` 关闭，
 * 关闭后焦点回到触发按钮（ux §8.3-8）。
 */

import { useEffect, useId, useRef, useState } from 'react'

import type { Identity } from '../../api/types'
import { cn } from '../../lib/format'

/** 角色主色方块：与状态色同族，但只在 6×6 的方块上出现，不构成"状态色做按钮" */
const ROLE_DOT: Record<string, string> = {
  employee: 'bg-ink-tertiary',
  project_owner: 'bg-status-pending-proj',
  dept_owner: 'bg-status-pending-approve',
  finance: 'bg-status-verified',
  finance_lead: 'bg-status-declared',
  cashier: 'bg-status-paid',
}

export function IdentityMenu({
  identities,
  current,
  onSelect,
  alert,
}: {
  identities: Identity[]
  current: Identity | null
  onSelect: (identity: Identity) => void
  /** 401 缺身份时给触发按钮加警示描边 */
  alert?: boolean
}) {
  const [open, setOpen] = useState(false)
  const [activeIndex, setActiveIndex] = useState(0)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const listRef = useRef<HTMLUListElement>(null)
  const listId = useId()

  useEffect(() => {
    if (!open) return
    const index = identities.findIndex((item) => item.employee_id === current?.employee_id)
    setActiveIndex(index >= 0 ? index : 0)
    // 浮层打开时锁滚动穿透
    const previous = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = previous
    }
  }, [open, identities, current])

  const close = (refocus = true) => {
    setOpen(false)
    if (refocus) triggerRef.current?.focus()
  }

  const pick = (identity: Identity) => {
    onSelect(identity)
    close()
  }

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (!open) {
      if (event.key === 'ArrowDown' || event.key === 'Enter' || event.key === ' ') {
        event.preventDefault()
        setOpen(true)
      }
      return
    }
    if (event.key === 'Escape') {
      event.preventDefault()
      close()
    } else if (event.key === 'ArrowDown') {
      event.preventDefault()
      setActiveIndex((index) => Math.min(index + 1, identities.length - 1))
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      setActiveIndex((index) => Math.max(index - 1, 0))
    } else if (event.key === 'Enter') {
      event.preventDefault()
      const target = identities[activeIndex]
      if (target) pick(target)
    } else if (event.key === 'Tab') {
      close(false)
    }
  }

  return (
    <div className="relative" onKeyDown={onKeyDown}>
      <button
        ref={triggerRef}
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        onClick={() => setOpen((value) => !value)}
        className={cn(
          'inline-flex h-8 items-center gap-2 rounded-md border bg-surface px-2 text-body font-bold text-ink-primary',
          alert ? 'border-feedback-warning' : 'border-line',
        )}
      >
        <span aria-hidden="true" className={cn('h-1.5 w-1.5 rounded-sm', ROLE_DOT[current?.role ?? ''] ?? 'bg-ink-tertiary')} />
        <span>{current ? current.name : '选择身份'}</span>
        <span aria-hidden="true" className="text-ink-tertiary">
          ▾
        </span>
      </button>

      {open ? (
        <ul
          ref={listRef}
          id={listId}
          role="listbox"
          aria-label="切换演示身份"
          className="absolute right-0 z-40 mt-1 w-[260px] rounded-md border border-transparent bg-surface p-1 shadow-pop"
        >
          {identities.map((identity, index) => {
            const selected = identity.employee_id === current?.employee_id
            return (
              <li
                key={identity.employee_id}
                role="option"
                aria-selected={selected}
                onMouseEnter={() => setActiveIndex(index)}
                onClick={() => pick(identity)}
                className={cn(
                  'flex h-9 cursor-pointer items-center gap-2 rounded-sm px-3 text-body',
                  selected && 'bg-accent-wash',
                  !selected && index === activeIndex && 'bg-hover',
                )}
              >
                <span aria-hidden="true" className={cn('h-1.5 w-1.5 rounded-sm', ROLE_DOT[identity.role] ?? 'bg-ink-tertiary')} />
                <span className="text-ink-primary">{identity.name}</span>
                <span className="mono ml-auto text-mono text-ink-tertiary">{identity.employee_id}</span>
              </li>
            )
          })}
        </ul>
      ) : null}
    </div>
  )
}
