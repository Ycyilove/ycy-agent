"""兼容 shim（已迁移到 core/execution/）。

core/tools/execution/ 的四个模块已提升为 core 域一等模块 core/execution/，
消除与顶层 tools/ 的命名空间冲突。本包仅 re-export 兼容旧 import 路径，
新代码请直接从 core.execution 导入。
"""

from core.execution import (
    ExecutionGateway,
    DefaultPolicyEvaluator,
    SqliteApprovalCoordinator,
    RegistryToolInvoker,
)

__all__ = [
    "ExecutionGateway",
    "DefaultPolicyEvaluator",
    "SqliteApprovalCoordinator",
    "RegistryToolInvoker",
]
