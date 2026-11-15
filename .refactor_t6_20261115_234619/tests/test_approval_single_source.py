"""Approval single source of truth: SqliteApprovalCoordinator.

Same semantics as the removed ApprovalStore tests, ported to the
coordinator API (request/decide/consume/validate_grant).
"""
from __future__ import annotations

import asyncio
import tempfile
import time

import pytest

from core.contracts import RunContext, ToolIntent
from core.tools.execution.approval_coordinator import SqliteApprovalCoordinator


def _ctx(task="t1", session="s1"):
    return RunContext(task_id=task, session_id=session, mode="agent")


def _intent(params=None):
    return ToolIntent(call_id="c", name="write_file", params=params or {"file_path": "a.txt"})


def _coordinator(ttl=60):
    db = tempfile.mktemp(suffix=".db")
    return SqliteApprovalCoordinator(db_path=db, ttl_seconds=ttl)


def test_decide_once():
    co = _coordinator()
    ctx = _ctx()
    rec = asyncio.run(co.request(_intent(), ctx))
    assert asyncio.run(co.decide(rec.approval_id, "s1", "allow")) is True
    assert asyncio.run(co.decide(rec.approval_id, "s1", "allow")) is False
    assert asyncio.run(co.decide(rec.approval_id, "s1", "deny")) is False


def test_wrong_session_rejected():
    co = _coordinator()
    ctx = _ctx()
    rec = asyncio.run(co.request(_intent(), ctx))
    assert asyncio.run(co.decide(rec.approval_id, "s2", "allow")) is False
    assert asyncio.run(co.decide(rec.approval_id, "s1", "allow")) is True


def test_consume_before_decide_fails():
    co = _coordinator()
    ctx = _ctx()
    rec = asyncio.run(co.request(_intent(), ctx))
    assert asyncio.run(co.consume(rec.approval_id, ctx)) is None


def test_consume_after_allow_passes():
    co = _coordinator()
    ctx = _ctx()
    rec = asyncio.run(co.request(_intent(), ctx))
    asyncio.run(co.decide(rec.approval_id, "s1", "allow"))
    grant = asyncio.run(co.consume(rec.approval_id, ctx))
    assert grant is not None
    assert asyncio.run(co.validate_grant(grant, _intent(), ctx)) is True


def test_consume_after_deny_fails():
    co = _coordinator()
    ctx = _ctx()
    rec = asyncio.run(co.request(_intent(), ctx))
    asyncio.run(co.decide(rec.approval_id, "s1", "deny"))
    assert asyncio.run(co.consume(rec.approval_id, ctx)) is None


def test_validate_params_mismatch_fails():
    co = _coordinator()
    ctx = _ctx()
    rec = asyncio.run(co.request(_intent({"file_path": "a.txt"}), ctx))
    asyncio.run(co.decide(rec.approval_id, "s1", "allow"))
    grant = asyncio.run(co.consume(rec.approval_id, ctx))
    tampered = _intent({"file_path": "b.txt"})
    assert asyncio.run(co.validate_grant(grant, tampered, ctx)) is False


def test_validate_expired_fails():
    co = _coordinator(ttl=1)
    ctx = _ctx()
    rec = asyncio.run(co.request(_intent(), ctx))
    asyncio.run(co.decide(rec.approval_id, "s1", "allow"))
    time.sleep(1.1)
    assert asyncio.run(co.consume(rec.approval_id, ctx)) is None


def test_task_mismatch_fails():
    co = _coordinator()
    ctx1 = _ctx(task="t1", session="s1")
    rec = asyncio.run(co.request(_intent(), ctx1))
    asyncio.run(co.decide(rec.approval_id, "s1", "allow"))
    ctx2 = _ctx(task="t2", session="s1")
    assert asyncio.run(co.consume(rec.approval_id, ctx2)) is None


def test_allow_always_grants_persistent_permission():
    co = _coordinator()
    ctx = _ctx()
    rec = asyncio.run(co.request(_intent(), ctx))
    assert asyncio.run(co.decide(rec.approval_id, "s1", "allow-always")) is True
    assert co.is_always_allowed("s1", "write_file") is True
    assert co.is_always_allowed("s2", "write_file") is False
