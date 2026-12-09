# Agent 编排核心链路

> AgentOrchestrator 是整个系统的大脑，每一步拆成两个 LLM 调用（两阶段决策），配合安全兜底策略驱动工具调用循环。

---

## 核心设计：两阶段决策

每一步不是一次 LLM 调用搞定，而是拆成两段：

```
阶段 1 (_decide):
  输入: goal + 工具目录摘要 + 最近成功记录 + 失败历史
  输出: 一个工具名（不填参数）+ done 标志

阶段 2 (_fill_params):
  输入: 目标 + 对话历史 + 该工具完整 JSON Schema
  输出: params JSON
```

**为什么拆？**
- 工具选择阶段只看"工具名 + 一句话描述 + tags"，不被庞大的参数 schema 干扰
- 参数填充阶段只给选定工具的 schema，上下文更聚焦
- 两个阶段分别落盘（debug_log），便于审计

---

## 主循环 run()

```python
for step_index in range(start_step, max_steps + 1):
    # Step 1: 快速路径（仅第一步，空 history）
    if step_index == 1 and not state.history:
        fast = route_intent(goal)     # 关键词匹配 → 直接命中工具
        if fast: yield tool_start → 执行 → yield tool_result → continue

    # Step 2: 阶段 1 - 选工具
    decision = await _decide(goal, allowed_tools, state)

    # Step 3: 校验 done（拒绝假装完成）
    if decision.done and not decision.tool_name:
        _validate_done(goal, state)   # action 类必须有过写操作成功
        break

    # Step 4: 阶段 2 - 填参数
    tool_call = await _fill_params(decision.tool_name, state)

    # Step 5: 幂等拦截（策略 E）
    if _intercept_call(tool_call, state):
        continue  # 非幂等工具紧邻重复 → 跳过

    # Step 6: 路径越界检查（plan 模式 + 写操作）
    if plan_mode and _is_write_operation(tool_name):
        if _is_path_out_of_workspace(tool_call.params, workspace):
            yield approval_required
            return

    # Step 7: 执行
    yield tool_start
    result = await agent.execute_tool_async(tool_call)
    yield tool_result

    # Step 8: 更新状态
    if result.success:
        state.mark_success(tool_name, params_key)
        # 读类工具 → 缓存 last_read_content / last_read_path
        # 写类工具 → 清读缓存
        # Mem0 remember_tool_success
    else:
        state.mark_failure(tool_name, error)
```

---

## 事件类型（Orchestrator → SSE）

```python
yield {"type": "thinking", "thought": "..."}      # 推理（可选）
yield {"type": "tool_start", "tool_call": {...}}
yield {"type": "tool_result", "tool_call": {...}, "result": {...}}
yield {"type": "approval_required", ...}          # 需审批
yield {"type": "done", "steps": [...]}
yield {"type": "error", "message": "..."}
```

AgentTaskService 把 orchestrator 事件转成 SSE `step` 事件。

---

## 策略清单

| 策略 | 位置 | 作用 |
|---|---|---|
| A - 工具格式 | `_format_tools` | 工具描述带用途标签索引 |
| B - Done 校验 | `_validate_done` | 拒绝 action 类假装完成（必须有写操作成功） |
| D - 渐进式披露 | `_fill_params` | 选定工具后才给完整 schema |
| E - 幂等拦截 | `_intercept_call` | 跳过非幂等工具紧邻重复；条件幂等工具紧邻重复 |
| Fast Path | `route_intent` | 关键词 + 正则，第一步直接命中工具 |

---

## OrchestratorState（会话级状态）

```python
@dataclass
class OrchestratorState:
    goal: str
    session_id: str
    history: list                     # 每轮 [user_msg, assistant_msg] 摘要
    successful_calls: dict           # (tool_name, params_key) → step_index
    failed_calls: dict               # (tool_name, params_key) → error
    succeeded_tool_names: set
    last_successful_call_key: str
    total_attempts: int
    last_read_content: str            # 读缓存（用于"再试试"）
    last_read_path: str
```

`snapshot()` / `from_snapshot()` 用于审批后恢复。

> ⚠️ snapshot 未包含 `mandatory_next_tool`（当前主流程未用）。

---

## 工具链与前置条件

`AgentOrchestrator._TOOL_PREREQUISITES`：

```python
{
    "convert_to_pdf": {"write_docx", "create_word"},
    "edit_docx":      {"write_docx", "create_word"},
    "pdf_preview":    {"convert_to_pdf"},
    ...
}
```

Prompt 中引导 LLM 自行按依赖顺序调用。

---

## 工具不可用黑名单

`AgentOrchestrator._UNAVAILABLE_TOOLS`：

```python
{
    "mcp__office-worker__render_document",    # Windows 缺 WeasyPrint
    "mcp__office-worker__pdf_ocr",
    "mcp__office-worker__create_book",
}
```

---

## 工作区路径安全

`_is_path_out_of_workspace` 检查写操作路径：
1. 只在 `plan_mode=True` 且工具是写操作时触发
2. 检查 `_WORKSPACE_PATH_KEYS = {directory, file_path, old_path, output_path, path}`
3. 任一参数值不在 workspace 根下 → 触发审批

写操作关键词：
```python
WRITE_OP_KEYS = (
    "write", "edit", "create", "delete", "remove",
    "move", "rename", "mkdir", "append", "insert",
    "update", "patch", "save", "overwrite",
)
```

---

## 审批流完整链路

```
Orchestrator 判断 → yield approval_required
  → AgentTaskService 生成 PendingApproval
  → SSE step(type="approval") 发给前端
  → ApprovalCard 弹窗 + 用户点击 "允许/拒绝"
  → POST /api/agent/tasks/{id}/approve (action, approval_id)
  → AgentTaskService.resume_orchestrator(approval, action)
    ├─ deny → 记 history + done
    └─ allow/allow-always → _build_resume_state(approval.state_snapshot)
       → yield from orchestrator.run(start_step=approval.step_index)
```

`allow-always` 当前实现等价于 `allow`（一次通过）。可扩展为会话级信任该写路径。

---

## LLM Prompt 关键点

`tools/orchestration/prompt.py::ORCHESTRATOR_PROMPT` 要求：
1. **只从工具目录里选工具名**，不能编造
2. **不填 parameters**（阶段 2 另做）
3. **优先选带 ⭐ 的内置工具**（prompt 里标注）
4. **失败一次换工具，同一工具连续失败 2 次直接 done**
5. **done 前自查副作用是否已通过工具完成**

---

## 工具名容错

`_resolve_tool_name` 处理 LLM 幻觉出的简写：
1. 精确匹配 → 返回
2. 后缀唯一匹配 → 返回（如 LLM 说 `search_knowledge` 实际有 `mcp__kb__search_knowledge`）
3. 包含匹配唯一 → 返回
4. 多匹配 → 返回 None（不猜）

`_adapt_params_for_tool` 处理参数名混淆：
- `path` → `file_path`
- `oldText` → `old_text`
- `newText` → `new_text`
- MCP 格式 `{path, edits}` → 内置格式 `{file_path, old_text, new_text}`

---

## 快速路径（已移除）

`route_intent` / `intent_router.py` 在 B8 重构中已删除（`tools/orchestrator.py` 顶部有说明）。
当前第一步同样走 `_decide`，由 embedding shortlist 收敛工具目录，不再有关键词直命中路径。

---

## ToolShortlister（两阶段之间的优化）

- 实现真源：`tools/semantics/index/strategies/shortlist.py::ShortlistStrategy`
  （`tools/orchestration/tool_shortlister.py` 只是兼容壳，委托给它）
- 模型：`BAAI/bge-small-zh-v1.5`；缓存 key = 工具名+描述+capability_tags 的哈希
- 阈值：`STRONG_SCORE=0.55`（强相关保留）、`DEFAULT_MIN_SCORE=0.35`（噪声剔除）
- 动态 top_k = `max(8, 2*secondary+3)`；scene 软过滤与 `_recent_insufficient` 通过
  `weight_overrides` 降权（0.5 / 0.6），不剔除

> ✅ 2026-12-09 已修复：兼容壳 `shortlist()` 现在透传 `top_k` / `weight_overrides` /
> `with_scores`；`backend/deps.py` 不再传 `min_score=0.10`，改用策略层调优值。
> `decision.py` 的 `except TypeError` 兜底保留，但会打 warning，避免参数再次被静默丢弃。

---

## 上下文治理与溢出恢复（2026-12-09）

### 组成
- `infra/token_budget.py`：`estimate_tokens` / `truncate_to_tokens`（中性层，core 与 tools 共用）
- `tools/orchestration/context_governor.py`：
  - `ContextGovernor`：分区 token 预算（pinned 优先，其余按占比分配）
  - `render_feedback_pins(state)`：自反馈固定位（枚举/不可用工具/最近失败/缺口/验证）
- `core/task/state.py::WorkingLedger`：结构化工作记忆（约束/产物/尝试/缺口/验证），与 history 解耦，随 snapshot 持久化（v3）

### 溢出阶梯
| 级别 | 动作 | 实现 |
|---|---|---|
| L0 | 工具结果逐条截断 + 大结果落盘 | `_HISTORY_LIMITS` / `build_handle_summary` |
| L1 | 用台账重建历史（pins + ledger + 最近 N 步） | `_build_compressed_history` |
| L2 | 早期历史一次性 LLM 摘要（缓存 `state.history_summary`） | `_summarize_history`（`LLM_SUMMARY_ENABLED`，默认开） |
| L3 | token 护栏：超预算先裁 history 再裁工具目录 | `_assemble_decide_prompt` |
| L4 | 溢出重试仍失败 → 如实告知 | `_decide` 返回 None → run 产出 error |

触发：`estimate_tokens(history) > LLM_COMPACT_TRIGGER_RATIO × LLM_PROMPT_BUDGET_TOKENS` 时走 L1；
`ContextLengthExceeded` 时走 L2→L1 重建后重试（不再清空历史）。

### 三阶段行为
- `_decide`：L1/L2 重建后重试，反馈固定位与台账永不丢失；缩工具目录用 `compact=True`
- `_fill_params`：溢出时用「任务 + 工具 schema + 台账」的紧凑 prompt 重试一次，仍失败才回退必填参数
- `answer`：先按 `LLM_PROMPT_BUDGET_TOKENS` 预压缩 messages；`stream_generate` 抛
  `ContextLengthExceeded`，`answer_stream` 捕获后压缩到 60% 预算重试一次，仍失败才报错

### 可观测
- 决策压缩：SSE `thinking` 事件 `[上下文压缩] ...`
- 回答压缩：SSE step「上下文压缩」
- 日志：`[dsh][orchestrator] L1 compaction applied` / `L2 history summary generated`

---

## 工具结果 → answer 上下文

`core/task/service.py` 在执行完工具后，把结果累积到 `tool_execution_context`
（最终作为 answer 阶段 prompt 的"工具执行结果"）。规则：

1. 知识库检索（payload 含 `chunks`）：走 `_format_knowledge_for_context()`
   专用格式化 —— 输出命中片段数、文件名、`chunks[].text` 正文预览，并显式说明
   "顶层 resources=[] 表示无嵌入附件，不代表无内容"。
2. 其他工具：小结果走 `_PRODUCTIVE_KEYS` 白名单；大结果落盘 + 摘要（`build_handle_summary`）。
3. 外部搜索（tavily/fetch/http）：由 `summarize_web_results()` 生成通用摘要。

> 2026-12-09 修复：此前 search_knowledge 正文在 `chunks[].text`（不在白名单）被过滤，
> 顶层 `resources=[]`（在白名单）被保留，answer LLM 只看到 `{"resources": []}`，
> 误判"知识库没有相关内容"。新增专用格式化 + 回归测试
> `tests/test_context_and_tools.py::TestKnowledgeContextFormat`。

---

## 2026-12-09 新架构落地（engine/decider 主链路）

> ⚠️ 上文描述的是**旧 `tools/orchestration/` 两阶段架构**，已被 `core/task/` 新架构取代。
> 以下说明当前真实链路与本期落地的四项能力。以代码为准。

### 真实主链路
```
AgentTaskService._stream_task_via_engine → TaskEngine.run
  → Decider.next（单次 LLM，function calling 同时输出 tool + params）
  → Executor → ExecutionGateway.execute（策略/审批/落盘卸载）
  → LLMCompletionVerifier.check_async（完成度审计，ArtifactVerifier 兜底）
  → AnswerEvent（decider 的 answer content）
```
`core/task/answer/` 下的 `answer_stream` 目前是**遗留待接回代码**（未接入主链路），
保留其 RAG/多模态/兜底逻辑供后续接回，不要误删。

### 1. 工具召回接入（原"半失效"根因）
- 旧 `backend/deps.py::get_tool_shortlister()` 返回 `None`，Decider 全量传工具；
  `ShortlistStrategy` 悬空未用。
- 修复：新增 `select_tool_names(goal, registry, failures, mode, always_keep, strategy)`，
  deps 的 `_tools_schema` 从最后一条真实 user 消息取 goal（跳过 `[Harness]`），
  召回失败/无结果自动回退全量。
- 动态 top_k `max(8, 2*failed+3)`；失败工具降权 0.5；ask 模式非 safe 工具降权 0.3；
  `read_tool_result` 强制保留。测试：`tests/test_tool_recall.py`。

### 2. 上下文治理 Phase 1（WorkingLedger）
- `core/contracts/ledger.py::WorkingLedger`：约束/产物/尝试/缺口/校验结构化工作记忆，
  随 `RunContext.snapshot()`（v3）持久化，向后兼容旧快照。
- `core/task/context_governor.py`（从 tools/orchestration 迁入）：分区 token 预算 + 反馈固定位。
- `Decider.next` 捕获 `ContextLengthExceeded` → 用 ledger + 最近 8 步重建 prompt 重试一次，
  不再整段丢弃 history。engine 在每次工具执行后更新 ledger。
- 测试：`tests/test_context_governor_ledger.py`。

### 3. 完成度判定 LLM 化
- `core/task/verifier.py::LLMCompletionVerifier`：LLM 主判定（语义层"目标是否真完成"，
  解决跨语言泛化）+ `ArtifactVerifier` 确定性兜底（文件不存在/越界硬事实优先拒绝）。
- LLM 不可用/输出无法解析 → 回退确定性判定；正则仅用于从 LLM 输出提取 JSON（解析兜底）。
- engine `_handle_answer` 走 `check_async`；连续拒绝 ≥2 次追加"换工具/如实说明"提示防死循环。
- 测试：`tests/test_llm_verifier.py`。

### 4. 回答层工具化补读
- 根因：`build_handle_summary` 落盘/摘要逻辑在新架构中从未被调用，大结果被截断丢失。
- 修复：`ExecutionGateway.execute` 成功路径调用 `_offload_if_large`——超 4000 tokens 的结果
  落盘，rendered 换成 `result_id` + `handle_path` + `read_tool_result` 分页补读指引。
- LLM 在后续 decide 步骤可按需补读完整内容，根治"压缩丢内容 / 截断后误判无数据"。
- 测试：`tests/test_answer_tool_offload.py`。
