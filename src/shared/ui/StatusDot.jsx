/**
 * StatusDot — 状态指示灯。
 *
 * Props:
 *   status: 'online' | 'offline' | 'busy' | 'error' | 'idle'
 *   label?: 可选文字标签（点右侧）
 *   size?: 'sm' (6px) | 'md' (8px) | 'lg' (12px)，默认 md
 *
 * 颜色映射（使用 tokens.css 里的 CSS 变量）：
 *   online  → --success (#22C55E)
 *   offline → --dim     (#525252)
 *   busy    → --accent  (#EAB308) + 闪烁动画
 *   error   → --danger  (#EF4444)
 *   idle    → --muted   (#8F8F8F)
 */
import React from 'react';

const SIZE_MAP = { sm: 6, md: 8, lg: 12 };

const COLOR_MAP = {
  online: 'var(--success)',
  offline: 'var(--dim)',
  busy: 'var(--accent)',
  error: 'var(--danger)',
  idle: 'var(--muted)',
};

export default function StatusDot({ status = 'idle', label, size = 'md' }) {
  const dotSize = SIZE_MAP[size] ?? SIZE_MAP.md;
  const color = COLOR_MAP[status] ?? COLOR_MAP.idle;
  const isBusy = status === 'busy';

  return (
    <span
      className="inline-flex items-center gap-1.5 select-none"
      title={status}
    >
      <span
        style={{
          width: dotSize,
          height: dotSize,
          borderRadius: '50%',
          backgroundColor: color,
          display: 'inline-block',
          flexShrink: 0,
          boxShadow: status === 'online'
            ? `0 0 6px ${color}40`
            : status === 'error'
            ? `0 0 6px ${color}40`
            : 'none',
          animation: isBusy ? 'status-pulse 1.2s ease-in-out infinite' : 'none',
        }}
      />
      {label && (
        <span
          className="text-xs"
          style={{ color: 'var(--muted)' }}
        >
          {label}
        </span>
      )}
    </span>
  );
}
