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
├─ api/         cases / decisions 两组路由
├─ graph/       LangGraph 编排：build.py 建图，nodes/ 下 N1–N8，tools/ 下工具注册表
├─ check/       只读核对客服：七节点单图 + 5 个只读工具 + 只读网关（不 import graph）
├─ rag/         切块、向量桶、BM25、RRF 融合、规则 rerank
├─ dao/         数据访问，SQL 只在这里出现
├─ models/      单据、事件、决策、角色与数据范围（scope.py）
├─ db/          session（七张业务表）、checkpoint、readonly（mode=ro）、check_store（cs.db）
├─ llm/         LLM 客户端，chat / chat_with_tools / chat_json
└─ services/    单据状态机、决策落库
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
| 工作记忆 | `CheckState`；checkpoint 按 `run_id` 落 `checkpoint_check.db` | 意图、实体、计划、各单据结果、evidence_id、预算（只减不增） | 七节点全程 |
| 短期记忆 | `cs.db` 的 `cs_session`，键 `工号\|会话号` | 最近 6 轮问答、已确认单号、上轮结论、上轮条款号与 evidence_id | `ctx_understand` |
| 长期 | 只有 `cs_evidence` / `cs_trace` 留痕，**无召回路径** | 工具返回原文、节点轨迹 | 审计与排查，不进 prompt |

三条纪律：会话窗口属于人（换人同 `session_id` 读不到前一个人的记忆，无工号/账号不落记忆）；
短期记忆有 TTL（`check.session_ttl_minutes`，默认 120 分钟）；单据、审批、发票永远以业务库
为准，进记忆的只有摘要和引用编号。

上下文不是"一份记忆"，而是每次调模型前临时拼的三个窄上下文：`ctx_understand` 1200B /
`ctx_plan` 1600B / `ctx_answer` 2400B，各装各的。制度原文只进 `ctx_answer`。

身份走请求头（ASCII 角色码）：`X-Role: employee|auditor|audit|cashier|project_owner|dept_owner`，
`X-Employee-Id`、`X-Projects`（逗号分隔）。没有角色时范围为空，查不到任何单，但制度问答仍可用。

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
export LANGSMITH_API_KEY=...     # 可选，不配则跳过上报
```

```bash
python scripts/check_config.py              # 配置自检
python scripts/indexer/build_index.py --rebuild   # 建 RAG 索引（改过 index 段必须重建）
uvicorn app.main:app --reload
python scripts/bench_async.py --n 8         # 并发验收：串行 vs 并发
```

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
| checkpoint | `AsyncSqliteSaver` | 与 `ainvoke` 同一条执行路径，interrupt/resume 时序可推理 |

三个刻意为之的决定：

1. **装配搬进 lifespan**（`app/runtime.py`）。异步 checkpointer 与连接池都要绑
   运行中的事件循环，import 期创建等于在没有循环时绑定。未就绪时依赖注入
   直接返回 503（`runtime_not_ready`），而不是让请求撞上半初始化的对象。
2. **客服 Act 并发执行工具**，并发度由 `check.act_concurrency` 控制（默认 4）。
   计划里的任务互不依赖，串行等于把彼此等待相加；结果按计划顺序合并，
   预算在合并阶段单线程扣减，所以轨迹仍然可复算。
3. **会话互斥用"占位集合"而不是锁对象**。`threading.Lock` 的字典条目只增不减，
   长跑进程里会随会话数无限增长；异步下同会话互斥只需"谁在用"，检查与占用
   之间没有 await，天然原子。抢不到立刻 409，语义与改造前一致。

实测（`scripts/bench_async.py --n 8`，单机）：8 个并发问句合计 3.4s，
串行合计 16.6s，**4.9×**；`GET /cases` 纯 DB 读 2.0×。同会话并发被正确
挡成 `[200, 409, 409]`。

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
| 客服会话锁是进程内的 | 单副本可用，多副本同一会话可能并发 | 锁换 Redis `SET NX EX`、存储换 `RedisSessionStore`、装配改 `app/runtime.py`，共 3 处（约 40 行）；真正的前置条件是 checkpointer 换 Postgres，`AsyncSqliteSaver` 跨进程不能共享 |
| 客服只能读判定结果 | N3 的三项判定从未落业务表，`check_rules` 解析的是 `human_decision.ai_summary` 历史文本；`case_attachment` 为空表 | 让 N3 把判定写进结构化列 + 开始写附件，两项核查才能实时复核 |
| 制度无城市/职级元数据 | 索引只按 `doc_type` 过滤，`chunk` 没有 city/grade/version | 补字段并全量 rebuild，才能做"按城市职级过滤" |

另：`config.yaml` 里 `index` 段改动后必须重建索引，否则向量维度与现有索引不一致，检索会静默失效——这一条写 `scripts/check_config.py` 里做启动校验。
