/**
 * P3 待办箱 `/inbox`（ux §3-P3、§5.1）。
 *
 * 这一页存在的唯一理由：`current_pending_role` 只说"该谁审"，说不出"审什么"。
 * 所以每行第二行必须直接显示 `pending.question`——**这是台词 3 的对比点**：
 * 同一张单在 P2 显示"当前在：财务审核"，在 P3 显示"金额超标，按标准核减还是走例外？"。
 *
 * 三种空态按固定顺序判定（先判 scope 再判角色），文案各不相同：
 * scope.is_empty → 配置提示（淡黄底）；employee → 员工没有审批待办；其余 → 真的没有。
 */

import { useNavigate } from 'react-router-dom'

import { listTodos } from '../api/client'
import type { TodoItem, TodoResponse } from '../api/types'
import { cn, formatCents, formatWait, isOverdue } from '../lib/format'
import { nodeLabel } from '../lib/nodes'
import { useResource } from '../hooks/useResource'
import { useSession } from '../hooks/useSession'
import { TextLink } from '../components/ui/Button'
import { InlineNote } from '../components/ui/InlineNote'
import { StatusBadge, StatusRowBar } from '../components/ui/StatusBadge'
import { EmptyState, Reading, Revalidating } from '../components/ui/States'
import { FixedPage } from '../components/shell/AppShell'
import { ListCard, scopeChip } from './CasesPage'

const GRID = 'grid grid-cols-[96px_104px_minmax(0,1fr)_112px_160px_88px] items-center gap-2'

/** 出纳不算"非审批角色"：N8 会有待办（ux §5.1） */
function isNonApprover(role: string): boolean {
  return role === 'employee'
}

export function InboxPage() {
  const navigate = useNavigate()
  const { me, identity, requestIdentity, identitySig } = useSession()

  const resource = useResource<TodoResponse>(
    requestIdentity ? `todos:${identitySig}` : null,
    (signal) => listTodos({ limit: 20 }, { identity: requestIdentity, signal }),
    { enabled: Boolean(requestIdentity) },
  )

  const items = resource.data?.items ?? []
  const count = resource.data?.total_returned ?? null
  const emptyScope = me?.scope.is_empty === true
  const role = identity?.role ?? ''

  const open = (item: TodoItem) => {
    // 带上 pending：详情页拿到它就能立刻渲染作答按钮，不用等三个接口（ux §3-P3-4）
    navigate(`/cases/${item.case_id}?from=inbox`, { state: { todoItem: item } })
  }

  const empty = (): React.ReactNode => {
    if (emptyScope) {
      return (
        <EmptyState
          tone="warn"
          title="这个身份没有配置数据范围"
          description={`当前身份是「${me?.role ?? '未知'}」。未知角色默认查不到任何单据——这是设计，不是故障。切一个演示身份就能看到数据。`}
          footnote={`scope.is_empty = true · role = ${me?.role_code || me?.role || '—'}`}
          primary={{
            label: '打开身份切换',
            onClick: () => document.querySelector<HTMLButtonElement>('[aria-haspopup="listbox"]')?.focus(),
          }}
        />
      )
    }
    if (isNonApprover(role)) {
      return (
        <EmptyState
          title="员工没有审批待办"
          description="你提交的单据在「我的单据」里看进度，审批依次由项目负责人、财务审核员、部门负责人完成。"
          primary={{ label: '去我的单据', onClick: () => navigate('/cases') }}
          secondary={{ label: '提交报销单', onClick: () => navigate('/submit') }}
        />
      )
    }
    if (role === 'cashier') {
      return (
        <EmptyState
          title="当前没有等付款的单据"
          description="出纳只在付款环节收到单据。有单进入「已批准待付款」并轮到付款时，才会出现在这里。"
          footnote={`scope: ${scopeChip(me, 0, identity?.role)} · 0 张待办`}
          primary={{ label: '重新检查', onClick: resource.refresh }}
          secondary={{ label: '看我经手过的单', onClick: () => navigate('/cases') }}
        />
      )
    }
    return (
      <EmptyState
        title="当前没有等你处理的单据"
        description="等有单据卡到你这一步，它会自动出现在这里。现在可以去「我的单据」看看别人的单走到哪了。"
        footnote={`scope: ${scopeChip(me, 0, identity?.role)} · 0 张待办`}
        primary={{ label: '重新检查', onClick: resource.refresh }}
        secondary={{ label: '看我经手过的单', onClick: () => navigate('/cases') }}
      />
    )
  }

  return (
    <FixedPage>
      <div className="flex items-baseline justify-between pt-8">
        <div className="flex items-baseline gap-3">
          <h1 tabIndex={-1} className="text-title text-ink-primary">
            待办箱
          </h1>
          <span className="mono text-mono text-ink-tertiary">{scopeChip(me, count, identity?.role)}</span>
          <Revalidating active={resource.slowRevalidate} />
        </div>
        <span className="mono text-mono text-ink-tertiary">按当前身份 · GET /cases/todos</span>
      </div>

      {resource.error ? (
        <div className="mt-3">
          <InlineNote
            tone={resource.error.isNetwork ? 'warn' : 'danger'}
            message={
              resource.error.isNetwork
                ? '连不上后端（127.0.0.1:8000）。'
                : `待办没读出来：${resource.error.detail || resource.error.code}`
            }
            hint={items.length > 0 ? '下面可能是 1 分钟前的数据。' : undefined}
            action={<TextLink onClick={resource.refresh}>重试</TextLink>}
          />
        </div>
      ) : null}

      <ListCard>
        {emptyScope ? (
          <div className="p-4">{empty()}</div>
        ) : items.length === 0 && !resource.loading ? (
          <div className="p-4">{empty()}</div>
        ) : items.length === 0 ? (
          <Reading active className="px-5 py-6" />
        ) : (
          <div className="scroll-region min-h-0 flex-1" tabIndex={0} role="region" aria-label="待办列表">
            <div
              className={cn(
                GRID,
                'sticky top-0 z-10 h-9 border-b border-line-strong bg-surface-2 px-4 text-caption font-bold text-ink-secondary',
              )}
            >
              <span>单号</span>
              <span>状态</span>
              <span>事由</span>
              <span className="text-right">估算</span>
              <span>项目</span>
              <span className="text-right">等了多久</span>
            </div>

            {items.map((item) => (
              <div
                key={item.case_id}
                role="link"
                tabIndex={0}
                aria-label={`处理单据 ${item.case_id}，待你作答 ${item.pending.node}`}
                onClick={() => open(item)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault()
                    open(item)
                  }
                }}
                className="relative h-row-todo cursor-pointer border-b border-line-subtle hover:bg-hover focus:bg-hover"
              >
                <StatusRowBar status={item.status} />
                <div className={cn(GRID, 'h-full px-4 py-2')}>
                  <span className="mono text-mono text-ink-primary">{item.case_id}</span>
                  <StatusBadge status={item.status} />
                  <span className="truncate-1 text-body text-ink-primary" title={item.trip_task}>
                    {item.trip_task || '—'}
                  </span>
                  <span className="mono tnum text-right text-mono text-ink-primary">
                    {formatCents(item.estimated_cost_cents)}
                  </span>
                  <span
                    className="mono text-mono text-ink-secondary"
                    title={item.tentative_project ? undefined : '列表接口不返回承担项目，只有详情返回'}
                  >
                    {item.tentative_project || '—'}
                  </span>
                  <span
                    className={cn(
                      'mono text-right text-mono',
                      isOverdue(item.waiting_since) ? 'text-feedback-warning' : 'text-ink-tertiary',
                    )}
                  >
                    {formatWait(item.waiting_since) || '—'}
                  </span>

                  {/* 第二行：pending.question 是这一页存在的理由 */}
                  <div className="col-span-6 flex items-center gap-3 pt-1">
                    <span className="truncate-1 text-caption text-ink-secondary" title={item.pending.question}>
                      {item.pending.question}
                    </span>
                    <span className="mono ml-auto shrink-0 text-mono text-ink-tertiary">
                      该你答 · {item.pending.node} {nodeLabel(item.pending.node)}
                    </span>
                    <span className="mono shrink-0 text-mono text-accent">去处理 →</span>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </ListCard>

      <p className="py-4 text-mono mono text-ink-tertiary">
        每行的第二行直接显示 pending.question，与「我的单据」同一水平位置的"当前在"形成对比 —— 换身份后这两处文字一起变。
      </p>
    </FixedPage>
  )
}
