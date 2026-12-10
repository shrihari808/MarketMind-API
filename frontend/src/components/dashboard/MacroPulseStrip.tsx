import React, { memo } from 'react';
import { ChevronRight } from 'lucide-react';
import { MacroIndicator } from '../../types/api';

interface MacroPulseStripProps {
  country: 'IN' | 'US';
  indicators: MacroIndicator[];
  isLoading?: boolean;
  onAskFollowUp?: (prompt: string) => void;
}

const MACRO_SKELETON = (
  <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-5 gap-3">
    {[1, 2, 3, 4, 5].map((i) => (
      <div
        key={i}
        className="h-[88px] rounded-xl bg-terminal-panel border border-white/[0.08] animate-pulse px-3.5 py-3 space-y-2"
      >
        <div className="h-3 w-24 rounded bg-white/[0.08]" />
        <div className="h-5 w-16 rounded bg-white/[0.1]" />
        <div className="h-2.5 w-20 rounded bg-white/[0.06]" />
      </div>
    ))}
  </div>
);

function formatObservationDate(isoDate: string): string {
  if (!isoDate) return '';
  const parsed = new Date(`${isoDate}T00:00:00Z`);
  if (Number.isNaN(parsed.getTime())) return isoDate;
  return parsed.toLocaleDateString('en-US', {
    month: 'short',
    year: 'numeric',
    timeZone: 'UTC',
  });
}

function formatMacroValue(value: number, unit: string): string {
  if (unit === '%') return `${value.toFixed(2)}%`;
  if (unit === 'INR') return `₹${value.toFixed(2)}`;
  return `${value.toFixed(2)} ${unit}`;
}

function formatMacroDelta(delta: number, unit: string): string {
  const sign = delta > 0 ? '+' : '';
  if (unit === '%') return `${sign}${delta.toFixed(2)}pp`;
  if (unit === 'INR') return `${sign}${delta.toFixed(2)}`;
  return `${sign}${delta.toFixed(2)}`;
}

export const MacroPulseStrip: React.FC<MacroPulseStripProps> = memo(function MacroPulseStrip({
  country,
  indicators,
  isLoading = false,
  onAskFollowUp,
}) {
  if (!isLoading && indicators.length === 0) {
    return null;
  }

  return (
    <section aria-label="Macroeconomic Pulse" className="space-y-2.5">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <h2 className="text-xs font-mono uppercase tracking-wider text-slate-400 font-medium">
            Macroeconomic Pulse
          </h2>
          <span className="text-[10px] font-mono text-slate-500 px-1.5 py-0.5 rounded bg-white/[0.04] border border-white/[0.06]">
            FRED · {country === 'IN' ? 'India' : 'US'}
          </span>
        </div>

        {onAskFollowUp ? (
          <button
            type="button"
            onClick={() =>
              onAskFollowUp(
                country === 'IN'
                  ? 'How are India 10Y G-Sec yields, CPI inflation, Real GDP growth, and USD/INR shaping Nifty 50 equity valuations?'
                  : 'How are the Fed Funds rate, 10Y Treasury yield, CPI inflation, and the 10Y-2Y yield spread shaping S&P 500 valuations?'
              )
            }
            className="inline-flex items-center gap-1 text-xs font-medium text-terminal-accentLight hover:text-white transition-colors duration-150 focus:outline-none focus-visible:ring-1 focus-visible:ring-terminal-accent rounded"
          >
            <span>Analyze macro impact</span>
            <ChevronRight className="w-3.5 h-3.5" />
          </button>
        ) : null}
      </div>

      {isLoading && indicators.length === 0 ? (
        MACRO_SKELETON
      ) : (
        <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-5 gap-3">
          {indicators.map((ind) => {
            const hasDelta = typeof ind.delta === 'number' && Number.isFinite(ind.delta) && ind.delta !== 0;
            // For GDP growth or yield curve spread, positive delta is constructive; for inflation/yields, neutral tint avoids misleading red/green semantics
            const isNeutralMetric = ind.key === 'policy_rate' || ind.key === 'bond_yield_10y' || ind.key === 'fx_or_curve';
            const deltaColor = !hasDelta
              ? 'text-slate-400'
              : isNeutralMetric
                ? 'text-slate-300'
                : ind.key === 'cpi_yoy'
                  ? (ind.delta as number) > 0
                    ? 'text-amber-300'
                    : 'text-emerald-400'
                  : (ind.delta as number) > 0
                    ? 'text-emerald-400'
                    : 'text-rose-400';

            return (
              <div
                key={ind.series_id || ind.key}
                title={ind.description || `${ind.label} (${ind.series_id})`}
                className="rounded-xl bg-terminal-panel border border-white/[0.08] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)] px-3.5 py-3 flex flex-col justify-between min-h-[88px]"
              >
                <div className="flex items-center justify-between gap-1.5">
                  <span className="text-[11px] font-medium text-slate-300 truncate">
                    {ind.label}
                  </span>
                  <span className="text-[9px] font-mono text-slate-500 uppercase shrink-0">
                    {ind.frequency.slice(0, 1)}
                  </span>
                </div>

                <div className="text-lg font-bold font-mono tabular-nums text-white tracking-tight mt-1">
                  {formatMacroValue(ind.value, ind.unit)}
                </div>

                <div className="flex items-center justify-between gap-1.5 mt-1 text-[10px] font-mono tabular-nums">
                  <span className={deltaColor}>
                    {hasDelta ? formatMacroDelta(ind.delta as number, ind.unit) : 'Unchanged'}
                  </span>
                  <span className="text-slate-500 truncate">
                    {formatObservationDate(ind.observation_date)}
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
});
