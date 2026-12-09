"""RAG 服务编排层（facade + 协作服务）。

对外只暴露 LocalRAGService（facade.py），统一公共 API。
协作模块：
    - ingest.py     文档入库（add_file / add_files）
    - search.py     检索编排（BM25 / record 路由、RRF 融合）
    - answer.py     答案生成（上下文构建、prompt）
    - lifecycle.py  生命周期（delete_file / clear_all / get_stats）

职责边界：本包做「编排」；底层检索原语在 rag/search/（如 record_search）。
命名区分：rag/service/search.py = 服务编排；rag/search/ = 检索原语。
"""
from .facade import LocalRAGService

__all__ = ["LocalRAGService"]