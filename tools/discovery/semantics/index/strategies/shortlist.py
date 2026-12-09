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
        generic_slot: int = 2,
    ):
        self._model_name = model_name
        self._top_k = top_k
        self._min_score = (
            self.DEFAULT_MIN_SCORE if min_score is None else min_score
        )
        self._min_keep = min_keep
        # generic 工具保底席位：不与 specific 抢 top_k
        self._generic_slot = max(0, generic_slot)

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

            from tools.discovery.semantics.index.encoder import build_tool_text, encode_texts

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

        from tools.discovery.semantics.index.encoder import encode_query
        try:
            goal_vec = encode_query(goal)
        except Exception:
            logger.exception("[shortlist] encode_query failed")
            return None

        _k = top_k if top_k is not None else self._top_k
        _w = weight_overrides or {}

        # ── 分层召回：按 generality 把工具分组 ──
        # specific 走语义相似度竞争；generic 走独立保底席位，
        # 不参与相似度竞争（解决"边界模糊的通用工具打分低→召回不到"的结构性问题）。
        specific: Dict[str, Any] = {}
        generic: Dict[str, Any] = {}
        for name, meta in tools.items():
            gen = getattr(meta, "generality", "specific")
            (generic if gen == "generic" else specific)[name] = meta

        scores: List[Tuple[str, float]] = []
        for name, vec in self._tool_vectors.items():
            if name not in specific:
                continue
            dot = 0.0
            for a, b in zip(goal_vec, vec):
                dot += a * b
            if name in _w:
                dot = dot * float(_w[name])
            scores.append((name, dot))

        scores.sort(key=lambda x: -x[1])

        # P2-7: 歧义度检测——根据 top1/top2 分差自适应调整 min_score
        # 分差大（精准 goal）→ 提高阈值，减少噪声；
        # 分差小（模糊 goal）→ 降低阈值，多保留几个候选
        _dynamic_min_score = self._min_score
        if len(scores) >= 2:
            _gap = scores[0][1] - scores[1][1]
            if _gap > 0.15:
                # 精准 goal：top1 明显领先，提高阈值剔除噪声
                _dynamic_min_score = min(self._min_score + 0.05, self.STRONG_SCORE - 0.05)
            elif _gap < 0.05 and scores[0][1] < self.STRONG_SCORE:
                # 模糊 goal：工具分数接近，降低阈值多保留
                _dynamic_min_score = max(self._min_score - 0.08, 0.20)
        logger.info(
            "[shortlist] goal ambiguity: gap=%.3f, dynamic_min_score=%.3f (base=%.2f)",
            scores[0][1] - scores[1][1] if len(scores) >= 2 else 0.0,
            _dynamic_min_score, self._min_score,
        )

        # 1. specific：强相关直接保留（最多 _k 个）
        strong = [n for n, s in scores if s >= self.STRONG_SCORE][:_k]

        # 2. specific：弱相关按阈值补充
        weak = [
            n for n, s in scores
            if _dynamic_min_score <= s < self.STRONG_SCORE and n not in strong
        ]
        kept = (strong + weak)[:_k]

        # 3. specific 保底：仅当存在明确相关工具但不足 min_keep 时用弱相关补齐；
        #    连强相关都没有则不保底（generic 席位可能仍让结果非空）
        if strong and len(kept) < self._min_keep:
            for n, _s in scores:
                if n not in kept and len(kept) < self._min_keep:
                    kept.append(n)
                else:
                    break

        # 4. generic 保底席位：不参与相似度竞争，独立占用名额。
        #    用 capability_tags 做粗粒度场景过滤（命中则优先，不命中也保留少量）。
        generic_picked = self._pick_generic(goal, generic, limit=self._generic_slot)
        kept += [n for n in generic_picked if n not in kept]

        if not kept:
            logger.info(
                "[shortlist] no tool above min_score=%.2f for goal=%r, fallback to full",
                self._min_score, goal[:60],
            )
            return None

        logger.info(
            "[shortlist] kept %d (specific=%d, generic=%d) for goal=%r",
            len(kept), len(kept) - len(generic_picked), len(generic_picked), goal[:50],
        )

        if with_scores:
            score_map = dict(scores)
            return {
                n: (
                    {"meta": tools[n], "score": round(score_map.get(n, 0.0), 4)}
                    if n in score_map else
                    {"meta": tools[n], "score": 0.0, "generic": True}
                )
                for n in kept if n in tools
            }
        return {n: tools[n] for n in kept if n in tools}

    @staticmethod
    def _pick_generic(
        goal: str,
        generic: Dict[str, Any],
        limit: int,
    ) -> List[str]:
        """为 generic 工具挑选保底席位。

        generic 工具不按语义打分（它的描述天然与具体 goal 相似度低）。
        仅用 capability_tags 与 goal 做粗粒度命中：命中者优先，未命中者按注册顺序补位。
        """
        if not generic or limit <= 0:
            return []
        goal_low = (goal or "").lower()
        hit, rest = [], []
        for name, meta in generic.items():
            tags = getattr(meta, "capability_tags", ()) or ()
            if any(str(t).lower() in goal_low for t in tags):
                hit.append(name)
            else:
                rest.append(name)
        return (hit + rest)[:limit]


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


def select_tool_names(
    goal: str,
    registry: Any,
    *,
    failures: Any = None,
    mode: str = "agent",
    always_keep: Any = None,
    strategy: Optional[ShortlistStrategy] = None,
) -> Optional[List[str]]:
    """面向装配层的工具召回入口（新 engine 主链路使用）。

    职责：
        1. 从 registry 取全量 metadata，交给 ShortlistStrategy 做语义召回；
        2. 动态 top_k：失败工具越多，候选面越宽（max(8, 2*failed+3)）；
        3. 失败降权：近期失败过的工具乘以 0.5，不直接剔除；
        4. ask 模式：非 safe 工具降权 0.3（真正的过滤由 to_openai_tools 完成）；
        5. 强制保留元工具（如 read_tool_result，供回答阶段补读）；
        6. 任何异常 / 无召回结果 → 返回 None，调用方回退全量。

    返回 None 表示"不要用 shortlist 过滤"（全量），返回 list 表示入选工具名。
    """
    meta = registry.get_all_metadata() if hasattr(registry, "get_all_metadata") else {}
    if not goal or not meta:
        return None

    failed_names = {
        getattr(f, "tool_name", None) for f in (failures or [])
        if getattr(f, "tool_name", None)
    }
    top_k = max(8, 2 * len(failed_names) + 3)

    overrides: Dict[str, float] = {n: 0.5 for n in failed_names if n in meta}
    if mode == "ask":
        for n, m in meta.items():
            if getattr(m, "danger_level", "safe") != "safe":
                overrides[n] = 0.3

    strat = strategy or get_shortlist_strategy()
    try:
        picked = strat.shortlist(
            goal, meta,
            weight_overrides=overrides or None,
            top_k=top_k,
        )
    except Exception:
        logger.exception("[shortlist] select_tool_names failed; fallback to full")
        return None

    if not picked:
        return None

    names = list(picked.keys())
    for n in (always_keep or ()):
        if n in meta and n not in names:
            names.append(n)
    return names
