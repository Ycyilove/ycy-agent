# 已知问题与改进清单

> 本文件记录系统现存的已知问题、技术债和改进方向。修改代码时请同步更新。

---

## 🔴 高优先级

### ✅ -1. 429 TPM 限流：日志格式串报错 + 无效指数退避（已修复 2026-12-09）
- **位置**: `infra/debug_log/llm.py::begin_turn`、`core/task/decider.py::_generate_with_retry`、`core/task/engine.py::_decide`
- **问题**: ①`begin_turn` 日志格式串只有 3 个 `%s` 却传 4 个参数，每次请求打
  `--- Logging error --- TypeError`；②硅基流动 429 不返回 `Retry-After` 头，
  旧逻辑用 5s→10s→20s→30s 指数退避，而 Qwen3-8B 免费层是 60s TPM 固定窗口，
  退避全程在窗口内 → 连续 429 后崩溃，且 decider/engine 各打一遍完整 traceback。
- **修复**:
  - 补齐第 4 个 `%s`；
  - `_rate_limit_delay()` 解析 `retry-after` / `x-ratelimit-reset-{tokens,requests}`
    （秒 / Go duration / HTTP-date），服务端无头则回退；
  - `_is_tpm_limit()` 识别 "TPM limit reached"，TPM 限流直接等一个完整计费窗口
    （`LLM_TPM_WINDOW_SECONDS` 默认 65s），RPM 仍走指数退避；
  - 429 降级为 `stop_reason=rate_limited` 事件 + warning 日志，不再重复 traceback；
  - 总等待预算 `LLM_429_MAX_TOTAL_WAIT`（默认 140s）防止长时间挂起。
- **说明**: 根因是账号级 TPM 配额，非代码 bug。若持续 429，需降低调用频率、
  错峰、减少 agent loop 步数，或升级到 Pro 付费模型（更高配额）。
  回归测试 `tests/test_rate_limit_and_logging.py`（13 项）。

### ✅ 0. 知识库检索成功但 answer 阶段读不到内容（已修复 2026-12-09）
- **位置**: `core/task/service.py::_process_orchestrator_event` / `_stream_single_tool`
- **根因**: 结果进 `tool_execution_context` 前被 `_PRODUCTIVE_KEYS` 白名单过滤；
  `search_knowledge` 的正文在 `chunks[].text`（不在白名单）被丢弃，
  顶层 `resources=[]`（在白名单）被保留 → answer LLM 只看到 `{"resources": []}`，
  误判"知识库没有相关资源"。
- **修复**: 新增 `_format_knowledge_for_context()`：输出命中片段数 + 文件名 +
  `chunks[].text` 预览，并显式说明"resources 为空不代表无内容"；
  `_PRODUCTIVE_KEYS` 补 `chunks` 兜底。回归测试
  `tests/test_context_and_tools.py::TestKnowledgeContextFormat`。

### ✅ 0b. ToolShortlister 薄壳吞掉调优参数（已修复 2026-12-09）
- **位置**: `tools/orchestration/tool_shortlister.py::shortlist` + `backend/deps.py:87`
- **问题**: ①`deps.py` 传 `min_score=0.10`，覆盖 `ShortlistStrategy` 调优后的 0.35，
  噪声工具大量进入 prompt；②薄壳 `shortlist()` 不接受 `top_k` / `weight_overrides`，
  `decision.py` 的 `except TypeError` 兜底静默丢弃，导致动态 top_k 与
  scene/insufficient 降权实际未生效。
- **修复**: 薄壳透传 `top_k` / `weight_overrides` / `with_scores`；`min_score` 默认
  交给策略层（0.35）；`deps.py` 移除 `min_score=0.10`；`except TypeError` 保留但打
  warning。回归测试 `tests/test_shortlist_dynamic_k.py`。

### ✅ 0c. "查一下/最新状态" 被误判为验证任务（已修复 2026-12-09）
- **位置**: `tools/orchestration/assess.py::_VERIFY_PATTERN`
- **问题**: 正则把"查一下|查询一下|搜一下|最新状态|最新情况|当前状态"当作验证关键词，
  导致信息查询类 goal 被要求提供 verification_evidence，`_validate_done` 反复拒绝 done。
- **修复**: 移除上述查询语义关键词；"查询…确认"保留（那确实是验证动作）。
  回归测试 `tests/test_orchestration.py::TestVerification::test_goal_needs_verification_coverage`。

### ✅ 0d. 上下文/状态/记忆/生成参数治理（已改进 2026-12-09）
- **上下文**: `_format_knowledge_for_context` 改为 token 预算 + 单 chunk 上限；
  `_format_history` 增加历史确定性折叠；`_assemble_decide_prompt` 增加 token 硬护栏
  （`LLM_PROMPT_BUDGET_TOKENS`，默认 8000）。
- **状态**: `OrchestratorState.snapshot()` 增加 `_snapshot_version=2`，补齐
  `failed_capabilities` / `discovery_count` / `_expanded_recall`；旧快照缺字段时安全降级。
- **记忆**: `recall_recent_facts` / `recall_preferences` 归一化去重 + 分类配额
  （偏好≤3、路径≤3），避免重复/单类挤占召回。
- **生成参数**: `LLM_MAX_TOKENS`（默认 4096）/ `LLM_TEMPERATURE` 可配置，不再硬编码。
- **环境硬编码**: `_UNAVAILABLE_TOOLS` 支持 `ORCH_UNAVAILABLE_TOOLS` 环境变量覆盖；
  删除未使用的 `_STATIC_MCP_SERVERS`。

### ✅ 0e. 上下文溢出导致自反馈丢失（已修复 2026-12-09）
- **问题**: `_decide` 遇 `ContextLengthExceeded` 时直接把 history 替换为"已省略"，
  失败原因/产物/缺口全部丢失，LLM 会重复犯错；`_fill_params` 静默回退必填参数；
  answer 阶段 `stream_generate` 吞异常只输出"请缩短任务"，无法重试。
- **修复**:
  - 新增 `infra/token_budget.py` + `tools/orchestration/context_governor.py`
    （`ContextGovernor` 分区预算、`render_feedback_pins` 反馈固定位）
  - `state.WorkingLedger` 结构化工作记忆（约束/产物/尝试/缺口/验证），snapshot v3
  - `_decide`：L1 台账重建 / L2 LLM 摘要后重试（不再清空历史）
  - `_fill_params`：溢出时用紧凑 prompt 重试一次
  - answer：预压缩 + provider 抛异常 + 自动压缩重试一次
- **配置**: `LLM_CONTEXT_WINDOW`（默认 32768）、`LLM_SUMMARY_ENABLED`（默认 true）
- **测试**: `tests/test_orchestration.py::TestOverflowRecovery`、
  `tests/test_context_and_tools.py::TestContextExceeded::test_stream_generate_raises_context_exceeded`

### ✅ 1. delete_file 未注册但被引用（已修复）
- **位置**: `tools/tools_def/file.py` + `tools/loader.py`
- **修复**: delete_file 和 restore_file 已存在且已在 loader.py 中 import/注册。README 的"已知问题"已过期。

### ✅ 2. ToolShortlister intent_tags 用错字段（已修复）
- **位置**: `tools/semantics/index/strategies/shortlist.py`
- **修复**: ShortlistStrategy 已改为用正确的 `capability_tags` 字段（ToolMetadata 的正式字段），而非旧的 intent_tags。缓存 key 也包含了 capability_tags 语义指纹。

### ✅ 3. /api/tools 未返回 capability_tags / generality（已修复 2026-12-09）
- **位置**: `tools/__init__.py::get_tool_descriptions()` + `backend/routes/tools.py::get_tool_info`
- **修复**: 两个接口现在都返回 `capability_tags` / `generality` / `essential_when` / `idempotent` / `trust_level` 完整字段。

### 4. ModelScopeLLM 命名不一致
- **位置**: `core/llm/provider.py`
- **问题**: 类名为 `ModelScopeLLM`，实际用的是 `SILICONFLOW_API_KEY`
- **改进**: 重命名为 `SiliconFlowLLM` 或 `OnlineLLMProvider`（注意兼容 re-export）

---

## 🟡 中优先级

### 5. 两套 RAG 服务并存
- **位置**: `backend/services/llm.py::RAGService`（legacy）vs `rag/service/facade.py::LocalRAGService`（主用）
- **问题**: Legacy RAGService 用内存 Chroma，只保留 `/api/rag/add` 和 `/api/rag/query` 两个接口
- **改进**: 移除 legacy RAGService，路由统一指向 LocalRAGService

### ✅ 6. CSS fade-in 重复定义（已修复 2026-12-09）
- **位置**: `src/index.css` 的 `.animate-fadeIn`（驼峰）+ `src/styles/tokens.css` 的 `.animate-fade-in`（连字符）
- **修复**: 统一为 `src/styles/tokens.css` 中的 `.animate-fade-in`（连字符版，TimelineStep.jsx 一直在用）。index.css 中删除死代码 `@keyframes fadeIn` / `.animate-fadeIn` / `pulse-glow` / `gradient-shift` / `cursor-blink` 动画，只保留 Tailwind + 全局 reset + 滚动条。新增 `status-pulse` 动画供 StatusDot 使用。

### ✅ 7. StatusDot.jsx 空文件（已修复 2026-12-09）
- **位置**: `src/shared/ui/StatusDot.jsx`
- **修复**: 实现了完整的 StatusDot 组件，支持 5 种状态色（online/offline/busy/error/idle）、3 种尺寸、可选文字标签、忙时闪烁动画。

### 8. LocalModelService 非真正流式
- **位置**: `core/llm/local_model.py::stream_generate`
- **问题**: "同步生成 + 逐字切片"，不是真正逐 token 流式
- **改进**: 接入模型的 streaming API（如 `generate_stream` 或 HuggingFace `streamer`）

### 9. MODEL_SOURCE 全局变量切换问题
- **位置**: `backend/config.py::MODEL_SOURCE`
- **问题**: 模块级全局变量，已存在的 LLM 实例不会自动跟随切换
- **改进**: 改为 LLM 实例内部定期查询，或切换时强制重建

### 10. Orchestrator snapshot 缺 mandatory_next_tool
- **位置**: `tools/orchestration/state.py::snapshot()`
- **问题**: 恢复审批后丢失 mandatory_next_tool 状态
- **改进**: snapshot/from_snapshot 包含该字段

---

## 🟢 低优先级 / 远期

### 11. config.py 和 vector_store.py 的 TRANSFORMERS_OFFLINE 冲突
- **位置**: `backend/config.py` 设 `'0'`，`rag/vector_store.py` 设 `'1'`，都用 `os.environ.setdefault`
- **问题**: 谁先 import 谁生效，实际值不确定
- **改进**: 统一在一个地方管理，或用优先级机制

### 12. 前端 AppStore 用 new Set() 存 resolvedApprovalIds
- **问题**: Reducer 中 `Set` 的浅合并不触发 re-render（需每次 new Set）
- **改进**: 确保 reducer 中 RESOLVE_APPROVAL 每次返回新 Set

### 13. LocalRAGService 每次 search 都重建 BM25
- **位置**: `rag/service/facade.py::search`
- **问题**: BM25 索引可以缓存（已有 bm25_cache 目录但没被利用）
- **改进**: 复用缓存，增量更新

### 14. 缺少单元测试覆盖
- **现状**: `tests/` 下有 E2E 测试和一些 pytest，但 tools/rag/mcp_client 大部分无单测
- **改进**: 逐步补充，优先覆盖 orchestration 策略和 semantics 失败分类

### 15. 日志落在项目内 data/ 目录
- **问题**: data/ 既是运行时数据（会话、向量），又存日志，职责混杂
- **改进**: 日志统一到独立 logs/ 目录（已部分实施，需清理 data/ 下的）

### 16. 缺少 API 文档自动生成
- **改进**: FastAPI 自带 `/docs`（Swagger）和 `/redoc`，确保路由都有完整 docstring

---

## ✅ 已修复的历史问题

| 编号 | 问题 | 修复 PR/commit |
|---|---|---|
| B8 | AgentOrchestrator 重构丢失 4 个 Mixin + _TOOL_PREREQUISITES | B8fix |
| B9-a | 全局单例散落在 app.py → 抽到 backend/deps.py | B9 |
| B9-b | app.py 瘦身 + bootstrap 装配 | B9 |
| B11 | MCP anyio task group 跨 task 崩溃 → MCPWorker 常驻 | B11 |
| B12 | 审批后 OrchestratorState 恢复不完整 | B12 |
| B15 | 前端 reducer action 命名统一 | B15 |
| 2026-12-09 | delete_file 已注册（README 过期）+ ToolShortlister capability_tags 正确 + /api/tools 返回完整元数据 + CSS fade-in 重复清理 + StatusDot 空文件实现 | docs 体系建立 + 5 项修复 |
| 2026-12-09 | 新架构四项落地：工具召回接入（ShortlistStrategy→Decider，动态 top_k/失败降权/回退全量）；上下文治理 Phase 1（WorkingLedger+溢出台账重建重试）；完成度判定 LLM 化（LLMCompletionVerifier+确定性兜底）；回答层补读（大结果落盘+result_id+read_tool_result 指引） | 本轮 4 项 + 4 个测试文件 |
