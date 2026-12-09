"""Test: ShortlistStrategy top_k / weight_overrides params."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from tools.semantics.index.strategies.shortlist import ShortlistStrategy


def _make_tools(n: int):
    out = {}
    for i in range(n):
        m = MagicMock()
        m.description = f"tool {i}"
        out[f"tool_{i}"] = m
    return out


def test_shortlist_accepts_top_k():
    strat = ShortlistStrategy(top_k=3)
    assert hasattr(strat, "shortlist")
    import inspect
    sig = inspect.signature(strat.shortlist)
    assert "top_k" in sig.parameters, f"shortlist should accept top_k, got {list(sig.parameters)}"
    assert "weight_overrides" in sig.parameters, "shortlist should accept weight_overrides"


def test_shortlist_module_level_passthrough():
    import importlib
    import inspect
    # strategies/__init__.py 把 shortlist 函数导出了，from ...strategies import shortlist
    # 拿到的是函数（不是模块），要 importlib 取模块
    mod = importlib.import_module("tools.semantics.index.strategies.shortlist")
    sig = inspect.signature(mod.shortlist)
    assert any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    ), f"module-level shortlist should accept **kwargs, got {list(sig.parameters)}"


# ═════════════════════════════════════════════════════════════
# 兼容壳链路（回归：薄壳曾吞掉 top_k / weight_overrides，且 deps 传 min_score=0.10）
# ═════════════════════════════════════════════════════════════

def test_tool_shortlister_forwards_kwargs():
    import inspect
    from tools.orchestration.tool_shortlister import ToolShortlister

    sig = inspect.signature(ToolShortlister.shortlist)
    for name in ("top_k", "weight_overrides", "with_scores"):
        assert name in sig.parameters, (
            f"ToolShortlister.shortlist should accept {name}, got {list(sig.parameters)}"
        )


def test_tool_shortlister_uses_tuned_default_min_score():
    from tools.orchestration.tool_shortlister import ToolShortlister
    from tools.semantics.index.strategies.shortlist import ShortlistStrategy

    sl = ToolShortlister()          # 不传 min_score
    assert sl._impl._min_score == ShortlistStrategy.DEFAULT_MIN_SCORE == 0.35, (
        f"default min_score should be tuned 0.35, got {sl._impl._min_score}"
    )


def test_deps_shortlister_not_lowered_to_0_10():
    """backend/deps.py 不应再把 min_score 覆盖成 0.10。"""
    import pathlib
    src = pathlib.Path(__file__).resolve().parents[1] / "backend" / "deps.py"
    text = src.read_text(encoding="utf-8")
    assert "min_score=0.10" not in text, (
        "deps.py should not override ShortlistStrategy min_score to 0.10"
    )
