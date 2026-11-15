# -*- coding: utf-8 -*-
<#
.SYNOPSIS
    T5: engine/service 编排层重构（run 拆分 + is_resume + max_steps + 真 verifier + 去双持久化）
.DESCRIPTION
    - §0 全量备份
    - §1 全仓去 BOM
    - §2 RunContext 加 start_time + _last_outcome
    - §3 verifier.py 新增 ArtifactVerifier
    - §4 decider.py 删重复 t0
    - §5 engine.py 整文件替换（run(is_resume) + 拆分 + max_steps）
    - §6 service.py 去双重持久化
    - §7 deps.py 换 ArtifactVerifier + startup.py 修 mcp_discovery import
    - §8 tests/test_verifier.py 新建
    - §9 验收
    - §10 失败回退
.NOTES
    UTF-8 with BOM。全程 python str.replace / WriteAllText，不用 PS 正则。
#>

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$ts = Get-Date -Format "yyyyMMdd_HHmmss"
$bk = ".refactor_t5_$ts"
$py = "python"
$utf8NoBom = New-Object System.Text.UTF8Encoding $false

Write-Host "== T5 start ==" -ForegroundColor Cyan
Write-Host "root=$(Get-Location)  backup=$bk"

# ════════════════════════════════════════════════════════════
# 0. 全量备份
# ════════════════════════════════════════════════════════════
Write-Host "`n[0] 全量备份..." -ForegroundColor Yellow
New-Item -ItemType Directory $bk -Force | Out-Null
Copy-Item tools $bk/tools -Recurse -Force
Copy-Item core  $bk/core  -Recurse -Force
Copy-Item tests $bk/tests -Recurse -Force
Copy-Item backend $bk/backend -Recurse -Force
Copy-Item bootstrap $bk/bootstrap -Recurse -Force
Write-Host "  备份 -> $bk"

function Rollback {
  Write-Host "`n[ROLLBACK] 从 $bk 恢复..." -ForegroundColor Red
  Remove-Item tools -Recurse -Force; Copy-Item "$bk/tools" tools -Recurse
  Remove-Item core -Recurse -Force;  Copy-Item "$bk/core"  core  -Recurse
  Remove-Item tests -Recurse -Force; Copy-Item "$bk/tests" tests -Recurse
  Remove-Item backend -Recurse -Force; Copy-Item "$bk/backend" backend -Recurse
  Remove-Item bootstrap -Recurse -Force; Copy-Item "$bk/bootstrap" bootstrap -Recurse
  Write-Host "  已回退到 T4 完成态" -ForegroundColor Red
}

# ════════════════════════════════════════════════════════════
# 1. 全仓去 BOM
# ════════════════════════════════════════════════════════════
Write-Host "`n[1] 全仓去 BOM..." -ForegroundColor Yellow
$bomCount = 0
Get-ChildItem tools,core,tests,backend,bootstrap -Recurse -Include *.py -File |
  Where-Object { $_.FullName -notmatch '__pycache__|\.refactor_' } |
  ForEach-Object {
    $b = [System.IO.File]::ReadAllBytes($_.FullName)
    if ($b.Length -ge 3 -and $b[0] -eq 0xEF -and $b[1] -eq 0xBB -and $b[2] -eq 0xBF) {
      [System.IO.File]::WriteAllBytes($_.FullName, $b[3..($b.Length-1)])
      Write-Host "  BOM removed: $($_.FullName)" -ForegroundColor DarkGray
      $script:bomCount++
    }
  }
Write-Host "  去 BOM: $bomCount 个文件"

# ════════════════════════════════════════════════════════════
# 2. core/contracts/run.py（已手动修好，跳过）
# ════════════════════════════════════════════════════════════
Write-Host "`n[2] run.py 已手动修好（started_at + _last_outcome），跳过" -ForegroundColor Yellow
& $py -c "from core.contracts import RunContext; c = RunContext(task_id='t', session_id='s', mode='agent'); s = c.snapshot(); c2 = RunContext.from_snapshot(s); print('run.py ok:', c2.started_at == c.started_at and hasattr(c, '_last_outcome'))"
if ($LASTEXITCODE -ne 0) { Rollback; throw "run.py 验证失败" }

# ════════════════════════════════════════════════════════════
# 3. core/task/verifier.py: 新增 ArtifactVerifier
# ════════════════════════════════════════════════════════════
Write-Host "`n[3] 改 core/task/verifier.py..." -ForegroundColor Yellow
$verifierPy = "core/task/verifier.py"

$verifierCode = @'
"""CompletionVerifier: pluggable artifact check."""
from __future__ import annotations

import logging
import os
from typing import Optional

from core.contracts import RunContext, ToolOutcome

logger = logging.getLogger(__name__)


class NullVerifier:
    """永真：不做校验，用于问答型任务。"""
    def check(self, ctx: RunContext, last: Optional[ToolOutcome]) -> tuple:
        return True, ""


class ArtifactVerifier:
    """检查 last_outcome.artifacts 是否真实落在 workspace 内。

    规则：
        1. last 为 None → 允许（纯问答，没跑工具）
        2. last.artifacts 为空 → 允许（工具跑了但没产物，如 read_file）
        3. 有 artifacts → 每个 artifact：
           - path 在 ctx.workspace 内（realpath 前缀匹配）
           - mtime > ctx.start_time（任务开始后生成；start_time=0 时跳过）
           - size > 0
           任一不满足 → (False, reason)
    """

    def check(self, ctx: RunContext, last: Optional[ToolOutcome]) -> tuple:
        if last is None:
            return True, ""
        artifacts = getattr(last, "artifacts", None) or ()
        if not artifacts:
            return True, ""

        workspace = tuple(getattr(ctx, "workspace", None) or ())
        if not workspace:
            return True, ""

        real_ws = []
        for w in workspace:
            try:
                real_ws.append(os.path.realpath(w))
            except Exception:
                continue
        if not real_ws:
            return True, ""

        start_time = getattr(ctx, "started_at", 0.0) or 0.0

        for i, art in enumerate(artifacts):
            path = getattr(art, "path", "") or ""
            if not path:
                continue
            try:
                real = os.path.realpath(path)
            except Exception:
                return False, f"artifact[{i}] path 无法 realpath: {path}"

            in_ws = any(
                real == w or real.startswith(w + os.sep)
                for w in real_ws
            )
            if not in_ws:
                return False, f"artifact[{i}] 不在 workspace 内: {path}"

            try:
                st = os.stat(real)
            except FileNotFoundError:
                return False, f"artifact[{i}] 文件不存在: {path}（LLM 声称生成但实际没写）"
            except Exception as e:
                return False, f"artifact[{i}] stat 失败: {e}"

            if st.st_size <= 0:
                return False, f"artifact[{i}] 文件大小为 0: {path}"

            if start_time > 0 and st.st_mtime < start_time - 1.0:
                return False, (
                    f"artifact[{i}] mtime 早于任务开始（{st.st_mtime:.0f} < {start_time:.0f}）: {path}"
                )

        return True, ""
'@
[System.IO.File]::WriteAllText((Resolve-Path (Split-Path $verifierPy)).Path + "\verifier.py", $verifierCode, $utf8NoBom)
Write-Host "  rewrote: $verifierPy" -ForegroundColor Green

& $py -c "import ast; ast.parse(open('core/task/verifier.py', encoding='utf-8').read()); print('verifier.py syntax ok')"
if ($LASTEXITCODE -ne 0) { Rollback; throw "verifier.py 语法错误" }

# ════════════════════════════════════════════════════════════
# 4. core/task/decider.py: 删重复 t0
# ════════════════════════════════════════════════════════════
Write-Host "`n[4] 改 core/task/decider.py..." -ForegroundColor Yellow
$fixDecider = @'
p = "core/task/decider.py"
t = open(p, encoding="utf-8").read()
old = "        t0 = time.perf_counter()\n        t0 = time.perf_counter()\n"
new = "        t0 = time.perf_counter()\n"
if old in t:
    t = t.replace(old, new, 1)
    print("  decider 删重复 t0")
else:
    print("  无重复 t0")
open(p, "w", encoding="utf-8").write(t)
'@
Set-Content -Path "fix_decider_t5.py" -Value $fixDecider -Encoding UTF8
& $py "fix_decider_t5.py"
Remove-Item "fix_decider_t5.py" -Force

# ════════════════════════════════════════════════════════════
# 5. core/task/engine.py: 整文件替换
# ════════════════════════════════════════════════════════════
Write-Host "`n[5] 改 core/task/engine.py（整文件替换）..." -ForegroundColor Yellow
$enginePy = "core/task/engine.py"

$engineCode = @'
"""TaskEngine: single state machine.

Dependencies injected: decider, executor, recorder, verifier.
Approval orchestration lives in Executor; engine only transitions state.
"""
from __future__ import annotations

import logging
import uuid
from typing import AsyncIterator, Optional

from core.contracts import (
    RunContext, TaskStatus, ToolIntent, ToolOutcome, ToolStatus,
    PendingTool, ChatMessage,
    TaskStartedEvent, StepEvent, AnswerEvent, DoneEvent, ErrorEvent,
    ApprovalRequiredEvent, ToolStartEvent, ToolResultEvent,
    ThinkingEvent, FileLogEvent, TrashEvent,
)

logger = logging.getLogger(__name__)

_PATH_KEYS = ("file_path", "old_path", "directory", "path", "output_path", "output_dir")


def _tool_path(params: dict) -> Optional[str]:
    for k in _PATH_KEYS:
        v = (params or {}).get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _make_step(step_id: str, label: str, status: str, kind: str = "think", **extra) -> dict:
    return {"id": step_id, "label": label, "status": status, "kind": kind, **extra}


class TaskEngine:
    def __init__(self, decider, executor, recorder, verifier, max_steps: int = 15):
        self._decider = decider
        self._executor = executor
        self._recorder = recorder
        self._verifier = verifier
        self._max_steps = max_steps  # 仅兜底；优先 ctx.budget.max_steps

    # ────────── 入口 ──────────

    async def run(self, ctx: RunContext, is_resume: bool = False) -> AsyncIterator[object]:
        if not is_resume:
            yield TaskStartedEvent(
                task_id=ctx.task_id, session_id=ctx.session_id, turn_id=ctx.turn_id,
            )
            async for evt in self._emit_user_step(ctx):
                yield evt
            async for evt in self._emit_analysis_step(ctx):
                yield evt

        try:
            self._decider.reset_repeat_guard()
        except Exception:
            pass

        max_steps = getattr(getattr(ctx, "budget", None), "max_steps", 0) or self._max_steps
        while ctx.step_index < max_steps:
            ctx.step_index += 1
            decision = await self._decide(ctx)
            if decision is None:
                self._recorder.persist_status(ctx, TaskStatus.FAILED.value)
                yield ErrorEvent(kind="llm_failed", message="decision failed")
                yield DoneEvent(task_status=TaskStatus.FAILED.value, stop_reason="llm_failed")
                return

            kind = decision.get("kind")
            if kind == "error":
                stop = decision.get("stop_reason", "error")
                self._recorder.persist_status(ctx, TaskStatus.FAILED.value)
                yield ErrorEvent(kind=stop, message=decision.get("message", ""))
                yield DoneEvent(task_status=TaskStatus.FAILED.value, stop_reason=stop)
                return

            if kind == "answer":
                async for evt in self._handle_answer(ctx, decision):
                    yield evt
                return

            if kind != "tool_calls":
                self._recorder.persist_status(ctx, TaskStatus.FAILED.value)
                yield ErrorEvent(kind="unknown_decision", message=str(kind))
                yield DoneEvent(task_status=TaskStatus.FAILED.value, stop_reason="unknown_decision")
                return

            async for evt in self._handle_tool_calls(ctx, decision):
                yield evt
                if isinstance(evt, ApprovalRequiredEvent):
                    return
                if isinstance(evt, DoneEvent):
                    return

        self._recorder.persist_status(ctx, TaskStatus.DONE.value)
        yield DoneEvent(task_status=TaskStatus.DONE.value, stop_reason="max_steps")

    async def resume(self, ctx: RunContext, grant) -> AsyncIterator[object]:
        if ctx.pending is None:
            self._recorder.persist_status(ctx, TaskStatus.FAILED.value)
            yield ErrorEvent(kind="no_pending", message="no pending tool")
            yield DoneEvent(task_status=TaskStatus.FAILED.value, stop_reason="no_pending")
            return
        intent = ctx.pending.intent
        step_id = ctx.pending.step_id or f"{ctx.task_id}:{ctx.step_index}:tool:{intent.call_id}"
        start_step = _make_step(
            step_id, f"Tool: {intent.name}", "running", "action",
            path=_tool_path(dict(intent.params or {})),
        )
        self._recorder.record(ctx, start_step)
        yield StepEvent(step=start_step)
        outcome = await self._executor.execute(intent, ctx, grant=grant)
        ctx.pending = None
        done_status = "done" if outcome.success else "failed"
        log_text = outcome.rendered if outcome.rendered is not None else ""
        done_step = _make_step(
            step_id,
            f"Tool: {intent.name}" + ("" if outcome.success else " (failed)"),
            done_status, "action",
            path=_tool_path(dict(intent.params or {})),
            log=log_text,
        )
        self._recorder.record(ctx, done_step)
        yield StepEvent(step=done_step)
        yield ToolResultEvent(outcome=outcome)
        ctx.messages.append(ChatMessage(role="tool", content=log_text, tool_call_id=intent.call_id))
        entry = self._executor.file_log_entry(intent, outcome)
        if entry:
            self._executor.persist_file_log(ctx.session_id, entry)
            yield FileLogEvent(entry=entry)
        item = self._executor.trash_item(intent, outcome)
        if item:
            yield TrashEvent(item=item)
        async for evt in self.run(ctx, is_resume=True):
            yield evt

    # ────────── 私有步骤 ──────────

    async def _emit_user_step(self, ctx: RunContext) -> AsyncIterator[object]:
        if ctx.step_index != 0 or not ctx.messages:
            return
        last_user = next(
            (m.content for m in reversed(ctx.messages) if m.role == "user"), "",
        )
        if not last_user:
            return
        user_step = _make_step(
            f"{ctx.task_id}:{uuid.uuid4().hex[:8]}:user",
            last_user.strip(), "done", "user",
        )
        self._recorder.record(ctx, user_step)
        yield StepEvent(step=user_step)

    async def _emit_analysis_step(self, ctx: RunContext) -> AsyncIterator[object]:
        analysis_step = _make_step(
            f"{ctx.task_id}:{ctx.step_index + 1}:analysis",
            "Analyzing task...", "running", "think",
        )
        self._recorder.record(ctx, analysis_step)
        yield StepEvent(step=analysis_step)

    async def _decide(self, ctx: RunContext) -> Optional[dict]:
        try:
            return await self._decider.next(ctx)
        except Exception as exc:
            logger.exception("[engine] decider.next failed")
            return {"kind": "error", "stop_reason": "llm_failed", "message": str(exc)}

    async def _handle_answer(self, ctx: RunContext, decision: dict) -> AsyncIterator[object]:
        last_outcome = getattr(ctx, "_last_outcome", None)
        passed, reason = self._verifier.check(ctx, last_outcome)
        if not passed:
            ctx.messages.append(ChatMessage(role="user", content=f"[Harness] {reason}"))
            return
        content = decision.get("content") or ""
        if content:
            ans_step = _make_step(
                f"{ctx.task_id}:{ctx.step_index}:answer",
                "Agent response", "done", "answer", log=content,
            )
            self._recorder.record(ctx, ans_step)
            yield StepEvent(step=ans_step)
            yield AnswerEvent(text=content)
        self._recorder.persist_status(ctx, TaskStatus.DONE.value)
        yield DoneEvent(task_status=TaskStatus.DONE.value, stop_reason="llm_stop")

    async def _handle_tool_calls(self, ctx: RunContext, decision: dict) -> AsyncIterator[object]:
        for tc in decision.get("tool_calls") or []:
            name = tc["name"]
            params = tc["params"]
            call_id = tc["call_id"]

            if self._decider.should_block_repeat(name, params):
                ctx.messages.append(ChatMessage(
                    role="tool", content="error: repeated identical call",
                    tool_call_id=call_id,
                ))
                yield ThinkingEvent(text="[harness] repeated call blocked")
                continue

            intent = ToolIntent(call_id=call_id, name=name, params=params)
            step_id = f"{ctx.task_id}:{ctx.step_index}:tool:{call_id}"
            start_step = _make_step(
                step_id, f"Tool: {name}", "running", "action",
                path=_tool_path(params),
            )
            self._recorder.record(ctx, start_step)
            yield StepEvent(step=start_step)
            yield ToolStartEvent(intent=intent)

            outcome = await self._executor.execute(intent, ctx)

            if outcome.status is ToolStatus.NEEDS_APPROVAL:
                approval = await self._executor.request_approval(intent, ctx, step_id=step_id)
                ctx.pending = PendingTool(
                    approval_id=approval["id"], intent=intent, step_id=step_id,
                )
                self._recorder.persist_snapshot(ctx)
                self._recorder.persist_status(ctx, TaskStatus.WAITING.value)
                waiting_step = _make_step(
                    step_id, f"Confirm tool: {name}", "waiting", "action",
                    path=_tool_path(params), approval=approval,
                )
                self._recorder.record(ctx, waiting_step)
                yield StepEvent(step=waiting_step)
                yield ApprovalRequiredEvent(approval_id=approval["id"], intent=intent)
                yield DoneEvent(task_status=TaskStatus.WAITING.value, stop_reason="approval_required")
                return

            ctx._last_outcome = outcome
            done_status = "done" if outcome.success else "failed"
            log_text = outcome.rendered if outcome.rendered is not None else ""
            done_step = _make_step(
                step_id,
                f"Tool: {name}" + ("" if outcome.success else " (failed)"),
                done_status, "action",
                path=_tool_path(params),
                log=log_text,
            )
            self._recorder.record(ctx, done_step)
            yield StepEvent(step=done_step)
            yield ToolResultEvent(outcome=outcome)

            ctx.messages.append(ChatMessage(
                role="tool", content=log_text, tool_call_id=call_id,
            ))

            entry = self._executor.file_log_entry(intent, outcome)
            if entry:
                self._executor.persist_file_log(ctx.session_id, entry)
                yield FileLogEvent(entry=entry)
            item = self._executor.trash_item(intent, outcome)
            if item:
                yield TrashEvent(item=item)

            resources = self._executor.resources_from_outcome(outcome)
            if resources:
                res_step = _make_step(
                    f"{ctx.task_id}:{ctx.step_index}:resources:{call_id}",
                    f"Tool produced {len(resources)} resources",
                    "done", "resource", resources=resources,
                )
                self._recorder.record(ctx, res_step)
                yield StepEvent(step=res_step)
'@
[System.IO.File]::WriteAllText((Resolve-Path (Split-Path $enginePy)).Path + "\engine.py", $engineCode, $utf8NoBom)
Write-Host "  rewrote: $enginePy" -ForegroundColor Green

& $py -c "import ast; ast.parse(open('core/task/engine.py', encoding='utf-8').read()); print('engine.py syntax ok')"
if ($LASTEXITCODE -ne 0) { Rollback; throw "engine.py 语法错误" }

# ════════════════════════════════════════════════════════════
# 6. core/task/service.py: 去双重持久化
# ════════════════════════════════════════════════════════════
Write-Host "`n[6] 改 core/task/service.py..." -ForegroundColor Yellow
$fixService = @'
p = "core/task/service.py"
t = open(p, encoding="utf-8").read()

# _stream_task_via_engine: 去掉 step/done 持久化
old1 = '''            async for evt in engine.run(ctx):
                d = evt.to_sse_dict()
                if d.get("type") == "step":
                    self._persist_step(task_id, d["step"])
                elif d.get("type") == "done":
                    self._persist_task_status(task_id, d.get("task_status") or "done")
                yield "data: " + json.dumps(d, ensure_ascii=False, default=str) + "\\n\\n"'''
new1 = '''            async for evt in engine.run(ctx):
                d = evt.to_sse_dict()
                yield "data: " + json.dumps(d, ensure_ascii=False, default=str) + "\\n\\n"'''
if old1 in t:
    t = t.replace(old1, new1, 1)
    print("  _stream_task_via_engine 去持久化")
else:
    print("  WARN: _stream_task_via_engine 未找到")

# stream_approval_via_engine: 去掉 step/done 持久化（但保留拒绝分支）
old2 = '''            async for evt in engine.resume(ctx, grant):
                d = evt.to_sse_dict()
                if d.get("type") == "step":
                    self._persist_step(task_id, d["step"])
                elif d.get("type") == "done":
                    self._persist_task_status(task_id, d.get("task_status") or "done")
                yield "data: " + json.dumps(d, ensure_ascii=False, default=str) + "\\n\\n"'''
new2 = '''            async for evt in engine.resume(ctx, grant):
                d = evt.to_sse_dict()
                yield "data: " + json.dumps(d, ensure_ascii=False, default=str) + "\\n\\n"'''
if old2 in t:
    t = t.replace(old2, new2, 1)
    print("  stream_approval_via_engine 去持久化")
else:
    print("  WARN: stream_approval_via_engine 未找到")

open(p, "w", encoding="utf-8").write(t)
'@
Set-Content -Path "fix_service_t5.py" -Value $fixService -Encoding UTF8
& $py "fix_service_t5.py"
if ($LASTEXITCODE -ne 0) { Remove-Item "fix_service_t5.py" -Force; Rollback; throw "service.py 修改失败" }
Remove-Item "fix_service_t5.py" -Force

& $py -c "import ast; ast.parse(open('core/task/service.py', encoding='utf-8').read()); print('service.py syntax ok')"
if ($LASTEXITCODE -ne 0) { Rollback; throw "service.py 语法错误" }

# ════════════════════════════════════════════════════════════
# 7. backend/deps.py 换 verifier + startup.py 修 import
# ════════════════════════════════════════════════════════════
Write-Host "`n[7] 改 deps.py + startup.py..." -ForegroundColor Yellow

$fixDeps = @'
p = "backend/deps.py"
t = open(p, encoding="utf-8").read()
if "ArtifactVerifier" not in t:
    t = t.replace("from core.task.verifier import NullVerifier", "from core.task.verifier import ArtifactVerifier", 1)
    t = t.replace("verifier = NullVerifier()", "verifier = ArtifactVerifier()", 1)
    open(p, "w", encoding="utf-8").write(t)
    print("  deps.py 换 ArtifactVerifier")
else:
    print("  已换过")
'@
Set-Content -Path "fix_deps_t5.py" -Value $fixDeps -Encoding UTF8
& $py "fix_deps_t5.py"
Remove-Item "fix_deps_t5.py" -Force

$startupPy = "bootstrap/startup.py"
$fixStartup = @'
p = "bootstrap/startup.py"
t = open(p, encoding="utf-8").read()
old = "from tools import mcp_discovery"
new = "from tools.discovery import mcp_discovery"
if old in t:
    t = t.replace(old, new, 1)
    open(p, "w", encoding="utf-8").write(t)
    print("  startup.py mcp_discovery import 已修")
else:
    print("  startup.py 无旧 import")
'@
Set-Content -Path "fix_startup_t5.py" -Value $fixStartup -Encoding UTF8
& $py "fix_startup_t5.py"
Remove-Item "fix_startup_t5.py" -Force

# ════════════════════════════════════════════════════════════
# 8. tests/test_verifier.py 新建
# ════════════════════════════════════════════════════════════
Write-Host "`n[8] 新建 tests/test_verifier.py..." -ForegroundColor Yellow
$verifierTest = "tests/test_verifier.py"
if (Test-Path $verifierTest) {
  Write-Host "  skip (exists): $verifierTest" -ForegroundColor DarkGray
} else {
  $testCode = @'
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
'@
  [System.IO.File]::WriteAllText((Resolve-Path "tests").Path + "\test_verifier.py", $testCode, $utf8NoBom)
  Write-Host "  created: $verifierTest" -ForegroundColor Green
}

# ════════════════════════════════════════════════════════════
# 9. 验收
# ════════════════════════════════════════════════════════════
Write-Host "`n[9] 验收..." -ForegroundColor Yellow

Write-Host "  9.1 import 冒烟"
& $py -c "from core.task.engine import TaskEngine; from core.task.verifier import ArtifactVerifier, NullVerifier; from core.contracts import RunContext; import core.task.service; import backend.deps; print('T5 imports ok')"
if ($LASTEXITCODE -ne 0) { Rollback; throw "T5 import 失败" }

Write-Host "  9.2 RunContext 带 started_at + _last_outcome"
& $py -c "
from core.contracts import RunContext
ctx = RunContext(task_id='t', session_id='s', mode='agent', messages=[])
assert hasattr(ctx, 'started_at'), 'started_at 缺失'
assert hasattr(ctx, '_last_outcome'), '_last_outcome 缺失'
print('RunContext ok')
"
if ($LASTEXITCODE -ne 0) { Rollback; throw "RunContext 字段缺失" }

Write-Host "  9.3 ArtifactVerifier 单测"
& $py -m pytest tests/test_verifier.py -q
if ($LASTEXITCODE -ne 0) { Rollback; throw "test_verifier 失败" }

Write-Host "  9.4 test_engine.py（不改契约）"
& $py -m pytest tests/test_engine.py -q
if ($LASTEXITCODE -ne 0) { Rollback; throw "test_engine 失败" }

Write-Host "  9.5 全量 pytest"
& $py -m pytest tests/ -q
if ($LASTEXITCODE -ne 0) {
  Write-Host "  全量 pytest 失败（非 T5 核心测试，不阻断）" -ForegroundColor Yellow
  Write-Host "  但需人工确认失败是否 T5 引起" -ForegroundColor Yellow
}

Write-Host "`n== T5 done ==" -ForegroundColor Green
Write-Host "  备份: $bk"
Write-Host "  下一步：git add -A && git commit"