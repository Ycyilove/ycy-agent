# 全局架构

> 本项目是「Agent 工作台」—— 一个本地优先、LLM 驱动的 Agent 助手平台，支持在线/本地模型、RAG 知识库、工具调用、MCP 动态工具发现、SSE 流式任务编排与危险操作审批。

---

## 分层架构

```
┌──────────────────────────────────────────────────────────────────────┐
│  前端 (React 19 + Vite + Tailwind)                                   │
│  src/app/  src/features/  src/services/  src/capabilities/          │
└────────────────────────────┬─────────────────────────────────────────┘
                             │ HTTP + SSE
┌────────────────────────────▼─────────────────────────────────────────┐
│  后端装配层 (FastAPI)                                                │
│  backend/app.py  backend/routes/*  backend/deps.py                   │
└────────────────────────────┬─────────────────────────────────────────┘
                             │ Protocol Ports (core/ports.py)
          ┌──────────────────┼──────────────────┐
┌─────────▼──────┐  ┌────────▼────────┐  ┌──────▼────────┐
│  core/         │  │  tools/         │  │  rag/          │
│  ─────────     │  │  ──────────     │  │  ─────────     │
│  llm/          │  │  agent.py       │  │  service/      │
│  task/service  │  │  orchestration/ │  │  vector_store  │
│  memory/       │  │  semantics/     │  │  bm25_store    │
│  ports.py      │  │  tools_def/     │  │  document_parser│
│  state.py      │  │  capability/    │  │  text_chunker  │
└────────────────┘  └─────────────────┘  └───────────────┘
                             │
┌────────────────────────────▼─────────────────────────────────────────┐
│  基础设施层                                                          │
│  mcp_client/  infra/  bootstrap/                                     │
└──────────────────────────────────────────────────────────────────────┘
```

**关键设计原则**：
- `core/ports.py` 定义 Protocol 接口，core 只依赖 Protocol 不依赖具体实现
- `bootstrap/startup.py` 在启动时把 tools / rag / mcp_client 注入到 core 的 ports
- 依赖方向：`backend → core → ports ← tools/rag/mcp_client/infra`（单向，避免循环依赖）

---

## 模块职责

| 模块 | 职责 | 关键入口 |
|---|---|---|
| `backend/app.py` | FastAPI 装配、lifespan、路由注册 | `app_lifespan()` |
| `backend/deps.py` | 7 个全局单例 factory | `get_tool_agent()` / `get_llm()` / ... |
| `backend/routes/*` | HTTP 入参解析、SSE 头、错误包装 | `create_*_router()` |
| `core/task/service.py` | 任务编排服务（SSE 流、审批、持久化） | `AgentTaskService.stream_task()` |
| `core/task/state.py` | OrchestratorState（会话历史、成功/失败记录） | |
| `core/contracts/ledger.py` | WorkingLedger 结构化工作记忆（约束/产物/尝试/缺口/校验），随快照 v3 持久化 | |
| `core/task/context_governor.py` | 分区 token 预算 + 反馈固定位（溢出时保 ledger/pins） | `ContextGovernor.fit` |
| `core/task/verifier.py` | ArtifactVerifier 确定性兜底 + LLMCompletionVerifier LLM 主判定 | `check_async` |
| `core/llm/provider.py` | ModelScopeLLM（在线）、MultimodalClient（多模态） | `ModelScopeLLM.generate()` |
| `core/llm/local_model.py` | 本地模型加载与生成 | |
| `core/memory/` | 会话持久化 + Mem0 结构化记忆 | |
| `core/ports.py` | 跨层 Protocol 接口定义 | |
| `tools/agent.py` | ToolAgent（工具注册、意图识别、执行） | `ToolAgent.execute_tool_async()` |
| `tools/orchestration/` | AgentOrchestrator（两阶段决策主循环） | `AgentOrchestrator.run()` |
| `tools/tools_def/` | 内置工具实现（file / network / data / knowledge / ...） | |
| `tools/semantics/` | 失败分类、意图标签、索引 | |
| `tools/capability/` | 能力索引 Pipeline | |
| `mcp_client/` | MCP 客户端（stdio/sse/http）、worker、registry | `MCPClientManager` |
| `rag/` | 文档解析 → 切分 → 向量化 → 检索 | `LocalRAGService` |
| `infra/` | 惰性加载、可观测性(Langfuse)、沙箱、embedding | |
| `bootstrap/` | 启动装配（ports 注入、MCP 建连顺序） | `boot_all()` |

---

## 启动流程

```
backend/app.py::app_lifespan
  ├─ infra.offline.configure_hf_env()
  ├─ init_langfuse()
  ├─ init_mem0()
  ├─ MCPClientManager(configs) + MCPWorker + MCPManagerProxy
  ├─ bootstrap.startup.boot_all()
  │   ├─ ports 注入（set_rag_port / set_memory_writer / ...）
  │   ├─ 预热 ToolAgent + 加载所有内置工具
  │   ├─ preload_all_in_background()（惰性模块后台加载）
  │   └─ load_or_build_index()（MCP 意图索引）
  └─ 注册 FastAPI 路由
```

---

## 三条核心链路

### 1. Agent 任务编排链路

```
前端 TaskComposer
  → POST /api/agent/tasks/stream (multipart + SSE)
    → routes/agent.py → AgentTaskService.stream_task()
      → AgentOrchestrator.run()
        → for each step:
            ├─ _decide (LLM): 选工具名（两阶段决策 Stage 1）
            ├─ _fill_params (LLM): 填参数（两阶段决策 Stage 2）
            ├─ ToolAgent.execute_tool_async()
            └─ 结果 → state.history → LLM 下一轮
```

详见 [agent-orchestration.md](agent-orchestration.md)。

### 2. RAG 问答链路

```
POST /api/rag/query/stream
  → rag/service/facade.py
    → vector_store.search(query, top_k)
    → resource_manager.enrich_search_results()
    → _build_context() 拼 prompt
    → ModelScopeLLM.stream_generate()
    → resolve_asset_tags() 替换 [[asset:<id>]]
    → SSE: resources + text chunks
```

详见 [rag.md](rag.md)。

### 3. MCP 动态发现链路

```
Agent 调 search_and_connect_mcp(capability="web search")
  → tools/mcp_discovery.py
    → registry_client.search_configs_multi(keywords)
    → _rank_candidates()（启发式 + LLM 精排）
    → MCPClientManager.register_config()
    → MCPWorker → connect() + discover()
    → ToolAgent.register_dynamic_tool("mcp__tavily__tavily_search")
    → Agent 后续可直接调用该工具
```

详见 [mcp.md](mcp.md)。
