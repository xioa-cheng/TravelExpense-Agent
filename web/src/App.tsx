/**
 * 路由表（契约 §1）。`/` 直接重定向到 `/cases`——默认落地页是"我的单据"。
 *
 * 提单刻意**不进顶栏导航**（ux §1.2）：顶栏每多一项，"当前在哪个域"就模糊一分；
 * 提单是低频、单角色动作，放在 P2 页头当主按钮，URL `/submit` 也能直接进。
 */

import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'

import { AppLayout } from './components/shell/AppShell'
import { SessionProvider } from './hooks/useSession'
import { AssistantPage } from './pages/AssistantPage'
import { CaseDetailPage } from './pages/CaseDetailPage'
import { CasesPage } from './pages/CasesPage'
import { InboxPage } from './pages/InboxPage'
import { SubmitPage } from './pages/SubmitPage'

export default function App() {
  return (
    <SessionProvider>
      <BrowserRouter>
        <Routes>
          <Route element={<AppLayout />}>
            <Route index element={<Navigate to="/cases" replace />} />
            <Route path="/submit" element={<SubmitPage />} />
            <Route path="/cases" element={<CasesPage />} />
            <Route path="/inbox" element={<InboxPage />} />
            <Route path="/cases/:id" element={<CaseDetailPage />} />
            <Route path="/assistant" element={<AssistantPage />} />
            <Route path="*" element={<Navigate to="/cases" replace />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </SessionProvider>
  )
}
