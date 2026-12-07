# Agent 系统架构梳理与改进设计

> 本文基于对当前代码树（2026-12-07）的逐文件核对，而非 `README.md` 的历史描述。
> 目标：先梳理全局架构与局部设计，再给出六大子系统的诊断结论与可落地的改进方案，最后进入实现。
> 配套问题清单：`agent系统迭代优化方向问题.txt`。

---

## 一、系统全局架构

### 1.1 分层视图

```text
┌──────────────────────────────────────────────────────────────┐
│ 前端  src/  (React + Vite)                                    │
│   AppContext/AppStore · SSE 流 · 三栏布局 · 领域化 services    │
└───────────────────────────┬──────────────────────────────────┘
                            │ HTTP / SSE  (绝对 URL → /api/*)
┌───────────────────────────▼──────────────────────────────────┐
│ 装配层  backend/app.py                                        │
│   lifespan · 惰性加载 · 服务单例工厂 · 路由注册                │
│   routes/ : health·tools·mcp·chat·rag·sessions·models·agent   │
└───────────────────────────┬──────────────────────────────────┘
                            │
┌───────────────────────────▼──────────────────────────────────┐
│ 领域层  core/                                                 │
│   task/    AgentTaskService + answer/ 两阶段编排               │
│   memory/  SessionMemory(sqlite) + Mem0Layer(事实向量)          │
│   llm/     provider · prompts · local_model                   │
│   resource/ store · attachments · ports(依赖注入接口)          │
└───────────┬──────────────────────────────┬───────────────────┘
            │                              │
┌───────────▼───────────────┐   ┌──────────▼───────────────────┐
│ 能力层  tools/            │   │ 检索层  rag/                  │
│  builtin tools/tools_def  │   │  解析·分块·向量·检索·资源      │
│  orchestration  编排决策   │   └───────────────────────────────┘
│  semantics     语义/索引   │
│  capability    MCP 能力管线│
│  security      安全网关    │
│  idempotency / guidance    │
└───────────┬───────────────┘
            │
┌───────────▼───────────────┐   ┌──────────────────────────────┐
│ 外部  mcp_client/          │   │ 基础设施 infra/              │
│  MCPClientManager·Worker   │   │  embedding·sandbox(e2b)·log  │
│  registry_client           │   └──────────────────────────────┘
└───────────────────────────┘
```

### 1.2 请求主链路（ask / craft 两阶段）

```text
用户消息
  → SSE /api/agent/task/stream
  → AgentTaskService.stream_task                 [core/task/service.py]
      ├─ 设置 SecurityContext (ContextVar)         [service.py:1527 / 2171]
      ├─ Orchestrator.run                          [tools/orchestration/run.py]
      │    └─ 循环直到完成:
      │         decide (LLM)                       [decision.py]
      │           ├─ recall_recent_facts 注入意图    [mem0_layer.py:549]
      │           ├─ _select_shortlist 工具筛选     [decision.py:290]
      │           │    └─ builtin / MCP 分别语义召回
      │         fill_params (LLM)                  [fill_params.py]
      │           └─ recall_file_paths 路径兜底     [fill_params.py:256]
      │         execute_tool_async                 [tools/agent.py:189]
      │           ├─ gateway.check 六层检查         [gateway.py:94]
      │           ├─ approval.verify (L2/写操作)    [approval.py]
      │           └─ 路由: 内置函数 / MCP 动态调用
      │         build_handle_summary 大结果落盘     [tool_result_store.py:149]
      │         assess_result 结果审计              [orchestration/assess.py]
      │         remember_tool_success 写事实        [mem0_layer.py:404]
      └─ stream_answer 最终回答                    [core/task/answer/]
           └─ inject_memory_intent 注入历史意图     [prompt_build.py:13]
```

### 1.3 六大子系统映射

| # | 问题方向 | 核心文件 | 在链路中的位置 |
|---|---------|---------|---------------|
| 1 | 长期记忆 | `core/memory/mem0_layer.py` | decide / fill_params / answer 三处注入 |
| 2 | 意图索引 vs 能力索引 | `tools/mcp_intent_index.py`、`tools/capability/index.py`、`tools/semantics/index/` | discovery 阶段的双索引召回 |
| 3 | shortlist 工具筛选 | `tools/semantics/index/strategies/shortlist.py`、`tools/orchestration/decision.py:290` | decide 后、prompt 生成前 |
| 4 | 安全网关 + 沙箱 | `tools/security/gateway.py`、`infra/sandbox.py`、`tools/tools_def/sandbox.py` | execute_tool_async 前置 + 工具注册 |
| 5 | 失败 hint 自反馈 | `tools/semantics/failure.py`、`tools/format.py`、`tools/agent.py` | 工具失败结果格式化时 |
| 6 | 落盘机制 | `core/task/tool_result_store.py`、`core/memory/session.py`、`data/`、`logs/` | 贯穿全链路 |

---

## 二、子系统诊断与改进设计

### 2.1 长期记忆（Mem0）

**现状设计**（`core/memory/mem0_layer.py`）
- 正则规则抽取三类事实：`file_path`、`file_modified`、`user_intent`（不调 LLM，`add(infer=False)`）。
- 本地 sentence-transformers + Qdrant 文件库（`data/mem0_qdrant/`）。
- 写入：`remember_user_message`（service.py:1481）、`remember_tool_success`（run.py:1090 / service.py:2079）。
- 召回：`recall_file_paths`（fill_params.py:256，路径兜底）、`recall_recent_facts`（decision.py:528 / prompt_build.py:19，注入 prompt）。
- 安全：只对 `builtin`/`skill` 来源写入，外部 MCP 结果不写（防 prompt 污染，设计正确）。

**诊断结论**
| 项 | 结论 |
|---|---|
| 是否接入主流程 | ✅ 是，三处真实调用，不是死代码 |
| 是否填补所有长期记忆需求 | ❌ 否。缺三类关键记忆：① 用户级偏好/约束（跨会话）② 事实有效性管理（冲突消解、过期）③ 结构化用户意图 |
| 具体缺陷 | ① `user_intent` 是整句截断 500 字，不是"事实"；② `recall_recent_facts:586-596` 的 `intent_count>=1` 逻辑只保留最近 1 条非路径事实，历史意图被丢弃；③ 全是 `session_id` 维度，无跨会话沉淀；④ 召回用 `get_all` 取最近 N 条，无相关性排序 |

**改进方案**
1. 事实模型分层：`session_fact`（会话内）、`user_profile`（跨会话偏好/约束）、`task_state`（任务态）。
2. `user_intent` 改为结构化抽取（`action` + `object` + `constraint`），过滤寒暄/重复问句。
3. 召回从"最近 N 条"改为"最近 ∩ 相关"：先按 session 过滤，再与当前 goal 做相关性重排。
4. 增加事实 TTL 与冲突消解（同 key 新值覆盖旧值）。

---

### 2.2 意图索引 vs 能力索引

**现状设计**
| 索引 | 文件 | 检索算法 | 粒度 | 用途 |
|---|---|---|---|---|
| MCP 意图索引 | `tools/mcp_intent_index.py` → `strategies/intent_search.py` | embedding→FAISS→阈值→server 聚合 | tool 级 | 把用户原话映射到具体工具 |
| 能力索引 | `tools/capability/index.py` → `strategies/hybrid.py` | embedding + BM25 + RRF | server 级 | 发现哪个 server 能满足能力需求 |

**诊断结论**
- 区别是存在的（tool 级精召回 vs server 级粗发现），但**职责边界仅靠注释维系**，两者编码文本高度重叠（`name + description + capability_tags`），无强制约束。
- ⚠️ **意图索引确实可能误导工具选择**：`intent_search.py:73-86` 的 domain 过滤是"软降权 0.8"而非硬过滤——domain 不符的 server 仍可能进入候选；`min_score=0.5` 固定阈值对 bge-small-zh 偏低，会放入弱相关工具。
- ⚠️ `per_server_cap=3` 但检索 `top_k*3`，高分 server 可能挤占其他 server 名额。

**改进方案**
1. 分层显式化：能力索引 = server 级粗召回（domain 硬过滤），意图索引 = tool 级精排（相关性阈值）。
2. domain 过滤从"固定 0.8 软降权"改为"可配置：硬过滤 / 软降权"，默认硬过滤。
3. 阈值按候选分布自适应（top1 分数的相对比例），而非全局固定 0.5。
4. 编码文本差异化：能力索引强调 `capability_tags`，意图索引强调 `description + 使用示例`。

---

### 2.3 Shortlist 工具筛选

**现状设计**（`strategies/shortlist.py` + `decision.py:290`）
- embedding 相似度（归一化点积）+ `min_score=0.10` + `min_keep=3` + `top_k=8`。
- 场景 blocklist 只降权 0.5，不剔除；动态 `top_k = max(8, 2*secondary+3)`。
- 缓存 key 仅用工具名 tuple。

**诊断结论**
| 项 | 结论 |
|---|---|
| 是否不够准确 | ⚠️ 是。`min_score=0.10` 是噪声级阈值（bge 归一化点积 0.1 几乎无筛选力），几乎任何工具都能进 prompt |
| 是否导致引导列表与实际无关 | ⚠️ 是。低阈值 + `min_keep=3` 不足时 `return None` → 调用方 fallback 全量，等于没筛选 |
| 其他缺陷 | ① 缓存 key 不含描述/标签哈希，工具语义变化后向量过期；② 场景软过滤只降权不剔除，弱相关工具仍进 prompt |

**改进方案**
1. 阈值分层：强相关（≥0.55）直接保留；弱相关（0.35~0.55）标记；噪声（<0.35）剔除。
2. `min_keep` 改为"存在明确相关工具时才保底"，避免无脑塞 3 个。
3. 缓存 key 加入 `(name, description, tags)` 的哈希，语义变化自动重编码。
4. 把"为什么推荐"的相关性证据写入 prompt，帮助 LLM 建立工具-目标映射。

---

### 2.4 安全网关 + 沙箱

**现状设计**（`gateway.py`）
- 六层检查：白名单 → danger_level → trust_level → workspace 路径 → SSRF → 写操作审批。
- 两处调用：`tools/agent.py:203`、`tools/orchestration/run.py:790`。
- 信任分级：`tools/security/trust.py`（L0 builtin / L1 静态 MCP / L2 动态 MCP / L3 运行时）。
- 沙箱：`infra/sandbox.py`，E2B 不可用返回 None，`tools/tools_def/sandbox.py` 条件注册、无本地回退（本地 exec 可被属性链逃逸，删除是正确决策）。

**诊断结论**
| 项 | 结论 |
|---|---|
| 权限粒度 | ⚠️ 粗。`danger_level` 仅三档，MCP 工具"非只读即 high"（manager.py:505），读写数据库混淆；决策信息不足 |
| 安全过滤覆盖率 | ⚠️ 有盲区：① `gateway.py:101-102` `ctx is None` 直接放行（fail-open）；② `SecurityContext.trust_levels` 字段定义但从未使用；③ SSRF 只检查顶层 `_URL_KEYS`，嵌套参数漏检；④ 路径校验混用 `realpath`/`abspath`，语义不统一 |
| e2b 不可用的隐患 | ⚠️ 能力缺失（无任意代码执行），且模型可能反复尝试不存在的 `run_python_code`；外部探索工具的安全检查在 `TrustStage`（管线 stage 4）执行，本地模式跳过未配置 server |

**改进方案**
1. fail-closed：`ctx is None` 时对写操作/危险操作拒绝，读操作放行但记录审计告警。
2. 落地 `trust_levels`：`ctx.trust_levels[tool]` 可覆盖 `meta.trust_level`，实现按会话动态收紧。
3. SSRF 递归检查嵌套 dict/list 中的 URL 键。
4. 路径统一 `os.path.realpath`；合并重复 workspace 判断（step 4 与 step 6）。
5. 沙箱不可用时，在工具目录注入明确的"能力降级说明"，避免模型反复试探。

---

### 2.5 失败 hint 与自反馈

**现状设计**
- `failure.py:classify_failure` 只识别 `TOOL_NOT_FOUND`，其他一律 `UNCLASSIFIED` → 空 hint。
- 设计理念："默认信任 LLM 读原文"（dsh 风格）。
- 但 `agent.py` 在 TypeError（参数名错）和 MCP 动态路由失败处硬编码了另一套 hint。

**诊断结论**
- ⚠️ hint 覆盖不足：权限拒绝、超时、限流、连接失败、审批拒绝、探索失败均无 hint。
- ⚠️ **两套 hint 机制并存**：`format.py` 走 `failure.py` 分类，`agent.py` 在异常分支直接拼字符串，维护割裂。
- ⚠️ 探索工具 `search_and_connect_mcp` 失败后无"换关键词/换候选"的引导，模型容易卡住。
- ⚠️ 无重试计数反馈，模型可能无限重试同一失败工具。

**改进方案**
1. 统一 hint 入口：所有失败原因经 `classify_failure` 分类 + `get_failure_recovery_hint` 生成建议。
2. 补充失败类型：`PERMISSION_DENIED` / `TIMEOUT` / `RATE_LIMITED` / `CONNECTION_FAILED` / `APPROVAL_REQUIRED` / `DISCOVERY_NO_MATCH`。
3. 每条 hint 带"下一步具体建议"且校验 LLM 是否真的拿不到该信息（遵循 dsh 原则，不冗余）。
4. 增加重试计数：同一工具连续失败 N 次后，hint 提示"换工具或向用户求助"。

---

### 2.6 落盘机制盘点

**全量落盘位置与作用**

| 路径 | 写入方 | 作用 | 生命周期 |
|---|---|---|---|
| `data/tool_results/` | `tool_result_store.py` | 大工具结果句柄化，缓解上下文截断 | ❌ 无清理 |
| `data/sessions.db` | `session.py` | 会话全量消息（SQLite） | ❌ 无清理 |
| `data/mem0_qdrant/` | `mem0_layer.py` | 结构化事实向量 | ❌ 无 TTL |
| `data/mcp_intent_index/` | `mcp_intent_index.py` | MCP 语义索引（含向量） | ✅ load_or_build 自愈 |
| `data/capability_index/` | `capability/index.py` | 能力混合检索索引 | ⚠️ 无版本 |
| `data/bm25_cache/` | rag | BM25 倒排缓存 | ⚠️ 无失效 |
| `data/resources/` `data/skills/` | resource store | 业务资源/技能 | — |
| `logs/llm/` | observability | 每轮 LLM 调用可观测 | ❌ 无轮转 |
| `logs/mem0/` `infra/debug_log/` | mem0 调试 | 记忆链路诊断 | ❌ 无清理 |
| `parsed_document_cache.json` · `*.chunks.jsonl` | rag 解析 | 解析/分块中间产物 | ⚠️ 无版本 |

**诊断结论**
- 落盘分散在 `data/`、`logs/`、`infra/`、根目录，无统一注册表与生命周期管理。
- `tool_results`、`logs/llm`、`sessions.db` 持续累积无清理（README #26 "7 天自动清理"承诺无实现）。
- 索引/缓存无 schema 版本，模型或算法升级后可能静默读旧数据。

**改进方案**
1. 建立落盘注册表：路径 / 用途 / 写入方 / TTL / 清理策略，集中声明。
2. 提供统一清理入口（按 TTL + 大小），可在 lifespan 或定时触发。
3. 索引文件加 `meta.version`，版本不匹配自动重建。

---

## 三、改进实现清单（按优先级）

| 优先级 | 子系统 | 改进项 | 目标文件 | 风险 |
|---|---|---|---|---|
| P0 | 安全网关 | fail-closed + trust_levels 落地 + SSRF 递归 + 路径统一 | `tools/security/gateway.py` | 中（需保证 ctx 覆盖） |
| P0 | 失败 hint | 统一入口 + 补充失败类型 + 下一步建议 + 重试计数 | `tools/semantics/failure.py`、`tools/format.py` | 低 |
| P1 | shortlist | 阈值分层 + 缓存 key 加哈希 + 保底逻辑修正 | `strategies/shortlist.py` | 低 |
| P1 | 意图索引 | domain 硬过滤 + 相对阈值 | `strategies/intent_search.py` | 低 |
| P1 | 落盘 | 落盘注册表 + 统一清理入口 + 索引版本 | 新增 `core/persistence.py` | 低 |
| P2 | 长期记忆 | 意图结构化 + 相关性召回 + 事实 TTL | `core/memory/mem0_layer.py` | 中 |

> 实现遵循"局部可验证"原则：每项改进都能独立做语法检查与单元级验证，不改变对外签名。

---

## 四、实现记录（2026-12-07 完成）

### 4.1 已落地改动清单

| # | 子系统 | 改动 | 文件 | 兼容性 |
|---|--------|------|------|--------|
| 1 | 失败 hint | 新增 8 类失败分类（含中文原文识别）+ 下一步策略 + 连续失败提醒；统一 hint 入口 | `tools/semantics/failure.py` | 向后兼容 |
| 2 | 失败 hint | `format_tool_result` 暴露可选 `retry_count`（默认 0） | `tools/format.py` | 向后兼容 |
| 3 | shortlist | min_score 0.10→0.35 + 强相关阈值 0.55 + 缓存 key 加语义哈希 + 保底逻辑修正 | `tools/semantics/index/strategies/shortlist.py` | 签名兼容 |
| 4 | 意图索引 | 提取 domain 关键词表；新增 `domain_hard_filter` 参数（默认 False 保持兼容） | `tools/semantics/index/strategies/intent_search.py` | 向后兼容 |
| 5 | 安全网关 | 落地 `trust_levels` 死字段（会话级信任收紧）；SSRF 递归检查嵌套 URL；路径统一 realpath；可配置严格模式审计日志 | `tools/security/gateway.py` | 向后兼容 |
| 6 | 落盘 | 新增落盘注册表（10 项）+ 只读 scan + 安全 clean（默认 dry_run，单文件删除） | `core/persistence.py`（新增） | 纯新增 |
| 7 | 长期记忆 | 意图结构化抽取（过滤寒暄、标注偏好）；召回从"只取 1 条"改为"偏好+路径+意图按价值排序" | `core/memory/mem0_layer.py` | 向后兼容 |

### 4.2 设计决策说明

- **安全网关未做 fail-closed 硬拒绝**：测试 `test_adversarial_goals.py` 明确依赖 `ctx is None` 时放行，且部分旧路径未注入 ctx。改为「严格模式开关 + ERROR 审计日志」暴露覆盖率盲区（`SECURITY_GATEWAY_STRICT=1` 开启），既不破坏兼容性又能监控 write-without-context。生产建议开启该开关并补齐 ctx 注入。
- **shortlist 阈值保守提升**：从 0.10 提到 0.35，避免过激导致召回率骤降；`with_scores=True` 可返回相关性证据供后续 prompt 增强。
- **domain 硬过滤默认关闭**：保留原软降权行为，调用方可按需开启，避免一次性改变 discovery 效果。

### 4.3 验证结果

| 验证项 | 结果 |
|--------|------|
| 语法编译（7 个改动模块） | ✅ ALL_COMPILE_OK |
| 行为验证脚本（38 项） | ✅ 37→38 PASS（修复相似工具回退后全通过） |
| 导入链冒烟（10 个模块） | ✅ 全部 OK |
| 对抗性安全测试 `test_adversarial_goals.py` | ✅ 9 passed |
| 完整测试套件 | ✅ 129 passed, 1 xfailed（3 例因缺 langchain_core 失败，安装后 13 passed） |
| 环境依赖补齐 | pytest / pytest-asyncio / httpx / numpy / langchain-core |

### 4.4 后续建议（未实现，需专项）

| 项 | 原因 |
|---|------|
| 跨会话 user_profile 沉淀 | 需要引入 user_id 体系，当前记忆全部是 session_id 维度，改动面大 |
| 索引 schema 版本化 | 需与 RAG 索引重建流程联动 |
| 安全上下文全路径注入 | 需梳理所有 execute_tool_async 调用方，逐一补 ctx（当前靠严格模式审计发现） |
| 失败 hint 接入重试计数 | 需 OrchestratorState 维护 per-tool 失败计数并传给 format_tool_result |
