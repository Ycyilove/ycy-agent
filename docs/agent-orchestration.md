# Agent 编排核心链路

> 当前实现以 `core/task/` 新架构为准：一次 LLM function calling 同时产出工具名与参数，
> 由 `TaskEngine` 驱动 decide → execute → verify 循环。
>
> **本文档描述当前（2026-12）实现**。早期 `tools/orchestration/` 两阶段决策架构
> （_decide 选工具 / _fill_params 填参数 / AgentOrchestrator / route_intent）已被取代并删除，
> 历史见 [REFACTOR_HISTORY.md](REFACTOR_HISTORY.md)。

---

## 核心设计：单次 function calling

每一步只调用一次 LLM，通过 OpenAI 兼容的 tool calling 同时产出 tool + params：

```
Decider.next(ctx):
  prompt = 工具目录摘要（召回收敛） + 工作记忆(ledger) + 最近历史
  tools  = to_openai_tools(registry, shortlist=召回工具名)
  → LLM 一次返回 message{tool_calls:[{name, arguments}]} 或纯文本 answer
```

**为什么不再拆两阶段**：Qwen3-8B 等模型原生支持 function calling，参数与工具名一次产出，
比旧的"先选工具再填参数"少一次 LLM 调用（也少一次撞 429 的机会），上下文更聚焦。

---

## 主循环 TaskEngine.run()

```python
for step in range(max_steps):
    decision = await _decide(ctx)          # Decider.next → 单次 LLM
    if decision.kind == "error":  → ErrorEvent + Done(FAILED)
    if decision.kind == "answer": → LLMCompletionVerifier 审计 → AnswerEvent + Done
    if decision.kind == "tool_calls":
        for tc in decision.tool_calls:
            if should_block_repeat(tc):  continue      # 幂等拦截
            outcome = await executor.execute(tc, ctx)  # 策略/审批/调用/落盘卸载
            ctx.ledger 更新（产物/失败/缺口）
            yield ToolStart / ToolResult 事件
```

状态与恢复：`RunContext`（`core/contracts/run.py`）+ `WorkingLedger`（`core/contracts/ledger.py`），
snapshot v3 随审批持久化，向后兼容。

---

## 事件类型（Engine → SSE）

由 `core/contracts/event.py` 定义，`AgentTaskService` 转成 SSE：
`TaskStartedEvent` / `StepEvent` / `ThinkingEvent` / `ToolStartEvent` /
`ToolResultEvent` / `ApprovalRequiredEvent` / `AnswerEvent` / `DoneEvent` / `ErrorEvent`。

---

## 关键策略

| 策略 | 位置 | 作用 |
|---|---|---|
| 工具召回 | `backend/deps.py::_tools_schema` + `ShortlistStrategy` | 按 goal 收敛工具目录，失败工具降权，read_tool_result 强制保留 |
| 幂等拦截 | `Decider.should_block_repeat` | 相同工具+参数连续重复 → 拦截 |
| 完成度审计 | `LLMCompletionVerifier` + `ArtifactVerifier` | LLM 语义判定 + 硬事实兜底；连续拒绝≥2 次提示换工具 |
| 上下文治理 | `ContextGovernor` + `WorkingLedger` | 分区 token 预算；溢出时用 ledger+最近 8 步重建重试 |
| 大结果卸载 | `ExecutionGateway._offload_if_large` | 超 4000 tokens 落盘 + result_id + read_tool_result 分页补读 |
| 429 退避 | `Decider._generate_with_retry` | TPM 限流等完整窗口（可配），RPM 走指数退避；预算耗尽降级 |

---

## 工具召回（原"半失效"根因，已修复）

- 真源：`tools/discovery/semantics/index/strategies/shortlist.py::select_tool_names()`
- `backend/deps.py::_tools_schema` 从最后一条真实 user 消息取 goal（跳过 `[Harness]` 反馈）
- 动态 top_k = `max(8, 2*failed+3)`；失败工具降权 0.5；ask 模式非 safe 工具降权 0.3；
  `read_tool_result` 强制保留；召回失败/无结果自动回退全量。
- 测试：`tests/test_tool_recall.py`。

---

## 上下文治理与溢出恢复

### 组成
- `infra/token_budget.py`：`estimate_tokens` / `truncate_to_tokens`
- `core/task/context_governor.py::ContextGovernor`：分区 token 预算（pinned 优先）
- `core/contracts/ledger.py::WorkingLedger`：结构化工作记忆（约束/产物/尝试/缺口/校验），
  随 snapshot v3 持久化

### 溢出阶梯
| 级别 | 动作 | 实现 |
|---|---|---|
| L0 | 大结果落盘 + 摘要 | `ExecutionGateway._offload_if_large` |
| L1 | 用 ledger + 最近 8 步重建 prompt | `Decider._rebuild_prompt_on_overflow` |
| L2 | token 护栏裁剪 | `ContextGovernor.fit` + `LLM_PROMPT_BUDGET_TOKENS` |

触发 `ContextLengthExceeded` → L1 重建后重试一次，仍失败才返回 error 事件。
测试：`tests/test_context_governor_ledger.py`。

---

## 回答层（core/task/answer/）

`service.py::_stream_answer` 调用 `answer_stream()`（`core/task/answer/orchestrator.py`），
由 7 个职责单一的子模块串联：

| 模块 | 职责 |
|---|---|
| `orchestrator.py` | 主入口编排 |
| `prompt_build.py` | prompt 组装 + 历史裁剪（`trim_history`） |
| `provider_call.py` | LLM 流式调用 |
| `multimodal.py` | 多模态消息构造 |
| `asset_resolve.py` | `[[asset:id]]` 资源替换 |
| `fallback_search.py` | 反向兜底搜索 |
| `splitter_bridge.py` | 流式分句桥接 |

> 这是回答层的**实际主链路**（`service.py:378` 调用），非遗留代码。

### 工具结果 → answer 上下文
`service.py` 执行工具后把结果累积进上下文，规则：
1. 知识库检索（payload 含 `chunks`）：`_format_knowledge_for_context()` 输出命中片段/文件名/正文预览，
   并说明"顶层 resources=[] 不代表无内容"。
2. 其他工具：小结果走白名单；大结果落盘 + `read_tool_result` 补读指引。
3. 外部搜索：`summarize_web_results()` 生成摘要。

---

## 审批流完整链路

```
Engine 判定危险操作 → ExecutionGateway 策略评估 → ApprovalRequiredEvent
  → AgentTaskService 生成 PendingTool → SSE step(type="approval") 发前端
  → 用户点击允许/拒绝 → POST /api/agent/tasks/{id}/approve
  → AgentTaskService 恢复 → Engine 从 snapshot 续跑
```

`allow-always` 当前等价于 `allow`（一次通过）。

---

## 工作区路径安全

写操作（write/edit/create/delete/...）在 plan 模式下检查路径是否在 workspace 根下，
越界则触发审批。`DefaultPolicyEvaluator`（`core/tools/execution/policy.py`）统一处理危险等级策略。

---

## 429 限流处理（2026-12-09）

硅基流动 429 不返回 `Retry-After` 头；Qwen3-8B 免费层是固定 TPM 配额：
- `Decider._is_tpm_limit()` 识别 "TPM limit reached" → 等完整计费窗口
  （`LLM_TPM_WINDOW_SECONDS` 默认 65s），RPM 限流仍走指数退避
- 总预算 `LLM_429_MAX_TOTAL_WAIT`（默认 140s）防长时间挂起
- 重试耗尽 → 降级为 `stop_reason=rate_limited` 事件，不打完整 traceback
- 根因是账号级 TPM 配额（非代码 bug），需降频/错峰/升级 Pro 模型

测试：`tests/test_rate_limit_and_logging.py`（13 项）。
