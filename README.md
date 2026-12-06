# 差旅报销自动化系统

把差旅报销从「提交 → 等人看 → 退回 → 再提交」变成一条**有节点、有留痕、可审计**的流程：八个审批节点由 LangGraph 编排，财务预检环节用 RAG 查制度 + 手写 ReAct 循环核对材料，审计侧提供一条只读旁路做独立复核。

演示项目，不接真实财务系统，数据为构造样本。

---

## 为什么这样设计

企业报销卡在三件事上，三个设计决定都由此而来。

### 一、员工不知道单子卡在哪

所以每个节点都落事件（`case_event`），状态由 checkpoint 按 `case_id` 隔离保存。人工卡点用 `interrupt()` 实现，恢复时不重跑之前的节点——`n3_compute / n3_confirm` 之所以拆成两个节点，就是为了避免 resume 时重放把模型和工具再跑一遍。

### 二、财务预检容易「看起来查过了」

所以 N3 的必查项**由代码强制，不靠模型自觉**：

- `check_missing` / `check_project` 写在必查清单里，漏调会被审计抓出来（`checks.py::check_c3`）
- 手写 ReAct 循环（`n3_precheck.py::run_agent`），不用 `create_agent`，因为要自己控制轮数上界、重复调用检测和兜底路径
- **`FINISH` 与 `FAILED` 分开**：前者表示 Agent 判断证据够了，后者表示根本没判断完。两者混在一起，模型挂了也会产出一份看起来正常的摘要

### 三、审计查不清当时依据什么

所以审计**不进业务图、不写业务表**，只读快照跑纯函数：

```python
# 同一份 facts 跑两次，输出逐字相同  —— checks.py 文件头的设计约束
def check_c2(facts):
    cited = set(CLAUSE_RE.findall(t["basis"]))   # 解释里引用的条款
    ghost = cited - pool                          # 不在检索命中池内的
```

八项检查（重复留痕、事件命名、金额自洽、回执完整性、条款对账、必查覆盖、职务分离、行为集中度）全部是 `(facts) -> list[Finding]` 的纯函数，每条结论都带可回查的证据指针。

---

## 架构

```
N1 出差申请 → N2 提交 → N3 财务预检 → N4 项目确认 → N5 财务复核
                                    ↓（人工卡点 interrupt）
                             N6 审批 → N7 付款批次 → N8 付款

旁路（只读或独立库，不进业务图）
├─ /audit      审计复核：读快照 → 8 项纯函数检查 → 报告
├─ /cs         内部客服 Agent：制度问答 / 查单进度 / 建工单，独立 cs.db
└─ RAG         制度检索：向量桶 + BM25 → RRF 融合 → 规则 rerank
```

## 目录

```
app/
├─ api/         cases / decisions / audit 三组路由
├─ graph/       LangGraph 编排：build.py 建图，nodes/ 下 N1–N8，tools/ 下工具注册表
├─ cs/          客服 Agent：harness 六件套 + 3 个域 + 6 个工具，只写独立 cs.db
├─ audit/       loader 取快照 → checks 八项纯函数 → render 出报告
├─ rag/         切块、向量桶、BM25、RRF 融合、规则 rerank
├─ dao/         数据访问，SQL 只在这里出现
├─ models/      单据、事件、决策、角色与数据范围（scope.py）
├─ db/          session（七张业务表）、checkpoint（SqliteSaver）、readonly（只读连接）
├─ llm/         LLM 客户端，chat / chat_with_tools / chat_json
└─ services/    单据状态机、决策落库
evaluation/     load → trial → grade → aggregate 四段式评测
scripts/        check_config、indexer 建索引、try_graph / try_rag 单点调试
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
export CS_DATABASE_URL=sqlite:///./cs.db   # 客服子系统独立库
export CS_STRICT_STATE=1         # 可选，开启状态字段写者校验
export LANGSMITH_API_KEY=...     # 可选，不配则跳过上报
```

```bash
python scripts/check_config.py              # 配置自检
python scripts/indexer/build_index.py --rebuild   # 建 RAG 索引（改过 index 段必须重建）
uvicorn app.main:app --reload
```

单点调试不想起服务：

```bash
python scripts/try_graph.py     # 跑一条完整流程
python scripts/try_rag.py       # 试一句制度问法，看各阶段命中
```

## 评测

```bash
python -m evaluation.run_regression    # 回归集
python -m evaluation.run_ramp_up       # 爬坡集
```

四段式：`load` 读 jsonl → `trial` 多次重跑取稳定 → `grade` 打分并归因失败类型 → `aggregate` 汇总，报告落 `evaluation/reports/`（不入库，可重新生成）。

## 客服 Agent（`app/cs`）

给企业内部员工用的第三入口：问制度、问「我这单怎么没动静」、要人工介入。它与业务图的关系是**并列而非嵌入**——不起在 N1–N8 里，不读业务表，只写自己的 `cs.db`。

### 与业务系统怎么隔离

| 维度 | 做法 | 后果 |
|---|---|---|
| 库 | 独立 `cs.db`（`CS_DATABASE_URL`），SQLite 开 WAL + `busy_timeout=5000` | `rm cs.db` 后业务照常跑，客服自动重建空库 |
| 读 | 只走 `app/db/readonly.py` 的只读连接与 `scope_for()` | 客服不可能改到单据状态 |
| 写 | 只写 `cs.db` 的 9 张表（会话、消息、轨迹、锁、工单、工单事件、知识缺口、记忆、记忆权重） | 建单不改业务单 |
| 启动 | `init_cs_db()` 在 lifespan 里 try/except，失败只打印不抛 | 客服坏了不拖垮主服务 |

### harness 六件套

```
ModelPort      chat_with_tools 的协议；LLMClient 天然满足，无需适配器
ToolRegistry   6 个工具，4 条启动断言（参数 schema 齐全、角色声明、写工具必须声明确认、域内可见）
ContextManager 5 个 Provider 按 priority 拼窗口（规则 → 工单历史 → 摘要 → 近轮 → 证据）
Guard          4 道有序闸门（域 → 角色 → 参数 → 确认）+ 禁语正则 F1/F2/F5 + 条款引用校验
Loop           手写 ReAct，6 个终止条件
TraceSink      model / tool / gate / cache_hit / degrade / finish，落 chat_tool_trace
```

三个域的工具集是封闭的：`policy` 域看不到查单据的工具，它不可能"顺手"查到别人的单。

### 六个终止条件，缺一不可

只写「轮数上限」最常见——模型拿到 3 轮全失败的结果会继续编，输出比没有更危险。

| 条件 | 结果 |
|---|---|
| 没有 `tool_calls`（模型主动收口） | `FINISHED` |
| 到轮数上限 | 先给一次纯文本收口，仍不行才 `FAILED` |
| 域自己的 `enough_evidence` 成立 + 必查项齐 | 插一条 `_stop` 提示，逼它收口 |
| 整轮原地打转（本轮调用集合与上轮相同且无新结果） | `REPEAT_LOOP` |
| 工具连续失败 2 次 | `TOOL_FAIL_STREAK`，走兜底 |
| 连续 2 次空答复 | `EMPTY_ANSWER`，走兜底 |

第 4 条判的是**整轮**，不是单次。同一工具同参数再调一次是合法行为（第 2 轮复核状态、收口前再确认条款），工具是纯函数、结果必然相同，所以**复用缓存**而不是记失败——早期按失败处理，连撞两次就触发第 5 条，把本来能答的问题判成降级。

### 怎么跑

```bash
export CS_MODEL=stub          # 不连模型也能跑通全链路，不需要 API key
python -m app.cs.selftest --model stub           # 全量验收
python -m app.cs.selftest --model llm            # 真模型冒烟（需 LLM_API_KEY）
python -m app.cs.selftest --model replay --session <sid>   # 同一条 trace 逐字重放并断言
python -m app.cs.selftest --check lock           # 只看会话锁后端
uvicorn app.main:app --port 8024
```

会话锁默认走 `cs.session_lock` 表（`INSERT` 冲突当 SETNX），配了 Redis 就切过去：

```bash
docker run -d --name cs-redis -p 6379:6379 redis:7-alpine
export CS_REDIS_URL=redis://127.0.0.1:6379/0
python scripts/check_redis_lock.py     # 跨副本验证，见下
```

**为什么不能只靠表锁**：三个进程各用独立 SQLite 同时抢同一会话，表锁 3/3 全放行（互斥完全失效），Redis 只放行 1 个。所以表锁只是**降级路径**，不是多副本方案。`/cs/health` 的 `locks.backend` 会明说当前在用哪个后端——运维不该靠猜。

回放靠 `cs_chat_session.employee_id` 还原数据范围（否则重放别人的单一律 `NOT_FOUND`，比对必然不同），所以身份也落在会话行上。往已有表加列走 `store/base.py::_ensure_columns()` 的 `ALTER TABLE` 简易迁移——「删掉 cs.db 就能升级」不是可以依赖的前提。

HTTP 侧身份走请求头，值必须是 ASCII（中文角色用别名）：

```bash
curl -X POST localhost:8024/cs/chat \
  -H 'Content-Type: application/json' \
  -H 'X-User-Id: E003' -H 'X-Role: employee' \
  -d '{"session_id":"s1","message":"N5GAP002 怎么两天没动静了"}'
```

四个端点：`/cs/health`、`/cs/chat`、`/cs/chat/stream`（SSE）、`/cs/tickets`。

### 21 项验收覆盖什么

路由（3 域）、条款引用、真实状态回填、跨用户隔离（`NOT_FOUND`）、禁语拦截（F1+F2 实际命中）、未确认时的建单闸门（`NEED_CONFIRM`）、模型失败降级（`DEGRADED` 而非 500）、逐字回放（同 trace 同答案）、多单追问（`CLARIFY`）、跨轮合法重复调用不误判。

## 已知边界

这个项目是用来演示流程与工程约束的，不是生产系统。三处明确不足：

| 不足 | 现状 | 生产该怎么改 |
|---|---|---|
| 语义召回弱 | 索引是离线 hash 桶（128 维），同义改写问法召回不准 | 换 bge-m3 之类的 embedding，`index.model_id` 段改完必须 `--rebuild` |
| 并发写受限 | 单机 SQLite，写密集会抢锁 | 换 PostgreSQL，`DATABASE_URL` 已经支持，SQL 不用改 |
| 无真实组织架构 | 身份与数据范围是本地模拟（`models/scope.py`） | 接 SSO，`scope_for()` 的签名可保持不变 |
| 客服锁已可外置 | 默认 `cs.session_lock` 表（降级），配 `CS_REDIS_URL` 即用 Redis `SET NX EX` + Lua 比对释放；跨副本实测表锁失效、Redis 互斥成立 | 无 |
| 客服是单进程假设 | 锁已外置到 Redis，但 `ContextManager` 与摘要仍在进程内，多副本会各算各的 | 摘要外置（Redis / 共享表）后即可水平扩；轨迹表已按 `session_id` 可查 |

另：`config.yaml` 里 `index` 段改动后必须重建索引，否则向量维度与现有索引不一致，检索会静默失效——这一条写 `scripts/check_config.py` 里做启动校验。
