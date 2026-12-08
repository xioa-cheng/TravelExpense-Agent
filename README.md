# 差旅报销自动化系统

把差旅报销从「提交 → 等人看 → 退回 → 再提交」变成一条**有节点、有留痕**的流程：八个审批节点由 LangGraph 编排，财务预检环节用 RAG 查制度 + 手写 ReAct 循环核对材料。

演示项目，不接真实财务系统，数据为构造样本。

---

## 为什么这样设计

企业报销卡在两件事上，两个设计决定都由此而来。

### 一、员工不知道单子卡在哪

所以每个节点都落事件（`case_event`），状态由 checkpoint 按 `case_id` 隔离保存。人工卡点用 `interrupt()` 实现，恢复时不重跑之前的节点——`n3_compute / n3_confirm` 之所以拆成两个节点，就是为了避免 resume 时重放把模型和工具再跑一遍。

### 二、财务预检容易「看起来查过了」

所以 N3 的必查项**由代码强制，不靠模型自觉**：

- `check_missing` / `check_project` 写在必查清单里，漏调会被循环判成"没查完"、打回重查
- 手写 ReAct 循环（`n3_precheck.py::run_agent`），不用 `create_agent`，因为要自己控制轮数上界、重复调用检测和兜底路径
- **`FINISH` 与 `FAILED` 分开**：前者表示 Agent 判断证据够了，后者表示根本没判断完。两者混在一起，模型挂了也会产出一份看起来正常的摘要

---

## 架构

```
N1 出差申请 → N2 提交 → N3 财务预检 → N4 项目确认 → N5 财务复核
                                    ↓（人工卡点 interrupt）
                             N6 审批 → N7 付款批次 → N8 付款

RAG 制度检索：向量桶 + BM25 → RRF 融合 → 规则 rerank
```

旁路（只读，不进业务图）：`POST /check/ask` 只读核对客服，见下文。

## 目录

```
app/
├─ api/         cases / decisions / meta 三组路由（meta 供前端字典与身份自检）
├─ graph/       LangGraph 编排：build.py 建图，nodes/ 下 N1–N8，tools/ 下工具注册表
├─ check/       只读核对客服：七节点单图 + 5 个只读工具 + 只读网关（不 import graph）
├─ rag/         切块、向量桶、BM25、RRF 融合、规则 rerank
├─ dao/         数据访问，SQL 只在这里出现
├─ models/      单据、事件、决策、角色与数据范围（scope.py）
├─ db/          session（七张业务表）、checkpoint、readonly（mode=ro）、check_store（cs.db）
├─ llm/         LLM 客户端，chat / chat_with_tools / chat_json
└─ services/    单据状态机、决策落库
web/           演示前端：Vite + React + TS + Tailwind（5 个页面）
docs/          前端接口契约、视觉方向、体验规范（三份是前后端的对齐物）
evaluation/     load → trial → grade → aggregate 四段式评测
scripts/        check_config、indexer 建索引、try_graph / try_rag 单点调试
```

## 主链路 HTTP 边界（`/cases`）

三条规则，都在服务层，节点代码不参与：

| 边界 | 规则 | 违反时 |
|---|---|---|
| 状态 | 提交的 `node` 必须等于 checkpointer 里当前挂起的节点 | 409 `state_conflict`，响应带 `expected.node` |
| 岗位 | `role` 必须是当前该作答的岗位（容忍 `项目负责人(P101)` 写法） | 403 `role_mismatch` |
| 幂等 | 每次提问一张票 `ask_id = 节点@步数#岗位`，唯一索引在 `(case_id, ask_id)` | 同答案重发 = 继续 resume；不同答案 = 409 `already_answered` |

身份走请求头 `X-Employee-Id`（必填，缺失 401），`X-Role`（看数据范围），`X-Projects`。
查单失败统一 404：不区分"不存在"和"无权"，否则等于提供一个探单接口。

时间约定：**库里一律 UTC，出站一律带 `+08:00`**（`app/timeutil.py`）。
请求里的时间按本地墙钟理解，入库前转 UTC；按墙钟判断的规则（N7 的 13:00 截单）在节点内换回本地再比。

```bash
curl -s localhost:8000/cases -H 'Content-Type: application/json' \
  -H 'X-Employee-Id: E1001' -H 'X-Role: employee' \
  -d '{"employee_id":"E1001","trip_task":"客户现场","trip_location":"太原",
       "trip_time":"2026-12-08","estimated_cost_cents":56000,"amount_cents":56000}'

python scripts/migrate_20261207.py     # 老库升级：补 ask_id/actor_id + 唯一索引（幂等）
python scripts/verify_mainchain_fix.py # 26 项 HTTP 验收，跑完自动清理
```

## 只读核对客服（`/check`）

员工问一句话，返回一张单的状态、卡点、金额与核查发现。**只查不改**：没有写工具，
业务库以 `mode=ro` 打开，写操作在驱动层报错。

图是七个节点，只有一个出口：

```
Understand → Planner → Validator → Act → Observer → Answer → Audit
     │            ↑___________|         |___________↑
     └─(缺单号)→ 追问并结束本轮          (need_replan 回 Planner)
```

- **谁做决定**：模型只做意图理解、计划草案、制度检索问句改写、结果叙述。单号只来自
  用户原话的正则或上一轮已确认实体，`Validator` 用登录态过滤可见性，模型不参与。
- **预算在 State 里**：`replan 2 / tool_calls 12 / retry 2 / cases 5 / llm 6`，
  归零就用已有结果收尾，不会无限重试。
- **事实与叙述分开**：金额、状态、单号、条款号由 `render.py` 生成，模型只写 2-4 句解释，
  事实清单原样附在后面。模型改不动数字，因为它在结构上拿不到写入权。
- **查不到 ≠ 没问题**：附件表至今 0 行，所以 `check_rules` 会明确输出"票据级核查未核查"，
  绝不写"未发现重复票据"。

只读四层防线：工具启动断言（AST 扫写方法/越界 import）→ 工具拿不到 `Session` →
网关里 `scope_for(viewer).allows(case)` → 驱动层 `mode=ro`。

三层记忆，边界按「任务 / 窗口 / 跨窗口」划：

| 层 | 存哪 | 内容 | 谁读 |
|---|---|---|---|
| 工作记忆 | `CheckState`；**内存 checkpointer**（`InMemorySaver`），按 `run_id` 隔离，run 结束即删 | 意图、实体、计划、各单据结果、evidence_id、预算（只减不增） | 七节点全程 |
| 短期记忆 | Redis `cs:sess:{工号\|会话号}`（热存）+ `cs.db` 的 `cs_session`（冷备，同键） | 最近 6 轮问答、已确认单号、上轮结论、上轮条款号与 evidence_id | `ctx_understand` |
| 长期 | 只有 `cs_evidence` / `cs_trace` 留痕，**无召回路径** | 工具返回原文、节点轨迹 | 审计与排查，不进 prompt |

三条纪律：会话窗口属于人（换人同 `session_id` 读不到前一个人的记忆，无工号/账号不落记忆）；
短期记忆有 TTL（`check.session_ttl_minutes`，默认 120 分钟）；单据、审批、发票永远以业务库
为准，进记忆的只有摘要和引用编号。

上下文不是"一份记忆"，而是每次调模型前临时拼的三个窄上下文：`ctx_understand` 1200B /
`ctx_plan` 1600B / `ctx_answer` 2400B，各装各的。制度原文只进 `ctx_answer`。

身份走请求头（ASCII 角色码）：`X-Role: employee|auditor|finance|finance_lead|audit|cashier|project_owner|dept_owner`，
`X-Employee-Id`、`X-Projects`（逗号分隔）。没有角色时范围为空，查不到任何单，但制度问答仍可用。

> `auditor` 与 `finance` 都映射到「财务审核员」，是同一角色的两个码位（保留 `auditor` 是为了兼容早先的调用方）。两者数据范围相同。`GET /me` 会把**收到的码原样回显**，不做反查。

```bash
curl -s localhost:8000/check/ask -H 'Content-Type: application/json' \
  -H 'X-Role: auditor' -H 'X-Employee-Id: E900' \
  -d '{"question":"C001 现在到哪一步了？"}'

python -m app.check.selftest                 # stub 模型，21 项
python -m app.check.selftest --model llm     # 真模型跑同一套问句集
```

## 快速开始

```bash
python -m venv .venv
.venv/Scripts/activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

配置里不含密钥，全部走环境变量：

```bash
export DEEPSEEK_API_KEY=...      # 或 LLM_API_KEY
export DATABASE_URL=sqlite:///reimbursement.db
export CHECKPOINT_DB=checkpoint.db
export LANGSMITH_API_KEY=...     # 可选，不配则主链路跳过上报
export LANGSMITH_CHECK_API_KEY=...   # 可选，客服 agent 单独一套 key
export REDIS_URL=redis://127.0.0.1:6379/0   # 可选，不配则短期记忆走 SQLite
```

观测这一层有两条业务线、两套 key：主链路（报销审批）用 `LANGSMITH_API_KEY` +
`LANGSMITH_PROJECT`，客服（只读核对）用 `LANGSMITH_CHECK_API_KEY` +
`LANGSMITH_CHECK_PROJECT`，各自报进各自的 project，不混在一起。

也可以不写进 shell，直接放在项目根 `.env.local`（已 gitignore，启动时自动读，
显式环境变量优先）：

```
LANGSMITH_API_KEY=...
LANGSMITH_PROJECT=reimbursement-rag
LANGSMITH_CHECK_API_KEY=...
LANGSMITH_CHECK_PROJECT=reimbursement-rag-check
```

配好后 `GET /health` 的 `tracing` 字段会逐个 agent 说明报不报、报去哪个 project、
不报的原因（不含 key 本身）。想看模型这一层的 prompt 与 token，控制在
`LANGSMITH_LLM_PREVIEW_CHARS`（默认 1200 字，`0` = 不截断）。

客服的短期记忆与会话互斥默认用 Redis，起一个容器：

```bash
docker compose up -d redis     # 只绑 127.0.0.1:6379，AOF 持久化
```

不起也能跑：连不上时自动降级到 `cs.db` + 进程内互斥，`/check/health` 会
把 `memory.store.redis.state` 报成 `open`。所以这一步不是硬依赖。

```bash
python scripts/check_config.py              # 配置自检
python scripts/indexer/build_index.py --rebuild   # 建 RAG 索引（改过 index 段必须重建）
python scripts/migrate_session_to_redis.py  # 首次切换前：把 cs.db 的有效会话灌进 Redis
uvicorn app.main:app --reload
python scripts/bench_async.py --n 8         # 并发验收：串行 vs 并发
```

## 前端（演示用）

`web/` 是配套的演示前端，5 个页面：提单、我的单据、待办箱、单据详情、客服对话。
定位是**投屏演示**，不是生产界面：身份靠顶栏的切换面板（6 个演示身份），没有登录；
只适配 1920 与 1440 两档，不做手机端。

```bash
# 后端
uvicorn app.main:app --port 8000
# 前端（另开一个终端）
cd web && npm install && npm run dev      # http://localhost:5173
```

端口是锁死的：后端 CORS 白名单只放行 5173，Vite 也配了 `strictPort`——端口被占时
宁可报错，也不要悄悄跳到 5174 然后每个请求都跨域失败（现象是"接口全挂"，很难查）。

演示数据用脚本造，不要手工点。单据的状态分布在 checkpoint 里，手工点既慢又容易漏：

```bash
python scripts/seed_demo.py                        # 造 DEMO001–004，并列出各身份可见量
python scripts/seed_demo.py --purge-junk --apply   # 1 分钱历史残留改归属到 TEST（可逆）
```

| 造出来的单 | 状态 | 卡在 | 用途 |
|---|---|---|---|
| `DEMO001` | 核定 | N3 | **3 次工具 / 2 轮**（R1 并行查缺件·重复·制度，R2 自判收尾）+ 5 条带分数的命中，讲「AI 凭什么这么判」 |
| `DEMO002` | 申报 | N1 | 干净的新单 |
| `DEMO003` | 待批准 | N6 追加批准 | 金额 >5000 的追加链路 |
| `DEMO004` | 暂停 | 终态 | **N1 行程未获准**这一支（`暂停` 共四种成因，别念成「被否决」）；轨迹与证据均为 0 条 |

> `DEMO004` 是库里唯一的暂停单，很容易让人以为"暂停 = 被否决"。实际四种成因（`行程未获准` /
> `批准未通过` / `追加未批准` / `付款未完成`）共用同一个状态值，**界面只引用
> `current_pending_role` 原文，不自己下结论**——尤其 `付款未完成` 那一支钱已经批了，
> 说成"否决"是错的。判定逻辑集中在 `web/src/lib/pause.ts`。

前端的两套自测（脚本在 `scripts/`，都需要后端在 8000）：

```bash
node scripts/smoke_web_api.mjs           # 30 项接口面：CORS 预检 / 6 身份分流 / 401·404·403 真实 code
node scripts/verify_web_ui.mjs           # 12 个场景真渲染（Edge headless + CDP），抓控制台异常
```

`verify_web_ui.mjs` 的三样前置（后端 / `npm run dev` / 无头 Edge 开 9222）写在脚本头部注释里。


三份文档是前后端的唯一对齐物，**改接口先改契约**：

- `docs/前端接口契约.md` —— 端点、字段、错误码（按实现核对过的真实值）
- `docs/design/visual-direction.md` —— 色板、字号、间距、组件视觉规范
- `docs/design/ux-spec.md` —— 信息架构、P4 栅格、状态矩阵、可直接抄的文案

身份走 4 个请求头：`X-Employee-Id` / `X-User-Id` / `X-Role` / `X-Projects`。
`X-Role` **只收 ASCII 角色码**（`employee` / `project_owner` / `dept_owner` /
`finance` / `finance_lead` / `cashier`）；中文角色名或人名塞进 header 会被浏览器直接拒绝。
岗位校验用的是请求体里的 `role`（原样回传 `pending.role`），不是这个头。

## 异步架构

整条链是 async 的：`async def` 路由 → `await service` → `await graph.ainvoke`
→ `async def` 节点 → `await llm.achat`。这样做的收益只有一个，但要紧：
**模型等待期不占线程**。一笔建单里 N3 最多等 4 轮模型、N5 再等 1 次，
同步实现下这段时间整条线程被占着；异步之后同一个 worker 可以同时挂几百笔。

分层边界（改代码时按这条线判断该不该 async）：

| 层 | 形态 | 理由 |
|---|---|---|
| 路由 / Service | `async def` | 只做编排，等的是下游 |
| LangGraph 节点 | `async def` | 同步节点在 `ainvoke` 下会被丢进线程池，白付切换成本 |
| 模型客户端 | `achat` / `achat_json` / `achat_with_tools` | 真正的网络等待；进程级 `httpx.AsyncClient` 复用连接 |
| RAG 检索 | **保持同步** | 全程在进程内（hash 向量 + BM25 + rerank），是 CPU 密集，async 只多一次切换 |
| SQLAlchemy 读写 | 同步函数 + `db_call()` 丢线程 | 同步 Session 与线程绑定，整段事务必须同线程；不让它阻塞循环 |
| checkpoint | 主链路 `AsyncSqliteSaver` / 客服 `InMemorySaver` | 见下方"两种生命周期" |

三个刻意为之的决定：

1. **装配搬进 lifespan**（`app/runtime.py`）。异步 checkpointer 与连接池都要绑
   运行中的事件循环，import 期创建等于在没有循环时绑定。未就绪时依赖注入
   直接返回 503（`runtime_not_ready`），而不是让请求撞上半初始化的对象。
2. **客服 Act 并发执行工具**，并发度由 `check.act_concurrency` 控制（默认 4）。
   计划里的任务互不依赖，串行等于把彼此等待相加；结果按计划顺序合并，
   预算在合并阶段单线程扣减，所以轨迹仍然可复算。
3. **会话互斥是两层：本地占位 + Redis `SET NX EX`**。本地那层是"占位集合"而不是
   锁对象——`threading.Lock` 的字典条目只增不减，长跑进程里会随会话数无限增长。
   **顺序不能反**：先占本地，再抢 Redis。反过来会留下一个真实破口——A 持有
   Redis 锁 → Redis 宕 → B 走降级路径拿到本地锁 → 同一会话两轮并发。先占本地
   则"本进程内不并发"永远成立，Redis 挂掉失去的只有跨进程互斥。
   抢不到立刻 409，语义与改造前一致。

实测（`scripts/bench_async.py --n 8`，单机）：8 个并发问句合计 3.4s，
串行合计 16.6s，**4.9×**；`GET /cases` 纯 DB 读 2.0×。同会话并发被正确
挡成 `[200, 409, 409]`。

### 两种归还周期，两个 checkpointer

主链路和客服的 `thread_id` 语义不同，这决定了它们不该用同一种 checkpointer：

| | 主链路 | 客服 |
|---|---|---|
| `thread_id` | `case_id`（一张单一个线程） | `run_id`（一次提问一个） |
| 寿命 | 几天到几个月，等人工批 | 几秒到几十秒 |
| 重启后要接上吗 | **要**（否则 pending 全丢，单据再也推不动） | 不要（下一轮靠短期记忆接上下文） |
| 结论 | `AsyncSqliteSaver` 落盘 | `InMemorySaver`，run 结束 `adelete_thread` |

客服那一侧"内存 saver 但显式删线程"是必须成对出现的：`InMemorySaver` 依然按
`thread_id` 攒字典，只换存储不删，泄漏只是从磁盘挪到了内存。加了两条断言看着它
（`checkpointer 不随提问累积`、`run 结束后工作记忆已释放`）。

代价说清楚：丢掉 checkpoint 后，**崩溃现场的完整 State 不再可得**。留下的是
`cs_trace`（每节点 node/action/detail）与 `cs_evidence`（工具返回快照，工具一执行完
就落盘），定位"哪一步答错了"够用；要逐字段复现某个中间态则不够。这个取舍是有意的
——客服每个 run 的 State 只有几十 KB，但一年几万次提问就是 GB 级死数据。

## 短期记忆与 Redis

三层记忆里，Redis 只管**短期记忆**（一个 Session 内的上下文）与**会话互斥**，
不碰工作记忆（那是 LangGraph checkpoint）、也不碰长期数据（`cs_evidence`/`cs_trace`）。

| 键 | 内容 | TTL |
|---|---|---|
| `cs:sess:{工号}\|{会话号}` | 最近 6 轮原文、已确认单号、上轮结论、上轮条款号与 evidence_id | `check.session_ttl_minutes`（120 分钟） |
| `cs:lock:{工号}\|{会话号}` | 抢位 token（Lua 比对后才删） | `redis.lock_ttl_seconds`（120 秒）+ 运行中每 40 秒续租 |

键里带工号是刻意的：同一个会话号在不同人手里是两个窗口，记忆与互斥都不该混。

三个设计取舍：

1. **双写，不是纯 Redis。** 每次保存先写 `cs.db`（必成路径）再写 Redis（尽力而为），
   读路径 Redis 优先、miss 回源 SQLite。代价是一次额外的本地写（微秒级），换来的是
   Redis 抖动窗口里记忆不丢：实测停掉容器期间写进 SQLite 的那一轮，Redis 恢复后
   下一句仍然接得上。`cs_session` 表由此从"主存"降级为"冷备 + 可查"。
2. **超时 0.3 秒 + 熔断。** redis-py 的 `socket_timeout` 缺省是 None（跟着 TCP 慢慢等）。
   连续 3 次失败进冷却 10 秒，期间直接走降级路径，结束后只放一个探针。
   实测：停掉 Redis 后前 3 次读各 ~315ms，第 4 次 6ms（熔断生效），
   降级期间提问仍 200。
3. **锁要续租。** 一次 run 可能跑几十秒，固定 TTL 会让锁中途失效。持有期间每 1/3 TTL
   续一次，进程崩了才靠完整 TTL 自动解锁。

**客服侧的多副本前置条件已经齐了，主链路还没。** 客服要跨副本共享的三样东西
——短期记忆、会话互斥、`cs_evidence`/`cs_trace`——前两个已在 Redis，第三个是共享
SQLite 文件；工作记忆本来就只活一个 run（一整个 run 在一个副本里跑完），不需要跨。
所以客服可以横向扩。

真正的阻塞在主链路：`thread_id=case_id` 的 checkpoint 必须落盘且被所有副本读到，
否则 A 副本上挂起等批的单据，B 副本 resume 时找不到 interrupt 位置。这一步只能
把 `AsyncSqliteSaver` 换成 Postgres。在那之前，主链路仍是单副本。

## 运维：checkpoint 回收

LangGraph 的 saver 只写不删。主链路 `thread_id=case_id`，单据走完流程之后那些
superstep 历史再也不会被读，但会一直留着。回收用 `scripts/prune_checkpoints.py`：

```bash
python scripts/prune_checkpoints.py                    # 干跑：看能删什么、为什么留
python scripts/prune_checkpoints.py --apply --vacuum   # 真删 + 压缩文件
python scripts/prune_checkpoints.py --apply --days 7   # 终态单据的翻查窗口收到 7 天
python scripts/prune_checkpoints.py --legacy-check --apply   # 归档旧的客服 checkpoint 库
```

删除规则只有两条，都很保守：**业务库里查不到的单据**（调试残留，永远 resume 不到），
以及**「已付款」且超过 `--days` 天没动静**的单据。非终态一律保留——那里面可能正挂着
等人工批的 interrupt，删掉单据就再也推不动了。SQLite 删行不缩文件，所以要 `--vacuum`。

## 单点调试与评测

```bash
python scripts/try_graph.py     # 跑一条完整流程（异步 saver + ainvoke）
python scripts/try_rag.py       # 试一句制度问法，看各阶段命中
```

```bash
python -m evaluation.run_regression    # 回归集
python -m evaluation.run_ramp_up       # 爬坡集
```

四段式：`load` 读 jsonl → `trial` 多次重跑取稳定 → `grade` 打分并归因失败类型 → `aggregate` 汇总，报告落 `evaluation/reports/`（不入库，可重新生成）。
评测链路只走检索（CPU 密集、无网络），所以刻意保持同步——异步改造没有碰它。

## 已知边界

这个项目是用来演示流程与工程约束的，不是生产系统。明确的不足如下：

| 不足 | 现状 | 生产该怎么改 |
|---|---|---|
| 语义召回弱 | 索引是离线 hash 桶（128 维），同义改写问法召回不准 | 换 bge-m3 之类的 embedding，`index.model_id` 段改完必须 `--rebuild` |
| 并发写受限 | 单机 SQLite，写密集会抢锁 | 换 PostgreSQL，`DATABASE_URL` 已经支持，SQL 不用改 |
| 无真实组织架构 | 身份与数据范围是本地模拟（`models/scope.py`） | 接 SSO，`scope_for()` 的签名可保持不变 |
| 主链路单副本 | `case_id` 的 checkpoint 是本地 `AsyncSqliteSaver`，第二个副本读不到 A 副本上挂起的 interrupt | checkpointer 换 Postgres（`PostgresSaver`），换完主链路才能横向扩；客服侧已无此限制 |
| checkpoint 只写不删 | LangGraph 的 saver 没有自动回收 | `scripts/prune_checkpoints.py`：孤儿线程 + 超期终态单据，默认干跑，`--apply --vacuum` 才真删。建议每周跑一次 |
| 单实例 Redis，无密码 | 只绑 `127.0.0.1`，容器重启靠 AOF 恢复 | 生产用托管 Redis + ACL，`redis.url` 换连接串即可 |
| 客服只能读判定结果 | N3 的三项判定从未落业务表，`check_rules` 解析的是 `human_decision.ai_summary` 历史文本；`case_attachment` 为空表 | 让 N3 把判定写进结构化列 + 开始写附件，两项核查才能实时复核 |
| 制度无城市/职级元数据 | 索引只按 `doc_type` 过滤，`chunk` 没有 city/grade/version | 补字段并全量 rebuild，才能做"按城市职级过滤" |

另：`config.yaml` 里 `index` 段改动后必须重建索引，否则向量维度与现有索引不一致，检索会静默失效——这一条写 `scripts/check_config.py` 里做启动校验。
