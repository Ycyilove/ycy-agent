# 版本 B：工程优化评估结论（架构改进版）

> 基于 `docs/SHORTLIST_RISK_CODE_AUDIT_2026-12-10.md` 的代码事实。
> 立场：承认风险，但按"投入产出比 + 现有兜底"排序，给出可落地的补强路径。

## 总体判定

**架构评价：分层合理，但信号链路断裂。**

项目的双层结构（shortlist 语义初筛 → decider 决策 → gateway 安全兜底 → verifier 结果校验）
方向正确。问题不在"缺一整套机制"，而在于**已有信号没有串起来**：

- `TrustGate` 有信任判定 → 但与 decider 候选池隔离
- `manager.statuses` 有健康状态 → 但 shortlist 不读
- `with_scores` 有置信度 → 但调用方从不启用
- `失败预算` 在执行层 → 但 shortlist 不知情
- `danger_level` 有硬过滤 → 但在下游 `to_openai_tools`，不在候选池源头

**结论：不需要推倒重来，需要接通 5 条断链。**

## 分层补强方案（按优先级）

### P0：接通"候选信号 → decider"链路（低成本高收益）

**问题**：decider 只知道工具名，不知道置信度、歧义、来源。

**方案**：
1. `backend/deps.py` 调用 `select_tool_names` 时启用 `with_scores=True`
2. 把 score/歧义/generic 标记格式化进 prompt 的工具目录段落：
   ```
   - read_pdf（相关度 0.82）
   - run_command（通用兜底，相关度 —）
   ```
3. 歧义标记复用现有 `gap` 计算，gap<0.05 时提示"以下工具相关度接近，请仔细甄别"

**收益**：直接缓解风险四（次优错误）和意图歧义分支选错。
**成本**：改 2 个文件，不改架构。

### P0：shortlist 源头做安全预过滤（消除"候选池混越权"）

**问题**：高危工具先进候选池，靠下游剔除。

**方案**：在 `select_tool_names` 里复用 `to_openai_tools` 的过滤规则：
```python
if ctx.mode == "ask" and meta.danger_level != "safe":
    continue  # 源头剔除，而非降权
```
**收益**：候选池干净，上层兜底失效时也不会越权。
**成本**：极小，且规则单一来源（抽成共享函数避免两处漂移）。

### P1：绑定健康状态（消除"死工具召回"）

**问题**：`manager.statuses` 与 shortlist 隔离。

**方案**：
1. 给 `ShortlistStrategy` 加 `health_checker` 回调（可选注入）
2. `select_tool_names` 传入 `lambda name: manager.is_tool_healthy(name)`
3. error/disconnected 的工具在打分前剔除

**收益**：动态 MCP 下线后不再被选中。
**成本**：新增一个可选回调，不破坏现有测试。

### P1：成功率反馈闭环（消除"不稳定工具均等概率"）

**问题**：失败工具只降权 0.5，无熔断。

**方案**：
1. 复用现有 `GrantStore`/失败预算的失败计数，做滑动窗口成功率
2. 成功率 < 50% 且调用次数 ≥ 5 → 权重 ×0.2；< 20% → 临时熔断（不进候选）
3. 熔断有 TTL（如 10 分钟），到期自动恢复试探

**收益**：稳定内置工具优先，不稳定 MCP 工具自然淘汰。
**成本**：需新增轻量统计存储（可落在内存 + 定期落盘）。

### P2：能力签名校验（治本，但成本高）

**问题**：语义相似 ≠ 能力兼容（sqlite 日志 vs mysql/csv）。

**方案**：
1. 工具元数据新增 `capability_signature`：
   ```python
   {domain: "storage", protocol: "sqlite", input_formats: ["local_file"], output: "rows"}
   ```
2. shortlist 在语义召回后做签名一致性校验：
   - domain/protocol 冲突 → 直接剔除
   - input_formats 与上下文资源不匹配 → 降权
3. 参数 schema 兼容性纳入打分（用户有经纬度时，支持经纬度的工具加分）

**收益**：从根上解决"同词不同义"。
**成本**：需为 70+ 工具补签名，MCP 动态工具需上报规范。建议先覆盖高频工具。

### P2：依赖图谱与竞态治理（动态 MCP 专项）

**问题**：无 `depends_on`；索引异步更新无就绪标志。

**方案**：
1. `ToolMetadata` 加 `depends_on: tuple`
2. shortlist 选中工具 A 时，自动带入其依赖 B（避免 decider 拿到碎片）
3. 动态注册加原子性：schema 校验通过 + 索引更新完成 → 才标记 `ready=True`
4. shortlist 只召回 `ready=True` 的工具

## 与版本 A 的差异

| 维度 | 版本 A（安全审计） | 版本 B（工程优化） |
|---|---|---|
| 立场 | 强调风险与兜底缺口 | 强调已有机制可复用 |
| 结论 | "不能承诺结果正确" | "接通 5 条断链即可闭环" |
| 优先级 | P0 安全预过滤 + 置信度透传 | 同左，但增加成功率/健康/能力签名 |
| 对自动补齐 | 有限条件下可补齐 | 补强后可靠补齐 |

## 建议执行顺序

```
P0-1 置信度透传（1天）→ P0-2 源头安全过滤（0.5天）
  → P1-1 健康绑定（1天）→ P1-2 成功率熔断（2天）
    → P2-1 能力签名（按需）→ P2-2 依赖图谱（按需）
```

**关键洞察**：前两项 P0 几乎零成本，却能消除"错选无兜底"和"候选池混越权"两个最高风险。
建议先做 P0，再用真实任务跑一轮评估，再决定 P1/P2 是否值得投入。

---

## 实施状态（2026-12-10 全部落地）

六项均已完成，详细实现见 `docs/SHORTLIST_P0P1P2_IMPLEMENTATION.md`。

| 项 | 状态 | 关键文件 |
|---|---|---|
| P0-1 置信度透传 | ✅ | `shortlist.py`（with_scores + signals）、`registry.py`（score_hints 注入 description）、`deps.py` |
| P0-2 源头安全过滤 | ✅ | `registry.py::danger_level_allowed`（单一规则）、`shortlist.py`（源头过滤） |
| P1-1 健康绑定 | ✅ | `shortlist.py`（health_checker 回调）、`deps.py::_tool_healthy` |
| P1-2 成功率熔断 | ✅ | `tools/security/success_tracker.py`（新增）、`engine.py::_update_ledger`（记录）、shortlist（降权/剔除） |
| P2-1 能力签名 | ✅ | `signature.py`（新增）、`ToolMetadata.capability_signature`、shortlist（协议/领域冲突剔除） |
| P2-2 依赖图谱+就绪 | ✅ | `ToolMetadata.depends_on/ready`、`shortlist.py`（传递闭包补齐）、`mcp_registry.py::mark_ready`、`manager.py` |

验证：语法编译 + 导入冒烟 + 六项逐项 mock 验证全部通过。未跑完整测试套件。
