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

旁路（只读，不进业务图）
├─ /audit      审计复核：读快照 → 8 项纯函数检查 → 报告
└─ RAG         制度检索：向量桶 + BM25 → RRF 融合 → 规则 rerank
```

## 目录

```
app/
├─ api/         cases / decisions / audit 三组路由
├─ graph/       LangGraph 编排：build.py 建图，nodes/ 下 N1–N8，tools/ 下工具注册表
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

## 已知边界

这个项目是用来演示流程与工程约束的，不是生产系统。三处明确不足：

| 不足 | 现状 | 生产该怎么改 |
|---|---|---|
| 语义召回弱 | 索引是离线 hash 桶（128 维），同义改写问法召回不准 | 换 bge-m3 之类的 embedding，`index.model_id` 段改完必须 `--rebuild` |
| 并发写受限 | 单机 SQLite，写密集会抢锁 | 换 PostgreSQL，`DATABASE_URL` 已经支持，SQL 不用改 |
| 无真实组织架构 | 身份与数据范围是本地模拟（`models/scope.py`） | 接 SSO，`scope_for()` 的签名可保持不变 |

另：`config.yaml` 里 `index` 段改动后必须重建索引，否则向量维度与现有索引不一致，检索会静默失效——这一条写 `scripts/check_config.py` 里做启动校验。
