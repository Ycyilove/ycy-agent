"""shortlist 策略：goal → top-k 工具（保持原 ToolShortlister 语义）。

改进（2026-12-07）：
    - 缓存 key 从「仅工具名」改为「工具名 + 描述 + 标签的哈希」，
      工具语义变化后自动重编码（修复向量过期导致的错选）。
    - min_score 从噪声级 0.10 提到 0.35，并引入强相关阈值 0.55：
      强相关直接保留，弱相关按分数排，噪声剔除。
    - min_keep 保底只在「存在明确相关工具」时生效，避免无脑塞满 top-k。
    - 返回每个工具的相似度作为证据，供上层写入 prompt（可选）。

失败返回 None（调用方兜底用全量）。
"""
from __future__ import annotations

import hashlib
import logging
import threading
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class ShortlistStrategy:
    """带工具向量缓存。一个实例可复用多次 shortlist。"""

    # 强相关阈值：超过此值视为明确相关，保底逻辑据此生效
    STRONG_SCORE = 0.55
    # 弱相关阈值：低于此值视为噪声，剔除
    DEFAULT_MIN_SCORE = 0.35

    def __init__(
        self,
        model_name: str = "BAAI/bge-small-zh-v1.5",
        top_k: int = 8,
        min_score: Optional[float] = None,
        min_keep: int = 3,
    ):
        self._model_name = model_name
        self._top_k = top_k
        self._min_score = (
            self.DEFAULT_MIN_SCORE if min_score is None else min_score
        )
        self._min_keep = min_keep

        self._tool_vectors: Dict[str, List[float]] = {}
        self._cache_key: Optional[str] = None
        self._lock = threading.Lock()

    @staticmethod
    def _semantic_key(tools: Dict[str, Any]) -> str:
        """工具集 + 语义指纹。任一工具描述/标签变化都会改变 key。

        原实现只用 tuple(sorted(tools.keys()))，工具描述微调后向量不更新。
        """
        parts: List[str] = []
        for name in sorted(tools.keys()):
            meta = tools[name]
            desc = getattr(meta, "description", "") or ""
            tags = getattr(meta, "capability_tags", ()) or ()
            tags_str = ",".join(str(t) for t in tags)
            parts.append(f"{name}|{desc}|{tags_str}")
        digest = hashlib.sha1("\n".join(parts).encode("utf-8")).hexdigest()
        return digest

    def _ensure_index(self, tools: Dict[str, Any]) -> bool:
        key = self._semantic_key(tools)
        if key == self._cache_key:
            return True

        with self._lock:
            if key == self._cache_key:
                return True

            from tools.semantics.index.encoder import build_tool_text, encode_texts

            names = list(tools.keys())
            texts = [build_tool_text(tools[n]) for n in names]
            try:
                vectors = encode_texts(texts)
            except Exception:
                logger.exception("[shortlist] encode_texts failed")
                return False

            self._tool_vectors = dict(zip(names, vectors))
            self._cache_key = key
            logger.info(
                "[shortlist] indexed %d tools (semantic_key=%s)",
                len(self._tool_vectors), key[:8],
            )
            return True

    def shortlist(
        self,
        goal: str,
        tools: Dict[str, Any],
        *,
        weight_overrides: Optional[Dict[str, float]] = None,
        top_k: Optional[int] = None,
        with_scores: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """goal -> top-k 工具。

        weight_overrides: {tool_name: weight}，降权（<1.0）不剔除。
        top_k: 动态 top_k，None 时用 self._top_k。
        with_scores: True 时返回 {name: {meta, score}} 结构（带相关性证据）；
                     False（默认）返回原 {name: meta}，调用方零改动。
        """
        if not goal or not tools:
            return None
        if not self._ensure_index(tools):
            return None

        from tools.semantics.index.encoder import encode_query
        try:
            goal_vec = encode_query(goal)
        except Exception:
            logger.exception("[shortlist] encode_query failed")
            return None

        _k = top_k if top_k is not None else self._top_k
        _w = weight_overrides or {}

        scores: List[Tuple[str, float]] = []
        for name, vec in self._tool_vectors.items():
            if name not in tools:
                continue
            dot = 0.0
            for a, b in zip(goal_vec, vec):
                dot += a * b
            if name in _w:
                dot = dot * float(_w[name])
            scores.append((name, dot))

        scores.sort(key=lambda x: -x[1])

        # 1. 强相关直接保留（最多 _k 个）
        strong = [n for n, s in scores if s >= self.STRONG_SCORE][:_k]

        # 2. 弱相关按阈值补充
        weak = [
            n for n, s in scores
            if self._min_score <= s < self.STRONG_SCORE and n not in strong
        ]
        kept = strong + weak
        kept = kept[:_k]

        # 3. 保底：仅当存在明确相关工具（强相关非空）但数量不足 min_keep 时，
        #    用弱相关补齐到 min_keep；若连强相关都没有，则不保底（返回 None 让上层全量兜底）。
        if strong and len(kept) < self._min_keep:
            for n, _s in scores:
                if n not in kept and len(kept) < self._min_keep:
                    kept.append(n)
                else:
                    break

        if not kept:
            logger.info(
                "[shortlist] no tool above min_score=%.2f for goal=%r, fallback to full",
                self._min_score, goal[:60],
            )
            return None

        if with_scores:
            score_map = dict(scores)
            return {
                n: {"meta": tools[n], "score": round(score_map.get(n, 0.0), 4)}
                for n in kept if n in tools
            }
        return {n: tools[n] for n in kept if n in tools}


_default_strategy: Optional[ShortlistStrategy] = None
_default_lock = threading.Lock()


def get_shortlist_strategy() -> ShortlistStrategy:
    global _default_strategy
    if _default_strategy is None:
        with _default_lock:
            if _default_strategy is None:
                _default_strategy = ShortlistStrategy()
    return _default_strategy


def shortlist(
    goal: str, tools: Dict[str, Any], **kwargs: Any,
) -> Optional[Dict[str, Any]]:
    return get_shortlist_strategy().shortlist(goal, tools, **kwargs)
