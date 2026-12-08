/**
 * 「暂停」这一态的文案判定：全项目唯一一份（视觉 §2.3 / ux §2.9）。
 *
 * 为什么需要这个模块：`暂停` 是**四种成因共用同一个状态值**，成因落在
 * `current_pending_role` 里，形如「谁（为什么）」。原文只有一句
 * "这张单被否决，停在暂停状态"，等于替系统下了它没下的结论——四支里有两支不是失败，
 * 其中「出纳（付款未完成）」更是钱已经批了、坏在付款环节。所以：
 *
 * 1. **标题恒定**（`这张单已暂停，需要人介入`）：四种成因都要人介入，换标题就会
 *    在观众看到成因行之前先给出一个偏的定性。
 * 2. **成因行原样输出**：`当前在` 那半段（"谁没批"）正好是讲解时要指着念的部分，
 *    拆开、拼接、裁剪都会把它弄丢。
 * 3. **人话只认末尾全角括注的全等匹配**：不用 `includes` 猜关键词——`批准未通过`
 *    里没有"未批准"，`付款未完成` 两个关键词都不含，关键词筛会把最后两支一起甩进兜底。
 * 4. **兜底只留标题**：匹配不到（空串 / 没有括注 / 将来新增的第五种成因）时
 *    `humanLine === null`，调用方整行不渲染。绝不猜、绝不默认成任何一支、
 *    绝不显示"原因未知"。
 *
 * 括注必须是**全角** `（`：库里存的就是全角，用半角 `(` 一条都匹配不上。
 */

export interface PauseNote {
  /** 恒定标题，四种成因共用 */
  title: string
  /** 原样渲染的 `current_pending_role`；空串时调用方不渲染这一行 */
  causeLine: string
  /** 人话解释；兜底为 `null`（整行不渲染） */
  humanLine: string | null
}

export const PAUSE_TITLE = '这张单已暂停，需要人介入'

/** 末尾全角括注。`(.+)` 贪婪是有意的：以最后一个 `）` 收尾，取最后一段括注 */
const FULL_WIDTH_TAIL = /（(.+)）$/

/**
 * 括注原文 → 人话。**全等比对**，四项各自独立，不允许互相包含或关键词联想。
 * 未命中的键一律走兜底，新增成因时只在这里加一条，别去改调用方。
 */
const HUMAN_BY_CAUSE = new Map<string, string>([
  ['行程未获准', '行程及预计支出未获准，这张单不会再往下走。'],
  ['追加未批准', '金额超过 ¥5,000，追加批准没有通过，这张单停在这里。'],
  ['批准未通过', '正式批准没有通过，需要补授权或重新确认。'],
  ['付款未完成', '付款没有成功，需要重新走审批。这不是单据被否决。'],
])

/**
 * 由 `current_pending_role` 推出暂停块的三行文案。
 * 入参允许 `null` / `undefined`（列表行的字段可能缺省），一律按空串处理。
 */
export function pauseNote(currentPendingRole: string | null | undefined): PauseNote {
  const raw = currentPendingRole ?? ''
  const value = raw.trim()
  if (!value) return { title: PAUSE_TITLE, causeLine: '', humanLine: null }

  const tail = FULL_WIDTH_TAIL.exec(value)?.[1]
  return {
    title: PAUSE_TITLE,
    causeLine: raw,
    humanLine: tail ? (HUMAN_BY_CAUSE.get(tail) ?? null) : null,
  }
}
