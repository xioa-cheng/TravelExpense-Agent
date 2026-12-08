/**
 * 会话（身份 + 字典）的唯一状态源。
 *
 * 三条踩过的坑：
 * 1. 选中身份**同时**写 localStorage 与内存 state，且同一个 tick 完成。所有请求从
 *    Context 读身份（绝不从 localStorage 读），否则会出现"下拉已经显示赵敏、请求还
 *    带张伟的头"——现场表现为"切了身份数据没变"，最要命。
 * 2. `X-Role` 只发 ASCII 角色码。中文角色名 / 人名进 header 会直接抛 TypeError。
 * 3. 切完身份必须调一次 `GET /me` 自检：`scope.is_empty` 为真说明这个身份查不到单，
 *    那是设计不是故障；`role_code` 对不上说明头没生效（CORS/拦截器丢头），要报警。
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'

import { ApiError, getMe, getMetaOptions, type RequestIdentity } from '../api/client'
import type { Identity, MeResponse, MetaOptions } from '../api/types'
import { resetObservability } from '../lib/observability'

const STORAGE_KEY = 'remit.identity'

interface SessionValue {
  /** 字典：下拉框、状态列表、动作白名单的唯一来源 */
  meta: MetaOptions | null
  metaError: ApiError | null
  metaLoading: boolean
  /** 当前身份（可能为 null：meta 还没到 / 字典里没有这个工号） */
  identity: Identity | null
  identitySig: string
  setIdentity: (identity: Identity) => void
  /** 发请求用的身份头载荷 */
  requestIdentity: RequestIdentity | null
  /** `/me` 自检结果 */
  me: MeResponse | null
  meError: ApiError | null
  /** 头没生效时的告警文案 */
  identityWarning: string | null
  reloadMeta: () => void
}

const SessionContext = createContext<SessionValue | null>(null)

/** 字典全站只取一次：P1 的下拉、P2 的筛选、P4 的动作白名单都从这里拿 */
let metaPromise: Promise<MetaOptions> | null = null

function fetchMeta(): Promise<MetaOptions> {
  if (!metaPromise) {
    // 字典是公开常量，不校验身份；仍然带上头是为了让预检请求里的 X-Role 可见
    metaPromise = getMetaOptions({ identity: null }).catch((err: unknown) => {
      metaPromise = null
      throw err
    })
  }
  return metaPromise
}

function readStoredEmployeeId(): string | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as { employee_id?: unknown }
    return typeof parsed.employee_id === 'string' ? parsed.employee_id : null
  } catch {
    return null
  }
}

function sameProjects(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false
  const setB = new Set(b)
  return a.every((item) => setB.has(item))
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [meta, setMeta] = useState<MetaOptions | null>(null)
  const [metaError, setMetaError] = useState<ApiError | null>(null)
  const [metaLoading, setMetaLoading] = useState(true)
  const [identity, setIdentityState] = useState<Identity | null>(null)
  const [me, setMe] = useState<MeResponse | null>(null)
  const [meError, setMeError] = useState<ApiError | null>(null)
  const [identityWarning, setIdentityWarning] = useState<string | null>(null)
  const [metaNonce, setMetaNonce] = useState(0)

  // 切换身份时用它丢弃迟到的 /me 响应（否则旧身份的自检结果会盖掉新的）
  const meSeq = useRef(0)

  useEffect(() => {
    let alive = true
    setMetaLoading(true)
    fetchMeta()
      .then((options) => {
        if (!alive) return
        setMeta(options)
        setMetaError(null)
        // 恢复上次选择；工号不在字典里（改过演示身份表）则回落到第一个
        const stored = readStoredEmployeeId()
        const found = options.identities.find((item) => item.employee_id === stored)
        setIdentityState(found ?? options.identities[0] ?? null)
      })
      .catch((err: unknown) => {
        if (!alive) return
        setMetaError(err instanceof ApiError ? err : new ApiError(0, 'network_error', String(err)))
      })
      .finally(() => {
        if (alive) setMetaLoading(false)
      })
    return () => {
      alive = false
    }
  }, [metaNonce])

  const setIdentity = useCallback((next: Identity) => {
    // 内存与 localStorage 同一 tick 更新：UI 立刻变，下一次 fetch 拿到的就是新头
    setIdentityState(next)
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({ employee_id: next.employee_id }))
    } catch {
      // 隐私模式下 localStorage 会抛：不影响本次会话，忽略
    }
  }, [])

  const requestIdentity = useMemo<RequestIdentity | null>(
    () =>
      identity
        ? { employee_id: identity.employee_id, role: identity.role, projects: identity.projects }
        : null,
    [identity],
  )

  // 身份变化即自检：/me 是"头真的生效了"的唯一证据
  useEffect(() => {
    if (!identity) return
    const seq = meSeq.current + 1
    meSeq.current = seq
    const headers: RequestIdentity = {
      employee_id: identity.employee_id,
      role: identity.role,
      projects: identity.projects,
    }
    setMeError(null)
    getMe({ identity: headers })
      .then((response) => {
        if (meSeq.current !== seq) return
        setMe(response)
        // 校验三项：角色 / 工号 / 项目，任一不符即视为头没生效。
        //
        // `role_code` 现在后端会原样回显（发什么 code 回什么 code）；这里仍保留
        // 按中文角色名（`role`）兜底，因为历史版本会反查 `ROLE_ALIASES`——「财务审核员」
        // 同时对应 auditor 与 finance 两个码位，反查只命中第一个（当时实测发 finance、
        // 回 auditor），只按 code 比对会把一次完全正常的切换报成"头没生效"。
        // 双条件两条都留：对旧后端对得上，对新后端也对得上。
        const roleOk = response.role === identity.role_name || response.role_code === identity.role
        if (!roleOk) {
          setIdentityWarning(
            `身份没有生效：X-Role 发的是 ${identity.role}，后端收到的是 ${response.role_code || response.role || '（空）'}。刷新页面重试。`,
          )
        } else if (response.employee_id !== identity.employee_id) {
          setIdentityWarning(
            `身份没有生效：X-Employee-Id 发的是 ${identity.employee_id}，后端收到的是 ${response.employee_id || '（空）'}。刷新页面重试。`,
          )
        } else if (!sameProjects(response.projects, identity.projects)) {
          setIdentityWarning(
            `身份没有生效：X-Projects 发的是 ${identity.projects.join(',') || '（空）'}，后端收到的是 ${response.projects.join(',') || '（空）'}。刷新页面重试。`,
          )
        } else {
          setIdentityWarning(null)
        }
      })
      .catch((err: unknown) => {
        if (meSeq.current !== seq) return
        setMe(null)
        setMeError(err instanceof ApiError ? err : new ApiError(0, 'network_error', String(err)))
      })
  }, [identity])

  // 明确叫 replay：
  // 切换身份 = 换人看同一份数据。上次身份留下的 case.xxx 痕迹不该继续挂在顶栏。
  useEffect(() => {
    resetObservability()
  }, [identity])

  const reloadMeta = useCallback(() => {
    metaPromise = null
    setMetaNonce((nonce) => nonce + 1)
  }, [])

  const value = useMemo<SessionValue>(
    () => ({
      meta,
      metaError,
      metaLoading,
      identity,
      identitySig: identity ? `${identity.employee_id}/${identity.role}/${identity.projects.join(',')}` : 'none',
      setIdentity,
      requestIdentity,
      me,
      meError,
      identityWarning,
      reloadMeta,
    }),
    [meta, metaError, metaLoading, identity, setIdentity, requestIdentity, me, meError, identityWarning, reloadMeta],
  )

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>
}

export function useSession(): SessionValue {
  const value = useContext(SessionContext)
  if (!value) throw new Error('useSession 必须在 SessionProvider 内使用')
  return value
}
