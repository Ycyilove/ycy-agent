# Agent 工具集与权限体系：对标分析与优化路线

> 目标：把当前 Agent 打造成"能通过自然语言实现丰富功能需求"的通用 Agent
> （对标 WorkBuddy/Claude Code 这类产品）。
> 本文基于代码事实，给出工具集缺口、权限体系缺口与优先级路线。

## 一、现状盘点

| 维度 | 当前状态 |
|---|---|
| 工具总数 | 66 个（含本轮新增 8 个 C 端工具） |
| 工具类别 | file(14) / document(11) / network(8) / database(7) / time(5) / knowledge(5) / data(4) / system(5) / desktop(3) / 其它 |
| 权限维度 | danger_level(3档) / trust_level(4级) / workspace / SSRF / approval |
| 决策架构 | ToolPolicy 单一事实来源（2026-12-07 统一） |
| 沙箱 | E2B 云端 / 本地 Docker（本轮实现）/ 无沙箱降级 |
| 参数级权限 | ❌ 无 |
| 工具间编排 | ❌ 无原生 workflow（靠 LLM 多步循环） |

## 二、工具集缺口分析（对标通用 Agent）

### 缺口 1：终端与命令执行能力（高优先级）

**现状**：`run_python_code` 依赖沙箱（E2B/Docker），无通用 shell 命令工具。
**对标**：WorkBuddy/Claude Code 都能执行 shell 命令（grep/curl/git/npm...）。
**建议**：
- 新增 `run_command(cmd, cwd, timeout)`，走 Docker 沙箱（非 shell=True 直接执行）
- 命令白名单 + 危险命令拦截（rm -rf /、格式化、sudo 等）
- 与 `run_python_code` 共用沙箱后端与审批流

### 缺口 2：GUI 自动化能力（中优先级）

**现状**：能启动应用、管进程，但不能操作界面（点击、输入、截图）。
**对标**：WorkBuddy 的 computer-use 能操作桌面。
**建议**：
- `computer_use` 工具族：screenshot / click / type / scroll / hotkey
- 依赖 pyautogui + 截图回传（多模态）
- 必须配合沙箱/审批（GUI 操作不可撤销）

### 缺口 3：文件同步与外部存储（中优先级）

**现状**：只有本地文件操作。
**建议**：`sync_to_cloud` / `upload_file` / `download_file`（对接对象存储），
让 Agent 能产出可分享的交付物链接。

### 缺口 4：多模态生成（中优先级）

**现状**：能读图/读 PDF，但不能生成图片/视频/音频。
**建议**：`generate_image` / `generate_video` 工具，对接多模态模型。

### 缺口 5：结构化任务编排（低优先级）

**现状**：复杂任务靠 LLM 每轮 decide 循环，token 消耗大、易漂移。
**建议**：`create_workflow` / `run_workflow`，把确定性多步流程固化为工具。

### 缺口 6：记忆的跨会话化（中优先级）

**现状**：mem0 全部是 session_id 维度，跨会话偏好无法沉淀。
**建议**：引入 user_id 维度，新增 `remember_preference` / `recall_preferences` 工具。

## 三、权限体系缺口分析

### 缺口 A：参数级权限（高优先级）

**现状**：danger_level 是工具级的——`write_file` 整体是 medium，
无法区分"写到工作区内（安全）"与"写到系统目录（危险）"。
**对标**：WorkBuddy 按路径、命令、域名分级授权。
**建议**：
- `ToolPolicy` 扩展为 `evaluate(tool, params, ctx) -> Decision`，支持规则：
  - 路径规则：workspace 内放行、系统目录拒绝
  - 命令规则：只读命令放行、破坏性命令审批
  - 域名规则：白名单域名放行、未知域名审批
- 规则声明式化（`policy_rules.yaml`），避免硬编码

### 缺口 B：权限的时效与作用域（中优先级）

**现状**：`approved_approval_ids` 是会话级集合，一次批准永久有效（会话内）。
**建议**：
- `allow-always` 持久化到用户偏好（带 scope: tool+param 模式）
- 支持 `allow-once` / `allow-session` / `allow-always` 三级
- 审批 id 带 TTL 与参数 hash（已有 verify，需补 UI 三层选择）

### 缺口 C：能力降级链的显式化（中优先级）

**现状**：后端降级（E2B→Docker→none）在 infra 层，工具层只知道 available/not。
**建议**：`get_backend_status()` 暴露给 LLM（作为工具），
让模型知道"当前沙箱不可用，请改用专用工具"，而非反复尝试。

### 缺口 D：权限的可观测与审计（低优先级）

**现状**：gateway 拦截有日志，但无统一审计 API。
**建议**：`GET /api/security/audit` 查询拦截记录、审批历史、权限变更。

## 四、优化路线图（按优先级）

| 阶段 | 工具集 | 权限体系 |
|---|---|---|
| P0（本轮已做） | C 端系统/桌面工具、Docker 沙箱 | ToolPolicy 统一决策、审批 verify 防篡改 |
| P1 | run_command（走沙箱）、后端状态工具 | 参数级权限规则、命令白名单 |
| P2 | GUI 自动化、多模态生成、云存储 | 权限时效三级、审计 API |
| P3 | 结构化 workflow、跨会话记忆 | 声明式 policy 配置 |

## 五、结论

当前 Agent 已从"文件/数据处理工具集合"演进为"具备基础系统控制能力的 Agent"，
但要达到 WorkBuddy 级"自然语言实现丰富需求"，关键差距在：
1. **执行面**：缺 shell 命令与 GUI 操作（手和脚）
2. **权限面**：工具级粗粒度 → 需要参数级细粒度（安全边界）
3. **交付面**：缺云存储/多模态生成（产出可分享成果）

这三面补齐后，Agent 才能从"能回答问题"升级为"能完成任务"。
