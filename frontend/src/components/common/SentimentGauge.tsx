import React from 'react';
import { PieChart, Pie, Cell, ResponsiveContainer } from 'recharts';

interface SentimentGaugeProps {
  /** Normalized sentiment score in [-1.0, +1.0] */
  score: number;
  label: string;
  bullishCount: number;
  bearishCount: number;
}

export const SentimentGauge: React.FC<SentimentGaugeProps> = ({
  score,
  label,
  bullishCount,
  bearishCount,
}) => {
  const clamped = Math.max(-1, Math.min(1, Number.isFinite(score) ? score : 0));
  // Normalize [-1, 1] -> [0, 100]
  const normalized = Math.round(((clamped + 1) / 2) * 100);

  const activeColor =
    clamped >= 0.15 ? '#10B981' : clamped <= -0.15 ? '#F43F5E' : '#F59E0B';

  const gaugeData = [
    { name: 'Score', value: Math.max(2, normalized) },
    { name: 'Remainder', value: Math.max(0, 100 - Math.max(2, normalized)) },
  ];

  const totalArgs = bullishCount + bearishCount;
  const bullPct = totalArgs > 0 ? Math.round((bullishCount / totalArgs) * 100) : 50;
  const bearPct = 100 - bullPct;

  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-center">
      {/* Semicircular Recharts Gauge */}
      <div className="relative h-36 flex flex-col items-center justify-center rounded-xl bg-terminal-card border border-white/[0.08] p-3">
        <div className="w-full h-28">
          <ResponsiveContainer width="100%" height="100%">
            <PieChart>
              <Pie
                data={gaugeData}
                dataKey="value"
                cx="50%"
                cy="82%"
                startAngle={180}
                endAngle={0}
                innerRadius="68%"
                outerRadius="96%"
                stroke="none"
                cornerRadius={6}
                isAnimationActive={false}
              >
                <Cell fill={activeColor} />
                <Cell fill="rgba(255,255,255,0.08)" />
              </Pie>
            </PieChart>
          </ResponsiveContainer>
        </div>

        <div className="absolute bottom-3 inset-x-0 text-center pointer-events-none">
          <div className="font-mono text-2xl font-bold tabular-nums text-white leading-none">
            {clamped >= 0 ? `+${clamped.toFixed(2)}` : clamped.toFixed(2)}
          </div>
          <div
            className="text-[11px] font-mono uppercase tracking-wider mt-1 font-semibold"
            style={{ color: activeColor }}
          >
            {label}
          </div>
        </div>

        <div className="w-full flex items-center justify-between px-3 text-[10px] font-mono text-slate-400 -mt-2">
          <span>-1.0 Bearish</span>
          <span>0.0</span>
          <span>+1.0 Bullish</span>
        </div>
      </div>

      {/* Bull vs Bear Argument Balance */}
      <div className="rounded-xl bg-terminal-card border border-white/[0.08] p-4 space-y-3 h-full flex flex-col justify-center">
        <div className="flex items-center justify-between text-xs">
          <span className="font-medium text-slate-300">Community Argument Balance</span>
          <span className="font-mono text-[11px] text-slate-400 tabular-nums">
            {totalArgs} key points
          </span>
        </div>

        <div className="h-2.5 w-full rounded-full overflow-hidden bg-white/[0.06] flex">
          <div
            className="h-full bg-emerald-500 transition-all duration-300"
            style={{ width: `${bullPct}%` }}
            title={`Bullish: ${bullishCount}`}
          />
          <div
            className="h-full bg-rose-500 transition-all duration-300"
            style={{ width: `${bearPct}%` }}
            title={`Bearish: ${bearishCount}`}
          />
        </div>

        <div className="flex items-center justify-between text-xs font-mono tabular-nums">
          <div className="flex items-center gap-2 text-emerald-400">
            <span className="w-2 h-2 rounded-full bg-emerald-400" />
            <span>Bullish: {bullishCount} ({bullPct}%)</span>
          </div>
          <div className="flex items-center gap-2 text-rose-400">
            <span>Bearish: {bearishCount} ({bearPct}%)</span>
            <span className="w-2 h-2 rounded-full bg-rose-400" />
          </div>
        </div>
      </div>
    </div>
  );
};
