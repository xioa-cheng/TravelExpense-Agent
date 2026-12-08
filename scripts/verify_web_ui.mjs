// 真渲染自测：用 Edge headless + CDP 逐页跑，抓 innerText 与控制台异常。
// 这样"页面能打开并显示真实数据"是被浏览器验证过的，不是靠读代码猜。
//
// 用法（三样都要先起）：
//   1) 后端   ./.venv/Scripts/python.exe -m uvicorn app.main:app --port 8000
//   2) 前端   cd web && npm run dev          # 注意下面 ORIGIN 用 127.0.0.1
//   3) 浏览器 "…/msedge.exe" --headless=new --remote-debugging-port=9222 \
//               --user-data-dir="%TEMP%\edge-verify" about:blank
//   然后  node scripts/verify_web_ui.mjs
//
// ORIGIN 必须是 127.0.0.1 而不是 localhost：vite 只监听 127.0.0.1，
// 而 localhost 在 Windows 上会被解析成 ::1，连不上会得到 `CDP 目标没起来` 之外的
// 一片空白页面（排查过一次，记在这里）。

const CDP = 'http://127.0.0.1:9222'
const ORIGIN = 'http://127.0.0.1:5173'

async function target() {
  for (let i = 0; i < 40; i++) {
    try {
      const list = await (await fetch(`${CDP}/json`)).json()
      const page = list.find((t) => t.type === 'page' && t.webSocketDebuggerUrl)
      if (page) return page.webSocketDebuggerUrl
    } catch {}
    await new Promise((r) => setTimeout(r, 250))
  }
  throw new Error('CDP 目标没起来')
}

class Client {
  constructor(ws) { this.ws = ws; this.id = 0; this.waiters = new Map(); this.errors = []; this.console = [] }
  static async open() {
    const url = await target()
    const ws = new WebSocket(url)
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej })
    const client = new Client(ws)
    ws.onmessage = (event) => {
      const msg = JSON.parse(event.data)
      if (msg.id && client.waiters.has(msg.id)) {
        const { resolve, reject } = client.waiters.get(msg.id)
        client.waiters.delete(msg.id)
        msg.error ? reject(new Error(JSON.stringify(msg.error))) : resolve(msg.result)
      } else if (msg.method === 'Runtime.exceptionThrown') {
        client.errors.push(msg.params.exceptionDetails?.exception?.description || msg.params.exceptionDetails?.text || 'exception')
      } else if (msg.method === 'Runtime.consoleAPICalled') {
        const level = msg.params.type
        const text = (msg.params.args || []).map((a) => a.value ?? a.description ?? '').join(' ')
        if (level === 'error' || level === 'warning') client.errors.push(`[console.${level}] ${text}`)
        else client.console.push(text)
      } else if (msg.method === 'Log.entryAdded') {
        const entry = msg.params.entry
        if (entry.level === 'error') client.errors.push(`[log] ${entry.text}`)
      }
    }
    await client.send('Page.enable')
    await client.send('Runtime.enable')
    await client.send('Log.enable')
    return client
  }
  send(method, params = {}) {
    const id = ++this.id
    return new Promise((resolve, reject) => {
      this.waiters.set(id, { resolve, reject })
      this.ws.send(JSON.stringify({ id, method, params }))
    })
  }
  async evaluate(expression) {
    const res = await this.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })
    return res.result?.value
  }
  async goto(url, wait = 2600) {
    this.errors.length = 0
    await this.send('Page.navigate', { url })
    await new Promise((r) => setTimeout(r, wait))
    return this.evaluate('document.body.innerText')
  }
}

const scenarios = [
  { name: 'P2 /cases 员工', identity: 'E1001', path: '/cases', expect: ['我方单据', 'scope: own', 'X-Role: employee', 'FLEAD001', '当前在'] },
  { name: 'P2 /cases 财务', identity: 'E3001', path: '/cases', expect: ['scope: finance', 'X-Role: finance', '全部'] },
  { name: 'P3 /inbox 部门负责人', identity: 'E2002', path: '/inbox', expect: ['待办箱', '该你答 · N1', '这次行程及预计支出是否获准', 'scope: P101'] },
  { name: 'P3 /inbox 财务审核员', identity: 'E3001', path: '/inbox', expect: ['待办箱', '该你答 · N3', '财务初检'] },
  { name: 'P3 /inbox 员工（空态B）', identity: 'E1001', path: '/inbox', expect: ['员工没有审批待办', '去我的单据'] },
  { name: 'P4 /cases/DEMO001 财务（N3 作答）', identity: 'E3001', path: '/cases/DEMO001', expect: ['审批时间线', '模型判定轨迹', '命中条款', 'N3', '财务初检', '按标准通过', '退回补件', '核减后通过', '估', '算', '批'] },
  { name: 'P4 /cases/RAGFIX001 财务（轨迹+证据）', identity: 'E3001', path: '/cases/RAGFIX001', expect: ['模型判定轨迹', '次工具调用', '末轮 FINISH', '主动收尾', '命中 5 条', '依据', '境内差旅报销管理办法', '第3条'] },
  { name: 'P4 /cases/FLEAD001 终态块', identity: 'E3001', path: '/cases/FLEAD001', expect: ['审批时间线', '已批准待付款', '这张单已结束', '返回待办箱', '再看一张'] },
  { name: 'P4 /cases/DEMO003 财务负责人（N6）', identity: 'E3003', path: '/cases/DEMO003', expect: ['N6', '正式批准', '批准后金额不可再改', '追加批准'] },
  { name: 'P4 404', identity: 'E1001', path: '/cases/NOPE404', expect: ['单据不存在或你无权查看'] },
  { name: 'P1 /submit', identity: 'E1001', path: '/submit', expect: ['提交报销单', '出差事由', '出差城市', '预计支出', '演示参数'] },
  { name: 'P5 /assistant', identity: 'E3001', path: '/assistant', expect: ['客服对话', 'agent: check', 'project: kefu', '新会话', '只读不改单'] },
]

const client = await Client.open()
await client.goto(`${ORIGIN}/cases`, 1500)

let failed = 0
const report = []
for (const scenario of scenarios) {
  // 写 localStorage（等价于用户在下拉里选人），然后直接导航
  await client.evaluate(`localStorage.setItem('remit.identity', JSON.stringify({ employee_id: '${scenario.identity}' }))`)
  const text = await client.goto(ORIGIN + scenario.path, scenario.path.includes('/cases/') ? 3400 : 2800)
  const missing = (scenario.expect || []).filter((kw) => !text.includes(kw))
  // 404 页会真的打出三条 404 资源日志（三个接口都 404），那是预期现象，不算运行期错误
  const errs = client.errors.filter(
    (e) => !e.includes('DevTools') && !e.includes('favicon') && !(scenario.path.includes('NOPE') && /404/.test(e)),
  )
  const ok = missing.length === 0 && errs.length === 0
  if (!ok) failed++
  report.push({ scenario, ok, missing, errs, preview: text.replace(/\s+/g, ' ').slice(0, 260) })
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${scenario.name}`)
  if (missing.length) console.log(`      缺: ${missing.join(' | ')}`)
  if (errs.length) console.log(`      控制台: ${errs.slice(0, 3).join(' | ')}`)
}

console.log('\n=== 逐页可见文本摘录 ===')
for (const item of report) console.log(`- ${item.scenario.name}\n  ${item.preview}`)
console.log(`\n${failed === 0 ? '全部通过' : `失败 ${failed} 页`}`)
process.exit(failed === 0 ? 0 : 1)
