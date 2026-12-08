/**
 * 唯一的 fetch 封装：注入身份头、把后端错误体解析成 `ApiError`。
 *
 * 两条硬约束（都是踩过的坑）：
 * 1. `X-Role` **只能放 ASCII 角色码**。中文角色名或人名塞进 header，`Headers.set()`
 *    会直接抛 `TypeError: Invalid character in header content` —— 而且是在 fetch 之前抛，
 *    看起来像"请求没发出去"。身份在这里被显式校验一次。
 * 2. 后端有两套错误体：领域错误走 `AppError` → `{code, detail}`；
 *    `HTTPException`（404 查单、客服 409）→ 只有 `{detail}`。所以 `code` 必须可缺省，
 *    缺省时按状态码补一个**真实**的默认值，禁止让界面落到"未知错误"。
 */

import type { AskRequest, AskResponse, DecisionRequest, CaseDetail, CaseListResponse, EventItem, MeResponse, MetaOptions, SubmitRequest, TodoResponse, TracesResponse } from './types'

export const API_BASE = 'http://127.0.0.1:8000'

/** 发请求需要的身份信息。`role` 必须是 ASCII 角色码。 */
export interface RequestIdentity {
  employee_id: string
  role: string
  projects: string[]
}

/** 非 ASCII 角色码的兜底：宁可发一个合法但查不到数据的角色，也不能让请求抛异常。 */
const FALLBACK_ROLE = 'employee'

const ASCII_ROLE = /^[A-Za-z0-9_-]+$/

/** 状态码 → 契约 §5 的真实 code。仅在响应体没给 code 时使用。 */
const CODE_BY_STATUS: Record<number, string> = {
  400: 'invalid_action',
  401: 'missing_identity',
  403: 'role_mismatch',
  404: 'case_not_found',
  409: 'state_conflict',
  503: 'runtime_not_ready',
}

export class ApiError extends Error {
  /** HTTP 状态码；0 表示请求根本没发出去（连不上后端 / CORS 被拦） */
  readonly status: number
  readonly code: string
  readonly detail: string
  /** 领域错误带的额外字段。409/403 会带 `expected: {node, role, ask_id}`，
   * 界面靠它说清"现在该谁答"，而不是笼统地"重试"。 */
  readonly extra: Record<string, unknown>

  constructor(status: number, code: string, detail: string, extra: Record<string, unknown> = {}) {
    super(detail || code)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.detail = detail
    this.extra = extra
  }

  /** 网络层失败（后端没起 / CORS / 断网），与"后端明确拒绝"分开处理 */
  get isNetwork(): boolean {
    return this.status === 0
  }

  /** 服务端告知的"当前该哪个节点 / 哪个岗位作答" */
  get expected(): { node: string; role: string } | null {
    const raw = this.extra.expected
    if (!raw || typeof raw !== 'object') return null
    const rec = raw as Record<string, unknown>
    if (typeof rec.node !== 'string' || typeof rec.role !== 'string') return null
    return { node: rec.node, role: rec.role }
  }
}

function headersFor(identity: RequestIdentity | null): HeadersInit {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (!identity) return headers

  const role = ASCII_ROLE.test(identity.role) ? identity.role : FALLBACK_ROLE
  headers['X-Employee-Id'] = identity.employee_id
  // 契约 §6：X-User-Id 统一等于 X-Employee-Id
  headers['X-User-Id'] = identity.employee_id
  headers['X-Role'] = role
  if (identity.projects.length > 0) headers['X-Projects'] = identity.projects.join(',')
  return headers
}

async function parseError(res: Response): Promise<ApiError> {
  let code = ''
  let detail = ''
  const extra: Record<string, unknown> = {}
  const raw = await res.text()
  if (raw) {
    try {
      const body = JSON.parse(raw) as Record<string, unknown>
      if (typeof body.code === 'string') code = body.code
      if (typeof body.detail === 'string') detail = body.detail
      // FastAPI 请求校验失败时 detail 是数组
      else if (Array.isArray(body.detail)) detail = '请求参数不合法'
      // 其余字段（expected / allowed / case_id …）原样保留给界面用
      for (const [key, value] of Object.entries(body)) {
        if (key !== 'code' && key !== 'detail') extra[key] = value
      }
    } catch {
      detail = raw.slice(0, 200)
    }
  }
  return new ApiError(res.status, code || CODE_BY_STATUS[res.status] || `http_${res.status}`, detail, extra)
}

interface RequestOptions {
  identity: RequestIdentity | null
  signal?: AbortSignal
}

async function request<T>(path: string, init: RequestInit, options: RequestOptions): Promise<T> {
  let res: Response
  try {
    res = await fetch(`${API_BASE}${path}`, {
      ...init,
      signal: options.signal,
      headers: { ...headersFor(options.identity), ...(init.headers as Record<string, string> | undefined) },
    })
  } catch (err) {
    // 主动取消不算失败：交给调用方的 AbortError 分支处理
    if (err instanceof DOMException && err.name === 'AbortError') throw err
    throw new ApiError(0, 'network_error', `连不上后端（${API_BASE.replace('http://', '')}）`)
  }

  if (!res.ok) throw await parseError(res)
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

function query(params: Record<string, string | number | undefined | null>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue
    search.set(key, String(value))
  }
  const qs = search.toString()
  return qs ? `?${qs}` : ''
}

/* ─────────────────────────── 元数据与身份 ─────────────────────────── */

/** N1 字典。全站只取一次（P1 的下拉、P4 的动作白名单都来自它）。 */
export const getMetaOptions = (options: RequestOptions) =>
  request<MetaOptions>('/meta/options', { method: 'GET' }, options)

/** N2 身份自检：切完身份调一次，确认请求头真的生效了。 */
export const getMe = (options: RequestOptions) => request<MeResponse>('/me', { method: 'GET' }, options)

/* ─────────────────────────────── 单据 ─────────────────────────────── */

export const listCases = (
  params: { status?: string; limit?: number },
  options: RequestOptions,
) => request<CaseListResponse>(`/cases${query({ status: params.status, limit: params.limit })}`, { method: 'GET' }, options)

export const listTodos = (params: { limit?: number }, options: RequestOptions) =>
  request<TodoResponse>(`/cases/todos${query({ limit: params.limit })}`, { method: 'GET' }, options)

/** 查单。`pending` 由后端回图里读，可能为 null（跑完 / 无 interrupt）。 */
export const getCase = (caseId: string, options: RequestOptions) =>
  request<CaseDetail>(`/cases/${encodeURIComponent(caseId)}`, { method: 'GET' }, options)

/** N5 审批时间线，按 `created_at` 升序。 */
export const getCaseEvents = (caseId: string, options: RequestOptions) =>
  request<EventItem[]>(`/cases/${encodeURIComponent(caseId)}/events`, { method: 'GET' }, options)

/** N6 工具轨迹 + RAG 证据，是 P4 的主视觉素材。 */
export const getCaseTraces = (caseId: string, options: RequestOptions) =>
  request<TracesResponse>(`/cases/${encodeURIComponent(caseId)}/traces`, { method: 'GET' }, options)

export const submitCase = (body: SubmitRequest, options: RequestOptions) =>
  request<CaseDetail>('/cases', { method: 'POST', body: JSON.stringify(body) }, options)

export const submitDecision = (caseId: string, body: DecisionRequest, options: RequestOptions) =>
  request<CaseDetail>(
    `/cases/${encodeURIComponent(caseId)}/decisions`,
    { method: 'POST', body: JSON.stringify(body) },
    options,
  )

/* ─────────────────────────────── 客服 ─────────────────────────────── */

export const askCheck = (body: AskRequest, options: RequestOptions) =>
  request<AskResponse>('/check/ask', { method: 'POST', body: JSON.stringify(body) }, options)
