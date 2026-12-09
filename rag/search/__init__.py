"""RAG 底层检索引擎（无状态、可组合）。

职责边界：
    - 本包只做「给定查询 → 返回候选记录」的纯检索逻辑，
      不编排、不生成答案、不依赖 service 层。
    - record_search.py —— 记录级召回 + 字段值实体下钻（有限下钻，非全图共现）。

上层消费者：rag/service/search.py (SearchService) 与 rag/service/facade.py。
注意与 rag/service/search.py 区分：
    本包 = 底层检索原语；service/search.py = 服务层编排（BM25/record 路由、RRF 融合）。
"""
