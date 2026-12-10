"""工具调用成功率统计与临时熔断（P1-2）。

设计目标：
    - 不让"经常超时的 MCP 工具"与"稳定内置工具"获得均等的召回机会
    - 用滑动窗口统计成功率，失败率高的工具降权；极高失败率临时熔断
    - 熔断有 TTL，到期自动恢复试探，避免永久拉黑

阈值（可配置）：
    - 样本数 < MIN_SAMPLES(5) → 不干预（冷启动保护）
    - 成功率 < CIRCUIT_BREAK_RATE(0.20) → 熔断 CIRCUIT_TTL(600s)
    - 成功率 < LOW_RATE(0.50) → 召回权重 × LOW_WEIGHT(0.2)
    - 熔断期内 → 不进入候选（等价于权重 0）

存储：内存 + 可选 JSON 落盘（跨进程重启保留统计）。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, Optional

logger = logging.getLogger(__name__)

_PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
_DEFAULT_PATH = os.path.join(_PROJECT_ROOT, "data", "tool_success_stats.json")


@dataclass
class ToolStats:
    """单个工具的滑动窗口统计。"""
    outcomes: Deque[int] = field(default_factory=lambda: deque(maxlen=50))
    circuit_until: float = 0.0

    @property
    def sample_count(self) -> int:
        return len(self.outcomes)

    @property
    def success_rate(self) -> float:
        if not self.outcomes:
            return 1.0
        return sum(self.outcomes) / len(self.outcomes)

    def is_circuit_open(self, now: float) -> bool:
        return self.circuit_until > now


class SuccessTracker:
    """成功率统计 + 熔断。线程安全。"""

    MIN_SAMPLES = 5
    LOW_RATE = 0.50
    LOW_WEIGHT = 0.2
    CIRCUIT_BREAK_RATE = 0.20
    CIRCUIT_TTL = 600.0

    def __init__(self, path: Optional[str] = _DEFAULT_PATH):
        self._path = path
        self._stats: Dict[str, ToolStats] = {}
        self._lock = threading.RLock()
        self._load()

    # ── 持久化 ──
    def _load(self) -> None:
        if not self._path or not os.path.isfile(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for name, item in (data or {}).items():
                st = ToolStats()
                st.outcomes.extend(item.get("outcomes", [])[-50:])
                st.circuit_until = float(item.get("circuit_until", 0.0))
                self._stats[name] = st
            logger.info("[success-tracker] loaded %d tools", len(self._stats))
        except Exception:
            logger.exception("[success-tracker] load failed")

    def _save(self) -> None:
        if not self._path:
            return
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            data = {
                n: {
                    "outcomes": list(s.outcomes),
                    "circuit_until": s.circuit_until,
                }
                for n, s in self._stats.items()
            }
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self._path)
        except Exception:
            logger.exception("[success-tracker] save failed")

    # ── 记录 ──
    def record(self, tool_name: str, success: bool) -> None:
        """记录一次调用结果。"""
        if not tool_name:
            return
        now = time.time()
        with self._lock:
            st = self._stats.setdefault(tool_name, ToolStats())
            st.outcomes.append(1 if success else 0)
            # 熔断检查：样本足够且成功率极低 → 开启/续期熔断
            if st.sample_count >= self.MIN_SAMPLES:
                if st.success_rate < self.CIRCUIT_BREAK_RATE:
                    st.circuit_until = now + self.CIRCUIT_TTL
                    logger.warning(
                        "[success-tracker] 工具 %s 成功率 %.0f%%，熔断 %.0fs",
                        tool_name, st.success_rate * 100, self.CIRCUIT_TTL,
                    )
            self._save()

    # ── 查询 ──
    def weight_for(self, tool_name: str) -> float:
        """返回该工具的召回权重（0=熔断，0.2=降权，1=正常）。"""
        now = time.time()
        with self._lock:
            st = self._stats.get(tool_name)
            if st is None:
                return 1.0
            if st.is_circuit_open(now):
                return 0.0
            if st.sample_count >= self.MIN_SAMPLES and st.success_rate < self.LOW_RATE:
                return self.LOW_WEIGHT
            return 1.0

    def is_available(self, tool_name: str) -> bool:
        return self.weight_for(tool_name) > 0

    def reset(self, tool_name: Optional[str] = None) -> int:
        """清除统计（工具名指定则只清该工具）。"""
        with self._lock:
            if tool_name:
                removed = 1 if tool_name in self._stats else 0
                self._stats.pop(tool_name, None)
            else:
                removed = len(self._stats)
                self._stats.clear()
            self._save()
            return removed

    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        """导出快照（供审计/诊断）。"""
        now = time.time()
        with self._lock:
            return {
                n: {
                    "samples": s.sample_count,
                    "success_rate": round(s.success_rate, 3),
                    "weight": self.weight_for(n),
                    "circuit_open": s.is_circuit_open(now),
                }
                for n, s in self._stats.items()
            }


_store: Optional[SuccessTracker] = None
_store_lock = threading.Lock()


def get_success_tracker() -> SuccessTracker:
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = SuccessTracker()
    return _store


__all__ = ["SuccessTracker", "ToolStats", "get_success_tracker"]
