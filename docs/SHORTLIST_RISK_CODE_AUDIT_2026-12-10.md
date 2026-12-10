# shortlist 风险核对：代码事实清单（2026-12-10）

> 依据用户提供的六大类风险框架，逐项核对当前代码。
> 本文只记录**代码事实**，结论见版本 A / 版本 B。

## 架构前提（关键）

项目里存在**两条独立的工具发现链路**，风险框架里混在一起了：

| 链路 | 入口 | 作用 | 是否进 decider 的 tools schema |
|---|---|---|---|
| 链路 1：内置工具召回 | `tools/discovery/semantics/index/strategies/shortlist.py::select_tool_names` | 从 registry 全量工具里语义召回 top-N | ✅ 是（`backend/deps.py:170` → `to_openai_tools(shortlist=names)`） |
| 链路 2：动态 MCP 发现 | `tools/discovery/capability/pipeline` + `index.py` + `trust.py` | 判断"未内置需求能否通过连接外部 MCP 补齐" | ❌ 否（产出 server 候选，走 connect 注册，不直接进 decider schema） |

**重要**：用户风险框架里"MCP 动态工具注册信息造假""同名冲突""信任分级"等，主要落在链路 2；
而"进入 decider 候选池的是哪些工具"落在链路 1。两条链路的兜底机制不同，需分开评估。

## 逐项核对结果（对照用户 5 个必查点 + 六大风险）

### 检查点 1：shortlist 是否带入 trust_level / sandbox_tag / policy_tag 过滤？

**结论：❌ 完全没有。链路 1 是纯语义召回。**

代码证据（`shortlist.py:126-212`）：
- 分组只用 `generality`（specific/generic）
- 打分只用 embedding 点积 `dot`
- 唯一额外信号是 `weight_overrides`（失败降权 0.5、ask 模式非 safe 降权 0.3）
- `trustrank`、来源、沙箱标签一律不读

**但**：`to_openai_tools` 有 `allowed_danger_levels` 硬过滤（`tools/registry.py:372-375`），
ask 模式下非 safe 工具被物理剔除，不只是降权。这是**下游兜底**，不是 shortlist 预过滤。

链路 2 有 `TrustGate`（`capability/trust.py`）：领域一致、描述注入检测、凭据预检、只读校验。
但它是**连接 MCP server 前的准入**，与 decider 候选池无关。

### 检查点 2：是否读取依赖图谱做依赖补齐/校验？

**结论：❌ 不存在依赖图谱。**

- 全库无 `depends_on` 字段（grep 确认）
- `core/execution/` 有工具依赖图 `_TOOL_PREREQUISITES`（如 convert_to_pdf 需 write_docx），
  但这是**编排前置条件**，不在 shortlist 阶段生效
- shortlist 只输出工具名列表，不带依赖信息

### 检查点 3：是否绑定 dynamic_store 的健康状态？

**结论：❌ 不绑定。**

- `mcp_client/manager.py` 有 `statuses`（connected/error/disabled/disconnected），是运行时健康源
- `shortlist.py` 不 import mcp_client，不读健康状态
- 已下线/报错的 MCP 工具若仍在 registry metadata 里，会被正常召回

### 检查点 4：top-N 是否附带置信度、歧义标记传给 decider？

**结论：⚠️ 部分有，但被丢弃。**

- `shortlist(..., with_scores=True)` 能返回 `{meta, score, generic}`（`shortlist.py:202-211`）
- 有歧义度检测（top1/top2 分差 → 动态阈值，`shortlist.py:148-164`），但**只用于调阈值，不输出给下游**
- 实际调用链 `select_tool_names` → `backend/deps.py` 只用返回的 key（工具名），
  **从不传 `with_scores=True`**，score 和歧义信息全部丢失
- decider 拿到的只有工具名列表 + schema，无置信度/歧义提示

### 检查点 5：召回失败是返回空还是强行兜底近似工具？

**结论：⚠️ 返回 None → 上层回退全量（强行兜底）。**

- `shortlist.py:190-195`：无候选 → `return None`
- `select_tool_names:305-306`：`if not picked: return None`
- `deps.py`：`names=None` → `to_openai_tools(shortlist=None)` → **返回全量工具**
- 这是"宁可全给也不空着"的保守设计，避免任务卡死，但意味着**召回失败时无任何过滤**

## 六大风险映射（基于上述事实）

| 风险类别 | 在链路 1（decider 候选池） | 在链路 2（MCP 发现） | 上游兜底 |
|---|---|---|---|
| 一、意图-能力失配 | ✅ 存在（纯语义相似度，无能力签名校验） | ✅ 存在（registry 描述可信度问题） | decider 可能选错；verifier 只验结果 |
| 二、元数据脏数据 | ⚠️ 部分（缓存 key 含描述哈希，但描述本身不可信） | ✅ 存在（TrustGate 有注入检测但不验能力真实性） | 无能力实测 |
| 三、约束/权限预过滤 | ✅ 缺失（shortlist 不过滤） | ✅ 有 TrustGate 但不进候选池 | `gateway` + `allowed_danger_levels` 兜底 |
| 四、打分缺陷 | ✅ 存在（无成功率反馈、无参数兼容性） | ✅ 存在（RRF 排名无历史反馈） | 失败降权仅有 `weight_overrides` |
| 五、动态 MCP 竞态 | ❌ 不涉及（链路 1 不读 dynamic_store） | ✅ 存在（索引异步更新，无半完成态标记） | 无 |
| 六、对评估结论影响 | 自动补齐链路的候选池本身不可靠 | 外部工具发现有误选风险 | 依赖 decider/verifier 兜底 |

## 已存在的缓解机制（不能忽略）

| 机制 | 位置 | 作用 |
|---|---|---|
| min_score 0.35 + strong 0.55 | shortlist.py | 剔除纯噪声 |
| 语义指纹缓存 key | shortlist.py:52-66 | 工具描述变化后重编码 |
| 歧义自适应阈值 | shortlist.py:148-164 | 模糊 goal 放宽候选面 |
| 失败工具降权 0.5 | select_tool_names:288 | 历史失败不直接剔除但降权 |
| ask 模式非 safe 降权 0.3 | select_tool_names:289-292 | 安全模式偏向只读工具 |
| danger_level 硬过滤 | to_openai_tools:372-375 | 安全模式物理剔除危险工具 |
| SecurityGateway | core/execution/gateway.py | 执行前的统一安全判定 |
| ApprovalStore + GrantStore | 审批链 | 写操作审批 |
| TrustGate | capability/trust.py | MCP 连接前准入 |
| generic 保底席位 | shortlist.py:185-188 | 避免通用工具被漏召回 |

## 核心结论一句话

**shortlist 是"语义相似度初筛"，不是"能力规约匹配 + 安全预过滤"。
它把信任、依赖、健康、置信度四类信号全部丢失，只输出工具名；
安全性完全依赖下游 gateway/danger_level 兜底，而"能力适配性"没有兜底。**
