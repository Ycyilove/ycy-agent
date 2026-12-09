# 工具系统

## 架构概览

```
tools/
├── __init__.py           # ToolRegistry 单例 + @tool 装饰器
├── agent.py              # ToolAgent（意图识别 + 执行 + 结果格式化）
├── loader.py             # 触发所有工具模块 import（自动注册）
├── mcp_discovery.py      # search_and_connect_mcp 工具
├── types.py              # ToolCallRequest / ToolCallResult / ToolMetadata
├── nlp_processor.py      # jieba 预处理
│
├── tools_def/            # 内置工具实现
│   ├── file.py           # list_files / read_text_file / write_file / edit_file / ...
│   ├── sandbox.py        # run_python_code
│   ├── data.py           # read_csv / analyze_csv / export_to_csv / ...
│   ├── network.py        # http_get / http_post / check_url / fetch_json / ...
│   ├── mysql.py          # mysql_connect / mysql_query / mysql_show_tables / ...
│   ├── knowledge.py      # knowledge_stats / search_knowledge / ...
│   ├── time.py           # get_current_time / calculate_age / ...
│   ├── documents.py      # PDF/DOCX 相关（通过 MCP office-worker）
│   ├── fetch.py          # fetch_url
│   ├── file_search.py    # search_files
│   ├── system.py         # get_system_info
│   └── memory_tools.py   # get_memory / remember
│
├── orchestration/        # Agent 编排（见 agent-orchestration.md）
├── semantics/            # 语义层
│   ├── failure.py        # classify_failure + get_failure_recovery_hint
│   ├── intent.py / tags.py  # 意图标签映射
│   ├── vocab.py          # 关键词表
│   └── index/            # 混合检索 facade
│
├── capability/           # 能力索引
│   ├── pipeline/         # 6-stage pipeline（normalize → trust → local_search → connect → rank → cover）
│   └── trust.py / types.py
│
├── guidance/extractor.py # 从 MCP 返回提取"下一步"引导
├── idempotency/classifier.py  # pure / conditional / none 分类
├── intent_frame/         # 意图帧（domain / action / freshness）
└── skills/               # 技能加载与会话级激活
```

---

## ToolRegistry（全局单例）

```python
# 注册方式
@tool(name="my_tool", description="...", category="general", danger_level="safe")
def my_tool(param: str) -> str:
    return param

# 运行期注册（MCP 动态工具）
registry.register_callable(
    handler, name="mcp__tavily__tavily_search",
    origin="mcp", danger_level="high", idempotent=True,
)
```

ToolMetadata 字段：
| 字段 | 说明 |
|---|---|
| `name` / `description` / `parameters` / `examples` | 基本 |
| `category` | 分类 |
| `danger_level` | `safe` / `medium` / `high` |
| `input_schema` | 完整 JSON Schema |
| `origin` | `builtin` / `mcp` |
| `idempotent` | 是否幂等 |

---

## ToolAgent 职责

```python
class ToolAgent:
    # 动态管理
    set_mcp_client_manager(mgr)
    register_dynamic_tool(handler, ...)
    unregister_dynamic_tool(name)

    # 查询
    list_all_tools(allowed_danger_levels) -> Dict[str, ToolMetadata]
    get_tool_metadata(name) -> Optional[ToolMetadata]

    # 意图识别
    analyze_intent(user_message) -> IntentAnalysis
        # 先走 LLM（LLMIntentRecognizer），失败/不在 allowed_tools 则退规则

    # 执行
    async execute_tool_async(ToolCallRequest) -> ToolCallResult
        # 路由:
        #   mcp__<server>__<tool> → mcp_client_manager.call_tool
        #   内置工具 → registry 取函数 → sync call / await

    # 结果格式化
    format_tool_result(ToolCallResult) -> FormattedResult
        # 提取 guidance / classify failure / 生成恢复提示
```

---

## 意图识别

两套实现：

| 实现 | 位置 | 特点 |
|---|---|---|
| `LLMIntentRecognizer` | tools/intent.py | 把工具描述 + 用户消息喂 LLM，返回 JSON |
| `IntentRecognizer` | loader.py 里 | 关键词 + 优先级 + 正则参数提取 |

规则意图模式内置：`export_to_csv` / `run_code` / `read_csv` / `list_files` / `check_url` / `fetch_json` / `calculate_age`

---

## 内置工具清单

### file
`list_files` / `read_text_file` / `write_file` / `edit_file` / `rename_file` / `move_file` / `create_directory` / `convert_file_format` / `get_file_info`

### sandbox
`run_python_code`（本地 subprocess 或 E2B）

### data
`read_csv` / `analyze_csv` / `read_excel` / `export_to_csv`

### network
`http_get` / `http_post` / `http_put` / `http_delete` / `check_url_status` / `parse_html` / `fetch_json`

### mysql
`mysql_connect` / `mysql_query` / `mysql_execute` / `mysql_show_tables` / `mysql_describe_table` / `mysql_show_databases` / `mysql_count`

### knowledge
`knowledge_stats` / `list_knowledge_sources` / `list_knowledge_resources` / `get_knowledge_resource` / `search_knowledge`

### time
`get_current_time` / `calculate_time_difference` / `add_time` / `format_timestamp` / `calculate_age`

---

## 幂等性分类

`tools/idempotency/classifier.py`：

| 分类 | 关键词 |
|---|---|
| `pure` | `get / list / read / calculate / count / check / describe / info / status / search / find / query / fetch` |
| `conditional` | `preview / scan / poll / watch` |
| `none` | `register / buy / create / insert / update / delete / remove / write / edit / move / rename / mkdir / append / overwrite / send / deploy / publish / execute / start` |

`metadata.idempotent=True` 时优先走关键词细分，否则按关键词判定，默认 `none`。

---

## 失败分类

`tools/semantics/failure.py::classify_failure(error_message)` → `TOOL_NOT_FOUND` / `PARAM_NAME_ERROR` / `PARAM_VALUE_ERROR` / `PERMISSION_ERROR` / `RATE_LIMIT` / `TIMEOUT` / `BUSINESS_TERMINAL` / `RECOVERABLE_GENERIC`

`get_failure_recovery_hint()` 按类型生成恢复提示。

---

## 意图标签

`tools/semantics/tags.py` 为每个工具生成意图标签：
```python
INTENT_TAG_DESCRIPTIONS = {
    "network_read": "网络读取",
    "knowledge_read": "知识检索",
    "file_read": "文件读取",
    "file_write": "文件写入",
    "sandbox_run": "沙箱执行",
    ...
}
```

按工具名后缀匹配（`tool_basename = name.rsplit("__", 1)[-1]`）。

---

## 引导提取（从 MCP 返回）

`tools/guidance/extractor.py`：
- 递归扫描 `structuredContent` 和 `content[0].text`（若是 JSON 则再解析）
- 按路径优先级：`error_next` (100) > `next_action` (60) > `guidance_like` (50) > `detail_like` (40) > `generic` (30)
- 分 `mandatory` / `optional`
- 若检测到认证要求且有 `guest_tools`，把第一个 guest tool 当作 `next_tool`

---

## 能力索引 Pipeline

`tools/capability/pipeline/` 6-stage：
```
normalize → trust → local_search → connect → rank → cover
```

用于 `CapabilityIndex.search(frame)` 混合检索 MCP server 候选。
