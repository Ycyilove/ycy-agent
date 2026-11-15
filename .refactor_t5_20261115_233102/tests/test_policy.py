"""Table-driven tests for DefaultPolicyEvaluator."""
from core.contracts import PolicyDecisionKind, ToolIntent, RunContext
from core.tools.execution.policy import DefaultPolicyEvaluator


class _Meta:
    def __init__(self, danger, trust):
        self.danger_level = danger
        self.trust_level = trust


class _Registry:
    def __init__(self, metas): self._metas = metas
    def get_metadata(self, name): return self._metas.get(name)


def _mk(metas, mode="agent", workspace=()):
    reg = _Registry(metas)
    ev = DefaultPolicyEvaluator(registry_provider=lambda: reg)
    ctx = RunContext(task_id="t", session_id="s", mode=mode, workspace=workspace)
    return ev, ctx


def _intent(name, params=None):
    return ToolIntent(call_id="c", name=name, params=params or {})


def test_ask_mode_denies_medium():
    ev, ctx = _mk({"write_file": _Meta("medium", 0)}, mode="ask")
    d = ev.evaluate(_intent("write_file"), ctx)
    assert d.kind is PolicyDecisionKind.DENY


def test_ask_mode_allows_safe():
    ev, ctx = _mk({"read_file": _Meta("safe", 0)}, mode="ask")
    d = ev.evaluate(_intent("read_file"), ctx)
    assert d.kind is PolicyDecisionKind.ALLOW


def test_runtime_trust_denied():
    ev, ctx = _mk({"weird": _Meta("safe", 3)})
    d = ev.evaluate(_intent("weird"), ctx)
    assert d.kind is PolicyDecisionKind.DENY


def test_dynamic_mcp_asks():
    ev, ctx = _mk({"mcp__x__y": _Meta("high", 2)})
    d = ev.evaluate(_intent("mcp__x__y"), ctx)
    assert d.kind is PolicyDecisionKind.ASK


def test_write_without_workspace_asks():
    ev, ctx = _mk({"write_file": _Meta("medium", 0)}, workspace=())
    d = ev.evaluate(_intent("write_file", {"file_path": "/tmp/a"}), ctx)
    assert d.kind is PolicyDecisionKind.ASK


def test_write_in_workspace_allows(tmp_path=None):
    import tempfile, os
    root = tempfile.mkdtemp()
    target = os.path.join(root, "a.txt")
    ev, ctx = _mk({"write_file": _Meta("medium", 0)}, workspace=(root,))
    d = ev.evaluate(_intent("write_file", {"file_path": target}), ctx)
    assert d.kind is PolicyDecisionKind.ALLOW


def test_write_outside_workspace_asks():
    import tempfile, os
    root = tempfile.mkdtemp()
    ev, ctx = _mk({"write_file": _Meta("medium", 0)}, workspace=(root,))
    d = ev.evaluate(_intent("write_file", {"file_path": "/etc/passwd"}), ctx)
    assert d.kind is PolicyDecisionKind.ASK