"""Policy evaluator: pure function, no IO, table-driven testable.

Decision matrix (mode x danger x trust x workspace).
SSRF check is injected via url_checker (optional).
allow-always grants are queried via always_grant (optional).
"""
from __future__ import annotations

import logging
import os
from typing import Any, Callable, Iterable, Optional

from core.contracts import PolicyDecision, PolicyDecisionKind, ToolIntent, RunContext

logger = logging.getLogger(__name__)

MODE_ASK = "ask"
MODE_AGENT = "agent"

DANGER_SAFE = "safe"
DANGER_MEDIUM = "medium"
DANGER_HIGH = "high"

TRUST_BUILTIN = 0
TRUST_STATIC_MCP = 1
TRUST_DYNAMIC_MCP = 2
TRUST_RUNTIME = 3

_WRITE_HINTS = (
    "write", "create", "delete", "remove", "update", "modify",
    "move", "rename", "mkdir", "rmdir", "append", "truncate",
    "upload", "edit", "insert", "drop", "exec", "run",
)

_READ_PATH_KEYS = (
    "path", "file_path", "directory", "dir", "source", "src",
    "file", "old_path",
)

_WRITE_PATH_KEYS = (
    "output_path", "new_path", "save_path", "target_path",
    "output", "destination", "dst", "target", "output_dir",
)

_ALL_PATH_KEYS = _READ_PATH_KEYS + _WRITE_PATH_KEYS

_URL_KEYS = ("url", "uri", "href", "endpoint", "target_url")


def _is_write_intent(intent: ToolIntent, meta: Any) -> bool:
    if meta is not None:
        dl = getattr(meta, "danger_level", "")
        if dl in (DANGER_MEDIUM, DANGER_HIGH):
            return True
    params = intent.params or {}
    for k in _WRITE_PATH_KEYS:
        v = params.get(k)
        if isinstance(v, str) and v:
            return True
    lower = (intent.name or "").lower()
    return any(h in lower for h in _WRITE_HINTS)


def _iter_paths(params: dict) -> Iterable[str]:
    for k in _ALL_PATH_KEYS:
        v = (params or {}).get(k)
        if isinstance(v, str) and v.strip():
            yield v


def _path_in_workspace(path: str, workspace: Iterable[str]) -> bool:
    try:
        abs_p = os.path.realpath(path)
    except Exception:
        return False
    for root in workspace:
        try:
            abs_r = os.path.realpath(root)
        except Exception:
            continue
        if abs_p == abs_r or abs_p.startswith(abs_r + os.sep):
            return True
    return False


class DefaultPolicyEvaluator:
    """Default policy. Table-driven and side-effect free."""

    def __init__(
        self,
        registry_provider=None,
        url_checker: Optional[Callable[[str], Optional[str]]] = None,
        always_grant: Optional[Callable[[str, str], bool]] = None,
    ):
        self._registry_provider = registry_provider
        self._url_checker = url_checker
        self._always_grant = always_grant

    def _get_meta(self, name: str):
        if self._registry_provider is None:
            return None
        try:
            reg = self._registry_provider()
        except Exception:
            return None
        if reg is None:
            return None
        try:
            return reg.get_metadata(name)
        except Exception:
            return None

    def _check_urls(self, params: dict) -> Optional[str]:
        if self._url_checker is None:
            return None
        for k in _URL_KEYS:
            v = (params or {}).get(k)
            if isinstance(v, str) and v:
                try:
                    reason = self._url_checker(v)
                except Exception:
                    logger.exception("[policy] url_checker failed")
                    continue
                if reason:
                    return f"url {v} rejected: {reason}"
        return None

    def evaluate(self, intent: ToolIntent, ctx: RunContext) -> PolicyDecision:
        meta = self._get_meta(intent.name)
        danger = getattr(meta, "danger_level", DANGER_SAFE) if meta else DANGER_SAFE
        trust = getattr(meta, "trust_level", TRUST_BUILTIN) if meta else TRUST_BUILTIN

        if trust >= TRUST_RUNTIME:
            return PolicyDecision(PolicyDecisionKind.DENY, "trust level L3 (runtime) is denied")

        mode = (ctx.mode or MODE_AGENT).lower()
        if mode == MODE_ASK:
            if danger != DANGER_SAFE:
                return PolicyDecision(
                    PolicyDecisionKind.DENY,
                    "ask mode allows only safe tools",
                )
            return PolicyDecision(PolicyDecisionKind.ALLOW)

        url_reason = self._check_urls(intent.params or {})
        if url_reason:
            return PolicyDecision(PolicyDecisionKind.DENY, url_reason)

        if trust == TRUST_DYNAMIC_MCP:
            if self._always_grant and self._always_grant(ctx.session_id, intent.name):
                return PolicyDecision(PolicyDecisionKind.ALLOW, "always-allow grant hit")
            return PolicyDecision(
                PolicyDecisionKind.ASK,
                "dynamic MCP tool requires approval",
            )

        is_write = _is_write_intent(intent, meta)
        if not is_write:
            return PolicyDecision(PolicyDecisionKind.ALLOW)

        if self._always_grant and self._always_grant(ctx.session_id, intent.name):
            return PolicyDecision(PolicyDecisionKind.ALLOW, "always-allow grant hit")

        workspace = ctx.workspace or ()
        if not workspace:
            return PolicyDecision(
                PolicyDecisionKind.ASK,
                "write operation but no workspace trusted",
            )

        for p in _iter_paths(intent.params or {}):
            if not _path_in_workspace(p, workspace):
                return PolicyDecision(
                    PolicyDecisionKind.ASK,
                    f"path {p} outside workspace",
                )

        return PolicyDecision(PolicyDecisionKind.ALLOW)