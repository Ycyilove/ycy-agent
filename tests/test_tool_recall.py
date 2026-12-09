"""工具召回链路回归测试（新 engine 主链路）。

覆盖：
    1. select_tool_names 动态 top_k（失败越多候选面越宽）
    2. 失败工具降权（0.5）
    3. ask 模式非 safe 工具降权（0.3）
    4. 异常 / 无召回 → None（调用方回退全量）
    5. always_keep 元工具强制保留
"""
from types import SimpleNamespace

from tools.discovery.semantics.index.strategies.shortlist import (
    select_tool_names,
)


class _Meta:
    def __init__(self, name, danger="safe"):
        self.name = name
        self.description = name
        self.capability_tags = ()
        self.generality = "specific"
        self.danger_level = danger


class _Registry:
    def __init__(self, metas):
        self._m = {m.name: m for m in metas}

    def get_all_metadata(self):
        return self._m


class _SpyStrategy:
    """记录调用参数，返回前 top_k 个工具名。"""

    def __init__(self, result=None, raise_exc=False):
        self.result = result
        self.raise_exc = raise_exc
        self.last_kwargs = None

    def shortlist(self, goal, tools, **kwargs):
        self.last_kwargs = kwargs
        if self.raise_exc:
            raise RuntimeError("boom")
        if self.result is not None:
            return self.result
        return dict(list(tools.items())[: kwargs.get("top_k", 8)])


def _reg():
    return _Registry([
        _Meta(f"tool{i}") for i in range(6)
    ] + [_Meta("danger_tool", danger="high")])


def test_dynamic_top_k_expands_with_failures():
    reg = _reg()
    strat = _SpyStrategy()
    select_tool_names(
        "生成一个表格", reg,
        failures=[], strategy=strat,
    )
    assert strat.last_kwargs["top_k"] == 8

    failures = [SimpleNamespace(tool_name=f"tool{i}") for i in range(3)]
    select_tool_names(
        "生成一个表格", reg,
        failures=failures, strategy=strat,
    )
    # max(8, 2*3+3) = 9
    assert strat.last_kwargs["top_k"] == 9


def test_failed_tools_downweighted():
    reg = _reg()
    strat = _SpyStrategy()
    select_tool_names(
        "x", reg,
        failures=[SimpleNamespace(tool_name="tool0")],
        strategy=strat,
    )
    assert strat.last_kwargs["weight_overrides"]["tool0"] == 0.5


def test_ask_mode_downweights_non_safe():
    reg = _reg()
    strat = _SpyStrategy()
    select_tool_names("x", reg, mode="ask", strategy=strat)
    assert strat.last_kwargs["weight_overrides"]["danger_tool"] == 0.3
    assert "tool0" not in (strat.last_kwargs["weight_overrides"] or {})


def test_exception_and_empty_fallback_to_none():
    reg = _reg()
    assert select_tool_names("x", reg, strategy=_SpyStrategy(raise_exc=True)) is None
    assert select_tool_names("x", reg, strategy=_SpyStrategy(result={})) is None
    # 无 goal 也回退
    assert select_tool_names("", reg, strategy=_SpyStrategy()) is None


def test_always_keep_forced():
    reg = _Registry([_Meta("read_tool_result"), _Meta("a"), _Meta("b")])
    strat = _SpyStrategy(result={"a": _Meta("a")})
    names = select_tool_names(
        "x", reg, always_keep=("read_tool_result",), strategy=strat,
    )
    assert "a" in names
    assert "read_tool_result" in names
