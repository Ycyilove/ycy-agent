"""intent_search 策略：goal → top-k server（按 server 聚合）。

原实现：tools/mcp_intent_index.py::search_intents
    - 编码 query → FAISS top_k → 阈值过滤 → 按 server 聚合
    - 每 server 保留最高分的 per_server_cap 条
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_MIN_SCORE = 0.5

# domain 关键词表：frame.domain → 命中词
_DOMAIN_KEYWORDS = {
    "news": ("news", "新闻", "headline"),
    "sports": ("sport", "体育", "match", "score"),
    "file": ("file", "文件", "path", "directory"),
    "web": ("web", "网页", "http", "url", "fetch"),
    "code": ("code", "代码", "function", "script"),
}


def search_intents(
    query: str,
    index_dir: str,
    *,
    top_k: int = 20,
    per_server_cap: int = 3,
    min_score: float = DEFAULT_MIN_SCORE,
    frame: Any = None,
    domain_hard_filter: bool = False,
) -> List[Dict[str, Any]]:
    """语义检索工具索引，返回按 server 聚合的候选。

    domain_hard_filter:
        True  → frame.domain 明确且候选文本不含该领域关键词时，直接剔除，
                避免跨领域工具误导工具选择（推荐，默认关闭保持兼容）。
        False → 仅对不匹配候选降权 0.8（原行为）。

    Returns:
        [{server_name, top_score, matched_tools: [{tool_name, score, text}]}, ...]
        按 top_score 降序。
    """
    from tools.discovery.semantics.index.encoder import encode_query
    from tools.discovery.semantics.index.store import load_index, load_records

    records = load_records(index_dir)
    index = load_index(index_dir)
    if not records or index is None:
        return []

    try:
        qv = encode_query(query)
    except Exception:
        logger.exception("[intent_search] encode_query failed")
        return []

    import numpy as np
    qv = np.array([qv], dtype="float32")

    k = min(top_k * 3, len(records))
    dists, idxs = index.search(qv, k)

    hits: List[Dict[str, Any]] = []
    for d, i in zip(dists[0], idxs[0]):
        if i < 0 or i >= len(records):
            continue
        score = float(d)
        if score < min_score:
            continue
        r = records[i]
        hits.append({
            "tool_name": r.get("tool_name", ""),
            "server_name": r.get("server_name", ""),
            "text": r.get("text", ""),
            "score": score,
        })

    if not hits:
        logger.info(
            "[intent_search] no hit above %.2f for %r", min_score, query,
        )
        return []

    # 领域过滤：硬过滤（剔除）或软降权（0.8），由 domain_hard_filter 控制
    if frame is not None and getattr(frame, "domain", "unknown") != "unknown":
        _domain_kw = _DOMAIN_KEYWORDS.get(frame.domain, ())
        if _domain_kw:
            if domain_hard_filter:
                hits = [
                    h for h in hits
                    if any(kw in h["text"].lower() for kw in _domain_kw)
                ]
                if not hits:
                    logger.info(
                        "[intent_search] domain hard filter removed all hits "
                        "for domain=%r", frame.domain,
                    )
                    return []
            else:
                for h in hits:
                    text_low = h["text"].lower()
                    if not any(kw in text_low for kw in _domain_kw):
                        h["score"] *= 0.8

    by_server: Dict[str, List[Dict[str, Any]]] = {}
    for h in hits:
        srv = h.get("server_name") or ""
        if not srv:
            continue
        by_server.setdefault(srv, []).append(h)

    out: List[Dict[str, Any]] = []
    for srv, items in by_server.items():
        items.sort(key=lambda x: -x["score"])
        out.append({
            "server_name": srv,
            "top_score": items[0]["score"],
            "matched_tools": items[:per_server_cap],
        })
    out.sort(key=lambda x: -x["top_score"])
    return out