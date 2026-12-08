/**
 * P2 我的单据 `/cases`（ux §3-P2）。
 *
 * 台账界面用**表格，不用卡片流**：卡片流会把 10 条单据变成 3 屏滚动（视觉 §5.8）。
 * 表头 sticky、tbody 内部滚动；行高 44px；W3（卡住）行左侧 2px 状态色竖条。
 *
 * 三项必须显示对：
 * 1. **scope chip**：切身份时这行会变，是观众能看见的"分流"（台词 3）。
 * 2. **当前在**列：库里这列有四形态脏值，非标准角色名一律原样渲染，不加"待"前缀。
 * 3. **金额空值**：`calculated_cents` / `approved_amount_cents` 空值是常态，必须显示 `—`。
 */

import { useMemo, type ReactNode } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'

import { listCases } from '../api/client'
import type { CaseListItem, CaseListResponse, MeResponse } from '../api/types'
import { cn, formatCents, formatDateTime } from '../lib/format'
import { pendingRoleText } from '../lib/nodes'
import { isStuck, statusVisual } from '../lib/status'
import { useResource } from '../hooks/useResource'
import { useSession } from '../hooks/useSession'
import { TextLink } from '../components/ui/Button'
import { InlineNote } from '../components/ui/InlineNote'
import { StatusBadge } from '../components/ui/StatusBadge'
import { EmptyState, Reading, Revalidating } from '../components/ui/States'
import { FixedPage } from '../components/shell/AppShell'

/** scope chip 文案（ux §3-P2 / §6.3）：`scope: own · 我的单据 8 张` */
export function scopeChip(me: MeResponse | null, count: number | null, roleCode?: string): string {
  if (!me) return 'scope: —'
  const suffix = count === null ? '…' : `${count} 张`
  // 用**发出去的那个角色码**（identity.role），不用 `/me.role_code`：
  // `role_code` 现在后端会原样回显（发 finance 就回 finance），但历史版本会反查
  // ROLE_ALIASES——「财务审核员」同时对应 auditor/finance，当时实测发 finance 回
  // auditor，照抄会让 chip 显示成 `scope: auditor`。所以仍以本地发的码为准。
  const code = roleCode || me.role_code || me.role
  if (me.scope.all_access) return `scope: ${code} · 全部 ${suffix}`
  if (me.scope.projects.length > 0) return `scope: ${me.scope.projects.join(',')} · ${suffix}`
  return `scope: own · 我的单据 ${suffix}`
}

/** 列表卡片容器（P2/P3 共用）：头部不滚，tbody 内部滚 */
export function ListCard({ children }: { children: ReactNode }) {
  return <div className="card mt-4 flex min-h-0 flex-1 flex-col overflow-hidden">{children}</div>
}

export function CasesPage() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const { meta, me, requestIdentity, identity, identitySig } = useSession()
  const status = params.get('status') ?? ''
  const limit = 50

  const resource = useResource<CaseListResponse>(
    requestIdentity ? `cases:${identitySig}:${status}:${limit}` : null,
    (signal) => listCases({ status: status || undefined, limit }, { identity: requestIdentity, signal }),
    { enabled: Boolean(requestIdentity) },
  )

  const roleNames = useMemo(() => new Set((meta?.roles ?? []).map((role) => role.name)), [meta])
  const items = resource.data?.items ?? []
  const count = resource.data?.total_returned ?? null
  const emptyScope = me?.scope.is_empty === true

  const open = (item: CaseListItem) => {
    // 带上行数据：详情页首帧就能渲染事实条，不必先等三个接口
    navigate(`/cases/${item.case_id}?from=cases`, { state: { listItem: item } })
  }

  return (
    <FixedPage>
      <div className="flex items-baseline justify-between pt-8">
        <div className="flex items-baseline gap-3">
          <h1 tabIndex={-1} className="text-title text-ink-primary">
            我方单据
          </h1>
          <span className="mono text-mono text-ink-tertiary">{scopeChip(me, count, identity?.role)}</span>
          <Revalidating active={resource.slowRevalidate} />
        </div>
        <TextLink onClick={() => navigate('/submit')}>+ 提交报销单</TextLink>
      </div>

      {/* 状态筛选：改 URL，行原地替换（不整页 loading） */}
      <div className="mt-4 flex flex-wrap items-center gap-2">
        <Chip label="全部" active={status === ''} onClick={() => setParams({})} />
        {(meta?.statuses ?? []).map((value) => (
          <Chip
            key={value}
            status={value}
            active={status === value}
            onClick={() => setParams(value ? { status: value } : {})}
          />
        ))}
      </div>

      {resource.error ? (
        <div className="mt-3">
          <InlineNote
            tone={resource.error.isNetwork ? 'warn' : 'danger'}
            message={
              resource.error.isNetwork
                ? '连不上后端（127.0.0.1:8000）。'
                : `列表没读出来：${resource.error.detail || resource.error.code}`
            }
            hint={resource.data ? '下面可能是上一次的数据。' : undefined}
            action={<TextLink onClick={resource.refresh}>重试</TextLink>}
          />
        </div>
      ) : null}

      <ListCard>
        {emptyScope ? (
          <EmptyState
            tone="warn"
            className="m-4"
            title="这个身份没有配置数据范围"
            description={`当前身份是「${me?.role ?? '未知'}」。未知角色默认查不到任何单据——这是设计，不是故障。切一个演示身份就能看到数据。`}
            footnote={`scope.is_empty = true · role = ${me?.role_code || me?.role || '—'}`}
            primary={{
              label: '打开身份切换',
              onClick: () => document.querySelector<HTMLButtonElement>('[aria-haspopup="listbox"]')?.focus(),
            }}
          />
        ) : items.length === 0 ? (
          resource.loading ? (
            <Reading active className="px-5 py-6" />
          ) : status ? (
            <EmptyState
              title="这个筛选下没有单据"
              description={`没有状态为「${status}」的单。`}
              primary={{ label: '看全部', onClick: () => setParams({}) }}
            />
          ) : (
            <EmptyState
              title={identity?.role === 'employee' ? '你还没有提交过报销单' : '当前没有单据'}
              description={
                identity?.role === 'employee'
                  ? '点右上角「提交报销单」，一张单从这里开始走流程。'
                  : '这个身份能看到的单据目前是空的。'
              }
              primary={
                identity?.role === 'employee'
                  ? { label: '提交报销单', onClick: () => navigate('/submit') }
                  : { label: '重新检查', onClick: resource.refresh }
              }
            />
          )
        ) : (
          <div className="scroll-region min-h-0 flex-1" tabIndex={0} role="region" aria-label="单据列表">
            <table className="w-full table-fixed border-collapse text-left">
              <thead>
                <tr className="sticky top-0 z-10 h-9 border-b border-line-strong bg-surface-2 text-caption font-bold text-ink-secondary">
                  <th className="w-[96px] pl-4 pr-2 font-bold">单号</th>
                  <th className="w-[104px] px-2 font-bold">状态</th>
                  <th className="min-w-[240px] px-2 font-bold">事由</th>
                  <th className="w-[160px] px-2 font-bold">项目</th>
                  <th className="w-[112px] px-2 text-right font-bold">估算</th>
                  <th className="w-[112px] px-2 text-right font-bold">核算</th>
                  <th className="w-[112px] px-2 text-right font-bold">批准</th>
                  <th className="w-[120px] px-2 font-bold">当前在</th>
                  <th className="w-[96px] px-2 pr-4 font-bold">更新</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => {
                  const role = pendingRoleText(item.current_pending_role, roleNames)
                  const visual = statusVisual(item.status)
                  const stuck = isStuck(item.status)
                  return (
                    <tr
                      key={item.case_id}
                      tabIndex={0}
                      role="link"
                      aria-label={`打开单据 ${item.case_id}，状态${item.status}`}
                      onClick={() => open(item)}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter' || event.key === ' ') {
                          event.preventDefault()
                          open(item)
                        }
                      }}
                      className="group h-row cursor-pointer border-b border-line-subtle hover:bg-hover focus:bg-hover"
                    >
                      <td className={cn('pr-2', stuck ? `border-l-2 pl-3 ${visual.barBorder}` : 'pl-4')}>
                        <span className="mono text-mono text-ink-primary">{item.case_id}</span>
                      </td>
                      <td className="px-2">
                        <StatusBadge status={item.status} />
                      </td>
                      <td className="px-2">
                        {/* 单行、44px 行高（视觉 §5.8）。地点与时间放进 title：
                            表格里第二行会让 8 行变成 3 屏，而它们详情页里一定看得到 */}
                        <div
                          className="truncate-1 text-body text-ink-primary"
                          title={`${item.trip_task || '—'} · ${item.trip_location || '—'} · ${item.trip_time || '—'}`}
                        >
                          {item.trip_task || '—'}
                        </div>
                      </td>
                      <td className="px-2">
                        <span
                          className="mono text-mono text-ink-secondary"
                          title={item.tentative_project ? undefined : '列表接口不返回承担项目，只有详情返回'}
                        >
                          {item.tentative_project || '—'}
                        </span>
                      </td>
                      <td className="px-2 text-right">
                        <span className="mono tnum text-mono text-ink-primary">{formatCents(item.estimated_cost_cents)}</span>
                      </td>
                      <td className="px-2 text-right">
                        <span
                          className={cn(
                            'mono tnum text-mono',
                            item.calculated_cents === null ? 'text-ink-disabled' : 'text-ink-primary',
                          )}
                        >
                          {formatCents(item.calculated_cents)}
                        </span>
                      </td>
                      <td className="px-2 text-right">
                        <span
                          className={cn(
                            'mono tnum text-mono',
                            item.approved_amount_cents === null ? 'text-ink-disabled' : 'text-ink-primary',
                          )}
                        >
                          {formatCents(item.approved_amount_cents)}
                        </span>
                      </td>
                      <td className="px-2">
                        <span
                          className={cn(
                            'block truncate-1',
                            role.prefixed ? 'text-caption text-ink-secondary' : 'text-micro font-normal text-ink-tertiary',
                          )}
                          title={item.current_pending_role || undefined}
                        >
                          {role.text}
                        </span>
                      </td>
                      <td className="px-2 pr-4">
                        {/* 单行不换行：`12-08 01:21` 在 72px 可用宽里会折成两行，
                            一行折行就把整行行高从 44 顶到 51，一屏少看 2 条单 */}
                        <span className="mono block truncate-1 text-mono text-ink-tertiary">
                          {formatDateTime(item.updated_at)}
                        </span>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </ListCard>

      <p className="py-4 text-mono mono text-ink-tertiary">
        {emptyScope
          ? '未知角色一律空范围：这是设计，不是故障（schema 在 scope_for）。'
          : `列表范围完全由请求头决定 —— 同一接口、换一个 X-Role，返回另一套数据（台词 3）。共 ${items.length} 行。`}
      </p>
    </FixedPage>
  )
}

function Chip({
  label,
  status,
  active,
  onClick,
}: {
  label?: string
  status?: string
  active: boolean
  onClick: () => void
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={cn(
        'inline-flex h-8 items-center rounded-sm border px-2 text-caption',
        active
          ? 'border-accent bg-accent-wash text-accent'
          : 'border-line bg-surface text-ink-secondary hover:bg-hover',
      )}
    >
      {status ? <StatusBadge status={status} /> : label}
    </button>
  )
}
