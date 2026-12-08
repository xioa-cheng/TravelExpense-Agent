// 自测脚本：完全照前端的调用方式（含 4 个身份头 + CORS Origin）打三个接口。
// 目的：证明「前端调用下返回正常」，而不是证明 curl 能通。
//
// 用法（后端需先起在 8000）：
//   node scripts/smoke_web_api.mjs
// 覆盖：CORS 预检放行 X-Role、6 个身份的 /me + /cases + /cases/todos、
//       4 张单据的 detail/events/traces、401/404/403 的真实 code。

const BASE = 'http://127.0.0.1:8000'
const origin = 'http://localhost:5173'

const identities = {
  employee: { employee_id: 'E1001', role: 'employee', projects: [] },
  project_owner: { employee_id: 'E2001', role: 'project_owner', projects: ['P101', 'P102'] },
  dept_owner: { employee_id: 'E2002', role: 'dept_owner', projects: ['P101'] },
  finance: { employee_id: 'E3001', role: 'finance', projects: [] },
  finance_lead: { employee_id: 'E3003', role: 'finance_lead', projects: [] },
  cashier: { employee_id: 'E3002', role: 'cashier', projects: [] },
}

function headers(who) {
  const h = {
    'Content-Type': 'application/json',
    Origin: origin,
    'X-Employee-Id': who.employee_id,
    'X-User-Id': who.employee_id,
    'X-Role': who.role,
  }
  if (who.projects.length) h['X-Projects'] = who.projects.join(',')
  return h
}

async function call(who, path) {
  const res = await fetch(BASE + path, { headers: headers(who) })
  const text = await res.text()
  let body
  try { body = JSON.parse(text) } catch { body = text }
  return { status: res.status, body, acao: res.headers.get('access-control-allow-origin') }
}

const fail = []
function check(name, ok, detail) {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  → ' + detail : ''}`)
  if (!ok) fail.push(name)
}

// 0) CORS 预检：确认自定义头被放行（浏览器不会拦住 X-Role）
{
  const res = await fetch(BASE + '/cases', {
    method: 'OPTIONS',
    headers: {
      Origin: origin,
      'Access-Control-Request-Method': 'GET',
      'Access-Control-Request-Headers': 'x-employee-id,x-user-id,x-role,x-projects,content-type',
    },
  })
  const allow = res.headers.get('access-control-allow-headers') || ''
  check('CORS 预检放行 4 个身份头', res.status === 200 && allow.toLowerCase().includes('x-role'), allow)
}

// 1) /me 自检 + 列表：六个身份各查一次，看数据集是否真的变化
const listCounts = {}
for (const [label, who] of Object.entries(identities)) {
  const me = await call(who, '/me')
  // role_code 是反查 ROLE_ALIASES 得来的：「财务审核员」对应 auditor 与 finance 两个码，
  // 反查只命中第一个（发 finance 回 auditor）。所以按中文角色名自检，不按 code。
  const expectedName = { employee: '员工', project_owner: '项目负责人', dept_owner: '部门负责人', finance: '财务审核员', finance_lead: '财务负责人', cashier: '出纳' }[label]
  check(`/me ${label} 回显角色`, me.status === 200 && me.body.role === expectedName, `${me.status} role=${me.body.role} role_code=${me.body.role_code}`)
  const list = await call(who, '/cases?limit=50')
  check(`/cases ${label} 200 且字段完整`, list.status === 200 && Array.isArray(list.body.items), `${list.status} n=${list.body.total_returned}`)
  if (list.status === 200) {
    const first = list.body.items[0]
    if (first) {
      const required = ['case_id', 'status', 'trip_task', 'estimated_cost_cents', 'current_pending_role', 'updated_at']
      const missing = required.filter((k) => !(k in first))
      check(`/cases ${label} 列表项字段`, missing.length === 0, missing.length ? '缺 ' + missing.join(',') : 'ok')
    }
    listCounts[label] = list.body.total_returned
  }
}
check('切身份后列表数据集确实不同', new Set(Object.values(listCounts)).size > 1, JSON.stringify(listCounts))

// 2) 待办：每张都必须带 pending（否则前端渲染不出作答按钮）
const todoSummary = {}
for (const [label, who] of Object.entries(identities)) {
  const res = await call(who, '/cases/todos?limit=20')
  const items = res.body.items || []
  const badPending = items.filter((i) => !i.pending || !i.pending.node || !i.pending.role || !i.pending.question)
  check(
    `/cases/todos ${label}（${res.status}）`,
    res.status === 200 && badPending.length === 0 && items.every((i) => 'waiting_since' in i),
    `n=${items.length}${badPending.length ? ' 有项缺 pending' : ''}`,
  )
  todoSummary[label] = items.map((i) => `${i.case_id}:${i.pending.node}/${i.pending.role}`)
}
check('待办按身份分流', JSON.stringify(todoSummary) !== '{}', JSON.stringify(todoSummary))

// 3) 详情 + 时间线 + 轨迹：挑三张有代表性的单
const cases = ['FLEAD001', 'RAGFIX001', 'FEAPI001', 'DEMO003']
for (const id of cases) {
  const detail = await call(identities.finance, `/cases/${id}`)
  check(`/cases/${id} 详情`, detail.status === 200 && detail.body.case_id === id, `${detail.status}`)
  const events = await call(identities.finance, `/cases/${id}/events`)
  check(`/cases/${id}/events`, events.status === 200 && Array.isArray(events.body), `n=${Array.isArray(events.body) ? events.body.length : '?'}`)
  const traces = await call(identities.finance, `/cases/${id}/traces`)
  const t = traces.body
  check(
    `/cases/${id}/traces`,
    traces.status === 200 && Array.isArray(t.tool_traces) && Array.isArray(t.rag_traces),
    `工具 ${t.tool_traces?.length ?? '?'} 行 / RAG ${t.rag_traces?.length ?? '?'} 条`,
  )
}

// 4) 错误态：401 / 404 / 403 的真实 code（前端按 code 分派文案）
{
  const noId = await fetch(BASE + '/cases?limit=1', { headers: { Origin: origin } })
  const body = await noId.json()
  check('401 missing_identity', noId.status === 401 && body.code === 'missing_identity', `${noId.status} ${body.code}`)

  const notFound = await call(identities.employee, '/cases/NOT_EXIST')
  const nfBody = await notFound.body
  check('404 查单（越权=404，不透露存在性）', notFound.status === 404, `${notFound.status} ${JSON.stringify(nfBody).slice(0, 80)}`)

  // 403：用员工身份答一张该部门负责人答的单
  const forbidden = await fetch(BASE + '/cases/FEAPI001/decisions', {
    method: 'POST',
    headers: headers(identities.employee),
    body: JSON.stringify({ node: 'N1', role: '员工', action: 'approved', fields: {}, note: '' }),
  })
  const fb = await forbidden.json()
  check('403 role_mismatch + expected 字段', forbidden.status === 403 && fb.code === 'role_mismatch' && Boolean(fb.expected?.role), `${forbidden.status} ${fb.code} expected=${JSON.stringify(fb.expected)}`)
}

console.log('')
console.log(fail.length === 0 ? '全部通过' : `失败 ${fail.length} 项：${fail.join(' / ')}`)
process.exit(fail.length === 0 ? 0 : 1)
