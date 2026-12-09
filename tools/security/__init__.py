"""统一安全域（单一事实来源 / Single Source of Truth）。

三个模块各司其职：
    - policy.py  —— 操作性质判定（read/write/execute/network），供 gateway/mem0/service 派生
    - grants.py  —— 授权时效存储（allow-once/session/always）
    - trust.py   —— 工具信任分级（builtin/static-mcp/dynamic-mcp/runtime）

从 tools/core/security/trust.py 迁入，使安全策略集中在一处。
旧路径 tools.core.security.trust 由 shim 兼容。
"""

from .trust import TrustLevel, assign_trust_level
from .policy import get_policy, ToolPolicy, OperationKind, OperationProfile
from .grants import Grant, GrantStore, get_grant_store

__all__ = [
    "TrustLevel",
    "assign_trust_level",
    "get_policy",
    "ToolPolicy",
    "OperationKind",
    "OperationProfile",
    "Grant",
    "GrantStore",
    "get_grant_store",
]
