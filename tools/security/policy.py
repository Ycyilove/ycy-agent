"""统一工具安全策略（单一事实来源 / Single Source of Truth）。

背景（架构审计 2026-12-07）：
    系统里"操作性质"曾在多处各自推导，标准漂移导致真实 bug：
      1. 写操作判定两套关键词表：
         gateway._WRITE_HINTS vs mem0._WRITE_TOOL_HINTS
         → save_file / exec_command / patch_file 在两处结论相反。
      2. 工作区根用 abspath 规范化、校验却用 realpath → 符号链接误判。
      3. 审批需求在 gateway / service / agent 三处独立判定 →
         "gateway 放行但 agent 要求 approval_id"，写操作既弹不出框又执行不了。
      4. danger_level → user_confirmation_needed 映射分散。

    根因是同一类反模式：**没有权威来源，每个消费者重新推导**。

本模块提供唯一的决策入口：
    - OperationKind：操作类型枚举（read / write / execute / network / unknown）
    - OperationProfile：一次工具调用的安全画像
    - ToolPolicy.classify()：统一判定（工具名 + 元数据 + 参数）
    - normalize_path()：唯一的路径规范化函数
    - danger_to_confirmation()：唯一的危险等级→确认需求映射

所有消费者（gateway / agent / mem0 / service）都从这里派生，
不再各自维护关键词表。旧函数保留为薄壳，向后兼容。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Optional

logger = None  # 延迟获取，避免 import 期循环


class OperationKind(str, Enum):
    READ = "read"
    WRITE = "write"
    EXECUTE = "execute"
    NETWORK = "network"
    UNKNOWN = "unknown"


# 危险等级 → 是否需要用户确认（唯一映射）
_DANGER_CONFIRMATION = {
    "safe": False,
    "low": False,
    "medium": True,
    "high": True,
}

# 官方三档危险等级（用于校验，避免拼写漂移）
VALID_DANGER_LEVELS = frozenset({"safe", "medium", "high"})

# 写操作关键词（统一表，取代 gateway / mem0 各自的版本）
_WRITE_HINTS = frozenset({
    "write", "create", "delete", "remove", "edit", "modify",
    "move", "rename", "mkdir", "rmdir", "append", "truncate",
    "save", "overwrite", "patch", "insert", "update", "upload",
    "drop", "set", "put", "add",
})

# 执行类关键词（exec/run 与写分开：写会改文件，执行会跑代码）
_EXECUTE_HINTS = frozenset({
    "exec", "execute", "run", "shell", "bash", "command", "eval",
})

# 网络类关键词
_NETWORK_HINTS = frozenset({
    "fetch", "http", "request", "download", "crawl", "search_web",
})

# 明确带这些输出参数 = 写操作（无视工具名，防止工具名不含写关键词时漏判）
_WRITE_PARAM_KEYS = frozenset({
    "output_path", "new_path", "save_path", "target_path",
    "output", "destination", "output_dir", "file_path",
})

# 良性写入豁免：这些工具虽含写关键词（set/send 等），但操作无破坏性，
# 不产生持久化副作用，不需要审批。集中声明避免每个消费者各自特判。
_BENIGN_WRITE_TOOLS = frozenset({
    "set_clipboard",      # 写剪贴板：无持久副作用
    "send_notification",  # 发通知：无持久副作用
})


@dataclass(frozen=True)
class OperationProfile:
    """一次工具调用的安全画像。所有消费者共享这一份判定。"""

    tool_name: str
    kind: OperationKind
    danger_level: str
    trust_level: int
    needs_confirmation: bool
    is_write: bool
    reason: str = ""

    @property
    def is_read(self) -> bool:
        return self.kind == OperationKind.READ


class ToolPolicy:
    """统一策略。无状态，可直接调用类方法。"""

    @staticmethod
    def danger_to_confirmation(danger_level: str) -> bool:
        """危险等级 → 是否需要确认。唯一的映射函数。"""
        return _DANGER_CONFIRMATION.get(
            (danger_level or "safe").lower(), False
        )

    @staticmethod
    def normalize_path(path: str) -> str:
        """唯一的路径规范化函数。

        统一用 realpath（解析符号链接），与目录存在性无关。
        取代 service.py 的 abspath + gateway 的 realpath 混用。
        """
        return os.path.realpath(os.path.expanduser(path))

    @staticmethod
    def is_path_within(path: str, root: str) -> bool:
        """判断 path 是否在 root 内（统一 realpath 语义）。"""
        p = ToolPolicy.normalize_path(path)
        r = ToolPolicy.normalize_path(root)
        return p == r or p.startswith(r + os.sep)

    @staticmethod
    def classify_operation(
        tool_name: str,
        meta: Any = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> OperationKind:
        """判定操作类型。这是写操作判定的唯一入口。"""
        name = (tool_name or "").lower()

        # 0. 良性写豁免优先（剪贴板/通知等无持久副作用的工具）
        if name in _BENIGN_WRITE_TOOLS:
            return OperationKind.UNKNOWN

        # 1. 元数据危险等级优先（显式声明强于关键词猜测）
        if meta is not None:
            dl = str(getattr(meta, "danger_level", "") or "").lower()
            if dl in ("medium", "high"):
                return OperationKind.WRITE
            cat = str(getattr(meta, "category", "") or "").lower()
            if cat == "sandbox":
                return OperationKind.EXECUTE

        # 2. 显式输出参数 = 写（防止工具名不含写关键词时漏判）
        if params:
            for key in _WRITE_PARAM_KEYS:
                if key in params and params.get(key):
                    # file_path 需排除只读工具（read_file 也传 file_path）
                    if key != "file_path" or not any(
                        h in name for h in ("read", "get", "list", "stat", "info")
                    ):
                        return OperationKind.WRITE

        # 3. 关键词判定：执行优先于写（exec_command 不算"写文件"）
        basename = name.rsplit("__", 1)[-1]
        if any(h in basename for h in _EXECUTE_HINTS):
            return OperationKind.EXECUTE
        if any(h in basename for h in _WRITE_HINTS):
            return OperationKind.WRITE
        if any(h in basename for h in _NETWORK_HINTS):
            return OperationKind.NETWORK

        # 4. MCP 工具：无 readOnlyHint 且非已知只读 → 保守视为写
        if name.startswith("mcp__"):
            read_only = False
            if meta is not None:
                read_only = bool(getattr(meta, "origin", "") == "builtin") or bool(
                    getattr(meta, "danger_level", "") == "safe"
                )
            if not read_only:
                return OperationKind.WRITE

        return OperationKind.READ

    @classmethod
    def classify(
        cls,
        tool_name: str,
        meta: Any = None,
        params: Optional[Dict[str, Any]] = None,
        *,
        ctx_trust_override: Optional[int] = None,
    ) -> OperationProfile:
        """统一分类入口。返回完整安全画像。"""
        kind = cls.classify_operation(tool_name, meta, params)
        danger = str(getattr(meta, "danger_level", "safe") or "safe") if meta else "safe"
        trust = getattr(meta, "trust_level", 0) if meta else 0
        if ctx_trust_override is not None:
            trust = max(int(trust), int(ctx_trust_override))

        # is_write：只有 WRITE 类型算写；EXECUTE 单独归类但同样需确认
        is_write = kind == OperationKind.WRITE
        # 执行类动作（exec/shell）本身即高风险，即使 danger_level 标为 safe 也需确认
        needs_confirmation = (
            cls.danger_to_confirmation(danger)
            or trust >= 2
            or is_write
            or kind == OperationKind.EXECUTE
        )

        return OperationProfile(
            tool_name=tool_name,
            kind=kind,
            danger_level=danger,
            trust_level=trust,
            needs_confirmation=needs_confirmation,
            is_write=is_write,
            reason=f"kind={kind.value}, danger={danger}, trust={trust}",
        )


# 模块级单例入口
_policy = ToolPolicy()


def get_policy() -> ToolPolicy:
    return _policy


__all__ = [
    "OperationKind",
    "OperationProfile",
    "ToolPolicy",
    "get_policy",
    "VALID_DANGER_LEVELS",
]
