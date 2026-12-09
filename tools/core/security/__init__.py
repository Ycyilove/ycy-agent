"""兼容 shim：实现已迁移到 tools/security/（统一安全域）。"""

from tools.security.trust import TrustLevel, assign_trust_level

__all__ = ["TrustLevel", "assign_trust_level"]
