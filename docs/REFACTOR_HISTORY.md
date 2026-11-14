# Refactor History

## 2026-11-12  Agent Runtime Refactor (Phases 1-4c)

**Goal**: replace the legacy agent_loop / orchestrator dual path with a single
TaskEngine + ExecutionGateway architecture. Remove all old code paths, no
backward-compatible shims.

### Architecture (post-refactor)

    L1 Routes (backend/routes)
      |  HTTP, SSE encoding (Event.to_sse_dict)
      v
    L2 TaskEngine (core/task/engine.py)
      |  single state machine, RunContext snapshot/restore
      v
    L3 ExecutionGateway (core/tools/execution/gateway.py)
      |  PolicyEvaluator -> ApprovalCoordinator -> ToolInvoker
      v
    L4 Capabilities (tools/*, mcp_client/*, rag/*)

    Runtime (core/runtime.py) owns llm / rag / mcp_worker / approvals / background tasks.
    ConfigSnapshot (bootstrap/ports.py) is a frozen dataclass; core never imports backend.

### Phases and backups

| Phase | Scope | Backup |
|-------|-------|--------|
| 1 | core/contracts + ExecutionGateway skeleton | .backups/refactor_phase1_*.zip |
| 2 | PolicyEvaluator + SqliteApprovalCoordinator + ToolInvoker + TaskEngine skeleton + messages ALTER | .backups/refactor_phase2_20261112_230901.zip |
| 3b | TaskEngine full, event.py rewrite, session.py rewrite, tool_result_reader no task_id, deps.get_task_engine | .backups/refactor_phase3b_20261112_231948.zip + dead_phase3b_*.zip |
| 4a | delete unreachable methods, move devtools/test_refactor.py to dead | .backups/refactor_phase4a_20261112_232419.zip + dead_phase4a_*.zip |
| 4b | Runtime, deps.py rewrite, startup.py rewrite, app.py lifespan, ConfigSnapshot, _SearchAdapter capability match | .backups/refactor_phase4b_20261112_232747.zip |
| 4c | app.py runtime lifespan fix, startup.py wire_ports ordering fix | .backups/refactor_phase4c_*.zip |

### Verification

- pytest 26 passed (contracts / gateway / policy / approval / engine / session)
- ast.parse + import: all modified modules OK
- dead ref scan: empty
- SSE smoke (mode=ask): task, step, answer, done; done.task_status=done

### Lessons learned (v2 handbook additions)

28. python -c inline: \n \t \r must use chr(10) chr(9) chr(13), never escape
    literals; PowerShell double-quoted string will interpret \n as a real newline.
29. Before deleting a method, grep its call sites and delete them together.
    ast.parse + import OK does not mean dead refs are clean; always run the
    dead ref scan after structural deletions.
30. Test-PyFile must verify each file independently; failure of one must not
    break the loop, otherwise later files are not validated.

### 2026-11-13 Remove legacy task pipeline + consolidate approval source

- **Scope**: engine split, service slimming, ToolAgent removal, approval single-source, policy hardening.
- **Backups**: .refactor_dead_20261113_* (P1-P5 intermediate)
- **Verification**: `pytest tests/` -> 53 passed, 5 deselected.

#### P1 contract layer
- `core/contracts/run.py`: `PendingTool.step_id`, `RunContext.turn_id`.
- `core/contracts/tool.py`: `ToolOutcome.rendered`, drop `to_llm_text`.
- `tools/format.py`: add `format_outcome(outcome)`.

#### P2 approval + policy + wiring
- `core/tools/execution/approval_coordinator.py`: implement `allow-always` via `session_tool_grants` + `is_always_allowed`.
- `core/tools/execution/policy.py`: add `output_dir`/`dir`/`save_path` keys, inject SSRF checker, query `always_grant`.
- `core/tools/execution/gateway.py`: fill `rendered`, cache tool names.
- `bootstrap/startup.py` + `backend/deps.py`: `runtime.approvals = SqliteApprovalCoordinator()`.
- `core/memory/session.py`: add `get_task_snapshot`.

#### P3 engine split
- `core/task/engine.py`: pure state machine, injected `decider/executor/recorder/verifier`.
- New: `core/task/decider.py`, `core/task/executor.py`, `core/task/recorder.py`, `core/task/verifier.py`.
- `backend/deps.py::get_task_engine`: new constructor.

#### P4 legacy removal
- `core/task/service.py`: 1768 -> 560 lines (-68%).
- New `tools/mcp_registry.py`.
- `backend/app.py` + `bootstrap/startup.py` + `bootstrap/ports.py` + `backend/routes/{mcp,tools,skills}.py`: switch to `registry_provider`.
- Delete: `tools/agent.py`, `tools/intent.py`, `tools/security/approval.py`, `tools/security/gateway.py`, `tools/executor.py`, `tools/schema_utils.py`.
- `tools/types.py`: drop `ToolCallRequest`, `IntentAnalysis`.
- `tools/security/__init__.py`: keep only `trust`.
- `tests/test_approval_single_source.py`: ported to `SqliteApprovalCoordinator` (9 tests).

#### Out of scope (unchanged)
- `rag/**`, `tools/capability/**`, `tools/semantics/**`, `tools/skills/**`, `tools/tools_def/**`, `mcp_client/**`.