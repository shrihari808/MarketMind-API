import React from 'react';
import { formatCurrency } from '../../lib/utils';

interface RangeBarProps {
  label: string;
  low?: number | null;
  high?: number | null;
  current?: number | null;
  currency?: string;
}

export const RangeBar: React.FC<RangeBarProps> = ({
  label,
  low,
  high,
  current,
  currency = 'INR',
}) => {
  const hasValidRange =
    typeof low === 'number' &&
    typeof high === 'number' &&
    Number.isFinite(low) &&
    Number.isFinite(high) &&
    high > low;

  let pct: number | null = null;
  if (hasValidRange && typeof current === 'number' && Number.isFinite(current)) {
    pct = Math.max(0, Math.min(100, ((current - low) / (high - low)) * 100));
  }

  return (
    <div className="p-3.5 rounded-xl bg-terminal-card border border-white/[0.08]">
      <div className="flex items-center justify-between text-[11px] text-slate-400 mb-2">
        <span className="font-mono uppercase tracking-wider">{label}</span>
        {pct !== null && (
          <span className="font-mono tabular-nums text-terminal-accentSoft">
            {pct.toFixed(0)}% of range
          </span>
        )}
      </div>

      <div className="relative h-1.5 rounded-full bg-white/[0.08] my-2.5">
        {pct !== null ? (
          <>
            <div
              className="absolute inset-y-0 left-0 rounded-full bg-gradient-to-r from-rose-500/70 via-terminal-accent to-emerald-400"
              style={{ width: `${pct}%` }}
            />
            <div
              className="absolute top-1/2 -translate-y-1/2 -translate-x-1/2 w-3 h-3 rounded-full bg-white border-2 border-terminal-accent shadow-sm"
              style={{ left: `${pct}%` }}
              aria-hidden="true"
            />
          </>
        ) : (
          <div className="absolute inset-0 rounded-full bg-white/[0.04]" />
        )}
      </div>

      <div className="flex items-center justify-between font-mono text-xs tabular-nums text-slate-200">
        <span>{formatCurrency(low, currency)}</span>
        <span>{formatCurrency(high, currency)}</span>
      </div>
    </div>
  );
};
