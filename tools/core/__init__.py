"""兼容 shim（已迁移）。

原 tools/core/ 的内容已按职责拆分：
    - format / guidance → tools/result/
    - security          → tools/security/

本包仅保留 re-export 以兼容旧 import 路径，新代码请直接引用新位置。
"""

from tools.result import format, guidance
from tools.security import trust as security

__all__ = ["format", "guidance", "security"]
