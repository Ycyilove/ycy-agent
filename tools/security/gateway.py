"""SecurityGateway：所有工具执行前的统一安全网关。

替代当前分散在 orchestrator / routes / tool_def 里的 6 处安全检查。
"""

from __future__ import annotations

import os
import re
import logging
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger(__name__)


@dataclass
class SecurityContext:
    allowed_danger_levels: Optional[Set[str]] = None
    allowed_tool_names: Optional[Set[str]] = None
    workspace_roots: Optional[List[str]] = None
    workspace_trusted: bool = False
    session_id: str = ""
    approved_approval_ids: Set[str] = field(default_factory=set)
    trust_levels: Dict[str, int] = field(default_factory=dict)


_security_ctx_var: ContextVar[Optional[SecurityContext]] = ContextVar(
    "security_context", default=None
)


def set_security_context(ctx: Optional[SecurityContext]):
    return _security_ctx_var.set(ctx)


def reset_security_context(token):
    _security_ctx_var.reset(token)


def get_security_context() -> Optional[SecurityContext]:
    return _security_ctx_var.get()


# ── 严格模式开关 ──
# 默认 False：保持历史兼容（无 ctx 时放行，测试与旧路径依赖此行为）。
# 设为 True 时：无 ctx 的「写操作」不再静默放行，而是记录 ERROR 审计日志
# （不硬拒绝，避免破坏未注入 ctx 的兼容路径；日志可供网关覆盖率监控）。
_strict_mode: bool = os.getenv("SECURITY_GATEWAY_STRICT", "0") == "1"


def set_strict_mode(enabled: bool) -> None:
    global _strict_mode
    _strict_mode = bool(enabled)


def is_strict_mode() -> bool:
    return _strict_mode


def _iter_url_values(params: Any, _depth: int = 0):
    """递归产出 params 里所有 URL 键的值（覆盖嵌套 dict/list）。

    原实现只遍历 params 顶层，params["opts"]["url"] 这类嵌套参数会绕过 SSRF 检查。
    """
    if _depth > 6 or not isinstance(params, (dict, list, tuple)):
        return
    if isinstance(params, (list, tuple)):
        for item in params:
            yield from _iter_url_values(item, _depth + 1)
        return
    for key, val in params.items():
        if key in SecurityGateway._URL_KEYS and isinstance(val, str) and val:
            yield val
        if isinstance(val, (dict, list, tuple)):
            yield from _iter_url_values(val, _depth + 1)


@dataclass
class SecurityDecision:
    allowed: bool
    reason: str = ""
    needs_approval: bool = False


class SecurityGateway:
    """统一安全网关。"""

    _WORKSPACE_KEYS = frozenset({
        "path", "file_path", "directory", "dir", "source", "destination",
        "src", "dst", "target", "target_path", "output_path", "file",
        "old_path", "new_path",
    })
    # 嵌套结构里也检查这些 URL 键（防 through params["opts"]["url"] 绕过）
    _URL_KEYS = frozenset({
        "url", "uri", "href", "endpoint", "target_url", "link",
    })
    _WRITE_HINTS = (
        "write", "create", "delete", "remove", "update", "modify",
        "move", "rename", "mkdir", "rmdir", "append", "truncate",
        "upload", "edit", "insert", "drop", "exec", "run",
    )

    def __init__(self, ssrf_checker=None):
        if ssrf_checker is None:
            try:
                from tools.tools_def.fetch import _check_url_safety
                ssrf_checker = _check_url_safety
            except Exception:
                logger.exception("[security] 无法加载 SSRF checker")
                ssrf_checker = None
        self._ssrf_check = ssrf_checker

    @classmethod
    def is_write_operation(cls, tool_name: str, meta: Any = None, params: Dict[str, Any] = None) -> bool:
        """判定写操作。已委托给统一策略（tools/security/policy.py）。

        原实现维护自己的 _WRITE_HINTS，与 mem0 的 _WRITE_TOOL_HINTS 漂移
        （save_file / patch_file 等结论相反）。现在所有消费者共享一份判定。
        """
        from tools.security.policy import get_policy
        return get_policy().classify(tool_name, meta, params).is_write

    @staticmethod
    def _approval_ok(tool_name: str, params: Dict[str, Any], ctx: SecurityContext) -> bool:
        """唯一的审批合法性判定。

        同时满足才算已批准：
          1) ctx.approved_approval_ids 含该 id（会话已授权）
          2) ApprovalStore.verify() 通过（id 未过期/已消费/参数未被篡改）
        消除原先只查集合、丢失参数绑定校验的安全缺口。
        """
        # 优先查持久化授权规则（allow-session / allow-always）
        try:
            from tools.security.grants import get_grant_store
            from tools.security.approval import ApprovalStore
            params_hash = ApprovalStore._hash_params(tool_name, params)
            if get_grant_store().is_granted(
                tool_name, params_hash, params, ctx.session_id
            ):
                return True
        except Exception:
            logger.exception("[security] grant check failed")

        approval_id = params.get("__approval_id__")
        if not approval_id or approval_id not in ctx.approved_approval_ids:
            return False
        try:
            from tools.security.approval import get_approval_store
            return get_approval_store().verify(approval_id, tool_name, params)
        except Exception:
            # 审批存储不可用 → 保守拒绝
            logger.exception("[security] approval verify failed")
            return False

    def check(
        self,
        tool_name: str,
        params: Dict[str, Any],
        meta: Any,
        ctx: Optional[SecurityContext],
    ) -> SecurityDecision:
        if ctx is None:
            # 兼容旧路径：仍放行。但写操作在严格模式下记 ERROR 审计日志，
            # 暴露「未注入安全上下文却执行写操作」的覆盖率盲区。
            if _strict_mode and self.is_write_operation(tool_name, meta, params):
                logger.error(
                    "[security][AUDIT] write tool %s executed with NO security "
                    "context (fail-open gap). params_keys=%s",
                    tool_name, list((params or {}).keys()),
                )
            return SecurityDecision(True)

        # 1. 白名单
        if ctx.allowed_tool_names is not None and tool_name not in ctx.allowed_tool_names:
            return SecurityDecision(False, f"工具 {tool_name} 不在允许列表")

        # 2. danger_level
        dl = getattr(meta, "danger_level", "safe") if meta else "safe"
        if ctx.allowed_danger_levels is not None and dl not in ctx.allowed_danger_levels:
            return SecurityDecision(
                False,
                f"工具 danger_level={dl} 不在允许范围 {sorted(ctx.allowed_danger_levels)}",
            )

        # 3. trust_level
        # meta.trust_level 是工具静态分级；ctx.trust_levels 允许按会话动态覆盖
        # （例如把某工具临时收紧为 L2 需审批）。取更严格者。
        trust = getattr(meta, "trust_level", 0) if meta else 0
        ctx_trust = ctx.trust_levels.get(tool_name)
        if ctx_trust is not None:
            trust = max(trust, int(ctx_trust))
        if trust >= 3:
            return SecurityDecision(False, f"工具 {tool_name} 信任级别 L3（拒绝）")
        if trust == 2:
            if not self._approval_ok(tool_name, params, ctx):
                return SecurityDecision(
                    False, f"工具 {tool_name} 需审批（L2 动态发现）",
                    needs_approval=True,
                )

        # 4. workspace（所有写操作）
        is_write = self.is_write_operation(tool_name, meta, params)
        if is_write:
            if not ctx.workspace_roots:
                # workspace 为空 → 无法校验，写操作一律需审批
                if not self._approval_ok(tool_name, params, ctx):
                    return SecurityDecision(
                        False,
                        "当前会话未授权任何工作区目录，写操作需审批",
                        needs_approval=True,
                    )
            else:
                for key, val in params.items():
                    if key not in self._WORKSPACE_KEYS or not isinstance(val, str) or not val:
                        continue
                    # 统一走策略层的路径判定（realpath），与工作区根规范化同源
                    from tools.security.policy import ToolPolicy
                    ok = any(
                        ToolPolicy.is_path_within(val, r)
                        for r in ctx.workspace_roots
                    )
                    if not ok:
                        return SecurityDecision(
                            False,
                            f"路径 {val} 不在工作区 {ctx.workspace_roots}",
                            needs_approval=True,
                        )

        # 5. SSRF（递归检查嵌套 dict/list 里的 URL 键）
        if self._ssrf_check:
            for url_val in _iter_url_values(params):
                reason = self._ssrf_check(url_val)
                if reason:
                    return SecurityDecision(
                        False, f"URL 安全检查失败: {reason}"
                    )

        # 6. 工作区未授权时，写操作强制审批
        if is_write and not ctx.workspace_trusted:
            if not self._approval_ok(tool_name, params, ctx):
                return SecurityDecision(
                    False, f"写操作 {tool_name} 需审批", needs_approval=True
                )

        return SecurityDecision(True)


_gateway: Optional[SecurityGateway] = None


def get_gateway() -> SecurityGateway:
    global _gateway
    if _gateway is None:
        _gateway = SecurityGateway()
    return _gateway
