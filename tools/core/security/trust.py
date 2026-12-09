"""兼容 shim：实现已迁移到 tools/security/trust.py。"""

from tools.security.trust import *  # noqa: F401,F403
from tools.security.trust import TrustLevel, assign_trust_level  # noqa: F401
