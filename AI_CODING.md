# AI Coding 指南：必须先读

> **任何 AI 辅助编码前，都必须先完整阅读 `docs/` 目录下的所有文档。**
> 这些文档是项目架构、核心链路、模块职责的唯一权威来源。
> 如果文档与代码不一致，以代码为准，但请在完成后更新文档。

---

## 🀱 编码注释规范（强制）

**所有新增/修改的代码，注释必须使用简体中文。** 这是项目硬性规范，适用于任何 AI 辅助编码与人工编码。

### 必须中文的部分

| 类型 | 示例 |
|---|---|
| 行注释（`#`） | `# 从缓存读取，避免重复编码` ✅ / `# read from cache` ❌ |
| 函数/类 docstring（三引号） | `"""查询用户偏好，跨会话有效。"""` ✅ / `"""Query user preferences."""` ❌ |
| 模块开头 docstring | `"""任务编排与工具调度。"""` ✅ |
| 注释内的说明性文字 | 变量名、API 名、命令可保留英文原样，但描述必须是中文 |

### 可以保留英文的部分

- 代码标识符（变量名、函数名、类名）
- 专有名词与技术术语（`SSE`、`Qdrant`、`mem0`、`danger_level`、`429 TPM`）
- 命令、SQL 语句、JSON 字段名、日志格式串
- 错误信息中的异常类型名（`TypeError`、`ReadTimeout`）

### 关键要求

1. **不要写英文句子作为注释**，即使是"简单"的一句话（如 `parse config` → `解析配置`）。
2. **docstring 首行必须是中文摘要**，后续说明也用中文；参数说明用中文。
3. **修改他人代码时，顺手把触碰到的英文注释一并翻译**，避免中英混杂。
4. **测试代码同样适用**：测试用例的注释与 docstring 也用中文。

> 本规范的目的：让代码库注释语言统一，降低阅读与维护成本。

---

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
