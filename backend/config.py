"""Runtime configuration shared by backend services."""

import os

from core.llm.local_model import LocalModelConfig, ModelSource

from dotenv import load_dotenv

PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
load_dotenv(os.path.join(PROJECT_ROOT, '.env'))

os.environ.setdefault('HF_ENDPOINT', 'https://hf-mirror.com')
os.environ.setdefault('TRANSFORMERS_OFFLINE', '0')
os.environ.setdefault('HF_HUB_CACHE', os.path.join(PROJECT_ROOT, 'models'))

# ─────────────────────────────────────────────────────────────
# RAG / 检索 embedding 配置
# ─────────────────────────────────────────────────────────────

# RAG 知识库的 embedding 模型（中文优化）
# 换模型后必须清空 vector_store/ 重建索引（维度可能变化）
RAG_EMBEDDING_MODEL = os.getenv(
    'RAG_EMBEDDING_MODEL',
    'BAAI/bge-small-zh-v1.5',
)

# 工具筛选器的 embedding 模型
SHORTLIST_EMBEDDING_MODEL = os.getenv('SHORTLIST_EMBEDDING_MODEL', 'sentence-transformers/all-MiniLM-L6-v2')

# 检索混合策略
RAG_TOP_K_DEFAULT = int(os.getenv('RAG_TOP_K_DEFAULT', '8'))
RAG_BM25_ENABLED = os.getenv('RAG_BM25_ENABLED', 'true').lower() in ('1', 'true', 'yes')
RAG_QUERY_REWRITE_ENABLED = os.getenv('RAG_QUERY_REWRITE_ENABLED', 'true').lower() in ('1', 'true', 'yes')
RAG_RRF_K = int(os.getenv('RAG_RRF_K', '20'))

def _require_env(name: str, allow_empty: bool = False) -> str:
    """必须从 .env 读取的敏感配置。缺失时启动即报错，避免静默用占位值。"""
    value = os.getenv(name, '').strip()
    if not value and not allow_empty:
        raise RuntimeError(
            f"缺少必需环境变量 {name}，请在 .env 中配置。"
            f"（不要硬编码到代码里——一旦提交就是永久泄漏）"
        )
    return value


MODESCOPE_API_KEY = _require_env('MODESCOPE_API_KEY')
MODESCOPE_BASE_URL = 'https://api-inference.modelscope.cn/v1'
SILICONFLOW_API_KEY = _require_env('SILICONFLOW_API_KEY')
SILICONFLOW_BASE_URL = 'https://api.siliconflow.cn/v1'

# Bailian (Aliyun) OpenAI-compatible endpoint
BAILIAN_API_KEY = os.getenv('BAILIAN_API_KEY', '').strip()
BAILIAN_BASE_URL = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
YUNDU_API_KEY = _require_env('YUNDU_API_KEY')
YUNDU_BASE_URL = 'https://yundu.lol/v1'
DEFAULT_MODEL = os.getenv('DEFAULT_MODEL', 'gpt-5.6-luna')
MODEL_SOURCE = ModelSource.ONLINE

LOCAL_MODEL_CONFIG = LocalModelConfig(
    model_name='deepseek-ai/DeepSeek-V4.1-Flash',
    model_path=os.getenv('LOCAL_MODEL_PATH'),
    device=os.getenv('DEVICE', 'cpu'),
    max_tokens=2048,
    temperature=0.7,
    use_modelscope=True,
)

# ─────────────────────────────────────────────────────────────
# 三方向重构开关（默认全部关闭，需要时在 .env 里逐个打开）
# ─────────────────────────────────────────────────────────────

# ── Langfuse 可观测性 ──
# 开关：LANGFUSE_ENABLED=true 且 PUBLIC/SECRET KEY 非空时才启用
LANGFUSE_ENABLED = os.getenv('LANGFUSE_ENABLED', 'false').lower() in ('1', 'true', 'yes')
# Langfuse 是可选功能：未配置时 observability 会静默降级，所以允许为空
LANGFUSE_PUBLIC_KEY = os.getenv('LANGFUSE_PUBLIC_KEY', '').strip()
LANGFUSE_SECRET_KEY = os.getenv('LANGFUSE_SECRET_KEY', '').strip()
LANGFUSE_HOST = (os.getenv('LANGFUSE_BASE_URL') or os.getenv('LANGFUSE_HOST', 'https://cloud.langfuse.com'))

# ── Mem0 结构化记忆 ──
MEM0_ENABLED = os.getenv('MEM0_ENABLED', 'true').lower() in ('1', 'true', 'yes')
MEM0_API_KEY = os.getenv('MEM0_API_KEY', '')
MEM0_CONFIG = os.getenv('MEM0_CONFIG', '')

# ── 沙箱后端 ──
# e2b    → E2B 云端微 VM（需 E2B_API_KEY）
# docker → 本地 Docker 容器（内核级隔离）
# local  → 优先 Docker，不可用时无沙箱（绝不用本地 exec）
SANDBOX_BACKEND = os.getenv('SANDBOX_BACKEND', 'local')
E2B_API_KEY = os.getenv('E2B_API_KEY', '')
E2B_TEMPLATE = os.getenv('E2B_TEMPLATE', 'base')   # 预留给 JSON 覆盖

# 本地 Docker 沙箱配置
DOCKER_IMAGE = os.getenv('DOCKER_IMAGE', 'python:3.11-slim')
DOCKER_MEMORY = os.getenv('DOCKER_MEMORY', '512m')
DOCKER_CPU = float(os.getenv('DOCKER_CPU', '1.0'))
DOCKER_NETWORK = os.getenv('DOCKER_NETWORK', 'none')  # none = 禁止网络
DOCKER_TIMEOUT = int(os.getenv('DOCKER_TIMEOUT', '30'))  # 容器启动+执行余量

ALLOWED_CORS_ORIGINS = [
    'http://localhost:5173',
    'http://127.0.0.1:5173',
    'http://localhost:5174',
    'http://127.0.0.1:5174',
]

# query 改写 LLM 调用的超时（秒），超时后降级为原 query
# LLM 改写实际耗时 10-30 秒，5 秒会让改写结果永远被丢弃
RAG_QUERY_REWRITE_TIMEOUT = int(os.getenv("RAG_QUERY_REWRITE_TIMEOUT", "15"))

# ─────────────────────────────────────────────────────────────
# Contextual Retrieval（情境化摘要）
# ─────────────────────────────────────────────────────────────

# 开关：入库时为每个 chunk 生成情境化摘要，提升检索召回
RAG_CONTEXTUAL_ENABLED = os.getenv(
    'RAG_CONTEXTUAL_ENABLED', 'false'
).lower() in ('1', 'true', 'yes')

# 生成摘要的并发数（SiliconFlow 有速率限制，建议 5-10）
RAG_CONTEXTUAL_CONCURRENCY = int(os.getenv('RAG_CONTEXTUAL_CONCURRENCY', '5'))

# 单 chunk LLM 调用超时（秒）
RAG_CONTEXTUAL_TIMEOUT = float(os.getenv('RAG_CONTEXTUAL_TIMEOUT', '30'))

# 短于此字符数的 chunk 跳过摘要（本身已带上下文）
RAG_CONTEXTUAL_MIN_CHARS = int(os.getenv('RAG_CONTEXTUAL_MIN_CHARS', '80'))

# ─────────────────────────────────────────────────────────────
# 上下文预算（短上下文模型友好）
# ─────────────────────────────────────────────────────────────
# 设计：单次 LLM 调用的 prompt 总量有上限，各 block 按优先级分配。
# 短上下文模型（8K context）在 .env 里覆盖：
#   LLM_PROMPT_BUDGET_CHARS=12000
#   LLM_HISTORY_BUDGET_RATIO=0.35
#   LLM_HISTORY_ENTRY_CHARS=800

# 单次 prompt 的字符预算（字符比 token 好估算）
# 24000 字符 ≈ 中文 16000 token / 英文 6000 token
LLM_PROMPT_BUDGET_CHARS = int(os.getenv('LLM_PROMPT_BUDGET_CHARS', '24000'))

# 单次 prompt 的 token 硬预算（字符预算之外的二次护栏，
# 防止中文长历史把 8K/16K context 模型撑爆）
LLM_PROMPT_BUDGET_TOKENS = int(os.getenv('LLM_PROMPT_BUDGET_TOKENS', '8000'))

# LLM 生成参数（此前 max_tokens=2048 硬编码，长回答会被截断）
LLM_MAX_TOKENS = int(os.getenv('LLM_MAX_TOKENS', '4096'))
LLM_TEMPERATURE = float(os.getenv('LLM_TEMPERATURE', '0.7'))

# 模型上下文窗口（用于 ContextGovernor 预算；缺省保守 32K）
LLM_CONTEXT_WINDOW = int(os.getenv('LLM_CONTEXT_WINDOW', '32768'))

# 是否允许 L2 语义摘要（额外的 LLM 调用，可在小模型/低成本场景关闭）
LLM_SUMMARY_ENABLED = os.getenv('LLM_SUMMARY_ENABLED', 'true').lower() in (
    '1', 'true', 'yes', 'on',
)

# history 占总预算的比例（history 是最大变量）
LLM_HISTORY_BUDGET_RATIO = float(os.getenv('LLM_HISTORY_BUDGET_RATIO', '0.4'))

# 单步工具结果进 history 的默认字符上限（覆盖 _HISTORY_LIMITS 缺省）
LLM_HISTORY_ENTRY_CHARS = int(os.getenv('LLM_HISTORY_ENTRY_CHARS', '1000'))

# 触发 L2 摘要压缩的阈值（prompt / budget 超过此比例时压缩）
LLM_COMPACT_TRIGGER_RATIO = float(os.getenv('LLM_COMPACT_TRIGGER_RATIO', '0.8'))

# 压缩时保留最近 N 步原文
LLM_COMPACT_KEEP_RECENT = int(os.getenv('LLM_COMPACT_KEEP_RECENT', '5'))
if LANGFUSE_ENABLED and not (LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY):
    import logging as _logging
    _logging.getLogger(__name__).warning(
        '[config] LANGFUSE_ENABLED=true 但 PUBLIC/SECRET KEY 为空，Langfuse 将静默降级'
    )