/**
 * 事件码 → 中文的唯一映射模块（视觉 §5.2 / 契约 N5）。
 *
 * `event_type` 是机器码，直接渲染等于在时间线上印 `N3.pass`。这张表按 `case_event`
 * 全量枚举核对过，包含两个**白名单外的历史遗留码**（`N2.submit`、`N4.hold`）——
 * 它们真实存在于库里，不映射就会在演示现场露出裸码。
 *
 * 未命中时**降级显示原始 mono 文本**，绝不显示"未知事件"：裸码对讲解者仍带信息量，
 * "未知"只会让人以为系统坏了（宗教条款，见视觉 §5.2）。
 */

import { actionLabel, nodeLabel } from './nodes'

export interface EventDescription {
  /** 中文动作名（时间线条目主行） */
  label: string
  /** 是否命中映射表；false 时界面降级用 mono 渲染 */
  mapped: boolean
}

/** 已核对的事件码（含遗留码） */
const EVENT_LABEL: Record<string, string> = {
  CASE_CREATED: '提交报销单',

  'N1.approved': '行程及预计支出 · 通过',
  'N1.rejected': '行程及预计支出 · 未通过',

  'N2.submitted': '补充材料',
  // 遗留码：白名单里是 submitted，但旧数据是 submit
  'N2.submit': '补充材料',

  'N3.pass': '财务初检 · 通过',
  'N3.return': '财务初检 · 退回补件',
  'N3.adjust': '财务初检 · 核减',

  'N4.confirm': '项目承担 · 确认',
  'N4.pending': '项目承担 · 暂不确认',
  // 遗留码：白名单里是 pending，但旧数据是 hold
  'N4.hold': '项目承担 · 暂不确认',
  'N4.rejected': '项目承担 · 驳回',

  'N5.pass': '金额核对 · 通过',
  'N5.ready': '金额核对 · 生成可审批版本',
  'N5.blocked': '金额核对 · 未决停滞',

  'N6.approved': '正式批准 · 批准',
  'N6.rejected': '正式批准 · 驳回',

  'N8.paid': '付款归档 · 已付款',
  'N8.rejected': '付款归档 · 未付',
}

/**
 * 描述一个事件。
 * 命中表 → 中文；未命中但形如 `N3.xxx` → 用节点中文名 + 动作中文名拼一句；
 * 两者都拿不到 → 原样返回 event_type（`mapped: false`，界面用 mono 渲染）。
 */
export function describeEvent(eventType: string): EventDescription {
  const direct = EVENT_LABEL[eventType]
  if (direct) return { label: direct, mapped: true }

  const dot = eventType.indexOf('.')
  if (dot > 0) {
    const node = eventType.slice(0, dot)
    const action = eventType.slice(dot + 1)
    const nodeName = nodeLabel(node)
    // 节点名未命中时 nodeLabel 原样返回 node，此时拼出来仍是机器码，交回降级分支
    if (nodeName !== node) return { label: `${nodeName} · ${actionLabel(action)}`, mapped: true }
  }

  return { label: eventType, mapped: false }
}
