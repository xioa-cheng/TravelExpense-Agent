/**
 * 终态视图（`pending === null`，ux §2.9）：**同一栅格原地替换**右栏下半，不跳页。
 *
 * 金额优先级：`approved_amount_cents` → `calculated_cents` → `estimated_cost_cents`，
 * 都没有则 `—`。暂停时顶部加一条 warn 条——让"整单停下来"有解释，而不是一个孤零零的
 * 炭黑徽章。
 *
 * 暂停条的文案**不在这里判断**：四种成因（行程未获准 / 追加未批准 / 批准未通过 /
 * 付款未完成）共用同一个 `暂停` 状态，判定只在 `lib/pause.ts` 一处（全项目只此一份）。
 * 这里只消费 `{title, causeLine, humanLine}`，不再自己下"被否决"这类结论。
 */

import type { CaseDetail } from '../../api/types'
import { formatCents, formatDateTime } from '../../lib/format'
import { pauseNote } from '../../lib/pause'
import { Button, TextLink } from '../ui/Button'
import { InlineNote } from '../ui/InlineNote'
import { StatusBadge } from '../ui/StatusBadge'

export function ResultBlock({
  detail,
  onBackInbox,
  onNext,
}: {
  detail: CaseDetail
  onBackInbox: () => void
  onNext: () => void
}) {
  const amount =
    detail.approved_amount_cents ?? detail.calculated_cents ?? detail.estimated_cost_cents ?? null

  const pause = detail.status === '暂停' ? pauseNote(detail.current_pending_role) : null

  return (
    <div className="flex flex-col gap-3 border-t border-line-subtle pt-4">
      <div className="flex items-baseline justify-between">
        <h2 className="text-heading text-ink-primary">结果</h2>
        <StatusBadge status={detail.status} />
      </div>

      {/* 标题恒定 + 成因行原样 + 人话（兜底时人话整行不渲染）。
          tone 用 warn 不用 danger：四支成因里有两支不是失败。 */}
      {pause ? (
        <InlineNote
          tone="warn"
          message={pause.title}
          hint={
            pause.causeLine || pause.humanLine ? (
              <span className="flex flex-col gap-1">
                {pause.causeLine ? (
                  <span className="mono text-mono text-ink-tertiary">{pause.causeLine}</span>
                ) : null}
                {pause.humanLine ? (
                  <span className="text-caption text-ink-secondary">{pause.humanLine}</span>
                ) : null}
              </span>
            ) : undefined
          }
        />
      ) : null}

      <dl className="grid grid-cols-[88px_minmax(0,1fr)] gap-x-2 gap-y-1">
        <dt className="text-micro font-normal text-ink-tertiary">金额</dt>
        <dd className="mono tnum text-subhead text-ink-primary">{formatCents(amount)}</dd>
        <dt className="text-micro font-normal text-ink-tertiary">完成时间</dt>
        <dd className="mono text-mono text-ink-secondary">
          {detail.approval_timestamp ? formatDateTime(detail.approval_timestamp) : formatDateTime(detail.updated_at)}
        </dd>
      </dl>

      <p className="text-caption text-ink-secondary">
        这张单已结束。金额、时间线、判定依据都保留在这页上，可以对着讲。
      </p>

      <div className="mt-1 flex items-center gap-2">
        <Button variant="secondary" onClick={onBackInbox}>
          返回待办箱
        </Button>
        <Button variant="primary" onClick={onNext}>
          再看一张
        </Button>
      </div>
    </div>
  )
}

/** 单据在流转但当前没有待人作答的问题（非终态） */
export function NoPendingBlock({ onRefresh }: { onRefresh: () => void }) {
  return (
    <div className="border-t border-line-subtle pt-4">
      <h2 className="text-heading text-ink-primary">这张单在系统里流转</h2>
      <p className="mt-1 text-caption text-ink-secondary">
        当前没有人需要作答。等它卡到某一步，对应的角色会在待办箱看到它。
      </p>
      <div className="mt-3">
        <TextLink onClick={onRefresh}>刷新</TextLink>
      </div>
    </div>
  )
}
