"""授权规则存储：allow-once / allow-session / allow-always 三级时效。

背景：原审批系统只有「本次 allow」——`allow-always` action 与 `allow` 完全等价，
用户点了"始终允许"下次同类操作仍要审批。本模块补齐真正的时效分层。

三级语义：
    allow-once    —— 单次：现有 ApprovalStore.consume 机制，不落规则
    allow-session —— 会话级：同 session 内，匹配 (tool + 参数模式) 的操作免审批
    allow-always  —— 永久级：落盘到 data/security_grants.json，跨会话免审批

匹配规则（参数模式）：
    - 精确参数 hash（params_hash）：仅完全相同的参数免批
    - 通配符模式（"*"）：该工具所有参数免批（最宽松，仅 allow-always 支持）
    - 路径前缀模式（{"path_prefix": "..."}）：该路径下的写操作免批

安全约束：
    - 危险等级 high 的工具不允许 allow-always 通配（防一次授权永久放行高危工具）
    - 规则可撤销（revoke），有过期时间
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_GRANTS_FILE = os.path.join(_PROJECT_ROOT, "data", "security_grants.json")


@dataclass
class Grant:
    """一条授权规则。"""
    rule_id: str
    tool_name: str
    scope: str                 # session | always
    session_id: str            # scope=session 时有效
    params_hash: str = ""      # 精确参数匹配
    path_prefix: str = ""      # 路径前缀匹配
    wildcard: bool = False     # 该工具全部参数
    danger_level: str = "safe" # 授权时的危险等级
    created_at: float = 0.0
    expires_at: float = 0.0    # 0 = 永不过期

    def matches(self, tool_name: str, params_hash: str, params: dict,
                session_id: str) -> bool:
        """判断本规则是否匹配一次调用。"""
        if self.tool_name != tool_name:
            return False
        if self.scope == "session" and self.session_id != session_id:
            return False
        if self.expires_at and time.time() > self.expires_at:
            return False
        if self.wildcard:
            return True
        if self.params_hash and self.params_hash == params_hash:
            return True
        if self.path_prefix:
            import os as _os
            import re as _re
            try:
                abs_prefix = _os.path.realpath(self.path_prefix)
            except Exception:
                abs_prefix = self.path_prefix
            for key in ("file_path", "path", "output_path", "new_path", "directory",
                        "source", "destination", "cmd", "command"):
                val = params.get(key)
                if not isinstance(val, str) or not val:
                    continue
                # 从字符串里提取所有可能的路径 token（含空格的路径加引号）
                candidates = _re.findall(
                    r'"([^"]+)"|\'([^\']+)\'|([A-Za-z]:\\[^\s"\']+|/[^\s"\']+)',
                    val,
                )
                tokens = [next((x for x in t if x), "") for t in candidates]
                if key in ("cmd", "command"):
                    # 命令场景：token 必须在前缀内
                    for tok in tokens:
                        try:
                            abs_tok = _os.path.realpath(tok)
                            if abs_tok == abs_prefix or abs_tok.startswith(abs_prefix + _os.sep):
                                return True
                        except Exception:
                            pass
                else:
                    try:
                        abs_val = _os.path.realpath(val)
                        if abs_val == abs_prefix or abs_val.startswith(abs_prefix + _os.sep):
                            return True
                    except Exception:
                        pass
        return False


class GrantStore:
    """授权规则存储。内存 + 文件持久化（仅 always 规则落盘）。"""

    def __init__(self, path: str = _GRANTS_FILE):
        self._path = path
        self._rules: List[Grant] = []
        self._lock = threading.RLock()
        self._load()

    # ── 持久化 ──
    def _load(self) -> None:
        if not os.path.isfile(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for item in data if isinstance(data, list) else []:
                try:
                    self._rules.append(Grant(**item))
                except Exception:
                    continue
            logger.info("[grants] loaded %d rules", len(self._rules))
        except Exception:
            logger.exception("[grants] load failed")

    def _save_always(self) -> None:
        """只持久化 always 规则（session 规则随进程消失）。"""
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            data = [asdict(r) for r in self._rules if r.scope == "always"]
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._path)
        except Exception:
            logger.exception("[grants] save failed")

    # ── 授权 ──
    def grant(
        self,
        tool_name: str,
        action: str,
        session_id: str,
        params: dict,
        params_hash: str,
        danger_level: str = "safe",
        path_prefix: str = "",
        ttl_seconds: float = 0.0,
    ) -> Optional[Grant]:
        """新增授权规则。action ∈ {allow-once, allow-session, allow-always}。"""
        if action == "allow-once":
            return None  # 单次不落规则，由 ApprovalStore.consume 处理

        if action not in ("allow-session", "allow-always"):
            return None

        # 安全：high 危险等级不允许通配 allow-always
        if danger_level == "high" and action == "allow-always" and not path_prefix:
            logger.warning(
                "[grants] 拒绝 high 危险工具的 allow-always 通配授权: %s", tool_name,
            )
            return None

        import uuid
        now = time.time()
        rule = Grant(
            rule_id=uuid.uuid4().hex[:12],
            tool_name=tool_name,
            scope="session" if action == "allow-session" else "always",
            session_id=session_id if action == "allow-session" else "",
            params_hash="" if path_prefix else params_hash,
            path_prefix=path_prefix,
            wildcard=(not path_prefix and not params_hash),
            danger_level=danger_level,
            created_at=now,
            expires_at=now + ttl_seconds if ttl_seconds > 0 else 0.0,
        )
        with self._lock:
            self._rules.append(rule)
            if rule.scope == "always":
                self._save_always()
        logger.info(
            "[grants] 新增授权: tool=%s scope=%s prefix=%r wildcard=%s",
            tool_name, rule.scope, path_prefix, rule.wildcard,
        )
        return rule

    # ── 查询 ──
    def is_granted(
        self, tool_name: str, params_hash: str, params: dict, session_id: str,
    ) -> bool:
        """是否已有授权规则覆盖本次调用。"""
        with self._lock:
            for rule in self._rules:
                if rule.matches(tool_name, params_hash, params, session_id):
                    return True
        return False

    # ── 撤销 ──
    def revoke(self, rule_id: str) -> bool:
        with self._lock:
            before = len(self._rules)
            self._rules = [r for r in self._rules if r.rule_id != rule_id]
            if len(self._rules) < before:
                self._save_always()
                return True
        return False

    def revoke_tool(self, tool_name: str) -> int:
        with self._lock:
            before = len(self._rules)
            self._rules = [r for r in self._rules if r.tool_name != tool_name]
            removed = before - len(self._rules)
            if removed:
                self._save_always()
            return removed

    def list_rules(self, session_id: str = "") -> List[Dict[str, Any]]:
        """列出规则（供审计 API）。"""
        with self._lock:
            out = []
            for r in self._rules:
                if session_id and r.scope == "session" and r.session_id != session_id:
                    continue
                out.append(asdict(r))
            return out


_store: Optional[GrantStore] = None
_store_lock = threading.Lock()


def get_grant_store() -> GrantStore:
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = GrantStore()
    return _store


__all__ = ["Grant", "GrantStore", "get_grant_store"]
