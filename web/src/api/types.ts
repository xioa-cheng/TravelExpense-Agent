/**
 * 接口类型：照抄契约 §3 的形状，并按后端实际响应校正（ux-spec §10 的 8 处差异）。
 *
 * 三条与契约示例不同的地方，都在字段注释里标了原因：
 * 1. `CaseDetail` 现在**确实**带 `trip_task/trip_location/trip_time/estimated_cost_cents/
 *    updated_at`（后端已补齐，原先缺这 5 个字段）；
 * 2. `RagHit.score` 是 RRF 融合分，不是百分比，可为 0（历史数据未记录）；
 * 3. `EventItem.event_type` 是机器码（`CASE_CREATED` / `N3.pass`），渲染前必须过映射模块。
 */

/** 金额一律整数分。显示走 `formatCents()`，组件里禁止 `/100`。 */
export type Cents = number;

/** 7 个业务状态。用 string 而非字面量联合：后端 `meta.statuses` 是唯一来源，
 * 徽章映射未命中时应降级而不是编译失败（与事件码同一条纪律）。 */
export type Status = string;

export interface Pending {
  node: string;
  /** 角色名（不是人名），待办箱按它筛 */
  role: string;
  question: string;
  /** 作答面板的全部素材。各节点键不同，按 `node` 分派渲染。 */
  payload: Record<string, unknown>;
}

export interface CaseListItem {
  case_id: string;
  status: Status;
  trip_task: string;
  trip_location: string;
  trip_time: string;
  employee_id: string;
  estimated_cost_cents: Cents;
  calculated_cents: Cents | null;
  approved_amount_cents: Cents | null;
  /** 含 `""` 与 `无（排下一批）`、`项目负责人（承担待确认）`、人名等脏值 → 原样渲染 */
  current_pending_role: string;
  /**
   * 承担项目 **可选**：`CaseListItem` 的响应里没有这个字段（只有 `CaseResponse` 有）。
   * 列表页的「项目」列因此显示 `—`——这是数据缺口，不在此处编一个值填上。
   * 标成可选而不是删掉，是为了让"列表 someday 补上"时不用改两处代码。
   */
  tentative_project?: string;
  updated_at: string;
}

export interface CaseListResponse {
  items: CaseListItem[];
  total_returned: number;
}

export interface CaseDetail extends CaseListItem {
  pending: Pending | null;
  tentative_project: string;
  project_allocation: Record<string, string>;
  approval_timestamp: string;
  result: Record<string, unknown> | null;
}

export interface TodoItem extends CaseListItem {
  pending: Pending;
  /** 卡住开始时间，用于「等了多久」 */
  waiting_since: string;
}

export interface TodoResponse {
  role: string;
  items: TodoItem[];
  total_returned: number;
}

export interface EventItem {
  /** 机器码：`CASE_CREATED` / `{node}.{action}`，禁止直接渲染 */
  event_type: string;
  /** 实测 10 种形态，含人名与带项目后缀 → 原样显示，不做归一化 */
  actor_role: string;
  actor_id: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface ToolTrace {
  round: number;
  tool_name: string;
  /** 实测全库为 `{}`，不渲染参数列 */
  args: Record<string, unknown>;
  /** 实测单键 `text`，只渲染 text，禁止 stringify */
  result_summary: Record<string, unknown>;
  created_at: string;
}

export interface RagHit {
  /** 实测恒为 `""`，不渲染 */
  chunk_id: string;
  /** 是「出处标签」不是条款号：`第3条` / `C005-2` / `财务审核员 唐映秋` */
  clause_no: string;
  doc_title: string;
  /** rule / process / case */
  doc_type: string;
  /** RRF 融合分，无量纲（0.9~1.3 正常，可 >1）。0 = 历史数据未记录 → 显示 `—` */
  score: number;
  /** 正文前 160 字 */
  preview: string;
}

export interface RagTrace {
  node: string;
  location: string;
  query: string;
  doc_types: string[];
  hits: RagHit[];
  /** 多段 markdown（含 `**` 与 `- `），前端做两种标记降级 */
  basis: string;
  created_at: string;
}

export interface TracesResponse {
  tool_traces: ToolTrace[];
  rag_traces: RagTrace[];
}

export interface DecisionRequest {
  node: string;
  /** 必须匹配服务端 `pending.role`（从服务端拿的角色名，不是本地选中身份） */
  role: string;
  action: string;
  fields: Record<string, unknown>;
  note: string;
}

export interface SubmitRequest {
  case_id?: string;
  employee_id: string;
  trip_task: string;
  trip_location: string;
  trip_time: string;
  estimated_cost_cents: Cents;
  amount_cents: Cents;
  projects: string[];
  submitted_materials: string[];
  missing_documents: string[];
  has_duplicate: boolean;
  over_standard: boolean;
  free_text_note: string;
}

export interface MeResponse {
  user_id: string;
  employee_id: string;
  role: string;
  role_code: string;
  projects: string[];
  full_access: boolean;
  project_scoped: boolean;
  scope: {
    all_access: boolean;
    employee_id: string | null;
    projects: string[];
    /** true = 这个身份查不到任何单，是设计不是故障 */
    is_empty: boolean;
  };
}

export interface Identity {
  name: string;
  employee_id: string;
  /** ASCII 角色码，只能这个进 `X-Role` 头 */
  role: string;
  role_name: string;
  projects: string[];
}

export interface RoleOption {
  code: string;
  name: string;
}

export interface MetaOptions {
  projects: Array<{ code: string; label: string }>;
  cities: string[];
  expense_types: string[];
  roles: RoleOption[];
  /** 7 个，含「暂停」「已付款」 */
  statuses: string[];
  /** 节点 → 允许动作。作答按钮的唯一来源，禁止前端硬编码 */
  actions: Record<string, string[]>;
  identities: Identity[];
  notes: string[];
}

/* ── 客服（P5）：与审批链路是两套 trace，响应里只有 `RUN-` 前缀 ── */
export interface AskRequest {
  question: string;
  session_id?: string | null;
}

export interface AskResponse {
  run_id: string;
  session_id: string;
  answer: string;
  verdict: string;
  intent: string;
  entities: Record<string, unknown>;
  tool_calls: number;
  evidence_ids: string[];
  budget_left: Record<string, unknown>;
  cases: string[];
  elapsed_ms: number;
}
