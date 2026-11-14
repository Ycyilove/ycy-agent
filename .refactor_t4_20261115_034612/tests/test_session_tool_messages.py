"""Session tool-message roundtrip tests."""
import json
import tempfile

from core.memory.session import SessionMemory


def test_add_tool_message_and_read_back():
    db = tempfile.mktemp(suffix=".db")
    mem = SessionMemory(db_path=db)
    sid = mem.create_session("t")
    mem.add_message(sid, "user", "hi")
    mem.add_message(
        sid, "tool", "result-payload",
        tool_call_id="c1", tool_name="write_file",
        tool_calls=[{"id": "c1", "name": "write_file", "arguments": "{}"}],
    )
    ctx = mem.get_conversation_context(sid, 10)
    assert len(ctx) == 2
    tool_row = ctx[-1]
    assert tool_row["role"] == "tool"
    assert tool_row["tool_call_id"] == "c1"
    assert tool_row["tool_name"] == "write_file"
    assert isinstance(tool_row["tool_calls"], list)
    assert tool_row["tool_calls"][0]["name"] == "write_file"


def test_update_task_snapshot_roundtrip():
    db = tempfile.mktemp(suffix=".db")
    mem = SessionMemory(db_path=db)
    sid = mem.create_session("t")
    mem.create_task({"task_id": "t1", "session_id": sid, "title": "x"})
    snap = {"task_id": "t1", "messages": [], "step_index": 3}
    assert mem.update_task_snapshot("t1", snap) is True
    with mem._get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT state_json FROM tasks WHERE task_id = ?", ("t1",))
        row = cur.fetchone()
        assert row["state_json"]
        assert json.loads(row["state_json"])["step_index"] == 3