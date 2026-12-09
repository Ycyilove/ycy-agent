# MCP 客户端与动态发现

> MCP（Model Context Protocol）是工具生态的核心扩展机制。本系统同时支持静态配置 server 和 Agent 运行时动态发现并连接新 server。

---

## 架构概览

```
mcp_client/
├── config.py          # MCPServerConfig（frozen dataclass）+ load_mcp_config
├── manager.py         # MCPClientManager（核心连接/发现/调用）
├── worker.py          # MCPWorker + MCPManagerProxy（解决 anyio task group 跨 task 问题）
├── dynamic_store.py   # 原子读写 mcp_servers.json
└── registry_client.py # 公共 MCP Registry 客户端

tools/mcp_discovery.py  # search_and_connect_mcp 工具实现
```

---

## 为什么需要 MCPWorker？

**问题**：MCP SDK 的 stdio / sse 客户端基于 anyio task group，`__aenter__` 和 `__aexit__` 必须在同一个 asyncio task 里执行，否则报：
```
Attempted to exit cancel scope in a different task
```

**方案**：
```
常驻 worker task（mcp-worker）
  ├─ connect / disconnect / discover / refresh / start → 通过 Queue 路由到 worker
  └─ call_tool / read_resource → 不走 worker（只读操作，无状态）
```

`MCPManagerProxy` 包装 `MCPClientManager`：
- `_WORKER_METHODS` 内的方法 → `await worker.call(...)`
- 其他属性 → 直接转发给真 manager

启动顺序：
```python
real_manager = MCPClientManager(configs)
worker = MCPWorker(real_manager)
await worker.start()
proxy = MCPManagerProxy(worker, real_manager)
agent.set_mcp_client_manager(proxy)
await proxy.start(register_cb, unregister_cb)
```

---

## 配置模型

```python
@dataclass(frozen=True)
class MCPServerConfig:
    name: str                          # ^[A-Za-z0-9_-]{1,64}$
    transport: Literal["stdio", "sse", "http"]
    command: Optional[str]             # stdio 必须
    args: tuple[str, ...]
    url: Optional[str]                 # sse/http 必须
    env_from: Dict[str, str]           # stdio 环境变量名映射
    header_env: Dict[str, str]         # http/sse header 名 → 环境变量名
    connect_timeout: float = 10.0
    call_timeout: float = 30.0
    retries: int = 2
    enabled: bool = True
```

配置文件支持两种格式：
```json
{ "servers": { "name": {...} } }
// 或
{ "mcp": { "servers": [...] } }
```

路径：`MCP_CONFIG_FILE` → 默认 `./mcp_servers.json`

---

## 连接流程

```
MCPClientManager.connect(name)
  │
  ├─ 取 config
  ├─ asyncio.wait_for(timeout=max(connect_timeout+10, 25))
  │
  └─ for attempt in range(retries + 1):
      ├─ stdio  → mcp.client.stdio.stdio_client
      ├─ sse    → mcp.client.sse.sse_client
      ├─ http   → mcp.client.streamable_http.streamable_http_client
      │
      ├─ AsyncExitStack + ClientSession(read, write)
      ├─ await session.initialize()
      ├─ 成功 → return
      └─ 失败 → sleep(2**attempt) 退避重试
```

---

## 工具发现

```
MCPClientManager.discover(name, register_cb, unregister_cb)
  │
  ├─ tools = await session.list_tools()
  ├─ for each tool:
  │     ├─ public_name = "mcp__<server>__<remote_name>"
  │     ├─ danger_level = "high" if no readOnlyHint else "safe"
  │     ├─ idempotent = annotations.idempotentHint
  │     └─ register_cb(...)
  │
  ├─ await session.list_resources()
  ├─ await session.list_resource_templates()
  └─ 更新 statuses
```

> ⚠️ 多数 MCP 工具不带 `readOnlyHint`，默认被标 `high`。ask 模式只放行 `safe`，因此这些工具 ask 模式不可见。

---

## 工具调用

```
MCPClientManager.call_tool(tool_name, params)
  │
  ├─ _split_public_name("mcp__tavily__tavily_search")
  │     → ("tavily", "tavily_search")
  │
  ├─ await session.call_tool(remote_name, arguments=params)
  │
  └─ _normalize_mcp_result(result)
        ├─ 已有 success → 原样返回
        ├─ isError=true → success=False
        ├─ 认证关键词 → success=False
        └─ 否则 success=True
```

认证关键词：`missing / required / unauthenticated / unauthorized / invalid / expired / forbidden`

**失败重试**：只针对 `(OSError, TimeoutError, ConnectionError)` 且 `idempotent_hint=True` 才重试。

---

## Registry 客户端

`mcp_client/registry_client.py` 访问 `https://registry.modelcontextprotocol.io/v0/servers`：

**关键设计**：
- **只接受 ASCII 关键词**（中文/空格/标点过滤）
- **查询上限 128 字符**
- 多关键词降级：整体搜 → 逐 token 搜 → 合并 → 按命中数排序
- **`trust_env=False`**：忽略 HTTP_PROXY / HTTPS_PROXY

---

## 动态发现工具：search_and_connect_mcp

Agent 可调用此工具从公共 Registry 搜索并连接新 MCP server：

```python
{
    name: "search_and_connect_mcp",
    category: "mcp",
    danger_level: "safe",
    parameters: {
        capability: str,   # 只允许英文，逗号分隔，按优先级排列
        limit: int = 100,  # 每个关键词的候选上限
    }
}
```

执行流程：
```
search_and_connect_mcp(capability="web search, news")
  │
  ├─ 去重 keywords
  ├─ registry_client.search_configs_multi(keywords, limit) → 候选 + meta
  ├─ 过滤 tried_servers（已尝试过的）
  ├─ 全被过滤过 → reset_tried_servers() + 全量候选
  │
  ├─ _rank_candidates(capability, candidates)
  │     ├─ 启发式 _score_candidate
  │     ├─ 候选 <= 5 → 直接启发式 Top 1
  │     ├─ 含地理词 → 直接启发式 Top 1
  │     ├─ Top1 - Top2 >= 5 → 直接启发式 Top 1
  │     └─ 否则调 LLM 精排（超时 15s）
  │
  └─ 命中一个 server:
        ├─ manager.register_config(config)
        ├─ manager.connect(local_name)
        ├─ manager.discover(local_name, register_cb, unregister_cb)
        └─ tried_servers.add(chosen.registry_name)
```

### 候选打分

```python
_score_candidate(capability, user_hint, candidate):
  + capability token 命中（每个 +10）
  + user_hint 命中（+15）
  + 无 headers（无认证 +5）
  + 地理 china（+10，若 user_hint 是 china 则 +30）
  - 地理 US-only（用户中国 -50，否则 -5）
  + URL 短（<40 +3，>80 -2）
```

---

## 动态配置读写

`dynamic_store.py`：
```python
load_all_servers() -> dict
save_server(name, mapping)      # tmp + replace 原子写入
delete_server(name) -> bool
set_server_enabled(name, enabled) -> bool
```

所有增删改都走此模块，确保文件与内存一致。
