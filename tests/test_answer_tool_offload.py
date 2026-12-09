"""回答层工具化补读回归测试。

覆盖：
    1. 大结果 → 落盘 + rendered 含 result_id/handle + read_tool_result 指引
    2. 小结果 → 不落盘（inline），原样返回
    3. 落盘后 read_tool_result 可按 result_id 读回完整内容
    4. search_knowledge 大结果 → 摘要按文件采样
"""
import json

from core.contracts import (
    RunContext, ChatMessage, ToolIntent, ToolOutcome, ToolStatus,
)
from core.tools.execution.gateway import _offload_if_large


def _ctx(task_id="task-offload-test"):
    return RunContext(
        task_id=task_id, session_id="s", mode="agent",
        messages=[ChatMessage(role="user", content="查一下")],
        step_index=3,
    )


def _outcome(payload):
    return ToolOutcome(
        ToolIntent(call_id="c1", name="some_tool", params={}),
        ToolStatus.SUCCESS, result=payload,
    )


def test_large_result_offloaded_with_handle():
    payload = {"data": ["x" * 100 for _ in range(200)]}  # ~20k chars
    out = _offload_if_large(_outcome(payload), _ctx(), max_inline_tokens=200)
    assert out.rendered is not None
    assert "result_id" in out.rendered
    assert "read_tool_result" in out.rendered
    assert "已卸载" in out.rendered
    # result 本体没有被删（完整内容仍在 outcome 里）
    assert out.result == payload


def test_small_result_stays_inline():
    out = _offload_if_large(
        _outcome({"ok": 1}), _ctx(), max_inline_tokens=200,
    )
    assert out.rendered is None


def test_offloaded_payload_can_be_read_back():
    from core.task.tool_result_store import (
        load_tool_result, find_result_path,
    )
    from tools.builtin.meta import read_tool_result, set_task_context

    payload = {"key": "value" * 500}
    out = _offload_if_large(_outcome(payload), _ctx("task-readback"), max_inline_tokens=100)
    assert out.rendered is not None
    # 提取 result_id
    import re
    m = re.search(r"result_id:\s*(tr-[0-9a-z-]+)", out.rendered)
    assert m, out.rendered
    result_id = m.group(1)

    # full payload stored
    stored = load_tool_result("task-readback", result_id)
    assert stored == payload
    assert find_result_path("task-readback", result_id)

    # read_tool_result API（char page）
    set_task_context("task-readback")
    try:
        got = read_tool_result(result_id=result_id, char_limit=50)
        assert got["success"] is True
        assert got["total_chars"] > 50
        assert len(got["content"]) <= 50
    finally:
        set_task_context("")


def test_search_knowledge_offload_summary():
    payload = {
        "query": "test",
        "chunks": [
            {"filename": "a.pdf", "text": "content A " * 100},
            {"filename": "b.pdf", "text": "content B " * 100},
        ],
    }
    big = _outcome(payload)
    big = ToolOutcome(
        ToolIntent(call_id="c2", name="search_knowledge", params={}),
        ToolStatus.SUCCESS, result=payload,
    )
    out = _offload_if_large(big, _ctx("task-sk"), max_inline_tokens=150)
    assert "内容摘要" in out.rendered
    assert "a.pdf" in out.rendered or "chunk" in out.rendered.lower()
