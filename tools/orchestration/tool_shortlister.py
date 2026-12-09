"""工具筛选器（兼容壳）：委托给 tools/semantics/index/strategies/shortlist。

2026-12-09 架构修复：
    - 原薄壳 shortlist() 只接受 (goal, tools)，decision.py 传入的
      top_k / weight_overrides 会触发 TypeError，被 `except TypeError`
      静默吞掉 → 动态 top_k、scene 降权、_recent_insufficient 降权全部失效。
    - 现在透传全部参数；min_score 默认 None，交给策略层使用调优值。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


class ToolShortlister:
    """goal → top-k 工具。委托给 ShortlistStrategy。"""

    def __init__(
        self,
        model_name: str = "BAAI/bge-small-zh-v1.5",
        top_k: int = 8,
        min_score: Optional[float] = None,
        min_keep: int = 3,
    ):
        from tools.semantics.index.strategies.shortlist import ShortlistStrategy

        self._impl = ShortlistStrategy(
            model_name=model_name,
            top_k=top_k,
            min_score=min_score,
            min_keep=min_keep,
        )

    def warmup(self) -> None:
        """预热：加载模型 + 编码一个占位串。失败静默。"""
        try:
            from tools.semantics.index.encoder import encode_texts
            encode_texts(["warmup"])
            logger.info("[shortlist] warmed up")
        except Exception:
            logger.exception("[shortlist] warmup failed")

    def shortlist(
        self,
        goal: str,
        tools: Dict[str, Any],
        *,
        top_k: Optional[int] = None,
        weight_overrides: Optional[Dict[str, float]] = None,
        with_scores: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """透传参数到 ShortlistStrategy（top_k / weight_overrides / with_scores）。"""
        return self._impl.shortlist(
            goal,
            tools,
            top_k=top_k,
            weight_overrides=weight_overrides,
            with_scores=with_scores,
        )


__all__ = ["ToolShortlister"]
