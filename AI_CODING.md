# AI Coding 指南：必须先读

> **任何 AI 辅助编码前，都必须先完整阅读 `docs/` 目录下的所有文档。**
> 这些文档是项目架构、核心链路、模块职责的唯一权威来源。
> 如果文档与代码不一致，以代码为准，但请在完成后更新文档。

---

## 编码注释请使用中文

## 📋 Docs 目录索引

| 文件 | 什么时候读 |
|---|---|
| [`docs/architecture.md`](docs/architecture.md) | **任何改动前必读**。全局分层、模块职责、三条核心链路 |
| [`docs/backend.md`](docs/backend.md) | 写后端代码、新增 API、调整路由 |
| [`docs/frontend.md`](docs/frontend.md) | 写前端组件、改状态管理、改 SSE 消费 |
| [`docs/agent-orchestration.md`](docs/agent-orchestration.md) | 改 Agent 编排策略、加新工具、调 prompt |
| [`docs/rag.md`](docs/rag.md) | 改 RAG 入库/检索/问答、加新文档解析器 |
| [`docs/mcp.md`](docs/mcp.md) | 改 MCP 连接、动态发现、Registry 搜索 |
| [`docs/tool-system.md`](docs/tool-system.md) | 加新工具、改意图识别、改语义标签 |
| [`docs/known-issues.md`](docs/known-issues.md) | 修 bug、做重构前看这里；修完更新 |

---

## 🧭 依赖方向（禁止违反）

```
backend → core → ports ← tools/rag/mcp_client/infra
                 ↑
              bootstrap 注入
```

- **core 不能 import backend**
- **core 不能 import tools/rag/mcp_client 的具体实现**（只能依赖 core/ports.py 的 Protocol）
- **backend 可以 import 所有**（它是装配层）
- 新增跨模块调用时，先在 `core/ports.py` 加 Protocol，再在 bootstrap 里 set_*

---

## ✅ 完成编码后的义务

1. **更新对应的 docs 文档**。如果改动了 Agent 编排 → 检查 `agent-orchestration.md`；改了 RAG → 检查 `rag.md`。
2. **如果修了 known-issues.md 里的某条**，在"已修复的历史问题"表格里加一行。
3. **如果引入了新问题或技术债**，在 known-issues.md 里添加。
4. **不要修改本文件**（除非新增了重要的 docs 索引项）。

---

## 🔍 快速定位决策

| 我想… | 应该读哪个 docs |
|---|---|
| 加一个新的内置工具 | `docs/tool-system.md` |
| 改 Agent 的工具选择逻辑 | `docs/agent-orchestration.md` |
| 改 LLM 生成参数 / 429 退避 | `docs/backend.md` 的 LLM 服务章节 |
| 改 RAG 的检索策略 | `docs/rag.md` |
| 加一个新的 MCP server 类型 | `docs/mcp.md` |
| 改前端的状态结构 | `docs/frontend.md` |
| 不知道从哪开始 | `docs/architecture.md`（全局分层图，**任何改动前必读**） |

---

## 🚨 常见陷阱速查

| 陷阱 | 原因 | 位置 |
|---|---|---|
| 静态段路由被 path param 吞 | 注册顺序 | `backend/routes/sessions.py` |
| TRANSFORMERS_OFFLINE 值不确定 | 两处 setdefault 冲突 | `backend/config.py` vs `rag/vector_store.py` |
| 429 TPM 限流重试全失败 | 硅基流动无 Retry-After 头，须等完整窗口 | `core/task/decider.py`（`LLM_TPM_WINDOW_SECONDS`） |
| 文本 LLM 只能有一个 | 统一走硅基流动，勿加回多模型路由 | `core/llm/provider.py::LLMProvider` |
| MCP anyio task group 跨 task 崩溃 | 必须在同一 asyncio task enter/exit | 已通过 MCPWorker 解决 |
| 工具召回阈值被覆盖 | 勿用低 min_score 覆盖策略层 0.35 | `backend/deps.py::_tools_schema` |
| 大结果进 answer 被截断 | 需落盘 + read_tool_result 补读 | `ExecutionGateway._offload_if_large` |

---

## 🛠️ 运行项目

```bash
# 后端（FastAPI + Uvicorn）
pip install -r requirements.txt
python -m uvicorn backend.app:app --reload --port 8000

# 前端（React + Vite）
npm install
npm run dev   # http://localhost:5173
```

## 📦 测试

```bash
pytest tests/ -v
```

## 📁 数据目录

```
data/                     # 运行时数据（会话、向量、BM25 缓存、回收站）
models/                   # 本地 HuggingFace 模型（HF_HOME）
logs/llm/                 # LLM 调用 debug 日志
mcp_servers.json          # MCP server 配置
```
