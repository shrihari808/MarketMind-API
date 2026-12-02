import React, { useEffect, useRef, useState } from 'react';
import {
  Sparkles,
  User,
  Loader2,
  AlertTriangle,
  Copy,
  Check,
} from 'lucide-react';
import { ChatMessageItem, SourceCitation, PromptSuggestion } from '../../types/api';
import { MarkdownRenderer } from '../common/MarkdownRenderer';
import { SourcesPopover } from './SourcesPopover';

interface FinancialChatViewProps {
  messages: ChatMessageItem[];
  isStreaming: boolean;
  streamingText: string;
  streamingStatus: string;
  streamingSources: SourceCitation[];
  streamingError: string | null;
  onSuggestionClick: (prompt: string) => void;
  suggestions?: PromptSuggestion[];
}

export const FinancialChatView: React.FC<FinancialChatViewProps> = ({
  messages,
  isStreaming,
  streamingText,
  streamingStatus,
  streamingSources,
  streamingError,
  onSuggestionClick,
  suggestions,
}) => {
  const bottomRef = useRef<HTMLDivElement>(null);
  const [copiedIndex, setCopiedIndex] = useState<number | null>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, streamingText, streamingStatus]);

  const handleCopy = (content: string, index: number) => {
    navigator.clipboard.writeText(content);
    setCopiedIndex(index);
    setTimeout(() => setCopiedIndex(null), 1800);
  };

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
            <div key={index}>
              {msg.role === 'user' ? (
                <div className="flex items-start gap-3 justify-end">
                  <div className="max-w-2xl rounded-2xl rounded-tr-sm bg-terminal-accent/20 border border-terminal-accent/35 text-slate-100 px-4 py-3 text-sm leading-relaxed">
                    {msg.content}
                  </div>
                  <div className="w-8 h-8 rounded-full bg-terminal-panel border border-white/[0.1] flex items-center justify-center text-slate-300 shrink-0">
                    <User className="w-4 h-4" />
                  </div>
                </div>
              ) : (
                <div className="flex items-start gap-3.5">
                  <div className="w-8 h-8 rounded-full bg-terminal-accent/15 border border-terminal-accent/30 flex items-center justify-center text-terminal-accentSoft shrink-0 mt-0.5">
                    <Sparkles className="w-4 h-4" />
                  </div>

                  <div className="flex-1 min-w-0 space-y-2.5">
                    <div className="text-sm text-slate-200 leading-relaxed py-0.5">
                      <MarkdownRenderer content={msg.content} sources={msg.sources} />
                    </div>

                    <div className="flex flex-wrap items-center gap-3 pt-1">
                      {msg.sources && msg.sources.length > 0 && (
                        <SourcesPopover sources={msg.sources} />
                      )}

                      <button
                        type="button"
                        onClick={() => handleCopy(msg.content, index)}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-terminal-card hover:bg-terminal-panelHover border border-white/[0.08] text-[11px] text-slate-400 hover:text-slate-100 transition"
                        title="Copy answer"
                      >
                        {copiedIndex === index ? (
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
              )}
            </div>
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
