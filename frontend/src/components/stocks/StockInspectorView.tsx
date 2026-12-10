import React, { startTransition, useState, useEffect, useCallback, useMemo } from 'react';
import {
  Search,
  TrendingUp,
  TrendingDown,
  Loader2,
  AlertCircle,
  Sparkles,
  ArrowUpRight,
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
import { ConsolidatedStockProfile, StockDeepFundamentals } from '../../types/api';
import { api } from '../../lib/api';
import { formatCurrency, formatPercent, formatCompactNumber } from '../../lib/utils';
import { RangeBar } from '../common/RangeBar';
import { DeepFundamentalsPanel } from './DeepFundamentalsPanel';

const deepFundamentalsCache = new Map<string, StockDeepFundamentals>();

interface StockInspectorViewProps {
  initialTicker?: string;
  selectionNonce?: number;
  country?: 'IN' | 'US';
  onAskAboutStock: (query: string) => void;
  clientId: string;
}

const STARTER_STOCKS = {
  IN: [
    { ticker: 'RELIANCE.NS', name: 'Reliance Industries', sector: 'Energy & Telecom' },
    { ticker: 'TCS.NS', name: 'Tata Consultancy Services', sector: 'IT Services' },
    { ticker: 'HDFCBANK.NS', name: 'HDFC Bank', sector: 'Private Banking' },
    { ticker: 'AXISBANK.NS', name: 'Axis Bank', sector: 'Private Banking' },
  ],
  US: [
    { ticker: 'NVDA', name: 'NVIDIA Corp.', sector: 'Semiconductors' },
    { ticker: 'AAPL', name: 'Apple Inc.', sector: 'Consumer Tech' },
    { ticker: 'MSFT', name: 'Microsoft Corp.', sector: 'Cloud & AI' },
    { ticker: 'GOOGL', name: 'Alphabet Inc.', sector: 'Internet & AI' },
  ],
};

export const StockInspectorView: React.FC<StockInspectorViewProps> = ({
  initialTicker = '',
  selectionNonce = 0,
  country = 'IN',
  onAskAboutStock,
  clientId,
}) => {
  const defaultTicker = country === 'IN' ? 'RELIANCE.NS' : 'NVDA';
  const [ticker, setTicker] = useState(initialTicker || defaultTicker);
  const [profile, setProfile] = useState<ConsolidatedStockProfile | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [deepState, setDeepState] = useState<{
    ticker: string;
    data: StockDeepFundamentals | null;
    error: string | null;
  } | null>(null);

  const handleSearch = useCallback(
    async (targetTicker: string) => {
      const cleaned = targetTicker.trim().toUpperCase();
      if (!cleaned) return;
      setIsLoading(true);
      setError(null);

      try {
        const data = await api.getStockProfile(cleaned, clientId);
        setProfile(data);
      } catch (err: any) {
        setError(err.message || 'Failed to fetch stock profile.');
      } finally {
        setIsLoading(false);
      }
    },
    [clientId]
  );

  // Auto-load whenever user arrives by clicking a ticker from Dashboard or Header Marquee
  useEffect(() => {
    if (!initialTicker || selectionNonce <= 0) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      if (cancelled) return;
      setTicker(initialTicker);
      handleSearch(initialTicker);
    }, 0);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [initialTicker, selectionNonce, handleSearch]);

  // Lazy non-blocking fetch for 4-year statements, Piotroski/DCF, consensus, ownership & calendar
  const activeProfileTicker = profile?.ticker ?? null;
  const cachedDeep = activeProfileTicker ? deepFundamentalsCache.get(activeProfileTicker) ?? null : null;

  useEffect(() => {
    if (!activeProfileTicker || deepFundamentalsCache.has(activeProfileTicker)) {
      return;
    }

    const controller = new AbortController();
    api
      .getStockDeepFundamentals(activeProfileTicker, clientId, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        deepFundamentalsCache.set(activeProfileTicker, res);
        startTransition(() => {
          setDeepState({ ticker: activeProfileTicker, data: res, error: null });
        });
      })
      .catch((err: any) => {
        if (controller.signal.aborted) return;
        startTransition(() => {
          setDeepState({
            ticker: activeProfileTicker,
            data: null,
            error: err?.message || 'Unable to load deep fundamentals',
          });
        });
      });

    return () => controller.abort();
  }, [activeProfileTicker, clientId]);

  const deepData = cachedDeep ?? (deepState?.ticker === activeProfileTicker ? deepState.data : null);
  const deepError = cachedDeep ? null : (deepState?.ticker === activeProfileTicker ? deepState.error : null);
  const isDeepLoading = Boolean(
    activeProfileTicker && !cachedDeep && deepState?.ticker !== activeProfileTicker
  );

  const quote = profile?.quote;
  const funds = profile?.fundamentals;
  const currency = quote?.currency || funds?.currency || (country === 'IN' ? 'INR' : 'USD');
  const resolvedPrice = quote?.price ?? quote?.current_price ?? null;
  const isPositive = (quote?.change ?? 0) >= 0;

  // Avoid repeating ticker twice if company name matches ticker
  const companyTitle =
    quote?.name && quote.name.toUpperCase() !== profile?.ticker.toUpperCase()
      ? quote.name
      : funds?.company_name && funds.company_name.toUpperCase() !== profile?.ticker.toUpperCase()
        ? funds.company_name
        : null;

  const formatDividendYield = (val?: number | null) => {
    if (val === undefined || val === null || isNaN(val)) return '—';
    const pct = val > 0.2 ? val : val * 100;
    return `${pct.toFixed(2)}%`;
  };

  // Truthful Recharts financial comparison bar chart when backend provides income/cashflow numbers
  const financialChartData = useMemo(() => {
    const items: Array<{ metric: string; value: number; color: string }> = [];
    if (typeof funds?.revenue === 'number' && funds.revenue > 0) {
      items.push({ metric: 'Revenue', value: funds.revenue, color: '#9013fe' });
    }
    if (typeof funds?.net_income === 'number' && funds.net_income !== 0) {
      items.push({
        metric: 'Net Income',
        value: funds.net_income,
        color: funds.net_income >= 0 ? '#10B981' : '#F43F5E',
      });
    }
    if (typeof funds?.free_cash_flow === 'number' && funds.free_cash_flow !== 0) {
      items.push({
        metric: 'Free Cash Flow',
        value: funds.free_cash_flow,
        color: funds.free_cash_flow >= 0 ? '#38BDF8' : '#F43F5E',
      });
    }
    return items;
  }, [funds]);

  const quickChips = ['RELIANCE.NS', 'TCS.NS', 'HDFCBANK.NS', 'NVDA', 'AAPL', 'MSFT'];
  const starterCards = STARTER_STOCKS[country];

  return (
    <div className="space-y-6 pb-8 max-w-5xl mx-auto w-full">
      {/* Header */}
      <div className="pb-4 border-b border-white/[0.08]">
        <h1
          data-view-heading
          tabIndex={-1}
          className="font-display text-xl sm:text-2xl font-bold text-white tracking-tight focus:outline-none"
        >
          Stock Inspector
        </h1>
        <p className="text-xs text-slate-400 mt-1">
          Live quotes, trading ranges, and valuation fundamentals across NSE/BSE and US exchanges
        </p>
      </div>

      {/* Primary Search Card */}
      <div className="p-4 rounded-xl bg-terminal-panel border border-white/[0.08] shadow-panel">
        <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
          <div className="relative flex-1 flex items-center">
            <Search className="w-4 h-4 text-slate-400 absolute left-3 pointer-events-none" />
            <input
              type="text"
              value={ticker}
              onChange={(e) => setTicker(e.target.value.toUpperCase())}
              onKeyDown={(e) => {
                if (e.key === 'Enter') handleSearch(ticker);
              }}
              placeholder="Enter ticker (e.g. RELIANCE.NS, TCS.NS, NVDA, AAPL)..."
              aria-label="Stock ticker symbol"
              className="w-full bg-terminal-card border border-white/[0.1] focus:border-terminal-accent/70 focus:shadow-violet-glow rounded-lg pl-9 pr-3 py-2 text-xs text-slate-100 font-mono uppercase placeholder-slate-400/70 focus:outline-none transition"
            />
          </div>
          <button
            type="button"
            onClick={() => handleSearch(ticker)}
            disabled={isLoading || !ticker.trim()}
            className="inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-lg bg-terminal-accent hover:bg-terminal-accentHover text-white font-semibold text-xs transition disabled:opacity-50 shrink-0"
          >
            {isLoading ? (
              <>
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                <span>Fetching...</span>
              </>
            ) : (
              <>
                <Search className="w-3.5 h-3.5" />
                <span>Inspect</span>
              </>
            )}
          </button>
        </div>

        {/* Scroll-Fade Quick Ticker Chips */}
        <div className="flex items-center gap-2 mt-3 text-xs scroll-fade-x scrollbar-none">
          <span className="text-[10px] font-mono text-slate-400 uppercase tracking-wider shrink-0">
            Quick:
          </span>
          {quickChips.map((t) => (
            <button
              key={t}
              type="button"
              onClick={() => {
                setTicker(t);
                handleSearch(t);
              }}
              className={`px-2.5 py-1 rounded-md border font-mono text-[11px] transition shrink-0 whitespace-nowrap ${
                profile?.ticker === t
                  ? 'bg-terminal-accent/20 border-terminal-accent/50 text-terminal-accentSoft'
                  : 'bg-terminal-card hover:bg-terminal-panelHover border-white/[0.08] text-slate-300 hover:text-white'
              }`}
            >
              {t}
            </button>
          ))}
        </div>

        {error && (
          <div className="mt-3 p-3 rounded-lg bg-rose-950/40 border border-rose-500/30 text-xs text-rose-300 flex items-center gap-2">
            <AlertCircle className="w-4 h-4 text-rose-400 shrink-0" />
            <span>{error}</span>
          </div>
        )}
      </div>

      {/* Loading Skeleton */}
      {isLoading && !profile && (
        <div className="space-y-4 animate-pulse">
          <div className="h-44 rounded-xl bg-terminal-panel border border-white/[0.08] p-6" />
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            {[1, 2, 3].map((n) => (
              <div key={n} className="h-24 rounded-xl bg-terminal-panel border border-white/[0.08]" />
            ))}
          </div>
        </div>
      )}

      {/* Populated Stock Profile */}
      {profile ? (
        <div className="space-y-5">
          {/* Quote Overview Card */}
          <div className="p-5 sm:p-6 rounded-xl bg-terminal-panel border border-white/[0.08] shadow-panel space-y-5">
            <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-4 pb-4 border-b border-white/[0.08]">
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-2.5">
                  <span className="font-mono text-xs px-2.5 py-1 rounded-md bg-terminal-accent/15 text-terminal-accentSoft font-bold border border-terminal-accent/35 trim-cap">
                    {profile.ticker}
                  </span>
                  {companyTitle && (
                    <h2 className="font-display text-xl sm:text-2xl font-bold text-white tracking-tight">
                      {companyTitle}
                    </h2>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
                  <span>{funds?.sector || 'Equities'}</span>
                  {funds?.industry && (
                    <>
                      <span>•</span>
                      <span>{funds.industry}</span>
                    </>
                  )}
                </div>
              </div>

              <div className="text-left sm:text-right">
                <div className="text-2xl sm:text-3xl font-bold font-mono tabular-nums text-white tracking-tight">
                  {formatCurrency(resolvedPrice, currency)}
                </div>
                <div
                  className={`inline-flex items-center gap-1 font-mono text-xs font-semibold tabular-nums mt-1 px-2 py-0.5 rounded-md ${
                    isPositive
                      ? 'text-emerald-400 bg-emerald-500/10'
                      : 'text-rose-400 bg-rose-500/10'
                  }`}
                >
                  {isPositive ? (
                    <TrendingUp className="w-3.5 h-3.5" />
                  ) : (
                    <TrendingDown className="w-3.5 h-3.5" />
                  )}
                  <span>{formatPercent(quote?.change_percent)}</span>
                  <span>
                    ({isPositive ? '+' : ''}
                    {(quote?.change ?? 0).toFixed(2)})
                  </span>
                </div>
              </div>
            </div>

            {/* Day Range & 52-Week Range Visual Bars */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
              <RangeBar
                label="Day Range"
                low={quote?.day_low}
                high={quote?.day_high}
                current={resolvedPrice}
                currency={currency}
              />
              <RangeBar
                label="52-Week Range"
                low={quote?.year_low}
                high={quote?.year_high}
                current={resolvedPrice}
                currency={currency}
              />
            </div>

            {/* Quick Telemetry Row (replaces redundant CURRENCY slot with EPS) */}
            <div className="grid grid-cols-3 gap-3 text-xs font-mono">
              <div className="p-3 rounded-lg bg-terminal-card border border-white/[0.06]">
                <span className="text-slate-400 text-[10px] uppercase tracking-wider block">
                  Market Cap
                </span>
                <span className="text-slate-100 font-semibold tabular-nums block mt-1">
                  {formatCompactNumber(funds?.market_cap ?? quote?.market_cap)}
                </span>
              </div>
              <div className="p-3 rounded-lg bg-terminal-card border border-white/[0.06]">
                <span className="text-slate-400 text-[10px] uppercase tracking-wider block">
                  Volume
                </span>
                <span className="text-slate-100 font-semibold tabular-nums block mt-1">
                  {formatCompactNumber(quote?.volume)}
                </span>
              </div>
              <div className="p-3 rounded-lg bg-terminal-card border border-white/[0.06]">
                <span className="text-slate-400 text-[10px] uppercase tracking-wider block">
                  EPS (TTM)
                </span>
                <span className="text-slate-100 font-semibold tabular-nums block mt-1">
                  {typeof funds?.eps === 'number'
                    ? formatCurrency(funds.eps, currency)
                    : '—'}
                </span>
              </div>
            </div>
          </div>

          {/* Single-year scale snapshot shown only until 4-year trajectory hydrates (no duplicate facts) */}
          {financialChartData.length > 0 && !(deepData && deepData.annual_income.length > 0) ? (
            <div className="p-5 rounded-xl bg-terminal-panel border border-white/[0.08]">
              <div className="flex items-center justify-between mb-3">
                <h3 className="text-xs font-mono uppercase tracking-wider text-slate-400 font-medium">
                  Financial Scale Snapshot ({currency})
                </h3>
              </div>
              <div className="h-44 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart
                    data={financialChartData}
                    margin={{ top: 8, right: 16, left: 4, bottom: 0 }}
                  >
                    <XAxis
                      dataKey="metric"
                      tick={{ fill: '#9ca3af', fontSize: 11, fontFamily: 'Inter, sans-serif' }}
                      axisLine={{ stroke: 'rgba(255,255,255,0.08)' }}
                      tickLine={false}
                    />
                    <YAxis
                      tick={{ fill: '#9ca3af', fontSize: 10, fontFamily: 'JetBrains Mono, monospace' }}
                      axisLine={false}
                      tickLine={false}
                      tickFormatter={(v) => formatCompactNumber(Number(v))}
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
                      formatter={(value: unknown) => [
                        formatCompactNumber(Number(value ?? 0)),
                        currency,
                      ]}
                    />
                    <Bar dataKey="value" radius={[6, 6, 0, 0]} maxBarSize={56} isAnimationActive={false}>
                      {financialChartData.map((entry, idx) => (
                        <Cell key={`fin-${idx}`} fill={entry.color} fillOpacity={0.85} />
                      ))}
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
          ) : null}

          {/* Valuation & Profitability Ratios */}
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3.5">
            <MetricCard
              title="Price-to-Earnings (P/E)"
              value={funds?.pe_ratio ? `${funds.pe_ratio.toFixed(2)}x` : '—'}
              subtext="Trailing 12-month earnings multiple"
            />
            <MetricCard
              title="Price-to-Book (P/B)"
              value={funds?.pb_ratio ? `${funds.pb_ratio.toFixed(2)}x` : '—'}
              subtext="Market value relative to book equity"
            />
            <MetricCard
              title="Return on Equity (ROE)"
              value={funds?.roe ? `${(funds.roe * 100).toFixed(2)}%` : '—'}
              subtext="Net income as a share of equity"
            />
            <MetricCard
              title="Debt-to-Equity"
              value={funds?.debt_to_equity ? `${funds.debt_to_equity.toFixed(2)}` : '—'}
              subtext="Balance sheet leverage ratio"
            />
            <MetricCard
              title="Dividend Yield"
              value={formatDividendYield(funds?.dividend_yield)}
              subtext="Annual cash payout relative to price"
            />
            <MetricCard
              title="Free Cash Flow"
              value={formatCompactNumber(funds?.free_cash_flow)}
              subtext="Operating cash flow minus capex"
            />
          </div>

          {/* Lazy-Loaded Deep Fundamentals (4Y Financials, Piotroski, FRED-Anchored DCF, Consensus, Ownership) */}
          <DeepFundamentalsPanel
            data={deepData}
            isLoading={isDeepLoading}
            error={deepError}
            currency={currency}
          />

          {/* Ask AI Action Strip */}
          <div className="p-4 sm:p-5 rounded-xl bg-terminal-panel ambient-violet-card border border-white/[0.08] flex flex-col sm:flex-row sm:items-center justify-between gap-4">
            <div className="flex items-center gap-3">
              <div className="p-2.5 rounded-lg bg-terminal-accent/15 border border-terminal-accent/25 text-terminal-accentSoft shrink-0">
                <Sparkles className="w-5 h-5 text-terminal-accentLight" />
              </div>
              <div>
                <h3 className="text-sm font-bold text-white">
                  Ask AI about {companyTitle || profile.ticker}
                </h3>
                <p className="text-xs text-slate-400">
                  Launch a live web-grounded valuation and financial health analysis.
                </p>
              </div>
            </div>

            <button
              type="button"
              onClick={() =>
                onAskAboutStock(
                  `Give me a detailed valuation outlook and financial health analysis of ${profile.ticker}`
                )
              }
              className="px-4 py-2.5 rounded-lg bg-terminal-accent hover:bg-terminal-accentHover text-white font-semibold text-xs transition shrink-0 text-center"
            >
              Analyze with AI
            </button>
          </div>
        </div>
      ) : (
        /* Curated Starter Grid replacing empty void */
        !isLoading && (
          <div className="space-y-3">
            <div className="text-[11px] font-mono uppercase tracking-wider text-slate-400">
              Popular {country === 'IN' ? 'Indian' : 'US'} Benchmarks to Inspect
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              {starterCards.map((item) => (
                <button
                  key={item.ticker}
                  type="button"
                  onClick={() => {
                    setTicker(item.ticker);
                    handleSearch(item.ticker);
                  }}
                  className="flex items-center justify-between p-4 rounded-xl bg-terminal-panel hover:bg-terminal-panelHover border border-white/[0.08] hover:border-terminal-accent/40 text-left transition group"
                >
                  <div>
                    <div className="font-mono text-xs font-bold text-terminal-accentSoft group-hover:text-white transition">
                      {item.ticker}
                    </div>
                    <div className="text-sm font-medium text-slate-200 mt-0.5">{item.name}</div>
                    <div className="text-[11px] text-slate-400 mt-0.5">{item.sector}</div>
                  </div>
                  <ArrowUpRight className="w-4 h-4 text-slate-400 group-hover:text-terminal-accentLight transition shrink-0" />
                </button>
              ))}
            </div>
          </div>
        )
      )}
    </div>
  );
};

const MetricCard: React.FC<{ title: string; value: string; subtext: string }> = ({
  title,
  value,
  subtext,
}) => (
  <div className="p-4 rounded-xl bg-terminal-panel border border-white/[0.08]">
    <div className="text-slate-400 text-xs font-medium mb-1">{title}</div>
    <div className="text-lg font-bold font-mono tabular-nums text-white mb-1">{value}</div>
    <div className="text-[11px] text-slate-400 leading-snug">{subtext}</div>
  </div>
);
