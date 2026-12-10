# 根因修复：mem0 初始化失败 + LLM 超时无重试（2026-12-10）

> 日志证据：
> - `TypeError: Memory.__init__() got an unexpected keyword argument 'custom_embedding'`
> - `[decider] llm failed (elapsed=120014.0ms)` → `APITimeoutError`，无重试直接冒泡

## 一、Bug 1：mem0 初始化 API 不兼容（致命）

### 根因
并发会话把 `_build_config()` 改为"直接传 custom_embedding"方案：
```python
_memory = Memory(config=config, custom_embedding=_mem0_custom_embedding)
```
但服务环境装的 **mem0ai 2.1.0** 的 `Memory.__init__` 签名是：
```python
def __init__(self, config: MemoryConfig = MemoryConfig())
```
既不接受 `custom_embedding`，也不接受裸 dict 作为 config（会被当成 dict 用 `config.embedder` 访问 → AttributeError）。

正确 API：`Memory.from_config(config_dict)`（内部做 `MemoryConfig(**dict)` 转换）。

### 修复（`core/memory/mem0_layer.py`）
1. `_build_config()` 恢复 huggingface embedder 配置（HEAD 版本的设计）：
   - `embedder.provider = "huggingface"`
   - `model = resolve_local_model_dir(RAG_EMBEDDING_MODEL)`（本地 bge-small-zh 快照）
   - `embedding_dims = 512`，与 qdrant 对齐
2. 初始化改为 `Memory.from_config(config)`（不再传 custom_embedding）
3. 删除无用的 `_mem0_custom_embedding` 与 `get_shared_encoder` import

### 验证（用服务 Python 3.14 + mem0ai 2.1.0）
- `Memory.from_config(cfg)` 成功，embedder=HuggingFaceEmbedding(512dims)，vector_store=Qdrant
- 完整 `init_mem0()` → `_enabled=True`
- `remember_preference` 写入 + `recall_preferences` 召回 → 成功

## 二、Bug 2：LLM 超时无重试（设计不一致）

### 根因
`provider.py:107` 注释明说：`max_retries=0  # 重试统一由 Decider 处理`
但 `decider._generate_with_retry()` 的 except 只捕获 `RateLimitError`——
`APITimeoutError` 直接冒泡。日志实证：第一次 48s 成功、第二次 120s 超时后任务直接失败。

### 修复（`core/task/decider.py`）
- 导入 `APITimeoutError`
- 新增 timeout 重试分支：最多 2 次尝试（1 次重试），退避 2/4s + 抖动
- 独立预算 `_TIMEOUT_TOTAL_BUDGET=300s`，不与 429 配额预算互相挤占
- 循环上限改为 `max(429上限, timeout上限)`，两套计数器独立

### 验证（mock FlakyLLM）
- 1 次超时后成功 → 2 次调用 ✓
- 持续超时 → 恰好 2 次尝试后放弃 ✓

## 三、附带修复：FutureWarning

`rag/vector_store.py`: `get_sentence_embedding_dimension` 已被 sentence-transformers 重命名为
`get_embedding_dimension`。改为优先调用新方法，旧方法仅作 fallback。

## 四、性能观察（非 bug，未改）

修复后 `init_mem0()` 冷启动 **~60s**（mem0 2.x 的 HuggingFaceEmbedding 独立加载
SentenceTransformer，不与 RAG 预热共享）。日志中 `wait_until_ready(timeout=5)` 超时
是设计内的降级（本轮无 mem0，不阻塞首轮响应），非缺陷。

若需优化：可考虑 patch mem0 EmbedderFactory 复用项目全局 encoder，
但属于性能专项，风险较高，本次未做。

## 五、改动文件

| 文件 | 改动 |
|---|---|
| `core/memory/mem0_layer.py` | _build_config 加 embedder、Memory.from_config、清理死代码 |
| `core/task/decider.py` | APITimeoutError 重试分支 |
| `rag/vector_store.py` | embedding dimension 新方法优先 |

验证方式：语法编译 + 服务 Python 3.14 真实初始化 + mock 重试测试。未跑完整套件。
