/**
 * 全局壳的顶栏（ux §1.1）：48px 高、sticky、`border-bottom` 用 strong。
 *
 * 四个槽位都是"讲解时的物证"，不是装饰：
 * - 导航三项（提单刻意不进导航）；
 * - 待办箱角标 = `todos.total_returned`，`0` 时不显示，未知角色显示 `!`；
 * - 观测条（台词 4）：只展示、不深链——能跳过去看就说明两条 trace 其实混在一起了；
 * - `X-Role: finance` 回显（台词 3 的唯一物证）+ 身份下拉。
 */

import { NavLink, useLocation } from 'react-router-dom'

import { listTodos } from '../../api/client'
import type { TodoResponse } from '../../api/types'
import { cn } from '../../lib/format'
import { useObservabilityText } from '../../lib/observability'
import { useResource } from '../../hooks/useResource'
import { useSession } from '../../hooks/useSession'
import { IdentityMenu } from './IdentityMenu'

const NAV = [
  { to: '/cases', label: '我方单据' },
  { to: '/inbox', label: '待办箱' },
]

export function TopBar() {
  const location = useLocation()
  const { meta, identity, setIdentity, requestIdentity, me, identityWarning } = useSession()
  const isAssistant = location.pathname.startsWith('/assistant')
  const observability = useObservabilityText(isAssistant ? 'kefu' : 'mainchain')

  // 角标：切身份与换页都会重取；接口要回图里读 state，慢，但只影响这一枚数字
  const todos = useResource<TodoResponse>(
    requestIdentity ? `todos-badge:${identity?.employee_id ?? ''}:${location.pathname}` : null,
    (signal) => listTodos({ limit: 20 }, { identity: requestIdentity, signal }),
    { enabled: Boolean(requestIdentity) },
  )

  const emptyScope = me?.scope.is_empty === true
  const todoCount = todos.data?.total_returned ?? null

  return (
    <header className="sticky top-0 z-30 h-topbar border-b border-line-strong bg-surface">
      <div className="mx-auto flex h-full max-w-content items-center gap-6 px-page">
        <NavLink to="/cases" className="text-subhead text-ink-primary">
          差旅报销 · 审批台
        </NavLink>
        <span aria-hidden="true" className="h-4 w-px bg-line-strong" />

        <nav aria-label="主导航" className="flex items-center gap-6">
          {NAV.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              className={({ isActive }) =>
                cn(
                  'relative inline-flex h-topbar items-center text-body',
                  isActive
                    ? 'font-bold text-ink-primary after:absolute after:inset-x-0 after:bottom-0 after:h-[2px] after:bg-accent'
                    : 'text-ink-secondary hover:text-ink-primary',
                )
              }
            >
              {item.label}
              {item.to === '/inbox' ? (
                emptyScope ? (
                  <span className="mono ml-1 text-mono text-feedback-warning" title="该身份没有配置数据范围">
                    !
                  </span>
                ) : todoCount ? (
                  <span className="mono ml-1 text-mono text-ink-primary">{todoCount}</span>
                ) : null
              ) : null}
            </NavLink>
          ))}

          <span aria-hidden="true" className="h-4 w-px bg-line-strong" />
          <NavLink
            to="/assistant"
            className={({ isActive }) =>
              cn(
                'relative inline-flex h-topbar items-center gap-1 text-body',
                isActive
                  ? 'font-bold text-ink-primary after:absolute after:inset-x-0 after:bottom-0 after:h-[2px] after:bg-accent'
                  : 'text-ink-secondary hover:text-ink-primary',
              )
            }
          >
            <span className="mono text-mono text-ink-tertiary">agent:check</span>
            客服
          </NavLink>
        </nav>

        <div className="ml-auto flex items-center gap-5">
          {identityWarning ? (
            <span role="alert" className="mono text-mono text-feedback-warning">
              {identityWarning}
            </span>
          ) : null}
          <span className="mono text-mono text-ink-tertiary">{observability}</span>
          <span className="mono text-mono text-ink-tertiary">
            X-Role: {identity?.role ?? '—'}
          </span>
          <IdentityMenu
            identities={meta?.identities ?? []}
            current={identity}
            onSelect={setIdentity}
            alert={emptyScope}
          />
        </div>
      </div>
    </header>
  )
}
