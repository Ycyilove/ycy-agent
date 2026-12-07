# 根因分析：系统性能查询导致工具召回死循环（2026-12-07 17:29）

> 现象：用户问"看看当前电脑的系统占用性能指标（GPU、CPU等）"，
> `get_system_info` 已成功返回 CPU/内存/磁盘，但 Agent 判定"不达标"，
> 转而调用 `search_and_connect_mcp` + `tavily_search` 联网找 GPU 信息，失败 5 次后用户停止。

## 一、根因链（三层缺陷叠加）

```text
用户："看看系统性能指标（GPU、CPU等）"
  │
  ├─ ① audit.py: "看看/查看" 命中 read 分类规则
  │      → 证据标准 = "read 类工具成功 + 目标文件在 read_paths 里"
  │      → get_system_info 成功但不写 read_paths（它不是读文件工具）
  │      → 判定"不达标"，生成 hint "读取/检索缺失内容"
  │
  ├─ ② get_system_info 未采集 GPU
  │      → 模型看到"缺 GPU 信息"的 gap，prompt 又把"信息来源"列为
  │         知识库 / 本地文件 / 外部搜索 三类，没有"本地系统状态"
  │      → 误选 search_and_connect_mcp → tavily_search 联网找本机 GPU（荒谬）
  │
  └─ ③ tavily_search 参数约束错误（country + fast 互斥，见另一份根因文档）
         → 失败后 _consecutive_failures 以 (tool, params) 为 key
         → 换参数即新 key，计数永不累加，失败预算失效
         → 同一工具失败 5 次仍循环
```

## 二、关键证据（代码位置）

| 缺陷 | 代码位置 | 说明 |
|---|---|---|
| "看看"命中 read 规则 | `audit.py:52-57` `_KIND_RULES` | 正则含 `看看/查看` |
| read 证据只认 read_paths | `audit.py:265-277` | 无其它证据来源 |
| 误导性 hint 文案 | `audit.py:136` | "read 类工具成功 + 目标文件在 read_paths 里" |
| 评估后强制继续 | `run.py:1065` `assess_msg` | "**必须继续尝试，不要 done=true**" |
| prompt 无本地系统状态类 | `prompt.py:95-98` | 只列知识库/文件/外部搜索 |
| 失败计数 key 含参数 | `state.py:64` + `run.py:1131` | 参数一变计数归零 |
| `_intercept_call` 无失败预算 | `run.py:271` 注释 | "失败切换交给 prompt 约束"（即无约束） |

## 三、修复（四层）

### 3.1 能力层：补 GPU 采集
`get_system_info` 新增 `gpu` 字段，多路径降级：
1. `nvidia-smi`（NVIDIA：名称/显存/利用率/温度）
2. Windows PowerShell CIM `Win32_VideoController`（AMD/Intel 通用）
3. Linux `/sys/class/drm`
4. macOS `system_profiler`

实测本机：`AMD Radeon 780M Graphics, 2048MB`（windows-cim 路径）。

### 3.2 评估层：承认本地信息查询工具
`audit.py` 新增 `_INFO_QUERY_TOOLS` 精确集合（get_system_info/list_processes/...），
`read` 分支在 `read_paths` 为空时，接受这些工具的成功作为合法证据。
同时修正 evidence_hint 文案，不再误导用户"需要 read_paths"。

### 3.3 引导层：prompt 明确本地状态边界
`prompt.py` 新增"本机系统状态/性能指标"优先级，并加红线：
> 禁止用联网搜索查询本机硬件信息——外部搜索无法知道用户电脑的 GPU/CPU 状态。
> 若本地工具已成功执行，信息即视为已获取，直接 done: true。

### 3.4 机制层：失败预算（按工具名）
`run.py` 新增 `_tool_failure_counts`（按工具名，忽略参数变化）：
- `_intercept_call` 在失败 3 次后拦截该工具，强制换工具/结束
- 成功时清零计数
- 修复了原 `_consecutive_failures[(tool, params)]` 换参数即失效的缺陷

## 四、验证

| 项 | 结果 |
|---|---|
| GPU 采集（本机 AMD 780M） | ✅ windows-cim 路径成功 |
| 审计：`get_system_info` 成功即满足"查看系统性能" | ✅ satisfied=True |
| 审计：真正读文件任务仍需 read_paths | ✅ 未被放宽 |
| `_is_info_query_tool("kill_process")` | ✅ False（未误伤写工具） |
| 失败预算：3 次后拦截、成功后清零 | ✅ |
| prompt 含本地状态规则 | ✅ |
| 语法编译 + 导入冒烟 | ✅ |

未执行完整测试套件（按用户偏好）。

## 五、设计教训

1. **分类规则要区分"读文件"与"查询信息"**：把"看看/查看"一律归为 read 并绑定
   read_paths 证据，是过度泛化。信息查询工具的证据应来自工具成功本身。
2. **prompt 的"信息来源清单"必须覆盖本地状态类**，否则模型会滑向外部搜索。
3. **失败预算必须按工具名计数**：按 (tool, params) 去重看似合理，实则让
   换参数的重试永远不受限——这正是本次死循环的直接原因。
4. **一个用户请求失败往往是多层缺陷叠加**：能力缺失 + 评估误判 + 机制失效，
   只修一层（如只加 GPU 工具）无法根治。
