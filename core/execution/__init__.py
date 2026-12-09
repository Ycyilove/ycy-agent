"""工具执行编排层（Execution layer）。

职责：把 LLM 决策出的 ToolIntent 安全地执行，串联策略判定 / 审批 / 调用 / 结果格式化。
本层只依赖 core.contracts（接口）与 core.task 的延迟调用，不依赖工具定义层 tools/，
是 core 域下与 task / contracts 平级的一等模块。

四个模块：
    - gateway.py               ExecutionGateway —— 唯一执行入口，编排审批
    - invoker.py               RegistryToolInvoker —— builtin + MCP 统一调用
    - policy.py                DefaultPolicyEvaluator —— 纯函数策略决策矩阵
    - approval_coordinator.py  SqliteApprovalCoordinator —— 审批单一事实来源

从 core/tools/execution/ 迁出，消除与顶层 tools/ 的命名空间冲突。
旧路径由 core/tools/execution/ shim 兼容。
"""

from .gateway import ExecutionGateway
from .policy import DefaultPolicyEvaluator
from .approval_coordinator import SqliteApprovalCoordinator
from .invoker import RegistryToolInvoker

__all__ = [
    "ExecutionGateway",
    "DefaultPolicyEvaluator",
    "SqliteApprovalCoordinator",
    "RegistryToolInvoker",
]
