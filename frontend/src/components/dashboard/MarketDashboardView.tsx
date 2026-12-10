import React, { startTransition, useEffect, useMemo, useState } from 'react';
import {
  TrendingUp,
  TrendingDown,
  RefreshCw,
  Sparkles,
  Clock,
  ArrowUpRight,
  ArrowDownRight,
  ChevronRight,
} from 'lucide-react';
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
  Cell,
} from 'recharts';
import { MacroIndicator, MarketDashboardResponse, StockQuote } from '../../types/api';
import { api } from '../../lib/api';
import { formatCurrency, formatPercent, formatCompactNumber } from '../../lib/utils';
import { CountryFlag } from '../common/CountryFlag';
import { MacroPulseStrip } from './MacroPulseStrip';

const macroCache = new Map<string, MacroIndicator[]>();

interface MarketDashboardViewProps {
  country: 'IN' | 'US';
  dashboardData: MarketDashboardResponse | null;
  isLoading: boolean;
  onRefresh: () => void;
  onSelectTicker: (ticker: string) => void;
  onAskFollowUp?: (prompt: string) => void;
}

export const MarketDashboardView: React.FC<MarketDashboardViewProps> = ({
  country,
  dashboardData,
  isLoading,
  onRefresh,
  onSelectTicker,
  onAskFollowUp,
}) => {
  const validIndices = useMemo(
    () => (dashboardData?.indices || []).filter((idx) => (idx.price ?? 0) > 0),
    [dashboardData]
  );

  // Lazy fallback for older cached dashboard snapshots that pre-date macro_indicators
  const snapshotMacros = dashboardData?.macro_indicators;
  const hasSnapshotMacros = Array.isArray(snapshotMacros) && snapshotMacros.length > 0;
  const [fetchedMacros, setFetchedMacros] = useState<{
    country: string;
    indicators: MacroIndicator[];
  } | null>(null);

  useEffect(() => {
    if (hasSnapshotMacros) {
      macroCache.set(country, snapshotMacros);
      return;
    }

    if (macroCache.has(country)) {
      return;
    }

    const controller = new AbortController();
    api
      .getMacroPulse(country, false, undefined, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        const list = Array.isArray(res.indicators) ? res.indicators : [];
        macroCache.set(country, list);
        startTransition(() => {
          setFetchedMacros({ country, indicators: list });
        });
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          startTransition(() => {
            setFetchedMacros({ country, indicators: [] });
          });
        }
      });

    return () => controller.abort();
  }, [country, hasSnapshotMacros, snapshotMacros]);

  const cachedCountryMacros = macroCache.get(country);
  const macroIndicators = hasSnapshotMacros
    ? snapshotMacros
    : fetchedMacros?.country === country
      ? fetchedMacros.indicators
      : cachedCountryMacros ?? [];
  const isMacroLoading =
    !hasSnapshotMacros && cachedCountryMacros === undefined && fetchedMacros?.country !== country;

  const gainers = useMemo(() => (dashboardData?.gainers || []).slice(0, 5), [dashboardData]);
  const losers = useMemo(() => (dashboardData?.losers || []).slice(0, 5), [dashboardData]);

  const maxMoverAbs = useMemo(() => {
    const all = [...gainers, ...losers].map((s) => Math.abs(s.change_percent ?? 0));
    return Math.max(1, ...all);
  }, [gainers, losers]);

  const moverChartData = useMemo(() => {
    const combined = [
      ...gainers.slice(0, 3).map((s) => ({
        ticker: s.ticker.replace(/\.(NS|BO)$/, ''),
        fullTicker: s.ticker,
        pct: Number((s.change_percent ?? 0).toFixed(2)),
        isGain: true,
      })),
      ...losers.slice(0, 3).map((s) => ({
        ticker: s.ticker.replace(/\.(NS|BO)$/, ''),
        fullTicker: s.ticker,
        pct: Number((s.change_percent ?? 0).toFixed(2)),
        isGain: false,
      })),
    ];
    return combined;
  }, [gainers, losers]);

  return (
    <div className="space-y-6 pb-6 max-w-7xl mx-auto w-full">
      {/* 1. Clean View Header (Single Country Switcher lives in global Header) */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-4 border-b border-white/[0.08]">
        <div className="flex items-center gap-3 min-w-0">
          <CountryFlag country={country} className="w-8 h-[22px] rounded-sm shrink-0" />
          <div className="min-w-0">
            <h1
              data-view-heading
              tabIndex={-1}
              className="font-display text-xl sm:text-2xl font-bold tracking-tight text-white focus:outline-none"
            >
              {country === 'IN' ? 'Indian Markets' : 'US Markets'}
            </h1>
            <p className="text-xs text-slate-400 mt-0.5">
              Benchmark indices, session movers, and daily macro synthesis
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2.5 shrink-0 flex-wrap justify-end">
          {dashboardData && (
            <span
              className={`inline-flex items-center gap-1.5 text-[11px] font-mono font-medium px-2.5 py-1 rounded-full border whitespace-nowrap ${
                dashboardData.stale
                  ? 'bg-amber-500/10 text-amber-300 border-amber-500/30'
                  : dashboardData.is_cached
                    ? 'bg-indigo-500/10 text-indigo-300 border-indigo-400/25'
                    : 'bg-emerald-500/10 text-emerald-300 border-emerald-500/30'
              }`}
            >
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  dashboardData.stale
                    ? 'bg-amber-400 animate-pulse'
                    : dashboardData.is_cached
                      ? 'bg-indigo-400'
                      : 'bg-emerald-400'
                }`}
              />
              {dashboardData.stale
                ? isLoading
                  ? 'Cached · Refreshing'
                  : 'Stale Cache'
                : dashboardData.is_cached
                  ? 'Cached'
                  : 'Live'}
            </span>
          )}

          {dashboardData?.last_updated && (
            <div className="inline-flex items-center gap-1.5 text-xs text-slate-400 font-mono tabular-nums whitespace-nowrap px-2.5 py-1.5 rounded-lg bg-terminal-card border border-white/[0.06]">
              <Clock className="w-3.5 h-3.5 text-slate-400 shrink-0" />
              <span className="trim-cap">
                {new Date(dashboardData.last_updated).toLocaleTimeString([], {
                  hour: '2-digit',
                  minute: '2-digit',
                })}
              </span>
            </div>
          )}

          <button
            type="button"
            onClick={onRefresh}
            disabled={isLoading}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-terminal-panel hover:bg-terminal-panelHover text-slate-200 border border-white/[0.1] hover:border-white/[0.18] text-xs font-medium transition disabled:opacity-50 whitespace-nowrap"
          >
            <RefreshCw
              className={`w-3.5 h-3.5 ${isLoading ? 'animate-spin text-terminal-accentLight' : ''}`}
            />
            <span className="trim-cap">{isLoading ? 'Refreshing' : 'Refresh'}</span>
          </button>
        </div>
      </div>

      {/* 2. Compact Benchmark Indices Strip */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3">
        {isLoading && validIndices.length === 0 ? (
          [1, 2, 3, 4].map((i) => (
            <div
              key={i}
              className="h-24 rounded-xl bg-terminal-panel border border-white/[0.08] animate-pulse px-3.5 py-3 space-y-2.5"
            >
              <div className="flex justify-between">
                <div className="h-3 w-20 rounded bg-white/[0.08]" />
                <div className="h-3 w-12 rounded bg-white/[0.06]" />
              </div>
              <div className="h-5 w-28 rounded bg-white/[0.1]" />
              <div className="h-3 w-20 rounded bg-white/[0.06]" />
            </div>
          ))
        ) : validIndices.length > 0 ? (
          validIndices.map((idx, index) => {
            const isPositive = (idx.change ?? 0) >= 0;
            return (
              <button
                key={idx.ticker || idx.name || `idx-${index}`}
                type="button"
                onClick={() => idx.ticker && onSelectTicker(idx.ticker)}
                className="group relative text-left rounded-xl bg-terminal-panel hover:bg-terminal-panelHover border border-white/[0.08] hover:border-white/[0.16] px-3.5 py-3 transition overflow-hidden focus:outline-none focus-visible:ring-1 focus-visible:ring-terminal-accent"
              >
                {/* Directional top hairline accent */}
                <div
                  className={`absolute inset-x-0 top-0 h-[2px] opacity-70 ${
                    isPositive ? 'bg-emerald-500/70' : 'bg-rose-500/70'
                  }`}
                />

                <div className="flex items-center justify-between gap-2 text-xs mb-1">
                  <span className="font-semibold text-slate-200 group-hover:text-white truncate transition">
                    {idx.name || idx.ticker}
                  </span>
                  <span className="font-mono text-[10px] text-slate-400 shrink-0">
                    {idx.ticker}
                  </span>
                </div>

                <div className="text-lg font-bold font-mono tabular-nums text-white tracking-tight leading-snug">
                  {formatCurrency(idx.price ?? 0, idx.currency || (country === 'IN' ? 'INR' : 'USD'))}
                </div>

                <div className="flex items-center justify-between text-xs mt-1">
                  <span
                    className={`inline-flex items-center gap-0.5 font-semibold font-mono tabular-nums ${
                      isPositive ? 'text-emerald-400' : 'text-rose-400'
                    }`}
                  >
                    {isPositive ? (
                      <ArrowUpRight className="w-3.5 h-3.5" />
                    ) : (
                      <ArrowDownRight className="w-3.5 h-3.5" />
                    )}
                    <span>{formatPercent(idx.change_percent ?? 0)}</span>
                  </span>
                  <span className="text-[11px] font-mono tabular-nums text-slate-400">
                    {isPositive ? '+' : ''}
                    {(idx.change ?? 0).toFixed(2)}
                  </span>
                </div>
              </button>
            );
          })
        ) : (
          <div className="col-span-full py-6 rounded-xl bg-terminal-panel border border-white/[0.08] text-center space-y-2">
            <p className="text-xs text-slate-300">Market index quotes are currently unavailable.</p>
            <button
              type="button"
              onClick={onRefresh}
              className="text-xs font-medium text-terminal-accentLight hover:text-white transition"
            >
              Try refreshing
            </button>
          </div>
        )}
      </div>

      {/* 2.5 Symmetric FRED Macroeconomic Pulse Strip (IN & US Parity) */}
      <MacroPulseStrip
        country={country}
        indicators={macroIndicators}
        isLoading={isLoading || isMacroLoading}
        onAskFollowUp={onAskFollowUp}
      />

      {/* 3. AI Macro Brief Card with Subtle Ambient Violet Glow & Follow-up Action */}
      <div className="rounded-xl bg-terminal-panel ambient-violet-card border border-white/[0.08] p-5 sm:p-6 shadow-panel">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div className="flex items-center gap-2 text-terminal-accentSoft font-semibold text-base">
            <Sparkles className="w-4 h-4 text-terminal-accentLight shrink-0" />
            <span>Daily Market Macro Brief</span>
          </div>

          {onAskFollowUp && (
            <button
              type="button"
              onClick={() =>
                onAskFollowUp(
                  `Give me a deeper sector breakdown and key catalysts behind today's ${
                    country === 'IN' ? 'Indian' : 'US'
                  } market move.`
                )
              }
              className="inline-flex items-center gap-1 text-xs font-medium text-terminal-accentLight hover:text-white transition"
            >
              <span>Ask follow-up</span>
              <ChevronRight className="w-3.5 h-3.5" />
            </button>
          )}
        </div>

        {isLoading && !dashboardData ? (
          <div className="space-y-2.5 animate-pulse">
            <div className="h-4 bg-white/[0.06] rounded w-3/4" />
            <div className="h-4 bg-white/[0.06] rounded w-full" />
            <div className="h-4 bg-white/[0.06] rounded w-5/6" />
          </div>
        ) : (
          <p className="text-[15px] sm:text-base text-slate-200 leading-[1.7] max-w-4xl">
            {dashboardData?.market_summary ||
              'Market participants are monitoring macroeconomic indicators, bond yields, and central bank commentary. Key sectors display mixed performance amid institutional portfolio rebalancing.'}
          </p>
        )}
      </div>

      {/* 4. Session Movers Spread Chart (Recharts) when movers exist */}
      {moverChartData.length > 0 && (
        <div className="rounded-xl bg-terminal-panel border border-white/[0.08] p-4 sm:p-5">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-xs font-mono uppercase tracking-wider text-slate-400 font-medium">
              Session Movers Spread (%)
            </h2>
            <span className="text-[11px] text-slate-400">Click any stock below to inspect</span>
          </div>
          <div className="h-36 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart
                data={moverChartData}
                margin={{ top: 6, right: 12, left: -16, bottom: 0 }}
              >
                <XAxis
                  dataKey="ticker"
                  tick={{ fill: '#9ca3af', fontSize: 11, fontFamily: 'JetBrains Mono, monospace' }}
                  axisLine={{ stroke: 'rgba(255,255,255,0.08)' }}
                  tickLine={false}
                />
                <YAxis
                  tick={{ fill: '#9ca3af', fontSize: 10, fontFamily: 'JetBrains Mono, monospace' }}
                  axisLine={false}
                  tickLine={false}
                  tickFormatter={(v) => `${v > 0 ? '+' : ''}${v}%`}
                />
                <Tooltip
                  cursor={{ fill: 'rgba(255,255,255,0.04)' }}
                  contentStyle={{
                    backgroundColor: '#14131b',
                    borderColor: 'rgba(255,255,255,0.14)',
                    borderRadius: '0.6rem',
                    fontSize: '12px',
                    fontFamily: 'JetBrains Mono, monospace',
                    color: '#f1f5f9',
                  }}
                  labelStyle={{ color: '#9ca3af', marginBottom: '2px' }}
                  itemStyle={{ color: '#f1f5f9' }}
                  formatter={(value: unknown) => {
                    const num = Number(value ?? 0);
                    return [`${num > 0 ? '+' : ''}${num.toFixed(2)}%`, 'Change'];
                  }}
                />
                <Bar
                  dataKey="pct"
                  radius={[4, 4, 4, 4]}
                  maxBarSize={42}
                  isAnimationActive={false}
                  onClick={(entry) => {
                    const payload = (entry as { payload?: { fullTicker?: string } })?.payload;
                    if (payload?.fullTicker) onSelectTicker(payload.fullTicker);
                  }}
                  className="cursor-pointer"
                >
                  {moverChartData.map((entry, idx) => (
                    <Cell
                      key={`mover-${idx}`}
                      fill={entry.isGain ? '#10B981' : '#F43F5E'}
                      fillOpacity={0.85}
                    />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>
      )}

      {/* 5. Top Gainers & Decliners Lists with Proportional Magnitude Bars */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 sm:gap-5 items-stretch">
        {/* Standout Gainers */}
        <div className="rounded-xl bg-terminal-panel border border-white/[0.08] p-4 sm:p-5 flex flex-col">
          <div className="flex items-center justify-between mb-3.5">
            <div className="flex items-center gap-2 text-emerald-400 font-semibold text-sm">
              <TrendingUp className="w-4 h-4" />
              <span>Standout Gainers</span>
            </div>
            <span className="text-[11px] font-mono tabular-nums text-slate-400">
              {gainers.length} movers
            </span>
          </div>

          <div className="space-y-2 flex-1">
            {gainers.length > 0 ? (
              gainers.map((stock) => (
                <StockMoverRow
                  key={stock.ticker}
                  stock={stock}
                  isGain
                  maxAbs={maxMoverAbs}
                  onSelectTicker={onSelectTicker}
                />
              ))
            ) : (
              <p className="text-xs text-slate-400 py-6 text-center">No gainers recorded</p>
            )}
          </div>
        </div>

        {/* Standout Decliners */}
        <div className="rounded-xl bg-terminal-panel border border-white/[0.08] p-4 sm:p-5 flex flex-col">
          <div className="flex items-center justify-between mb-3.5">
            <div className="flex items-center gap-2 text-rose-400 font-semibold text-sm">
              <TrendingDown className="w-4 h-4" />
              <span>Standout Decliners</span>
            </div>
            <span className="text-[11px] font-mono tabular-nums text-slate-400">
              {losers.length} movers
            </span>
          </div>

          <div className="space-y-2 flex-1">
            {losers.length > 0 ? (
              losers.map((stock) => (
                <StockMoverRow
                  key={stock.ticker}
                  stock={stock}
                  isGain={false}
                  maxAbs={maxMoverAbs}
                  onSelectTicker={onSelectTicker}
                />
              ))
            ) : (
              <p className="text-xs text-slate-400 py-6 text-center">No decliners recorded</p>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};

interface StockMoverRowProps {
  stock: StockQuote;
  isGain: boolean;
  maxAbs: number;
  onSelectTicker: (ticker: string) => void;
}

const StockMoverRow: React.FC<StockMoverRowProps> = ({
  stock,
  isGain,
  maxAbs,
  onSelectTicker,
}) => {
  const magnitudePct = Math.max(
    8,
    Math.min(100, (Math.abs(stock.change_percent ?? 0) / maxAbs) * 100)
  );

  return (
    <button
      type="button"
      onClick={() => onSelectTicker(stock.ticker)}
      className="relative w-full text-left flex items-center justify-between gap-3 p-3 rounded-lg bg-terminal-card hover:bg-terminal-panelHover border border-white/[0.06] hover:border-white/[0.15] transition group overflow-hidden focus:outline-none focus-visible:ring-1 focus-visible:ring-terminal-accent"
    >
      {/* Subtle proportional magnitude tint along right side */}
      <div
        className={`pointer-events-none absolute inset-y-0 right-0 opacity-[0.07] group-hover:opacity-[0.12] transition-opacity ${
          isGain ? 'bg-emerald-400' : 'bg-rose-400'
        }`}
        style={{ width: `${magnitudePct * 0.45}%` }}
        aria-hidden="true"
      />

      <div className="min-w-0 relative">
        <div className="flex items-center gap-2 min-w-0">
          <span className="font-bold text-xs text-slate-100 group-hover:text-terminal-accentSoft transition font-mono shrink-0">
            {stock.ticker}
          </span>
          <span className="text-xs text-slate-400 truncate">
            {stock.name}
          </span>
        </div>
        {stock.volume ? (
          <span className="text-[10px] font-mono tabular-nums text-slate-400 block mt-0.5">
            Vol {formatCompactNumber(stock.volume)}
          </span>
        ) : null}
      </div>

      <div className="text-right shrink-0 relative flex items-center gap-2.5">
        <div>
          <div className="font-mono text-xs font-semibold tabular-nums text-slate-100">
            {formatCurrency(stock.price, stock.currency)}
          </div>
          <div
            className={`inline-flex items-center justify-end text-[11px] font-mono font-semibold tabular-nums ${
              isGain ? 'text-emerald-400' : 'text-rose-400'
            }`}
          >
            {formatPercent(stock.change_percent)}
          </div>
        </div>
        <ChevronRight className="w-3.5 h-3.5 text-slate-500 group-hover:text-terminal-accentLight group-hover:translate-x-0.5 transition" />
      </div>
    </button>
  );
};
