import React, { useEffect, useRef, useState, useCallback } from 'react';
import {
  Sparkles,
  User,
  Loader2,
  AlertTriangle,
  Copy,
  Check,
  ArrowUpRight,
  ArrowDownRight,
} from 'lucide-react';
import {
  ChatMessageItem,
  MarketDataQuoteItem,
  SourceCitation,
  PromptSuggestion,
} from '../../types/api';
import { formatCurrency, formatPercent, formatCompactNumber } from '../../lib/utils';
import { MarkdownRenderer } from '../common/MarkdownRenderer';
import { SourcesPopover } from './SourcesPopover';

interface FinancialChatViewProps {
  messages: ChatMessageItem[];
  isStreaming: boolean;
  streamingText: string;
  streamingStatus: string;
  streamingSources: SourceCitation[];
  streamingMarketData?: MarketDataQuoteItem[];
  streamingError: string | null;
  onSuggestionClick: (prompt: string) => void;
  suggestions?: PromptSuggestion[];
}

const MarketDataStrip: React.FC<{ quotes?: MarketDataQuoteItem[] }> = React.memo(({ quotes }) => {
  if (!quotes || quotes.length === 0) return null;

  return (
    <div
      className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2 mb-2.5"
      aria-label="Live market data snapshot"
    >
      {quotes.map((q) => {
        const isPositive = (q.change_percent ?? 0) >= 0;
        const curr = q.currency || (q.ticker.endsWith('.NS') || q.ticker.endsWith('.BO') ? 'INR' : 'USD');
        const ret1Y = q.returns_pct?.['1Y'];
        const ret2Y = q.returns_pct?.['2Y'];

        return (
          <div
            key={q.ticker}
            className="rounded-xl bg-terminal-card border border-white/[0.08] px-3 py-2.5 flex flex-col gap-1.5"
          >
            <div className="flex items-center justify-between gap-2 min-w-0">
              <div className="min-w-0">
                <div className="font-mono text-xs font-bold text-slate-100 truncate">
                  {q.ticker}
                </div>
                {q.company_name && (
                  <div className="text-[11px] text-slate-400 truncate">
                    {q.company_name}
                  </div>
                )}
              </div>
              <div className="text-right shrink-0">
                <div className="font-mono text-xs font-semibold tabular-nums text-white">
                  {formatCurrency(q.current_price, curr)}
                </div>
                {q.change_percent !== undefined && q.change_percent !== null && (
                  <div
                    className={`inline-flex items-center justify-end gap-0.5 text-[11px] font-mono font-semibold tabular-nums ${
                      isPositive ? 'text-emerald-400' : 'text-rose-400'
                    }`}
                  >
                    {isPositive ? (
                      <ArrowUpRight className="w-3 h-3" />
                    ) : (
                      <ArrowDownRight className="w-3 h-3" />
                    )}
                    <span>{formatPercent(q.change_percent)}</span>
                  </div>
                )}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-1.5 pt-1 border-t border-white/[0.06] text-[10px] font-mono tabular-nums">
              {ret1Y !== undefined && ret1Y !== null && (
                <span
                  className={`px-1.5 py-0.5 rounded bg-white/[0.04] border border-white/[0.06] ${
                    ret1Y >= 0 ? 'text-emerald-300' : 'text-rose-300'
                  }`}
                >
                  1Y {formatPercent(ret1Y)}
                </span>
              )}
              {ret2Y !== undefined && ret2Y !== null && (
                <span
                  className={`px-1.5 py-0.5 rounded bg-white/[0.04] border border-white/[0.06] ${
                    ret2Y >= 0 ? 'text-emerald-300' : 'text-rose-300'
                  }`}
                >
                  2Y {formatPercent(ret2Y)}
                </span>
              )}
              {q.pe_ratio !== undefined && q.pe_ratio !== null && (
                <span className="px-1.5 py-0.5 rounded bg-white/[0.04] border border-white/[0.06] text-slate-300">
                  P/E {q.pe_ratio.toFixed(1)}
                </span>
              )}
              {q.market_cap !== undefined && q.market_cap !== null && (
                <span className="px-1.5 py-0.5 rounded bg-white/[0.04] border border-white/[0.06] text-slate-300">
                  MCap {formatCompactNumber(q.market_cap)}
                </span>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
});

interface ChatMessageRowProps {
  msg: ChatMessageItem;
  index: number;
  isCopied: boolean;
  onCopy: (content: string, index: number) => void;
}

const ChatMessageRow: React.FC<ChatMessageRowProps> = React.memo(
  ({ msg, index, isCopied, onCopy }) => {
    if (msg.role === 'user') {
      return (
        <div className="flex items-start gap-3 justify-end">
          <div className="max-w-2xl rounded-2xl rounded-tr-sm bg-terminal-accent/20 border border-terminal-accent/35 text-slate-100 px-4 py-3 text-sm leading-relaxed">
            {msg.content}
          </div>
          <div className="w-8 h-8 rounded-full bg-terminal-panel border border-white/[0.1] flex items-center justify-center text-slate-300 shrink-0">
            <User className="w-4 h-4" />
          </div>
        </div>
      );
    }

    return (
      <div className="flex items-start gap-3.5">
        <div className="w-8 h-8 rounded-full bg-terminal-accent/15 border border-terminal-accent/30 flex items-center justify-center text-terminal-accentSoft shrink-0 mt-0.5">
          <Sparkles className="w-4 h-4" />
        </div>

        <div className="flex-1 min-w-0 space-y-2.5">
          <MarketDataStrip quotes={msg.market_data} />

          <div className="text-sm text-slate-200 leading-relaxed py-0.5">
            <MarkdownRenderer content={msg.content} sources={msg.sources} />
          </div>

          <div className="flex flex-wrap items-center gap-3 pt-1">
            {msg.sources && msg.sources.length > 0 && <SourcesPopover sources={msg.sources} />}

            <button
              type="button"
              onClick={() => onCopy(msg.content, index)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-terminal-card hover:bg-terminal-panelHover border border-white/[0.08] text-[11px] text-slate-400 hover:text-slate-100 transition"
              title="Copy answer"
            >
              {isCopied ? (
                <>
                  <Check className="w-3 h-3 text-emerald-400" />
                  <span className="text-emerald-400">Copied</span>
                </>
              ) : (
                <>
                  <Copy className="w-3 h-3" />
                  <span>Copy</span>
                </>
              )}
            </button>

            {msg.created_at && (
              <span className="text-[11px] font-mono tabular-nums text-slate-500">
                {new Date(msg.created_at).toLocaleTimeString([], {
                  hour: '2-digit',
                  minute: '2-digit',
                })}
              </span>
            )}
          </div>
        </div>
      </div>
    );
  }
);

export const FinancialChatView: React.FC<FinancialChatViewProps> = ({
  messages,
  isStreaming,
  streamingText,
  streamingStatus,
  streamingSources,
  streamingMarketData = [],
  streamingError,
  onSuggestionClick,
  suggestions,
}) => {
  const bottomRef = useRef<HTMLDivElement>(null);
  const [copiedIndex, setCopiedIndex] = useState<number | null>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, streamingText, streamingStatus]);

  const handleCopy = useCallback((content: string, index: number) => {
    navigator.clipboard.writeText(content);
    setCopiedIndex(index);
    setTimeout(() => setCopiedIndex(null), 1800);
  }, []);

  const defaultCards = [
    {
      title: 'Tata Motors EV Roadmap',
      desc: 'Analyze JLR electrification timeline and domestic passenger EV market share.',
    },
    {
      title: 'Reliance Industries Capex',
      desc: 'Assess 5G rollout returns, retail segment growth, and net debt position.',
    },
    {
      title: 'Nvidia Blackwell Demand',
      desc: 'Evaluate data center revenue catalysts and hyperscaler AI infrastructure capex.',
    },
    {
      title: 'S&P 500 Valuation Multiples',
      desc: 'Historical P/E comparison against long-term averages in declining rate regimes.',
    },
  ];

  const cards =
    suggestions && suggestions.length > 0
      ? suggestions.slice(0, 4).map((s) => ({ title: s.header, desc: s.prompt }))
      : defaultCards;

  return (
    <div className="flex-1 flex flex-col min-h-full max-w-4xl mx-auto px-1 sm:px-3 w-full pb-8">
      {/* Empty State */}
      {messages.length === 0 && !isStreaming && !streamingError && (
        <div className="flex-1 flex flex-col items-center justify-center text-center py-10 px-4">
          <div className="w-12 h-12 rounded-2xl bg-terminal-accent/15 border border-terminal-accent/30 flex items-center justify-center mb-4 text-terminal-accentSoft shadow-violet-glow">
            <Sparkles className="w-6 h-6" />
          </div>
          <h1
            data-view-heading
            tabIndex={-1}
            className="font-display text-xl sm:text-2xl font-bold text-white mb-2 tracking-tight focus:outline-none"
          >
            AI Financial Research
          </h1>
          <p className="text-xs sm:text-sm text-slate-400 max-w-md mb-7 leading-relaxed">
            Ask valuation, earnings, capex, or competitive moat questions backed by live web
            retrieval and market quotes.
          </p>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 w-full max-w-2xl text-left">
            {cards.map((card, idx) => (
              <button
                key={idx}
                type="button"
                onClick={() => onSuggestionClick(card.desc)}
                className="p-4 rounded-xl bg-terminal-panel hover:bg-terminal-panelHover border border-white/[0.08] hover:border-terminal-accent/45 text-left transition group"
              >
                <div className="text-xs font-semibold text-slate-100 group-hover:text-terminal-accentSoft transition mb-1">
                  {card.title}
                </div>
                <div className="text-xs text-slate-400 line-clamp-2 leading-relaxed">
                  {card.desc}
                </div>
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Active Conversation Stream */}
      {(messages.length > 0 || isStreaming || streamingError) && (
        <div className="space-y-7 pt-2">
          <h1 data-view-heading tabIndex={-1} className="sr-only">
            AI Financial Research Conversation
          </h1>

          {messages.map((msg, index) => (
            <ChatMessageRow
              key={msg.id ?? `${msg.role}-${index}`}
              msg={msg}
              index={index}
              isCopied={copiedIndex === index}
              onCopy={handleCopy}
            />
          ))}

          {/* Live Streaming Turn */}
          {isStreaming && (
            <div className="flex items-start gap-3.5">
              <div className="w-8 h-8 rounded-full bg-terminal-accent/15 border border-terminal-accent/30 flex items-center justify-center text-terminal-accentSoft shrink-0 mt-0.5">
                <Sparkles className="w-4 h-4 animate-spin" />
              </div>

              <div className="flex-1 min-w-0 space-y-2.5">
                {streamingStatus && (
                  <div className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg bg-terminal-accent/10 border border-terminal-accent/30 text-xs text-terminal-accentSoft font-mono">
                    <Loader2 className="w-3.5 h-3.5 animate-spin text-terminal-accentLight shrink-0" />
                    <span>{streamingStatus}</span>
                  </div>
                )}

                <MarketDataStrip quotes={streamingMarketData} />

                {streamingText ? (
                  <div className="text-sm text-slate-200 leading-relaxed py-0.5">
                    <MarkdownRenderer
                      content={streamingText}
                      sources={streamingSources}
                      isStreaming
                    />
                  </div>
                ) : (
                  <div className="text-sm text-slate-400 animate-pulse py-1">
                    Synthesizing financial information...
                  </div>
                )}

                {streamingSources.length > 0 && (
                  <SourcesPopover sources={streamingSources} />
                )}
              </div>
            </div>
          )}

          {/* Error Banner */}
          {streamingError && (
            <div className="flex items-center gap-3 p-4 rounded-xl bg-rose-950/40 border border-rose-500/35 text-xs text-rose-300 max-w-2xl mx-auto">
              <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />
              <div className="flex-1">{streamingError}</div>
            </div>
          )}

          <div ref={bottomRef} />
        </div>
      )}
    </div>
  );
};
