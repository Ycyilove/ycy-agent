# 架构一致性治理：统一安全策略层

> 起因：修复 `write_file` 审批 bug 时发现——同一个决策（写操作是否需要审批）
> 在两个组件里独立判定、标准不同，导致"gateway 放行但 agent 硬要 approval_id"。
> 本文审计了全系统的同类不一致，并给出统一设计。

## 一、反模式定义

**症状**：同一个"操作性质"决策，被多个消费者各自重新推导：
- 各自维护关键词表 / 常量 / 映射
- 判定结果不一致时，用户看到"不该发生的失败"
- 修一处会破坏另一处（打补丁式修复）

**根因**：缺少单一事实来源（Single Source of Truth）。

## 二、审计发现的不一致清单

| # | 决策 | 分散位置 | 不一致表现 | 真实影响 | 严重度 |
|---|------|---------|-----------|---------|--------|
| 1 | 是否写操作 | `gateway._WRITE_HINTS`（20 词） vs `mem0._WRITE_TOOL_HINTS`（19 词） | `save_file`/`patch_file` 仅 mem0 认写；`exec_command`/`upload_file` 仅 gateway 认写 | 工具在网关放行、但记忆层记为"文件已修改"，事实错误 | 高 |
| 2 | 是否需要审批 | `gateway.check` / `service.needs_confirmation` / `agent` 硬校验 approval_id | gateway 在"工作区已信任"时放行，agent 仍要求 id | **write_file 既弹不出框又执行不了**（本次 bug） | 高 |
| 3 | 审批合法性 | gateway 只查 `approved_approval_ids` 集合；agent 用 `ApprovalStore.verify` | 集合检查无参数绑定，verify 有；两处都要做但语义不同 | 移除 agent 校验会丢失参数篡改防护 | 高 |
| 4 | 路径规范化 | `service._normalise_workspace` 用 `abspath`；gateway 用 `realpath` | 符号链接路径在两处解析不同 | workspace 内的符号链接被误判越界 | 中 |
| 5 | 危险等级→确认需求 | `agent.prepare_tool_call` 用 `danger in [medium,high]`；`service` 显示时又分档 | 映射规则散落，新增等级易漏改 | 潜在确认弹框缺失 | 中 |
| 6 | 执行类操作 | `exec_command`/`run_tests` 被 gateway 算作"写" | 执行与写文件混为一类 | 记忆层把命令执行记为文件修改 | 中 |
| 7 | `is_safe_path` | `file.py` 定义；`documents.py` ImportError 时 fallback 返回 `True` | 导入失败静默 fail-open | 路径保护失效 | 中 |

> 已存在的良好实践：`core/task/modes.py` 用单一常量定义模式——本次统一设计沿用此思路。

## 三、统一设计：ToolPolicy 单一事实来源

新增 `tools/security/policy.py`，提供：

```python
class OperationKind(Enum):
    READ / WRITE / EXECUTE / NETWORK / UNKNOWN

@dataclass(frozen=True)
class OperationProfile:
    tool_name, kind, danger_level, trust_level,
    needs_confirmation, is_write, reason

class ToolPolicy:
    classify(tool_name, meta, params) -> OperationProfile   # 统一分类入口
    classify_operation(...) -> OperationKind                 # 写/执行/读判定
    danger_to_confirmation(danger) -> bool                   # 唯一的等级→确认映射
    normalize_path(path) -> str                              # 唯一的 realpath 规范化
    is_path_within(path, root) -> bool                       # 唯一的包含判定
```

**判定优先级**（写死在策略层，所有消费者共享）：
1. 元数据 `danger_level` 显式声明优先于关键词猜测
2. 显式输出参数 → 写（排除只读工具的 `file_path`）
3. 关键词：执行类（exec/run）单独归类，不与写混淆
4. MCP 工具无只读声明 → 保守视为写

## 四、职责重新划分（消除双重标准）

```text
统一前（决策分散）:
  run.py      → gateway.check → needs_approval → 弹框
  service.py  → needs_confirmation → 弹框（另一套）
  agent.py    → is_write_operation → 硬要 approval_id（第三套）
  mem0        → _is_write_tool（第四套关键词）

统一后（单一决策）:
  tools/security/policy.py  ← 唯一的操作性质判定
       ↓
  gateway.check()           ← 唯一的审批裁决（含 verify 参数绑定）
       ↓
  run.py 消费 needs_approval → 弹框
  agent 只执行，不重复判定
  mem0 消费 classify().is_write
  service 消费 normalize_path()
```

## 五、已落地改动

| 文件 | 改动 |
|---|---|
| `tools/security/policy.py`（新增） | 统一策略层：OperationKind / OperationProfile / ToolPolicy |
| `tools/security/gateway.py` | `is_write_operation` 委托策略层；新增 `_approval_ok()` 合并 3 处审批检查并恢复 verify；路径判定走策略层 |
| `tools/agent.py` | `classify()` 统一操作画像；移除独立的审批二次判定与 verify；`prepare_tool_call` 用策略层映射 |
| `core/memory/mem0_layer.py` | `_is_write_tool` 委托策略层，消除第二套关键词表 |
| `core/task/service.py` | `_normalise_workspace` 改用统一 `realpath` |
| `tools/security/__init__.py` | 导出新策略 API |

## 六、验证

| 项 | 结果 |
|---|---|
| 写操作判定一致性（save_file / exec_command / patch_file 等） | ✅ 统一 |
| 审批端到端：未批准→弹框 / 批准后→放行 / 参数篡改→拒绝 | ✅ 全部通过 |
| 对抗性测试 `test_adversarial_goals.py` | ✅ 9 passed |
| 完整测试套件 | ✅ 132 passed, 1 xfailed |

## 七、遗留事项

| 项 | 说明 |
|---|---|
| `documents.py` 的 `is_safe_path` fail-open fallback | 建议改为 `raise ImportError` 而非返回 True，需评估是否影响可选依赖场景 |
| `connect.py` 的 `allowed = ctx.allowed_danger_levels or {safe,medium,high}` | 硬编码默认值，建议改为策略层常量 `VALID_DANGER_LEVELS` |
| 并发会话的补丁式改动 | 工作区里有另一会话加入的 `service.py:2198` 强塞 approval_id 补丁，本次统一后已冗余，建议后续清理 |
