# 前端架构

## 技术栈
- **框架**: React 19 + Vite 8
- **样式**: Tailwind CSS 3 + CSS Design Tokens
- **Markdown**: react-markdown + remark-gfm
- **HTTP**: fetch + EventSource（SSE）

---

## 目录结构

```
src/
├── main.jsx                  # 入口：render(App)
├── app/
│   ├── App.jsx               # Provider 嵌套
│   ├── shell/
│   │   ├── AppShell.jsx      # 三栏布局
│   │   └── TopBar.jsx        # Logo + 模式切换 + 按钮组
│   └── state/
│       ├── AppContext.js     # createContext / useApp hook
│       └── AppStore.jsx      # useReducer 全局状态
├── features/
│   ├── tasks/                # 任务相关（TaskList / TaskTimeline / TaskComposer / TimelineStep / ApprovalCard / DiffPreview）
│   ├── sessions/             # SessionPanel
│   ├── knowledge-base/       # KnowledgeBasePanel
│   ├── skills/               # SkillsPanel
│   ├── workspace/            # WorkspacePanel
│   └── activity/             # ApprovalQueue / FileLogPanel / TrashPanel
├── capabilities/
│   ├── mcp/                  # MCPProvider + MCPContext
│   └── tools/                # ToolsProvider + ToolsContext
├── services/
│   ├── http/client.js        # fetch + SSE 基础设施
│   ├── api.js                # barrel export
│   └── domains/              # agent / rag / sessions / tools / skills / trash
├── shared/
│   ├── capabilityUtils.js    # parseToolName / isToolFromServer
│   └── ui/                   # Icon (SVG path) / StatusDot / icons
└── styles/
    ├── tokens.css            # 深色主题 Design Tokens
    ├── index.css             # 空文件（⚠️）
    └── App.css               # 全局样式
```

---

## Provider 嵌套顺序

```
StrictMode
  └── AppProvider          (全局状态 + stream AbortController 管理)
      └── MCPProvider      (MCP server 状态)
          └── ToolsProvider (工具列表)
              └── AppShell  (三栏布局)
```

顺序**不可变**：ToolsProvider 依赖 MCPProvider 数据，都依赖 AppContext。

---

## 三栏布局

```
TopBar
┌───────────┬────────────────────┬───────────┐
│ 左栏      │ 中栏               │ 右栏      │
│ TaskList  │ TaskTimeline       │ Approval  │
│ Workspace │ TaskComposer       │ FileLog   │
│           │                    │ Trash     │
└───────────┴────────────────────┴───────────┘
         右下角浮动按钮：折叠右栏
         模态框：KnowledgeBase / Session / Tools
```

- 左栏固定宽 `--sidebar-w: 240px`
- 右栏固定宽 `--right-w: 300px`，可折叠（整块不渲染）
- 中栏自适应

---

## 顶栏模式

| 按钮 | value | 说明 |
|---|---|---|
| Ask | `ask` | 纯对话，无工具（知识库除外） |
| Plan | `plan` | 计划后执行，写操作需审批 |
| Auto | `craft` | 直接执行，中高风险仍需审批 |

> ⚠️ UI 显示 `Auto` 但实际传 `craft`，内部与后端一致，文档需注意口径。

---

## 全局状态（AppStore）

### State Shape

```js
{
  sessions: {},               // id → { id, name, taskIds, activeTaskId, workspace }
  tasks: {},                  // id → { id, sessionId, title, steps, mode, status, createdAt }
  activeSessionId: null,
  modelName: '',
  mode: 'ask',
  fileLog: [],                // 最近 200 条
  trash: [],
  approvals: [],
  rightCollapsed: false,
  resolvedApprovalIds: new Set(),
}
```

### Reducer Action 分类

| 分类 | Actions |
|---|---|
| 模式 | `SET_MODE` |
| 会话 | `CREATE_SESSION` / `DELETE_SESSION` / `SET_ACTIVE_SESSION` / `SET_SESSION_NAME` |
| 任务 | `ADD_TASK` / `UPDATE_TASK` / `SET_ACTIVE_TASK` / `HYDRATE_TASKS` |
| 步骤 | `APPEND_STEP` / `UPSERT_STEP` / `UPDATE_STEP` |
| 文件日志 | `ADD_FILE_LOG`（前插，上限 200） |
| 回收站 | `ADD_TRASH` / `RESTORE_TRASH` / `PURGE_TRASH` |
| 审批 | `ADD_APPROVAL` / `RESOLVE_APPROVAL` |
| 工作区 | `ADD_WORKSPACE_DIR` / `REMOVE_WORKSPACE_DIR` |
| 布局 | `TOGGLE_RIGHT` |

### 流控制（AbortController）

```
AppProvider 维护 Map<taskId, AbortController>
registerStream(taskId, controller)   同 taskId 存在时先 abort 旧的
clearStream(taskId)
abortStream(taskId)
```

### 任务恢复

`activeSessionId` 变化时自动调 `listAgentTasks`：
1. hydratedSessionsRef 记录已 hydrate 的 session → 跳过
2. state.sessions 里没有该 sessionId → 跳过
3. 失败 → 从 ref 移除，允许下次重试

### 审批前端权威

`resolvedApprovalIds` 存已处理的审批 id，**不被后端 SSE 覆盖**。防止重连时重复弹窗。

---

## SSE 事件流（前端解析）

`src/services/http/client.js::openSseStream`：
1. `fetch()` 请求后端
2. 逐行扫描 response.body
3. 解析 `data: {...}\n\n` 格式
4. yield `{event: "step", ...}` 给调用方

`TaskComposer` 用此消费 `/api/agent/tasks/stream`。

---

## 设计令牌（Design Tokens）

`src/styles/tokens.css` 定义深色主题：

| 分类 | 令牌 |
|---|---|
| 背景 | `--bg: #0A0A0A` / `--surface: #141414` / `--surface-2: #1A1A1A` |
| 边框 | `--border: #262626` / `--border-hover: #333333` |
| 文字 | `--text: #EDEDED` / `--muted: #8F8F8F` / `--dim: #525252` |
| 强调 | `--accent: #EAB308` |
| 语义 | `--danger: #EF4444` / `--success: #22C55E` |
| 布局 | `--sidebar-w: 240px` / `--right-w: 300px` / `--topbar-h: 48px` |

---

## 拖拽附件

TaskComposer 监听 window 级 dragenter/dragover/dragleave/drop，用 dragCounter 计数防止子元素冒泡。

`autoDiscoverMcp` 从 `localStorage.getItem('dsh.autoDiscoverMcpTools')` 读取。

---

## 后端交互路径

| 前端模块 | 对应 API |
|---|---|
| TaskComposer | `POST /api/agent/tasks/stream` |
| ApprovalCard | `POST /api/agent/tasks/{id}/approve` |
| KnowledgeBasePanel | `POST /api/rag/add_files` / `DELETE /api/rag/file` |
| SessionPanel | `GET /api/session/list` / `POST /api/session/create` |
| ToolsPanel | `GET /api/tools` + `GET /api/mcp/status` |
