"""Tests for SqliteApprovalCoordinator (request/decide/consume/validate)."""
import asyncio
import os
import tempfile

from core.contracts import ToolIntent, RunContext
from core.tools.execution.approval_coordinator import SqliteApprovalCoordinator


def _ctx(task="t", session="s"):
    return RunContext(task_id=task, session_id=session, mode="agent")


def _intent(name="write_file", params=None):
    return ToolIntent(call_id="c", name=name, params=params or {"file_path": "a"})


def test_request_and_validate():
    db = tempfile.mktemp(suffix=".db")
    co = SqliteApprovalCoordinator(db_path=db)
    ctx = _ctx()
    intent = _intent()
    rec = asyncio.run(co.request(intent, ctx))
    assert rec.approval_id
    ok = asyncio.run(co.decide(rec.approval_id, "s", "allow"))
    assert ok is True
    grant = asyncio.run(co.consume(rec.approval_id, ctx))
    assert grant is not None
    assert asyncio.run(co.validate_grant(grant, intent, ctx)) is True


def test_validate_fails_on_params_mismatch():
    db = tempfile.mktemp(suffix=".db")
    co = SqliteApprovalCoordinator(db_path=db)
    ctx = _ctx()
    intent = _intent(params={"file_path": "a"})
    rec = asyncio.run(co.request(intent, ctx))
    asyncio.run(co.decide(rec.approval_id, "s", "allow"))
    grant = asyncio.run(co.consume(rec.approval_id, ctx))
    tampered = _intent(params={"file_path": "b"})
    assert asyncio.run(co.validate_grant(grant, tampered, ctx)) is False


def test_validate_fails_on_session_mismatch():
    db = tempfile.mktemp(suffix=".db")
    co = SqliteApprovalCoordinator(db_path=db)
    ctx = _ctx(session="s1")
    intent = _intent()
    rec = asyncio.run(co.request(intent, ctx))
    asyncio.run(co.decide(rec.approval_id, "s1", "allow"))
    grant = asyncio.run(co.consume(rec.approval_id, ctx))
    other = _ctx(session="s2")
    assert asyncio.run(co.validate_grant(grant, intent, other)) is False


def test_second_decide_rejected():
    db = tempfile.mktemp(suffix=".db")
    co = SqliteApprovalCoordinator(db_path=db)
    ctx = _ctx()
    rec = asyncio.run(co.request(_intent(), ctx))
    assert asyncio.run(co.decide(rec.approval_id, "s", "allow")) is True
    assert asyncio.run(co.decide(rec.approval_id, "s", "deny")) is False