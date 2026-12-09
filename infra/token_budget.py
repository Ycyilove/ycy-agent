"""Token 预算工具：估算与按 token 截断。

放在 infra（中性层）供 core / tools 共同使用，避免 core → tools 的反向依赖。
只用于上下文预算护栏，不追求精确（中文 ≈1.5 字符/token，其他 ≈4 字符/token）。
"""
from __future__ import annotations

from typing import Optional

# 截断标记
TRUNC_MARK_HEAD = "...(早期内容已省略)\n"
TRUNC_MARK_TAIL = "\n...(内容已截断)"


def estimate_tokens(text: Optional[str]) -> int:
    """粗略估算 token 数。"""
    if not text:
        return 0
    cn = 0
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff":
            cn += 1
    other = len(text) - cn
    return int(cn / 1.5 + other / 4) + 1


def truncate_to_tokens(
    text: Optional[str],
    max_tokens: int,
    *,
    keep_tail: bool = False,
) -> str:
    """按 token 预算截断文本。

    keep_tail=True 时保留尾部（用于历史：近期信息更重要）。
    返回的文本始终带截断标记，便于 LLM 知道内容不完整。
    """
    if not text:
        return ""
    max_tokens = max(8, int(max_tokens))
    if estimate_tokens(text) <= max_tokens:
        return text

    # 按估算比例切，留 5% 余量避免二次超限
    ratio = max_tokens / max(1, estimate_tokens(text))
    cut = max(1, int(len(text) * ratio * 0.95))
    if keep_tail:
        return TRUNC_MARK_HEAD + text[-cut:]
    return text[:cut] + TRUNC_MARK_TAIL


__all__ = ["estimate_tokens", "truncate_to_tokens"]
