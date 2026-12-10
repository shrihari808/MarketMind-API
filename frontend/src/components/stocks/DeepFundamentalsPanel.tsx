import React, { memo, useMemo, useState } from 'react';
import {
  CheckCircle2,
  XCircle,
  MinusCircle,
  ChevronDown,
  ChevronUp,
  Calendar,
  Users,
  Info,
} from 'lucide-react';
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
} from 'recharts';
import {
  AnalystConsensus,
  BalanceSheetRow,
  CashFlowRow,
  ComputedValuationMetrics,
  EarningsSchedule,
  FinancialPeriodRow,
  OwnershipBreakdown,
  StockDeepFundamentals,
} from '../../types/api';
import { formatCompactNumber, formatCurrency } from '../../lib/utils';

interface DeepFundamentalsPanelProps {
  data: StockDeepFundamentals | null;
  isLoading: boolean;
  error: string | null;
  currency: string;
}

const DEEP_SKELETON = (
  <div className="space-y-4 animate-pulse" aria-label="Loading deep fundamentals">
    <div className="h-64 rounded-xl bg-terminal-panel border border-white/[0.08]" />
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
      <div className="h-56 rounded-xl bg-terminal-panel border border-white/[0.08]" />
      <div className="h-56 rounded-xl bg-terminal-panel border border-white/[0.08]" />
    </div>
  </div>
);

function formatFiscalYear(period: string): string {
  if (!period) return '';
  const year = period.slice(0, 4);
  return year ? `FY${year.slice(2)}` : period;
}

function formatRatioPct(val?: number | null): string {
  if (typeof val !== 'number' || !Number.isFinite(val)) return '—';
  return `${(val * 100).toFixed(1)}%`;
}

function formatRatioX(val?: number | null): string {
  if (typeof val !== 'number' || !Number.isFinite(val)) return '—';
  return `${val.toFixed(2)}x`;
}

function formatDateReadable(iso?: string | null): string {
  if (!iso) return '—';
  const parsed = new Date(`${iso}T00:00:00Z`);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: 'UTC',
  });
}

// --- 1. Multi-Year Financial Trajectory + Balance Sheet Strip ---

interface FinancialTrajectoryCardProps {
  income: FinancialPeriodRow[];
  balanceSheet: BalanceSheetRow[];
  cashFlow: CashFlowRow[];
  currency: string;
}

const FinancialTrajectoryCard: React.FC<FinancialTrajectoryCardProps> = memo(
  function FinancialTrajectoryCard({ income, balanceSheet, cashFlow, currency }) {
    const chartData = useMemo(() => {
      const cfByYear = new Map<string, CashFlowRow>();
      for (const row of cashFlow) {
        cfByYear.set(row.period.slice(0, 4), row);
      }
      // Chronological left-to-right
      return [...income]
        .slice(0, 4)
        .reverse()
        .map((row) => {
          const yrKey = row.period.slice(0, 4);
          const cf = cfByYear.get(yrKey);
          return {
            label: formatFiscalYear(row.period),
            period: row.period,
            revenue: typeof row.revenue === 'number' ? row.revenue : null,
            operatingIncome: typeof row.operating_income === 'number' ? row.operating_income : null,
            netIncome: typeof row.net_income === 'number' ? row.net_income : null,
            freeCashFlow: typeof cf?.free_cash_flow === 'number' ? cf.free_cash_flow : null,
          };
        });
    }, [income, cashFlow]);

    const latestBs = balanceSheet[0] ?? null;
    const hasNetDebt = typeof latestBs?.net_debt === 'number' && Number.isFinite(latestBs.net_debt);

    if (chartData.length === 0 && !latestBs) {
      return null;
    }

    return (
      <section className="p-5 sm:p-6 rounded-xl bg-terminal-panel border border-white/[0.08] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)] space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-xs font-mono uppercase tracking-wider text-slate-400 font-medium">
              Multi-Year Financial Trajectory ({currency})
            </h3>
            <p className="text-[11px] text-slate-400 mt-0.5">
              Annual GAAP / Ind-AS statements across recent fiscal years
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-3 text-[11px] font-mono text-slate-300">
            <span className="inline-flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded-sm bg-[#9013fe]" />
              Revenue
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded-sm bg-[#38BDF8]" />
              Op. Income
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded-sm bg-[#10B981]" />
              Net Income
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded-sm bg-[#F59E0B]" />
              Free Cash Flow
            </span>
          </div>
        </div>

        {chartData.length > 0 ? (
          <div className="h-56 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chartData} margin={{ top: 8, right: 12, left: 4, bottom: 0 }}>
                <XAxis
                  dataKey="label"
                  tick={{ fill: '#9ca3af', fontSize: 11, fontFamily: 'JetBrains Mono, monospace' }}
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
                  labelStyle={{ color: '#9ca3af', marginBottom: '4px' }}
                  formatter={(value: unknown, name: unknown) => [
                    `${currency} ${formatCompactNumber(Number(value ?? 0))}`,
                    String(name ?? ''),
                  ]}
                />
                <Bar dataKey="revenue" name="Revenue" fill="#9013fe" fillOpacity={0.9} radius={[4, 4, 0, 0]} maxBarSize={24} isAnimationActive={false} />
                <Bar dataKey="operatingIncome" name="Op. Income" fill="#38BDF8" fillOpacity={0.85} radius={[4, 4, 0, 0]} maxBarSize={24} isAnimationActive={false} />
                <Bar dataKey="netIncome" name="Net Income" fill="#10B981" fillOpacity={0.85} radius={[4, 4, 0, 0]} maxBarSize={24} isAnimationActive={false} />
                <Bar dataKey="freeCashFlow" name="Free Cash Flow" fill="#F59E0B" fillOpacity={0.85} radius={[4, 4, 0, 0]} maxBarSize={24} isAnimationActive={false} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        ) : null}

        {/* Latest Balance Sheet Health Hairline Row (Two levels, no nested boxes) */}
        {latestBs ? (
          <div className="pt-4 border-t border-white/[0.08] grid grid-cols-2 sm:grid-cols-4 gap-4 text-xs font-mono">
            <div>
              <span className="text-[10px] uppercase tracking-wider text-slate-400 block">
                Cash &amp; Equiv ({formatFiscalYear(latestBs.period)})
              </span>
              <span className="text-sm font-semibold tabular-nums text-slate-100 block mt-1">
                {formatCompactNumber(latestBs.cash_and_equivalents)}
              </span>
            </div>
            <div>
              <span className="text-[10px] uppercase tracking-wider text-slate-400 block">
                Total Debt
              </span>
              <span className="text-sm font-semibold tabular-nums text-slate-100 block mt-1">
                {formatCompactNumber(latestBs.total_debt)}
              </span>
            </div>
            <div>
              <span className="text-[10px] uppercase tracking-wider text-slate-400 block">
                Net Debt
              </span>
              <span
                className={`text-sm font-semibold tabular-nums block mt-1 ${
                  hasNetDebt && (latestBs.net_debt as number) < 0 ? 'text-emerald-400' : 'text-slate-100'
                }`}
              >
                {hasNetDebt
                  ? (latestBs.net_debt as number) < 0
                    ? `Net Cash ${formatCompactNumber(Math.abs(latestBs.net_debt as number))}`
                    : formatCompactNumber(latestBs.net_debt)
                  : '—'}
              </span>
            </div>
            <div>
              <span className="text-[10px] uppercase tracking-wider text-slate-400 block">
                Stockholders&apos; Equity
              </span>
              <span className="text-sm font-semibold tabular-nums text-slate-100 block mt-1">
                {formatCompactNumber(latestBs.stockholders_equity)}
              </span>
            </div>
          </div>
        ) : null}
      </section>
    );
  }
);

// --- 2. Quantitative Valuation & Piotroski Quality Scorecard ---

interface ValuationQualityCardProps {
  valuation: ComputedValuationMetrics;
  currentPrice?: number | null;
  currency: string;
}

const ValuationQualityCard: React.FC<ValuationQualityCardProps> = memo(
  function ValuationQualityCard({ valuation, currentPrice, currency }) {
    const [showAssumptions, setShowAssumptions] = useState(false);
    const [showCriteria, setShowCriteria] = useState(false);

    const hasDcf =
      valuation.dcf_applicable &&
      typeof valuation.dcf_intrinsic_value === 'number' &&
      Number.isFinite(valuation.dcf_intrinsic_value);
    const upside = valuation.dcf_upside_pct;
    const isUndervalued = typeof upside === 'number' && upside >= 0;

    const pScore = valuation.piotroski_score;
    const pMax = valuation.piotroski_max_score;
    const pRatio = typeof pScore === 'number' && pMax > 0 ? pScore / pMax : null;
    const pTone =
      pRatio === null
        ? 'text-slate-400'
        : pRatio >= 0.7
          ? 'text-emerald-400'
          : pRatio >= 0.45
            ? 'text-amber-300'
            : 'text-rose-400';

    const ratioItems = [
      { label: 'ROIC', value: formatRatioPct(valuation.roic) },
      { label: 'EV / EBITDA', value: formatRatioX(valuation.ev_to_ebitda) },
      { label: 'FCF Yield', value: formatRatioPct(valuation.fcf_yield) },
      { label: 'Net Debt / EBITDA', value: formatRatioX(valuation.net_debt_to_ebitda) },
      { label: 'Interest Cov.', value: formatRatioX(valuation.interest_coverage) },
      { label: 'Current Ratio', value: formatRatioX(valuation.current_ratio) },
      { label: 'Rev CAGR', value: formatRatioPct(valuation.revenue_cagr_3y) },
      { label: 'FCF CAGR', value: formatRatioPct(valuation.fcf_cagr_3y) },
    ];

    const assumptions = valuation.dcf_assumptions || {};

    return (
      <section className="p-5 sm:p-6 rounded-xl bg-terminal-panel border border-white/[0.08] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)] space-y-5">
        <div className="flex flex-wrap items-start justify-between gap-4 pb-4 border-b border-white/[0.08]">
          <div>
            <h3 className="text-xs font-mono uppercase tracking-wider text-slate-400 font-medium">
              Quantitative Valuation &amp; Accounting Quality
            </h3>
            <p className="text-[11px] text-slate-400 mt-0.5">
              Deterministic 2-stage DCF anchored to FRED 10Y sovereign yield + Piotroski F-Score
            </p>
          </div>

          {typeof pScore === 'number' && pMax > 0 ? (
            <div className="text-right">
              <span className="text-[10px] font-mono uppercase tracking-wider text-slate-400 block">
                Piotroski F-Score
              </span>
              <span className={`text-lg font-bold font-mono tabular-nums ${pTone}`}>
                {pScore}
                <span className="text-xs text-slate-500 font-normal"> / {pMax}</span>
              </span>
            </div>
          ) : null}
        </div>

        {/* DCF Fair Value Block */}
        {hasDcf ? (
          <div className="space-y-3">
            <div className="flex flex-wrap items-baseline justify-between gap-3">
              <div>
                <span className="text-[11px] font-mono uppercase tracking-wider text-slate-400 block">
                  2-Stage DCF Intrinsic Value
                </span>
                <div className="flex items-baseline gap-2.5 mt-1">
                  <span className="text-2xl font-bold font-mono tabular-nums text-white">
                    {formatCurrency(valuation.dcf_intrinsic_value, currency)}
                  </span>
                  {typeof upside === 'number' ? (
                    <span
                      className={`text-xs font-mono font-semibold tabular-nums px-2 py-0.5 rounded-md ${
                        isUndervalued
                          ? 'text-emerald-400 bg-emerald-500/10'
                          : 'text-rose-400 bg-rose-500/10'
                      }`}
                    >
                      {upside > 0 ? '+' : ''}
                      {upside.toFixed(1)}% vs {formatCurrency(currentPrice, currency)}
                    </span>
                  ) : null}
                </div>
              </div>

              <button
                type="button"
                onClick={() => setShowAssumptions((prev) => !prev)}
                className="inline-flex items-center gap-1 text-xs font-mono text-slate-300 hover:text-white transition-colors duration-150 focus:outline-none focus-visible:ring-1 focus-visible:ring-terminal-accent rounded px-2 py-1 border border-white/[0.08] bg-terminal-card"
              >
                <span>Model assumptions</span>
                {showAssumptions ? (
                  <ChevronUp className="w-3.5 h-3.5" />
                ) : (
                  <ChevronDown className="w-3.5 h-3.5" />
                )}
              </button>
            </div>

            {showAssumptions ? (
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 pt-3 border-t border-white/[0.06] text-xs font-mono">
                <div>
                  <span className="text-[10px] text-slate-400 block">Risk-Free Rate</span>
                  <span className="text-slate-100 tabular-nums">
                    {assumptions.risk_free_rate_pct ?? '—'}%{' '}
                    <span className="text-[10px] text-slate-400">
                      ({String(assumptions.risk_free_source ?? 'Baseline')})
                    </span>
                  </span>
                </div>
                <div>
                  <span className="text-[10px] text-slate-400 block">WACC / Beta</span>
                  <span className="text-slate-100 tabular-nums">
                    {assumptions.wacc_pct ?? '—'}% / β {assumptions.beta_used ?? '—'}
                  </span>
                </div>
                <div>
                  <span className="text-[10px] text-slate-400 block">Stage 1 Growth (5Y)</span>
                  <span className="text-slate-100 tabular-nums">
                    {assumptions.stage1_growth_pct ?? '—'}%
                  </span>
                </div>
                <div>
                  <span className="text-[10px] text-slate-400 block">Terminal Growth</span>
                  <span className="text-slate-100 tabular-nums">
                    {assumptions.terminal_growth_pct ?? '—'}%
                  </span>
                </div>
              </div>
            ) : null}
          </div>
        ) : valuation.sector_note ? (
          <div className="flex items-start gap-2.5 text-xs text-slate-300 bg-terminal-card border border-white/[0.08] rounded-lg px-3.5 py-3">
            <Info className="w-4 h-4 text-terminal-accentLight shrink-0 mt-0.5" />
            <div>
              <span className="font-mono uppercase text-[10px] tracking-wider text-slate-400 block mb-0.5">
                DCF Valuation Guardrail
              </span>
              <p className="leading-relaxed text-slate-200">{valuation.sector_note}</p>
            </div>
          </div>
        ) : null}

        {/* Derived Ratios Strip */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-x-4 gap-y-3 pt-4 border-t border-white/[0.08] text-xs font-mono">
          {ratioItems.map((item) => (
            <div key={item.label}>
              <span className="text-[10px] uppercase tracking-wider text-slate-400 block">
                {item.label}
              </span>
              <span className="text-sm font-semibold tabular-nums text-slate-100 block mt-0.5">
                {item.value}
              </span>
            </div>
          ))}
        </div>

        {/* Piotroski Segmented Meter + Expandable Audit */}
        {valuation.piotroski_criteria.length > 0 ? (
          <div className="pt-4 border-t border-white/[0.08] space-y-2.5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 flex-1">
                {valuation.piotroski_criteria.map((c) => (
                  <div
                    key={c.name}
                    title={`${c.name}: ${c.detail}`}
                    className={`h-1.5 flex-1 rounded-full ${
                      c.passed === true
                        ? 'bg-emerald-400'
                        : c.passed === false
                          ? 'bg-rose-400/75'
                          : 'bg-white/[0.08]'
                    }`}
                  />
                ))}
              </div>
              <button
                type="button"
                onClick={() => setShowCriteria((prev) => !prev)}
                className="inline-flex items-center gap-1 text-[11px] font-mono text-slate-300 hover:text-white transition-colors duration-150 shrink-0 ml-3"
              >
                <span>{showCriteria ? 'Hide audit' : 'Audit 9 checks'}</span>
                {showCriteria ? (
                  <ChevronUp className="w-3.5 h-3.5" />
                ) : (
                  <ChevronDown className="w-3.5 h-3.5" />
                )}
              </button>
            </div>

            {showCriteria ? (
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2 pt-2">
                {valuation.piotroski_criteria.map((c) => (
                  <div
                    key={c.name}
                    className="flex items-start gap-2 text-xs py-1.5 border-b border-white/[0.05]"
                  >
                    {c.passed === true ? (
                      <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
                    ) : c.passed === false ? (
                      <XCircle className="w-3.5 h-3.5 text-rose-400 shrink-0 mt-0.5" />
                    ) : (
                      <MinusCircle className="w-3.5 h-3.5 text-slate-500 shrink-0 mt-0.5" />
                    )}
                    <div className="min-w-0">
                      <div className="text-slate-200 font-medium truncate">{c.name}</div>
                      <div className="text-[11px] font-mono text-slate-400 truncate">{c.detail}</div>
                    </div>
                  </div>
                ))}
              </div>
            ) : null}
          </div>
        ) : null}
      </section>
    );
  }
);

// --- 3. Analyst Consensus & Price Target Range ---

interface AnalystConsensusCardProps {
  consensus: AnalystConsensus;
  currency: string;
}

const AnalystConsensusCard: React.FC<AnalystConsensusCardProps> = memo(
  function AnalystConsensusCard({ consensus, currency }) {
    const total = consensus.total_analysts;
    const segments = [
      { label: 'Strong Buy', count: consensus.strong_buy, color: 'bg-emerald-400' },
      { label: 'Buy', count: consensus.buy, color: 'bg-emerald-500/65' },
      { label: 'Hold', count: consensus.hold, color: 'bg-slate-400/70' },
      { label: 'Sell', count: consensus.sell, color: 'bg-rose-400/75' },
      { label: 'Strong Sell', count: consensus.strong_sell, color: 'bg-rose-500' },
    ];

    const hasTargetRange =
      typeof consensus.target_low === 'number' &&
      typeof consensus.target_high === 'number' &&
      consensus.target_high > consensus.target_low;

    const rangeSpan = hasTargetRange
      ? (consensus.target_high as number) - (consensus.target_low as number)
      : 1;
    const meanPct =
      hasTargetRange && typeof consensus.target_mean === 'number'
        ? Math.max(0, Math.min(100, (((consensus.target_mean - (consensus.target_low as number)) / rangeSpan) * 100)))
        : null;
    const currentPct =
      hasTargetRange && typeof consensus.current_price === 'number'
        ? Math.max(0, Math.min(100, (((consensus.current_price - (consensus.target_low as number)) / rangeSpan) * 100)))
        : null;

    return (
      <section className="p-5 rounded-xl bg-terminal-panel border border-white/[0.08] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)] flex flex-col justify-between space-y-5">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-xs font-mono uppercase tracking-wider text-slate-400 font-medium">
            Analyst Consensus
          </h3>
          {total > 0 ? (
            <span className="text-[11px] font-mono tabular-nums text-slate-300">
              {total} analysts
            </span>
          ) : consensus.recommendation_key ? (
            <span className="text-[11px] font-mono uppercase text-slate-300">
              {consensus.recommendation_key.replace(/_/g, ' ')}
            </span>
          ) : null}
        </div>

        {/* Stacked Rating Distribution */}
        {total > 0 ? (
          <div className="space-y-2.5">
            <div className="h-2.5 w-full rounded-full overflow-hidden flex bg-white/[0.06]">
              {segments.map((seg) =>
                seg.count > 0 ? (
                  <div
                    key={seg.label}
                    style={{ width: `${(seg.count / total) * 100}%` }}
                    className={seg.color}
                    title={`${seg.label}: ${seg.count}`}
                  />
                ) : null
              )}
            </div>
            <div className="grid grid-cols-5 gap-1 text-[10px] font-mono tabular-nums text-center">
              {segments.map((seg) => (
                <div key={seg.label}>
                  <div className="text-slate-200 font-semibold">{seg.count}</div>
                  <div className="text-slate-500 truncate">{seg.label.replace('Strong ', 'Str ')}</div>
                </div>
              ))}
            </div>
          </div>
        ) : null}

        {/* Target Price Range */}
        {typeof consensus.target_mean === 'number' ? (
          <div className="pt-4 border-t border-white/[0.08] space-y-2.5">
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-[11px] font-mono text-slate-400">Mean Price Target</span>
              <div className="flex items-baseline gap-2 font-mono tabular-nums">
                <span className="text-base font-bold text-white">
                  {formatCurrency(consensus.target_mean, currency)}
                </span>
                {typeof consensus.implied_upside_pct === 'number' ? (
                  <span
                    className={`text-xs font-semibold ${
                      consensus.implied_upside_pct >= 0 ? 'text-emerald-400' : 'text-rose-400'
                    }`}
                  >
                    {consensus.implied_upside_pct > 0 ? '+' : ''}
                    {consensus.implied_upside_pct.toFixed(1)}%
                  </span>
                ) : null}
              </div>
            </div>

            {hasTargetRange ? (
              <div className="space-y-1.5">
                <div className="relative h-2 rounded-full bg-white/[0.08]">
                  {meanPct !== null ? (
                    <div
                      className="absolute top-1/2 -translate-y-1/2 -translate-x-1/2 w-2.5 h-2.5 rounded-full bg-terminal-accent border border-white/80"
                      style={{ left: `${meanPct}%` }}
                      title={`Mean Target: ${formatCurrency(consensus.target_mean, currency)}`}
                    />
                  ) : null}
                  {currentPct !== null ? (
                    <div
                      className="absolute top-1/2 -translate-y-1/2 -translate-x-1/2 w-1.5 h-3.5 rounded-sm bg-slate-200"
                      style={{ left: `${currentPct}%` }}
                      title={`Current: ${formatCurrency(consensus.current_price, currency)}`}
                    />
                  ) : null}
                </div>
                <div className="flex items-center justify-between text-[10px] font-mono tabular-nums text-slate-400">
                  <span>Low {formatCurrency(consensus.target_low, currency)}</span>
                  <span>High {formatCurrency(consensus.target_high, currency)}</span>
                </div>
              </div>
            ) : null}
          </div>
        ) : null}
      </section>
    );
  }
);

// --- 4. Ownership Structure & Upcoming Earnings Calendar ---

interface OwnershipEarningsCardProps {
  ownership?: OwnershipBreakdown | null;
  earnings?: EarningsSchedule | null;
  currency: string;
}

const OwnershipEarningsCard: React.FC<OwnershipEarningsCardProps> = memo(
  function OwnershipEarningsCard({ ownership, earnings, currency }) {
    const insiders = ownership?.insiders_percent ?? null;
    const institutions = ownership?.institutions_percent ?? null;
    const publicFloat =
      typeof insiders === 'number' || typeof institutions === 'number'
        ? Math.max(0, Number((100 - (insiders ?? 0) - (institutions ?? 0)).toFixed(2)))
        : null;

    return (
      <section className="p-5 rounded-xl bg-terminal-panel border border-white/[0.08] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)] flex flex-col justify-between space-y-5">
        {/* Ownership Block */}
        {ownership ? (
          <div className="space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 text-xs font-mono uppercase tracking-wider text-slate-400 font-medium">
                <Users className="w-3.5 h-3.5 text-slate-400" />
                <span>Ownership Structure</span>
              </div>
              {typeof ownership.institutions_count === 'number' && ownership.institutions_count > 0 ? (
                <span className="text-[11px] font-mono tabular-nums text-slate-400">
                  {ownership.institutions_count.toLocaleString()} institutions
                </span>
              ) : null}
            </div>

            <div className="h-2.5 w-full rounded-full overflow-hidden flex bg-white/[0.06]">
              {typeof insiders === 'number' && insiders > 0 ? (
                <div
                  style={{ width: `${Math.min(100, insiders)}%` }}
                  className="bg-terminal-accent"
                  title={`Insiders / Promoters: ${insiders.toFixed(2)}%`}
                />
              ) : null}
              {typeof institutions === 'number' && institutions > 0 ? (
                <div
                  style={{ width: `${Math.min(100, institutions)}%` }}
                  className="bg-sky-400"
                  title={`Institutions: ${institutions.toFixed(2)}%`}
                />
              ) : null}
            </div>

            <div className="grid grid-cols-3 gap-2 text-xs font-mono tabular-nums">
              <div>
                <span className="text-[10px] text-slate-400 block">Insiders / Promoters</span>
                <span className="text-slate-100 font-semibold">
                  {typeof insiders === 'number' ? `${insiders.toFixed(1)}%` : '—'}
                </span>
              </div>
              <div>
                <span className="text-[10px] text-slate-400 block">Institutions</span>
                <span className="text-slate-100 font-semibold">
                  {typeof institutions === 'number' ? `${institutions.toFixed(1)}%` : '—'}
                </span>
              </div>
              <div>
                <span className="text-[10px] text-slate-400 block">Public / Other</span>
                <span className="text-slate-300 font-semibold">
                  {typeof publicFloat === 'number' ? `${publicFloat.toFixed(1)}%` : '—'}
                </span>
              </div>
            </div>
          </div>
        ) : null}

        {/* Upcoming Earnings & Dividend Calendar */}
        {earnings ? (
          <div className={ownership ? 'pt-4 border-t border-white/[0.08] space-y-3' : 'space-y-3'}>
            <div className="flex items-center gap-1.5 text-xs font-mono uppercase tracking-wider text-slate-400 font-medium">
              <Calendar className="w-3.5 h-3.5 text-slate-400" />
              <span>Upcoming Calendar &amp; Estimates</span>
            </div>

            <div className="grid grid-cols-2 gap-3 text-xs font-mono">
              <div>
                <span className="text-[10px] text-slate-400 block">Next Earnings</span>
                <span className="text-slate-100 font-semibold tabular-nums">
                  {formatDateReadable(earnings.next_earnings_date)}
                </span>
              </div>
              <div>
                <span className="text-[10px] text-slate-400 block">Ex-Dividend Date</span>
                <span className="text-slate-100 font-semibold tabular-nums">
                  {formatDateReadable(earnings.ex_dividend_date)}
                </span>
              </div>
              {typeof earnings.eps_estimate_avg === 'number' ? (
                <div>
                  <span className="text-[10px] text-slate-400 block">Consensus EPS</span>
                  <span className="text-slate-100 font-semibold tabular-nums">
                    {formatCurrency(earnings.eps_estimate_avg, currency)}
                  </span>
                </div>
              ) : null}
              {typeof earnings.revenue_estimate_avg === 'number' ? (
                <div>
                  <span className="text-[10px] text-slate-400 block">Consensus Revenue</span>
                  <span className="text-slate-100 font-semibold tabular-nums">
                    {formatCompactNumber(earnings.revenue_estimate_avg)}
                  </span>
                </div>
              ) : null}
            </div>
          </div>
        ) : null}
      </section>
    );
  }
);

// --- Composite Lazy Panel ---

export const DeepFundamentalsPanel: React.FC<DeepFundamentalsPanelProps> = memo(
  function DeepFundamentalsPanel({ data, isLoading, error, currency }) {
    if (isLoading && !data) {
      return DEEP_SKELETON;
    }

    if (error && !data) {
      return (
        <div className="p-4 rounded-xl bg-terminal-panel border border-white/[0.08] text-xs text-slate-400 font-mono">
          Deep fundamentals temporarily unavailable ({error}). Core quote and ratios above remain live.
        </div>
      );
    }

    if (!data) {
      return null;
    }

    const effCurrency = data.currency || currency;
    const hasConsensus = Boolean(data.analyst_consensus);
    const hasOwnershipOrEarnings = Boolean(data.ownership || data.earnings_schedule);

    return (
      <div className="space-y-5">
        <FinancialTrajectoryCard
          income={data.annual_income}
          balanceSheet={data.annual_balance_sheet}
          cashFlow={data.annual_cash_flow}
          currency={effCurrency}
        />

        {data.valuation ? (
          <ValuationQualityCard
            valuation={data.valuation}
            currentPrice={data.current_price}
            currency={effCurrency}
          />
        ) : null}

        {hasConsensus || hasOwnershipOrEarnings ? (
          <div
            className={
              hasConsensus && hasOwnershipOrEarnings
                ? 'grid grid-cols-1 lg:grid-cols-2 gap-4 items-stretch'
                : 'grid grid-cols-1 gap-4'
            }
          >
            {data.analyst_consensus ? (
              <AnalystConsensusCard consensus={data.analyst_consensus} currency={effCurrency} />
            ) : null}
            {hasOwnershipOrEarnings ? (
              <OwnershipEarningsCard
                ownership={data.ownership}
                earnings={data.earnings_schedule}
                currency={effCurrency}
              />
            ) : null}
          </div>
        ) : null}
      </div>
    );
  }
);
