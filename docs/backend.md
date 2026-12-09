# 后端架构

## 技术栈
- **Web**: FastAPI + Uvicorn
- **LLM**: LangChain / LangChain OpenAI / LangChain Community
- **模型来源**: SiliconFlow（在线）/ ModelScope（在线+本地下载）/ 本地 HuggingFace
- **向量库**: FAISS（主存储）/ ChromaDB（legacy）
- **Embedding**: sentence-transformers/all-MiniLM-L6-v2 + BAAI/bge-small-zh-v1.5
- **可观测性**: Langfuse
- **长期记忆**: Mem0 + Qdrant
- **沙箱**: E2B / 本地 Python subprocess
- **MCP**: MCP Python SDK

---

## 目录结构

```
backend/
├── app.py           # FastAPI 装配层：lifespan、CORS、路由注册
├── config.py        # 环境变量加载（LLM 参数/429 退避/RAG/沙箱等）
├── deps.py          # 全局单例 factory（LLM / task engine / RAG / MCP）
└── routes/
    ├── health.py    # 健康检查 + 惰性模块状态
    ├── agent.py     # Agent 任务流（SSE 主入口 + 审批续跑）
    ├── tools.py     # 工具列表 / 意图分析 / 执行
    ├── mcp.py       # MCP server 管理
    ├── rag.py       # RAG 入库 / 检索 / 问答
    ├── sessions.py  # 会话 CRUD + 上下文
    ├── skills.py    # 技能加载与会话技能
    ├── resource.py  # 多模态资源文件
    └── trash.py     # 回收站
```

---

## 全局单例（backend/deps.py）

| Factory | 返回类型 | 延迟初始化 |
|---|---|---|
| `get_tool_shortlister()` | `ShortlistStrategy` | 工具语义召回（真源在 shortlist.py） |
| `get_local_rag_service()` | `LocalRAGService` | FAISS + ResourceManager |
| `get_agent_task_service()` | `AgentTaskService` | 注入所有 provider |
| `get_task_engine()` | `TaskEngine` | decider + executor + verifier + recorder |
| `get_llm()` | `LLMProvider` | **唯一文本 LLM**：硅基流动（默认 Qwen/Qwen3-8B） |
| `get_multimodal_client()` | `MultimodalClient` | 独立图片/PDF 通道（惰性加载） |

> ⚠️ 已删除旧的多模型路由（`MODEL_SOURCE` / ModelScopeLLM / local_model）：
> 文本 LLM 统一走硅基流动，配置见 `.env` 的 `SILICONFLOW_*` / `DEFAULT_MODEL`。
> 修改配置后需重启服务。

---

## 惰性加载机制（infra/lazy_loader.py）

重模块不立即 import，首次使用时在 Uvicorn 线程池中加载：
- `anthropic`（多模态分析）
- `langchain_openai`（LLM 对话）
- `langchain_core`（消息类型、回调）

`GET /api/modules/status` 返回各模块加载状态。

---

## API 接口一览

### Agent 任务（核心）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/agent/tasks/stream` | **主入口**。multipart form，SSE 流。入参：message / mode / session_id / task_id / workspace / files |
| POST | `/api/agent/tasks/{task_id}/approve` | 审批续跑。action: allow / deny / allow-always |
| GET | `/api/agent/tasks` | 会话下任务列表 |
| GET | `/api/agent/tasks/{task_id}` | 任务详情 |
| DELETE | `/api/agent/tasks/{task_id}` | 删除 |

### SSE 事件类型

| type | payload |
|---|---|
| `task` | task 状态更新 |
| `step` | 步骤新增/更新（kind: think / answer / resource / action） |
| `file_log` | 文件操作日志 |
| `approval` | 需要审批（含 tool_call + 状态快照） |
| `error` | 错误信息 |
| `done` | 完成，含 steps 数组 |

### 工具 & MCP

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/tools` | 所有工具元数据 |
| GET | `/api/tools/{name}` | 单个工具 |
| POST | `/api/tools/execute` | 执行工具（中高风险返回 confirmation_needed） |
| GET | `/api/mcp/status` | MCP server 状态 |
| POST | `/api/mcp/servers` | 动态注册新 MCP server |
| DELETE | `/api/mcp/servers/{name}` | 反注册 |
| POST | `/api/mcp/reload` | 同步配置文件 |

### RAG

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/rag/add_file` | 单文件入库 |
| POST | `/api/rag/add_files` | 批量入库 |
| GET | `/api/rag/stats` | 统计 |
| POST | `/api/rag/search` | 语义检索 |
| POST | `/api/rag/query/stream` | SSE 流式 RAG 问答 |
| DELETE | `/api/rag/file` | 按文件名删除 |
| DELETE | `/api/rag/clear` | 清空 |

### 会话

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/session/create` | 新建 |
| GET | `/api/session/list` | 列表 |
| GET | `/api/session/{id}/messages` | 全量消息 |
| GET | `/api/session/{id}/context` | 上下文（默认最近 20 条） |
| PUT | `/api/session/{id}/rename` | 重命名 |

> **注册顺序陷阱**：静态段路由（`create`/`list`/`search`）必须先于 `/{session_id}` 注册，否则会被 path param 吞掉。

### 健康 & 配置

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 运行状态 |
| GET | `/api/modules/status` | 惰性模块加载状态 |
| GET | `/api/health` | 健康检查 |

> 旧的 `/api/model/info` 与 `/api/model/switch`（online/local 切换）已随多模型路由删除；
> 当前模型由 `.env` 的 `DEFAULT_MODEL` 决定，切换需改配置并重启。

---

## LLM 服务（core/llm/provider.py）

### LLMProvider（唯一文本 LLM）
- 硅基流动 OpenAI 兼容接口：`SILICONFLOW_API_KEY` + `langchain_openai.ChatOpenAI`
- 默认模型 `Qwen/Qwen3-8B`（`DEFAULT_MODEL` 可配），文本生成/function calling 统一走这里
- `ModelScopeLLM` 仅作为兼容别名保留（指向 `LLMProvider`）；本地模型分支已删除

### MultimodalClient（独立通道）
- 惰性加载 `anthropic` 包，仅图片/PDF 分析使用，不参与文本 LLM 路由
- base_url 指向 ModelScope，模型 `deepseek-ai/DeepSeek-V4.1-Flash`，由 `MODESCOPE_API_KEY` 控制

> 429 限流退避见 [agent-orchestration.md](agent-orchestration.md) 与 `LLM_TPM_WINDOW_SECONDS` 配置。

---

## 两套 RAG 服务（共存）

| 服务 | 位置 | 存储 | 状态 |
|---|---|---|---|
| `RAGService` | backend/services/llm.py | 内存 Chroma | Legacy，只保留 `/api/rag/add` / `/api/rag/query` |
| `LocalRAGService` | rag/service/facade.py | FAISS + ResourceManager | **主用** |

---

## 环境变量关键项

| 变量 | 说明 | 默认 |
|---|---|---|
| `SILICONFLOW_API_KEY` | 在线模型 API Key | — |
| `MODESCOPE_API_KEY` | ModelScope（下载 + 多模态） | — |
| `LOCAL_MODEL_PATH` | 本地模型路径 | — |
| `HF_ENDPOINT` | HF 镜像 | `https://hf-mirror.com` |
| `HF_HOME` | 模型缓存 | `./models` |
| `MCP_CONFIG_FILE` | MCP 配置路径 | `./mcp_servers.json` |
| `LANGFUSE_ENABLED` | Langfuse 开关 | `true` |
| `MEM0_ENABLED` | Mem0 开关 | `true` |
| `SANDBOX_BACKEND` | 沙箱 | `local` |
| `VITE_API_BASE_URL` | 前端后端地址 | `http://localhost:8000` |
