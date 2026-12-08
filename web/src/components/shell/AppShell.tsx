/**
 * 应用壳：顶栏 + 内容区。
 *
 * 页面分两类（ux §1.3）：
 * - `fixed`（P2/P3/P4）：容器 `height: 100vh - 48px; overflow: hidden`，滚动只发生在
 *   指定的内部区域。这是投屏可讲性的基础设施——讲解者永远不会"滚下去找按钮"。
 * - `flow`（P1/P5）：正常文档流。
 *
 * 字典（`/meta/options`）是全站前置依赖：没它就渲染不出下拉和动作按钮，
 * 所以在这一层挡住，并给出"后端还没就绪 / 连不上"两种明确文案。
 */

import { useEffect, type ReactNode } from 'react'
import { Outlet, useLocation } from 'react-router-dom'

import { describeError } from '../../lib/errors'
import { useDelayedFlag } from '../../hooks/useResource'
import { useSession } from '../../hooks/useSession'
import { InlineNote } from '../ui/InlineNote'
import { ErrorPage, Reading } from '../ui/States'
import { TextLink } from '../ui/Button'
import { TopBar } from './TopBar'

export function AppLayout() {
  const { meta, metaError, metaLoading, reloadMeta, meError } = useSession()
  const booting = useDelayedFlag(metaLoading, 400)
  const identityError = meError && meError.code === 'missing_identity' ? describeError(meError) : null
  const { pathname } = useLocation()

  // 路由切换后焦点到新页 h1（ux §8.3-1），否则键盘用户要 Tab 一整轮才知道页面变了
  useEffect(() => {
    const heading = document.querySelector<HTMLElement>('main h1')
    if (heading) {
      heading.setAttribute('tabindex', '-1')
      heading.focus({ preventScroll: true })
    }
  }, [pathname])

  return (
    <div className="min-h-screen bg-page">
      <TopBar />
      {identityError ? (
        <div className="mx-auto max-w-content px-page pt-4">
          <InlineNote
            tone={identityError.tone}
            message={identityError.message}
            hint={identityError.hint}
            action={<TextLink onClick={reloadMeta}>重新读取</TextLink>}
            assertive
          />
        </div>
      ) : null}

      {metaError ? (
        <ErrorPage
          title={metaError.isNetwork || metaError.status === 503 ? '后端还没就绪' : '字典没读出来'}
          description={
            metaError.isNetwork
              ? '连不上后端（127.0.0.1:8000）。服务刚启动或正在重启，等 3 秒再试。'
              : describeError(metaError).message
          }
          footnote={`code: ${metaError.code}`}
          action={{ label: '重试', onClick: reloadMeta }}
        />
      ) : meta || metaLoading ? (
        <>
          {booting ? (
            <div className="mx-auto max-w-content px-page pt-4">
              <Reading active text="正在读取字典…" />
            </div>
          ) : null}
          {meta ? <Outlet /> : null}
        </>
      ) : (
        <ErrorPage title="字典没读出来" description="页面的下拉与按钮都依赖字典，缺它无法渲染。" action={{ label: '重试', onClick: reloadMeta }} />
      )}
    </div>
  )
}

/** 不滚动的页面容器（P2/P3/P4）：内容按 100vh − 48px 定高 */
export function FixedPage({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <main
      className={`mx-auto flex h-[calc(100vh-48px)] max-w-content flex-col overflow-hidden px-page ${className ?? ''}`}
    >
      {children}
    </main>
  )
}

/** 正常文档流容器（P1/P5） */
export function FlowPage({ children }: { children: ReactNode }) {
  return <main className="mx-auto max-w-content px-page py-8">{children}</main>
}
