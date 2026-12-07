# 根因分析：天气查询任务失败循环（2026-12-07 16:10–16:15）

> 分析对象：用户贴出的 uvicorn 运行日志（"今天广州的天气怎么样"任务）
> 结论先行：这是**三层缺陷叠加**——(1) MCP 工具参数约束未被模型感知，
> (2) 失败信号在回传给 LLM 时被削弱为空信息，(3) 无重试预算与换策略机制导致死循环。
> mem0 超时是**独立的时序问题**，与天气循环无因果关系。

---

## 一、故障现象时间线

| 时间 | 事件 | 性质 |
|---|---|---|
| 16:11:22 | `[mem0] wait_until_ready 超时 (30s)` → `mem0 ready=False` | 独立问题 A |
| 16:11:27 | `[mem0] init done in 2.6s` → mem0 才真正就绪 | 时序倒挂证据 |
| 16:11:44 | `tavily_search` 失败：`Country parameter is not supported for fast or ultra-fast search_depth` | 主故障第 1 次 |
| 16:12:33 | `tavily_research` 被填入幻觉参数 `file_path`，被 drop | 次生问题 B |
| 16:13:03 | `tavily_research` 失败：`error='', result=None`（30s 空转） | 主故障第 2 次 |
| 16:13:51 | `tavily_search` **再次**填入 `country=China + search_depth=fast`，同样失败 | 主故障第 3 次（重复） |
| 16:14:57 | `tavily_research` 再次 `error='', result=None` | 主故障第 4 次 |
| 16:15:13 | `_decide cancelled` → 任务被用户取消（stream ended） | 结果：任务失败 |

LLM 的 thought 从"改用 research"→"换回 search 避免 country"→"再试 research"，始终在同一组工具里打转，约 4 分钟无有效结果。

---

## 二、根因分解

### 根因 1（主因）：工具参数约束没有进入模型可见的 schema

**证据**
- 日志 16:11:43：`fill_params` 生成 `{"query":..., "search_depth":"fast", "country":"China"}`。
- Tavily API 规则：`country` 与 `fast/ultra-fast` 的 `search_depth` 互斥，这是工具**语义约束**。
- 代码核对：MCP 工具的 `parameters` 来自 `inputSchema.properties`（`mcp_client/manager.py`），
  只描述每个字段的类型与枚举，**不描述字段间约束**。
- `fill_params` 的 prompt（`tools/orchestration/fill_params.py`）按字段独立填充，无交叉校验。

**结论**：模型从 schema 里看不到"fast 时不能传 country"，只能靠失败后从错误原文反推；
这是"事后学习"而非"事前约束"，天然容易重复犯错。

### 根因 2（关键放大器）：失败信号回传时被削弱为"空"

这是最值得关注的一环，链条如下：

```text
工具失败 (error 有信息)
  → agent.execute_tool_async 返回 ToolCallResult(error=原文)
  → run.py:886  agent.format_tool_result(result)        ← 未传 retry_count
  → format.py:218 classify_failure(error_message)
       ├─ Tavily 错误 → UNCLASSIFIED  → 空 hint
       ├─ result=None → UNCLASSIFIED  → 空 hint
       └─ error=''    → UNCLASSIFIED  → 空 hint
  → format.py 输出核心仍是原文，但经过 _strip_format_noise 清洗
  → state.add_history(...) 写入历史
  → decision.py 从 history 读取，喂给 LLM
```

**代码证据**
1. `classify_failure()` 对日志中的三条错误全部返回 `UNCLASSIFIED`（已本地验证）：
   - `Country parameter is not supported...` → 未命中任何关键词
   - `工具执行失败但未返回错误详情（result=None）` → 未命中
   - `error=''` → 未命中
2. `get_failure_recovery_hint()` 对 `UNCLASSIFIED` 返回空字符串 → **没有"去掉 country"这类可操作建议**。
3. `tools/orchestration/run.py:886` 调用 `format_tool_result(result)` 时**没有传 `retry_count`**，
   尽管 `format.py:24` 已支持该参数 → 上一轮新增的"连续失败提醒"在真实链路里永远不会触发。
4. `tools/orchestration/core.py:118` 默认历史限制 1000 字符 + `decision.py:468-472` 早期历史裁剪
   → 第 1 次的 country 错误在第 4 次决策时可能已被裁掉，模型"忘记"了最初的教训。

**结论**：错误信息虽然写进了历史，但缺乏**结构化分类 + 可操作建议 + 失败计数**，
LLM 只能读到零散原文，导致反复试错。

### 根因 3（机制缺失）：无重试预算、无换策略硬约束

**证据**
- `run.py:578 for step_index in range(start_step, self._max_steps + 1)` 只有总步数上限，
  没有"单工具连续失败上限"。
- 上一轮加的 `retry_count` 参数在编排层未接入（见根因 2.3）。
- LLM 每轮都重新 `decide` → 重新 `fill_params`，是**无记忆的独立重试**，
  没有"该工具已失败 2 次，本轮禁止再选"的硬约束。

**结论**：模型在 `tavily_search ↔ tavily_research` 之间震荡 4 轮直到用户手动取消。

### 根因 4（工具侧）：tavily_research 返回空错误，进一步剥夺诊断信息

- 16:13:03 / 16:14:57 两次 `success=False, error='', result=None`。
- MCP 动态路由（`tools/agent.py:349-355`）对 `result=None` 会补一句通用错误，
  但补的是"工具执行失败但未返回错误详情"，**仍不含任何领域诊断信息**。
- 推测该工具在服务端超时/鉴权失败，但错误体未透传 → 模型完全无法判断原因。

---

## 三、独立问题：mem0 就绪时序倒挂

**现象**：16:11:22 报"等待超时 30s，本任务将无 mem0"，但 16:11:27 就 `init done in 2.6s`。

**根因**（`bootstrap/startup.py:36-59`）：
```text
boot_all 里 _warmup_then_mem0() 是串行链：
    RAG embedding warmup  →  init_mem0
```
- RAG warmup 首次要加载 sentence-transformers（日志 16:11:21 "No device provided, using cpu"），
  耗时约 30s+，把 mem0 初始化**整个推迟到它后面**。
- 而 `_init_started_at`（`mem0_layer.py:291`）是在 `init_mem0()` **函数真正开始**时才设置，
  所以后台任务日志显示"已运行 30.0s"时，实际 mem0 初始化还没开始。
- 任务 16:10:52 到达，`wait_until_ready(timeout=30)` 在 16:11:22 超时，
  5 秒后（16:11:27）mem0 才就绪 → **第一个请求稳定踩空**。

**影响**：首个任务无长期记忆（不影响正确性，但降低回答质量）。与天气任务失败循环无因果。

---

## 四、次生问题

| 问题 | 证据 | 根因 |
|---|---|---|
| 幻觉参数 file_path | 16:12:33 / 16:13:49 两次被 drop | 模型把"输出到文件"的通用习惯带到 MCP 工具；`fill_params` 只做白名单 drop，不回灌"该参数不存在"的负反馈 |
| docgen 首次连接被取消 | 16:10:13 `_connect_once cancelled` | 启动期并发连接，超时窗口过短；第 2 次重试成功，影响有限 |
| 双重 reload | 16:10:37 两次 `POST /api/mcp/reload` | 前端两个 Provider 各触发一次（README #20 已记录） |

---

## 五、根因优先级与建议修复方向

| 优先级 | 根因 | 建议方向 |
|---|---|---|
| P0 | 失败 hint 分类缺口 + retry_count 未接入 | ① 扩充 `classify_failure` 覆盖"参数约束冲突/空错误"；② 编排层调用 `format_tool_result` 时传入连续失败计数；③ 失败超 2 次时 hint 强制提示"换工具/去掉冲突参数" |
| P0 | 无重试预算 | 在 state 维护 per-tool 失败计数，达阈值后从候选工具中剔除或强制换策略 |
| P1 | schema 缺参数间约束 | 对已知 MCP 工具（tavily）在 `fill_params` prompt 注入"字段互斥规则"；或在工具描述里声明 |
| P1 | mem0 时序倒挂 | mem0 与 RAG warmup 改为并行启动；`_init_started_at` 提前到 boot_all 起点，让超时日志反映真实等待 |
| P2 | 空错误无诊断 | MCP 路由层对 `result=None` 返回工具名 + 超时/鉴权候选原因 |
| P2 | 历史裁剪丢失早期失败 | 失败信息单独保留"失败摘要区"，不随普通历史裁剪 |

---

## 六、与上一轮架构改进的关系

上一轮（16:03 完成）的改动中：
- ✅ `shortlist` 的 `semantic_key` 已生效（日志 16:11:24 可见 `semantic_key=d566c12b`）。
- ❌ `failure.py` 的新分类**未覆盖本次错误类型**，且 `retry_count` 参数**未接入编排层**，
  所以本次故障中失败 hint 体系等于没起作用——这正是本次要补齐的闭环。
