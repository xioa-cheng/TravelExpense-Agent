/**
 * 极简 markdown 降级渲染：只处理两种标记（视觉 §5.4）。
 *
 * `RagTrace.basis` 实测是多段 markdown（最长 622 字、6 段、含 `**加粗**` 与 `- 列表`），
 * 但**不引入 markdown 渲染器**：一个 30KB 的依赖只为了把两种标记变成两种样式，
 * 而其余标记原样输出比"渲染成半成品"更诚实。
 *
 * 处理的两种：`**x**` → 700 主色；行首 `- ` → 缩进后接 `·`。
 */

import type { ReactNode } from 'react'

const BOLD = /\*\*(.+?)\*\*/g

function renderInline(text: string): ReactNode[] {
  const nodes: ReactNode[] = []
  let cursor = 0
  let match: RegExpExecArray | null
  BOLD.lastIndex = 0
  while ((match = BOLD.exec(text)) !== null) {
    if (match.index > cursor) nodes.push(text.slice(cursor, match.index))
    nodes.push(
      <strong key={`${match.index}`} className="font-bold text-ink-primary">
        {match[1]}
      </strong>,
    )
    cursor = match.index + match[0].length
  }
  if (cursor < text.length) nodes.push(text.slice(cursor))
  return nodes
}

export function RichText({ text, className }: { text: string; className?: string }) {
  const blocks = text.split('\n')
  return (
    <div className={className}>
      {blocks.map((line, index) => {
        const trimmed = line.trim()
        if (!trimmed) return <div key={index} className="h-1" />
        if (trimmed.startsWith('- ')) {
          return (
            <p key={index} className="pl-2 text-caption text-ink-secondary">
              <span aria-hidden="true" className="mr-1">
                ·
              </span>
              {renderInline(trimmed.slice(2))}
            </p>
          )
        }
        return (
          <p key={index} className="text-caption text-ink-secondary">
            {renderInline(trimmed)}
          </p>
        )
      })}
    </div>
  )
}
