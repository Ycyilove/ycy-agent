# 全局架构

> 本项目是「Agent 工作台」—— 本地优先、LLM 驱动的 Agent 助手平台，支持硅基流动在线模型、RAG 知识库、工具调用、MCP 动态工具发现、SSE 流式任务编排与危险操作审批。
>
> **本文档描述当前（2026-12）实现**。历史重构过程见 [REFACTOR_HISTORY.md](REFACTOR_HISTORY.md)；若发现与代码不一致，以代码为准并更新本文档。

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
│  backend/app.py  backend/routes/*  backend/deps.py  backend/config.py│
└────────────────────────────┬─────────────────────────────────────────┘
                             │ Protocol Ports (core/ports.py)
          ┌──────────────────┼──────────────────┐
┌─────────▼──────┐  ┌────────▼────────┐  ┌──────▼────────┐
│  core/         │  │  tools/         │  │  rag/          │
│  ─────────     │  │  ──────────     │  │  ─────────     │
│  contracts/    │  │  registry.py    │  │  service/      │
│  task/engine   │  │  loader.py      │  │  vector_store  │
│  llm/provider  │  │  builtin/       │  │  bm25_store    │
│  memory/       │  │  discovery/     │  │  *_parser.py   │
│  tools/        │  │  security/      │  │  search/       │
│  ports.py      │  │                 │  │                │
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
- 唯一文本 LLM：`core/llm/provider.py::LLMProvider`（硅基流动 OpenAI 兼容接口，默认 `Qwen/Qwen3-8B`）

---

## 模块职责

| 模块 | 职责 | 关键入口 |
|---|---|---|
| `backend/app.py` | FastAPI 装配、lifespan、路由注册 | `app_lifespan()` |
| `backend/deps.py` | 全局单例 factory（LLM / task engine / RAG / MCP） | `get_task_engine()` / `get_llm()` |
| `backend/routes/*` | HTTP 入参解析、SSE 头、错误包装 | `create_*_router()` |
| `backend/config.py` | 环境变量与配置（含 LLM 生成参数、429 退避参数） | |
| `core/contracts/` | 纯 dataclass + Protocol（tool/message/event/run/ledger/approval/policy） | |
| `core/task/engine.py` | **任务编排主引擎**：decide → execute → verify 循环 | `TaskEngine.run()` |
| `core/task/decider.py` | LLM 决策（原生 function calling）+ 429 退避 + 溢出重建 | `Decider.next()` |
| `core/task/executor.py` | 工具执行编排 + 结果落 ledger | `Executor.execute()` |
| `core/task/verifier.py` | ArtifactVerifier 确定性兜底 + LLMCompletionVerifier LLM 主判定 | `check_async()` |
| `core/task/answer/` | 回答层（7 模块）：编排 / prompt / 多模态 / 补读 / 兜底 | `answer_stream()` |
| `core/task/context_governor.py` | 分区 token 预算 + 工作记忆固定位（溢出时保 ledger） | `ContextGovernor.fit()` |
| `core/task/service.py` | 任务服务（SSE 流、审批、持久化、恢复） | `AgentTaskService.stream_task()` |
| `core/llm/provider.py` | 唯一文本 LLM（硅基流动）+ 多模态独立通道 | `LLMProvider.generate()` |
| `core/memory/` | 会话持久化 + Mem0 结构化记忆 | |
| `core/execution/` | 执行编排层：网关 / 策略 / 审批 / 调用器（只依赖 contracts） | `ExecutionGateway.execute()` |
| `core/tools/` | 仅兼容 shim，re-export 到 execution；新代码勿用 | |
| `core/ports.py` | 跨层 Protocol 接口定义 | |
| `core/runtime.py` | 运行时容器（持有已装配的 ports 实例） | `get_runtime()` |
| `tools/registry.py` | 工具注册表 + `to_openai_tools` | `get_registry()` |
| `tools/loader.py` | 内置工具 + MCP 工具加载与条件注册 | |
| `tools/builtin/` | 内置工具实现（fs / net / data / docs / knowledge / ...） | |
| `tools/discovery/` | 工具发现：语义 shortlist / 意图检索 / capability pipeline / MCP registry | |
| `tools/result/` | 工具结果处理：format_outcome + 分层引导提取（extract_guidance） | `format_outcome()` |
| `tools/security/` | 统一安全域：策略(policy) + 授权(grants) + 信任分级(trust) | `get_policy()` |
| `tools/core/` | 仅兼容 shim，re-export 到 result/security；新代码勿用 | |
| `mcp_client/` | MCP 客户端（stdio/sse/http）、worker、registry | `MCPClientManager` |
| `rag/` | 文档解析 → 切分 → 向量化 → 检索 → 问答 | `LocalRAGService` |
| `infra/` | 惰性加载、可观测性(Langfuse)、沙箱、embedding、debug_log | |
| `bootstrap/` | 启动装配（ports 注入、MCP 建连顺序） | `boot_all()` |

> 注：早期文档中的 `tools/orchestration/`（两阶段决策）、`tools/agent.py`、
> `ModelScopeLLM` / `local_model.py`（本地模型）均已被上述架构取代或删除，不再存在。
>
> 目录重组（2026-12-09）：
> ① 原 `tools/core/` 按职责拆分——format/guidance 迁入 `tools/result/`，trust 并入
> `tools/security/`（统一安全域）；`tools/core/` 仅保留 shim 兼容旧 import。
> ② 执行层从 `core/tools/execution/` 提升为 `core/execution/`（core 域一等模块），
> 消除与顶层 `tools/` 的命名空间冲突；`core/tools/` 保留 shim。
> ③ `rag/search/`（检索原语）与 `rag/service/`（服务编排）职责边界已在包 docstring 明确。

---

## 启动流程

```
backend/app.py::app_lifespan
  ├─ infra.offline.configure_hf_env()
  ├─ init_langfuse() / init_mem0()
  ├─ MCPClientManager(configs) + MCPWorker + MCPManagerProxy
  ├─ bootstrap.startup.boot_all()
  │   ├─ ports 注入（set_rag_port / set_memory_writer / ...）
  │   ├─ 加载所有内置工具
  │   ├─ preload_all_in_background()（惰性模块后台加载）
  │   └─ load_or_build_index()（MCP 意图索引）
  ├─ 预热 RAG embedding
  └─ 注册 FastAPI 路由
```

---

## 三条核心链路

### 1. Agent 任务编排链路

```
前端 TaskComposer
  → POST /api/agent/tasks/stream (multipart + SSE)
    → routes/agent.py → AgentTaskService.stream_task()
      → TaskEngine.run()
        → for each step:
            ├─ Decider.next()：一次 LLM function calling 同时产出 tool+params
            ├─ Executor.execute() → ExecutionGateway（策略/审批/调用）
            ├─ 结果更新 WorkingLedger
            └─ 下一轮；结束时 LLMCompletionVerifier 审计回答
      → core/task/answer/answer_stream() 生成最终回答
```

详见 [agent-orchestration.md](agent-orchestration.md)。

### 2. RAG 问答链路

```
POST /api/rag/query/stream
  → rag/service/facade.py::LocalRAGService
    → search/（向量+BM25+RRF）
    → resource_manager 富化检索结果
    → _build_context() 拼 prompt
    → LLMProvider.stream_generate()
    → resolve_asset_tags() 替换 [[asset:<id>]]
    → SSE: resources + text chunks
```

详见 [rag.md](rag.md)。

### 3. MCP 动态发现链路

```
Agent 调 search_and_connect_mcp(capability="web search")
  → tools/discovery/mcp_discovery.py
    → capability/pipeline（7 阶段：normalize → cover → local_search
      → registry → rank → trust → connect）
    → MCPClientManager.register_config()
    → MCPWorker → connect() + discover()
    → 动态工具注册进 registry
    → Agent 后续可直接调用该工具
```

详见 [mcp.md](mcp.md)。
