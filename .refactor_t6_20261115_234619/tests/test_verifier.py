"""T5 verifier 单测：ArtifactVerifier。"""
from __future__ import annotations

import os
import time

import pytest

from core.contracts import RunContext, ToolIntent, ToolOutcome, ToolStatus, ChatMessage
from core.task.verifier import ArtifactVerifier, NullVerifier


class _Art:
    def __init__(self, path, size=0):
        self.path = path
        self.size = size


def _ctx(workspace=None, start_time=0.0):
    return RunContext(
        task_id="t", session_id="s", mode="agent",
        messages=[ChatMessage(role="user", content="do it")],
        workspace=tuple(workspace or []),
        started_at=start_time,
    )


def _outcome_with_artifacts(paths):
    intent = ToolIntent(call_id="c1", name="write_file", params={})
    return ToolOutcome(
        intent, ToolStatus.SUCCESS, result={}, rendered="ok",
        artifacts=tuple(_Art(p) for p in paths),
    )


class TestNullVerifier:
    def test_always_true(self):
        v = NullVerifier()
        assert v.check(_ctx(), None) == (True, "")


class TestArtifactVerifier:
    def test_no_last_returns_true(self):
        v = ArtifactVerifier()
        ok, _ = v.check(_ctx(), None)
        assert ok is True

    def test_no_artifacts_returns_true(self):
        v = ArtifactVerifier()
        last = ToolOutcome(
            ToolIntent(call_id="c", name="read_file", params={}),
            ToolStatus.SUCCESS, result={}, rendered="ok",
        )
        ok, _ = v.check(_ctx(), last)
        assert ok is True

    def test_no_workspace_returns_true(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        last = _outcome_with_artifacts([str(f)])
        ok, _ = ArtifactVerifier().check(_ctx(workspace=[]), last)
        assert ok is True

    def test_artifact_outside_workspace(self, tmp_path):
        ws = tmp_path / "ws"; ws.mkdir()
        outside = tmp_path / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        last = _outcome_with_artifacts([str(outside)])
        ok, reason = ArtifactVerifier().check(_ctx(workspace=[str(ws)]), last)
        assert ok is False
        assert "不在 workspace" in reason

    def test_artifact_missing(self, tmp_path):
        last = _outcome_with_artifacts([str(tmp_path / "not_exist.txt")])
        ok, reason = ArtifactVerifier().check(_ctx(workspace=[str(tmp_path)]), last)
        assert ok is False
        assert "不存在" in reason

    def test_artifact_zero_size(self, tmp_path):
        f = tmp_path / "empty.txt"
        f.write_text("", encoding="utf-8")
        last = _outcome_with_artifacts([str(f)])
        ok, reason = ArtifactVerifier().check(_ctx(workspace=[str(tmp_path)]), last)
        assert ok is False
        assert "大小为 0" in reason

    def test_artifact_mtime_older_than_task(self, tmp_path):
        f = tmp_path / "old.txt"
        f.write_text("x", encoding="utf-8")
        last = _outcome_with_artifacts([str(f)])
        ctx = _ctx(workspace=[str(tmp_path)], start_time=time.time() + 3600)
        ok, reason = ArtifactVerifier().check(ctx, last)
        assert ok is False
        assert "mtime 早于任务开始" in reason

    def test_artifact_valid(self, tmp_path):
        f = tmp_path / "ok.txt"
        f.write_text("hello", encoding="utf-8")
        last = _outcome_with_artifacts([str(f)])
        ctx = _ctx(workspace=[str(tmp_path)], start_time=time.time() - 10)
        ok, reason = ArtifactVerifier().check(ctx, last)
        assert ok is True, reason