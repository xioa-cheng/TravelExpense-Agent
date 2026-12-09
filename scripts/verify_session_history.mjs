// 会话存档验证：用 Edge headless + CDP 真点一遍客服页，验证
//   1) 发问题 → 对话上屏
//   2) 新会话 → 屏幕清空，但旧会话进"历史会话"
//   3) 点历史 → 切回旧对话，问题还在
//   4) 刷新页面 → 当前会话还在（localStorage 恢复）
//   5) 换身份 → 看不到上一个身份的会话（按身份隔离）
//
// 前置：后端 8000、前端 5173、Edge --remote-debugging-port=9222 都已起。
// 用法：node scripts/verify_session_history.mjs

const CDP = 'http://127.0.0.1:9222'
const ORIGIN = 'http://127.0.0.1:5173'
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function target() {
  for (let i = 0; i < 40; i++) {
    try {
      const list = await (await fetch(`${CDP}/json`)).json()
      const page = list.find((t) => t.type === 'page' && t.webSocketDebuggerUrl)
      if (page) return page.webSocketDebuggerUrl
    } catch {}
    await sleep(250)
  }
  throw new Error('CDP 目标没起来')
}

class Client {
  constructor(ws) { this.ws = ws; this.id = 0; this.waiters = new Map(); this.errors = [] }
  static async open() {
    const ws = new WebSocket(await target())
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej })
    const c = new Client(ws)
    ws.onmessage = (e) => {
      const m = JSON.parse(e.data)
      if (m.id && c.waiters.has(m.id)) {
        const { resolve, reject } = c.waiters.get(m.id)
        c.waiters.delete(m.id)
        m.error ? reject(new Error(JSON.stringify(m.error))) : resolve(m.result)
      } else if (m.method === 'Runtime.exceptionThrown') {
        c.errors.push(m.params.exceptionDetails?.exception?.description || 'exception')
      }
    }
    await c.send('Page.enable'); await c.send('Runtime.enable')
    return c
  }
  send(method, params = {}) {
    const id = ++this.id
    return new Promise((resolve, reject) => {
      this.waiters.set(id, { resolve, reject })
      this.ws.send(JSON.stringify({ id, method, params }))
    })
  }
  async evaluate(expression) {
    const r = await this.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || 'evaluate error')
    return r.result?.value
  }
  async goto(url, wait = 2200) {
    this.errors.length = 0
    await this.send('Page.navigate', { url })
    await sleep(wait)
  }
  text() { return this.evaluate('document.body.innerText') }
}

// React 受控输入：用原生 setter 触发 onChange
async function typeQuestion(client, q) {
  await client.evaluate(`(() => {
    const el = document.querySelector('input[aria-label="向客服提问"]');
    if (!el) throw new Error('input not found');
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    setter.call(el, ${JSON.stringify(q)});
    el.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
  })()`)
}
async function clickButton(client, predicateJs) {
  return client.evaluate(`(() => {
    const btns = [...document.querySelectorAll('button')];
    const el = btns.find(b => ${predicateJs});
    if (!el) throw new Error(${JSON.stringify('button not found: ' + predicateJs)});
    el.click();
    return true;
  })()`)
}
async function clickTextLink(client, label) {
  return client.evaluate(`(() => {
    const el = [...document.querySelectorAll('a,button,span')].find(x => x.textContent.trim() === ${JSON.stringify(label)});
    if (!el) throw new Error('link not found: ${label}');
    el.click();
    return true;
  })()`)
}

const results = []
function check(name, cond, detail) {
  results.push({ name, ok: !!cond, detail })
  console.log(`${cond ? 'PASS' : 'FAIL'}  ${name}${detail ? '  — ' + detail : ''}`)
}

const c = await Client.open()
const UNIQ = `会话验证${Date.now()}`

// 先导航到前端域，否则 about:blank 下 localStorage 访问被拒
await c.goto(`${ORIGIN}/assistant`, 2000)
// 清掉历史遗留的客服存档，保证每次运行从干净状态开始
await c.evaluate(`(() => {
  Object.keys(localStorage).filter(k => k.startsWith('remit.kefu.store.')).forEach(k => localStorage.removeItem(k));
  return true;
})()`)

// ——— 场景 1：员工身份 E1001，发一条问题 ———
await c.evaluate(`localStorage.setItem('remit.identity', JSON.stringify({ employee_id: 'E1001' }))`)
await c.goto(`${ORIGIN}/assistant`, 2500)
await typeQuestion(c, UNIQ)
await clickButton(c, `b.textContent.trim() === '发送'`)
// 轮询等真模型回答落定（问题文本出现且不再"正在核查"），最多 30s
for (let i = 0; i < 60; i++) {
  const convo = await c.evaluate(`document.querySelector('[aria-label="对话记录"]')?.innerText || ''`)
  if (convo.includes(UNIQ) && !convo.includes('正在核查')) break
  await sleep(500)
}
let text = await c.text()
check('发问题后对话上屏', text.includes(UNIQ), `找到问题文本=${text.includes(UNIQ)}`)

// 抓当前 localStorage 存档，确认第一条会话已落盘
let store = await c.evaluate(`(() => {
  const k = Object.keys(localStorage).find(k => k.startsWith('remit.kefu.store.'));
  return k ? { key: k, data: JSON.parse(localStorage.getItem(k)) } : null;
})()`)
check('当前会话已落盘 localStorage', !!store && store.data.conversations.some(x => x.firstQuestion === UNIQ),
  store ? `key=${store.key} 会话数=${store.data.conversations.length}` : '无存档')

// ——— 场景 2：点新会话 → 屏幕清空但历史出现 ———
await clickTextLink(c, '新会话')
await sleep(600)
text = await c.text()
// 只看"对话记录"区，历史列表里出现旧问题是正常的
const convoText = await c.evaluate(`document.querySelector('[aria-label="对话记录"]')?.innerText || ''`)
check('新会话后对话记录区清空', !convoText.includes(UNIQ),
  `对话区仍含旧问题=${convoText.includes(UNIQ)}`)
check('新会话后历史会话列表出现', text.includes('历史会话') && text.includes(UNIQ),
  `历史区含旧问题=${text.includes(UNIQ)}`)

// ——— 场景 3：点历史项 → 切回旧对话 ———
await clickButton(c, `b.textContent.includes(${JSON.stringify(UNIQ)})`)
await sleep(600)
text = await c.text()
check('点历史后旧对话回到屏幕', text.includes(UNIQ))

// ——— 场景 4：刷新页面 → 当前会话仍在 ———
await c.goto(`${ORIGIN}/assistant`, 2500)
text = await c.text()
check('刷新后当前会话恢复', text.includes(UNIQ))

// ——— 场景 5：换身份 E3001 → 看不到 E1001 的会话 ———
await c.evaluate(`localStorage.setItem('remit.identity', JSON.stringify({ employee_id: 'E3001' }))`)
await c.goto(`${ORIGIN}/assistant`, 2500)
text = await c.text()
check('换身份后看不到他人会话（隔离）', !text.includes(UNIQ), `新身份页含旧问题=${text.includes(UNIQ)}`)

// 换回来 → 旧会话应还在
await c.evaluate(`localStorage.setItem('remit.identity', JSON.stringify({ employee_id: 'E1001' }))`)
await c.goto(`${ORIGIN}/assistant`, 2500)
text = await c.text()
check('切回原身份后会话还在', text.includes(UNIQ))

const failed = results.filter((r) => !r.ok)
console.log(`\n结果：${results.length - failed.length}/${results.length} 通过`)
process.exit(failed.length === 0 ? 0 : 1)
