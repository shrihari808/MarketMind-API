import React from 'react';
import { Menu, Search } from 'lucide-react';
import { MarketIndexQuote } from '../../types/api';
import { formatCurrency, formatPercent } from '../../lib/utils';
import { CountrySelector, MarketRegion } from '../common/CountrySelector';

interface HeaderProps {
  indices?: MarketIndexQuote[];
  country: MarketRegion;
  onSelectCountry: (country: MarketRegion) => void;
  onSelectTicker?: (ticker: string) => void;
  onOpenQuickChat?: () => void;
  onToggleMobileSidebar?: () => void;
}

export const Header: React.FC<HeaderProps> = React.memo(({
  indices = [],
  country,
  onSelectCountry,
  onSelectTicker,
  onOpenQuickChat,
  onToggleMobileSidebar,
}) => {
  const validIndices = (indices || []).filter((idx) => (idx.price ?? 0) > 0);
  const hasLiveFeed = validIndices.length > 0;
  // Duplicate items for seamless infinite marquee loop
  const tickerItems = hasLiveFeed ? [...validIndices, ...validIndices, ...validIndices, ...validIndices] : [];

  return (
    <header className="sticky top-0 z-40 w-full bg-terminal-sidebar/95 backdrop-blur-md border-b border-white/[0.08]">
      <div className="w-full py-2 px-3 sm:px-4 flex items-center gap-2.5 sm:gap-3">
        {/* Mobile Sidebar Toggle */}
        {onToggleMobileSidebar && (
          <button
            type="button"
            onClick={onToggleMobileSidebar}
            className="lg:hidden flex items-center justify-center w-8 h-8 rounded-lg bg-terminal-panel hover:bg-terminal-panelHover text-slate-200 border border-white/[0.1] active:scale-95 transition shrink-0"
            title="Open navigation menu"
            aria-label="Open navigation menu"
          >
            <Menu className="w-4 h-4" />
          </button>
        )}

        {/* Truthful Feed Status Pill */}
        <div className="flex items-center gap-1.5 shrink-0 pr-3 border-r border-white/[0.08]">
          <span
            className={`w-2 h-2 rounded-full shrink-0 ${
              hasLiveFeed ? 'bg-emerald-400 animate-live' : 'bg-amber-400 animate-pulse'
            }`}
          />
          <span className="font-mono font-semibold tracking-wider uppercase text-[10px] text-slate-300 whitespace-nowrap trim-cap">
            {hasLiveFeed ? 'LIVE' : 'SYNCING'}
          </span>
        </div>

        {/* Marquee Ticker Strip with Edge Fade Mask */}
        <div className="flex-1 min-w-0 overflow-hidden marquee-mask">
          {hasLiveFeed ? (
            <div className="animate-marquee flex items-center gap-7 text-xs font-mono tabular-nums">
              {tickerItems.map((item, idx) => {
                const isPositive = (item.change ?? 0) >= 0;
                return (
                  <button
                    key={`${item.ticker}-${idx}`}
                    type="button"
                    onClick={() => onSelectTicker?.(item.ticker)}
                    className="flex items-center gap-2 shrink-0 group focus:outline-none"
                    title={`Inspect ${item.name || item.ticker}`}
                  >
                    <span className="font-sans font-semibold text-slate-200 group-hover:text-terminal-accentSoft transition">
                      {item.name || item.ticker}
                    </span>
                    <span className="text-slate-300">
                      {formatCurrency(item.price, item.currency)}
                    </span>
                    <span
                      className={`inline-flex items-center text-[11px] font-medium px-1.5 py-0.5 rounded-sm trim-cap ${
                        isPositive
                          ? 'text-emerald-400 bg-emerald-500/10'
                          : 'text-rose-400 bg-rose-500/10'
                      }`}
                    >
                      {isPositive ? '▲' : '▼'} {formatPercent(item.change_percent)}
                    </span>
                  </button>
                );
              })}
            </div>
          ) : (
            <div className="flex items-center gap-5 animate-pulse" aria-label="Loading market indices">
              {[1, 2, 3, 4].map((slot) => (
                <div key={slot} className="flex items-center gap-2 shrink-0">
                  <div className="h-3 w-16 rounded bg-white/[0.08]" />
                  <div className="h-3 w-14 rounded bg-white/[0.05]" />
                  <div className="h-3.5 w-12 rounded bg-white/[0.06]" />
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Right Controls: Quick AI Jump (⌘K) + Single Unified Country Selector */}
        <div className="flex items-center gap-2 shrink-0 pl-2 border-l border-white/[0.08]">
          {onOpenQuickChat && (
            <button
              type="button"
              onClick={onOpenQuickChat}
              className="hidden md:inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-terminal-card hover:bg-terminal-panelHover border border-white/[0.08] hover:border-white/[0.15] text-xs text-slate-400 hover:text-slate-100 transition"
              title="Jump to AI Search & Chat (Ctrl+K)"
            >
              <Search className="w-3.5 h-3.5 text-slate-400" />
              <span className="text-[11px] font-sans">Ask AI</span>
              <kbd className="font-mono text-[10px] text-slate-400 bg-white/[0.06] px-1.5 py-0.5 rounded-sm border border-white/[0.08]">
                ⌘K
              </kbd>
            </button>
          )}

          <CountrySelector
            country={country}
            onChange={onSelectCountry}
            variant="segmented"
            compactLabelsOnMobile
          />
        </div>
      </div>
    </header>
  );
});
