# shortlist 六项补强实施记录（2026-12-10）

> 按 P0-1 → P0-2 → P1-1 → P1-2 → P2-1 → P2-2 顺序落地。
> 对应 `docs/SHORTLIST_RISK_VERDICT_A_SECURITY.md` / `..._B_ENGINEERING.md` 的审计建议。

## 总览

| 项 | 核心机制 | 新增/改动文件 |
|---|---|---|
| P0-1 置信度透传 | with_scores → signals → description 注入 | shortlist / registry / deps |
| P0-2 源头安全过滤 | danger_level_allowed 单一规则 | registry / shortlist / deps |
| P1-1 健康绑定 | health_checker 回调 | shortlist / deps |
| P1-2 成功率熔断 | 滑动窗口 + 熔断 TTL | success_tracker(新) / engine / shortlist |
| P2-1 能力签名 | domain/protocol 冲突剔除 | signature(新) / registry / shortlist |
| P2-2 依赖+就绪 | depends_on 传递闭包 + ready 原子标志 | registry / shortlist / mcp_registry / manager |

## P0-1 置信度透传

**问题**：`with_scores=True` 有信号能力，但调用链从不启用，decider 只拿到工具名。

**实现**：
1. `select_tool_names(..., return_signals=True)` → 返回 `(names, signals)`
   - signals = `{name: {score, generic, ambiguous, always_keep, dependency_of}}`
2. 歧义判定在 `ShortlistStrategy.shortlist` 内基于**全局 top1/top2 分差**（gap<0.05 且 top1<0.55），
   避免落选工具导致信号丢失
3. `to_openai_tools(..., score_hints=signals)` 把信号追加到 function description：
   ```
   [召回信号] 召回相关度=0.45；注意：候选意图接近，请仔细甄别
   ```
   选 description 注入而非新增 system message，避免破坏现有 prompt 治理/token 预算

**兼容**：`return_signals` 默认 False，老调用方拿 `List[str]` 零改动。

## P0-2 源头安全过滤

**问题**：危险工具先进候选池，靠下游 `to_openai_tools` 剔除。

**实现**：
- `tools/registry.py::danger_level_allowed(meta, allowed)` —— 单一规则来源
- `select_tool_names(..., allowed_danger_levels=allowed)` 在召回前先过滤 meta
- `to_openai_tools` 内部同样调用该函数（不再重复硬编码）
- 删除原"ask 模式降权 0.3"逻辑（源头已剔除，降权冗余且易规则漂移）

**验证**：ask 模式候选中无 medium/high 工具；agent 模式保留。

## P1-1 健康绑定

**问题**：`mcp_client.manager.statuses` 有 connected/error/disconnected，shortlist 不读。

**实现**：
- `select_tool_names(..., health_checker=callback)`，`health_checker(name, meta) -> bool`
- 内置工具（origin=builtin）默认放行
- `deps.py::_tool_healthy` 解析 `mcp__<server>__<tool>` 的 server 名，
  查 proxy.status() 的 status ∈ {connected, configured} 才放行

**验证**：error 状态的 server 工具被剔除，内置与 connected 工具保留。

## P1-2 成功率熔断

**问题**：失败工具只降权 0.5，无熔断，不稳定 MCP 与稳定工具均等召回。

**实现**（`tools/security/success_tracker.py` 新增）：
- 滑动窗口（50 次）记录每次调用 1/0
- 阈值：
  - 样本 < 5 → 不干预（冷启动保护）
  - 成功率 < 50% → 权重 ×0.2
  - 成功率 < 20% → 熔断 600s（不进候选），TTL 到期自动恢复
- 内存 + JSON 落盘（`data/tool_success_stats.json`），跨重启保留
- 记录点：`core/task/engine.py::_update_ledger`（统一入口，异常安全）
- 应用点：`select_tool_names` 里 w=0 剔除 meta，w<1 乘权重

**验证**：冷启动不干预、38% 降权、16.7% 熔断、持久化重载、TTL 恢复、shortlist 集成。

## P2-1 能力签名

**问题**：语义相似≠能力兼容（sqlite 日志 vs mysql/csv）。

**实现**：
- `ToolMetadata.capability_signature = {domain, protocol, input_formats}`
- `tools/discovery/semantics/index/strategies/signature.py`：
  - `infer_from_goal(goal)` —— 从关键词推断需求签名（多协议命中则不约束）
  - `check_compatibility(tool_sig, req_sig)` —— 领域/协议冲突剔除，格式不匹配降权 0.3
- `select_tool_names` 召回前按签名过滤 meta

**保守性**：无签名的工具一律放行（兼容未标注工具），避免误伤。

**验证**：sqlite 需求下 mysql 工具被剔除；未声明签名工具放行；装饰器签名正确写入 metadata。

## P2-2 依赖图谱 + 就绪标志

**问题**：无 depends_on，decider 拿到碎片工具缺前置；动态 MCP 半完成态被召回。

**实现**：
- `ToolMetadata.depends_on: tuple`、`ready: bool`
- shortlist 选中工具后，用**队列做传递闭包**补齐依赖（A→B→C 全带出），
  并在 signals 里标 `dependency_of`
- `ready=False` 的工具在召回前剔除
- `mcp_registry.register_dynamic_tool(..., ready=)` 透传
- `make_register(...).mark_ready` —— 给注入的 Callable 附加就绪入口（duck-type，不改签名）
- `mcp_client/manager.py`：注册时 `ready=False`，连接事务全部完成（工具+资源+模板发现完）后 mark_ready

**验证**：传递依赖补齐（main_a→dep_b→dep_c）、ready=False 剔除、mark_ready 后放行。

## 全局验证

- 语法编译：8 个核心文件全部通过（服务 Python 3.14）
- 导入冒烟：8 个模块全部 OK
- 六项逐项 mock 验证：全部通过
- 未执行完整测试套件（按用户偏好）

## 残余风险（诚实披露）

1. **签名标注覆盖率**：已为 7 个 mysql 工具标注
   `{domain: database, protocol: mysql}`（覆盖最典型的"读 sqlite vs mysql"混淆场景），
   其余存量工具为空 → 签名校验对它们不生效（保守放行）。需按业务逐步补标。
2. **健康状态时效性**：依赖 `manager.status` 更新；server 异常但未改状态时仍可能召回。
3. **熔断冷启动**：样本 <5 不干预，短期内不稳定工具仍可能被选中（设计取舍）。
4. **置信度注入 prompt**：占用少量 token，且 LLM 未必严格按相关度决策——
   这是"提供信号"而非"强制约束"。
