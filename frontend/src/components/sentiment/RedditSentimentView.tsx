import React, { useState } from 'react';
import {
  Sparkles,
  Loader2,
  ExternalLink,
  ThumbsUp,
  ThumbsDown,
  AlertCircle,
  MessageSquare,
  ArrowUpRight,
} from 'lucide-react';
import { RedditSentimentReport, SourceCitation } from '../../types/api';
import { api } from '../../lib/api';
import { SentimentGauge } from '../common/SentimentGauge';

interface RedditSentimentViewProps {
  clientId: string;
  country?: 'IN' | 'US';
}

const TRENDING_TOPICS = {
  IN: [
    { topic: 'Tata Motors', tag: 'r/IndianStockMarket' },
    { topic: 'HDFC Bank', tag: 'r/IndianStreetBets' },
    { topic: 'Reliance Industries', tag: 'r/IndiaInvestments' },
    { topic: 'Nifty IT Sector', tag: 'r/IndianStockMarket' },
  ],
  US: [
    { topic: 'Nvidia', tag: 'r/stocks' },
    { topic: 'Tesla', tag: 'r/wallstreetbets' },
    { topic: 'Apple', tag: 'r/investing' },
    { topic: 'AMD', tag: 'r/stocks' },
  ],
};

export const RedditSentimentView: React.FC<RedditSentimentViewProps> = ({
  clientId,
  country = 'IN',
}) => {
  const [topic, setTopic] = useState(country === 'IN' ? 'Tata Motors' : 'Nvidia');
  const [report, setReport] = useState<RedditSentimentReport | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleAnalyze = async (targetTopic: string = topic) => {
    const cleaned = targetTopic.trim();
    if (!cleaned || isLoading) return;
    setTopic(cleaned);
    setIsLoading(true);
    setError(null);

    try {
      const data = await api.getRedditSentiment(cleaned, clientId);
      setReport(data);
    } catch (err: any) {
      setError(err.message || 'Failed to analyze Reddit sentiment.');
    } finally {
      setIsLoading(false);
    }
  };

  const resolvedSentiment = report
    ? report.overall_sentiment || report.sentiment || 'Neutral'
    : 'Neutral';
  const resolvedScore =
    report && typeof report.sentiment_score === 'number' ? report.sentiment_score : 0;

  const discussions: Array<{ title: string; url: string }> = report
    ? report.top_discussions && report.top_discussions.length > 0
      ? report.top_discussions.map((d: SourceCitation | any) => ({
          title: d.title || d.url || 'Discussion Thread',
          url: d.url || (typeof d === 'string' ? d : '#'),
        }))
      : (report.thread_links || []).map((link: string) => ({
          title: link,
          url: link,
        }))
    : [];

  const starterTopics = TRENDING_TOPICS[country];

  return (
    <div className="space-y-6 pb-8 max-w-4xl mx-auto w-full">
      {/* Header */}
      <div className="pb-4 border-b border-white/[0.08]">
        <h1
          data-view-heading
          tabIndex={-1}
          className="font-display text-xl sm:text-2xl font-bold text-white tracking-tight focus:outline-none"
        >
          Retail Community Sentiment
        </h1>
        <p className="text-xs text-slate-400 mt-1">
          Multi-subreddit sentiment across r/IndianStockMarket, r/wallstreetbets, and r/stocks
        </p>
      </div>

      {/* Primary Search Input Bar */}
      <div className="p-4 rounded-xl bg-terminal-panel border border-white/[0.08] shadow-panel">
        <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
          <input
            type="text"
            value={topic}
            onChange={(e) => setTopic(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') handleAnalyze();
            }}
            placeholder="Enter stock name or ticker (e.g. Tata Motors, Nvidia, Reliance)..."
            aria-label="Stock topic for sentiment analysis"
            className="flex-1 bg-terminal-card border border-white/[0.1] focus:border-terminal-accent/70 focus:shadow-violet-glow rounded-lg px-3.5 py-2 text-xs text-slate-100 placeholder-slate-400/70 focus:outline-none transition"
          />
          <button
            type="button"
            onClick={() => handleAnalyze()}
            disabled={isLoading || !topic.trim()}
            className="inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-lg bg-terminal-accent hover:bg-terminal-accentHover text-white font-semibold text-xs transition disabled:opacity-50 shrink-0"
          >
            {isLoading ? (
              <>
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                <span>Scanning Threads...</span>
              </>
            ) : (
              <>
                <Sparkles className="w-3.5 h-3.5" />
                <span>Analyze Sentiment</span>
              </>
            )}
          </button>
        </div>

        {error && (
          <div className="mt-3 p-3 rounded-lg bg-rose-950/40 border border-rose-500/35 text-xs text-rose-300 flex items-center gap-2">
            <AlertCircle className="w-4 h-4 text-rose-400 shrink-0" />
            <span>{error}</span>
          </div>
        )}
      </div>

      {/* Populated Sentiment Analysis Report */}
      {report ? (
        <div className="space-y-5">
          {/* Summary & Recharts Semicircular Gauge */}
          <div className="p-5 rounded-xl bg-terminal-panel border border-white/[0.08] shadow-panel space-y-5">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-white/[0.08]">
              <div>
                <span className="text-[10px] font-mono text-slate-400 uppercase tracking-wider">
                  Community Consensus
                </span>
                <h2 className="font-display text-xl font-bold text-white capitalize mt-0.5">
                  {report.topic}
                </h2>
              </div>
              <span className="text-xs font-mono tabular-nums text-slate-400">
                {report.threads_analyzed || discussions.length} threads analyzed
              </span>
            </div>

            <SentimentGauge
              score={resolvedScore}
              label={resolvedSentiment}
              bullishCount={report.bullish_arguments?.length ?? 0}
              bearishCount={report.bearish_arguments?.length ?? 0}
            />

            <p className="text-sm text-slate-300 leading-relaxed">
              {report.summary || 'No narrative summary available.'}
            </p>
          </div>

          {/* Bull vs Bear Breakdown */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div className="p-4 sm:p-5 rounded-xl bg-terminal-panel border border-white/[0.08]">
              <div className="flex items-center gap-2 text-emerald-400 font-semibold text-xs mb-3">
                <ThumbsUp className="w-4 h-4" />
                <span>Bullish Retail Arguments</span>
              </div>
              <ul className="space-y-2.5">
                {report.bullish_arguments && report.bullish_arguments.length > 0 ? (
                  report.bullish_arguments.map((arg, idx) => (
                    <li key={idx} className="text-xs text-slate-300 leading-relaxed flex items-start gap-2">
                      <span className="text-emerald-400 font-mono font-bold shrink-0">•</span>
                      <span>{arg}</span>
                    </li>
                  ))
                ) : (
                  <p className="text-xs text-slate-400">No major bullish points reported.</p>
                )}
              </ul>
            </div>

            <div className="p-4 sm:p-5 rounded-xl bg-terminal-panel border border-white/[0.08]">
              <div className="flex items-center gap-2 text-rose-400 font-semibold text-xs mb-3">
                <ThumbsDown className="w-4 h-4" />
                <span>Bearish Retail Arguments</span>
              </div>
              <ul className="space-y-2.5">
                {report.bearish_arguments && report.bearish_arguments.length > 0 ? (
                  report.bearish_arguments.map((arg, idx) => (
                    <li key={idx} className="text-xs text-slate-300 leading-relaxed flex items-start gap-2">
                      <span className="text-rose-400 font-mono font-bold shrink-0">•</span>
                      <span>{arg}</span>
                    </li>
                  ))
                ) : (
                  <p className="text-xs text-slate-400">No major bearish points reported.</p>
                )}
              </ul>
            </div>
          </div>

          {/* Analyzed Discussion Threads */}
          {discussions.length > 0 && (
            <div className="p-4 sm:p-5 rounded-xl bg-terminal-panel border border-white/[0.08]">
              <div className="text-[11px] font-mono font-semibold text-slate-400 mb-3 uppercase tracking-wider">
                Source Discussions ({discussions.length})
              </div>
              <div className="space-y-1.5">
                {discussions.map((d, idx) => (
                  <a
                    key={idx}
                    href={d.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="flex items-center justify-between gap-3 p-2.5 rounded-lg bg-terminal-card hover:bg-terminal-panelHover border border-white/[0.06] text-xs text-slate-300 hover:text-white transition"
                  >
                    <span className="truncate">{d.title || d.url}</span>
                    <ExternalLink className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                  </a>
                ))}
              </div>
            </div>
          )}
        </div>
      ) : (
        /* Curated Starter Topics (eliminating 550px blank void) */
        !isLoading && (
          <div className="space-y-3">
            <div className="text-[11px] font-mono uppercase tracking-wider text-slate-400">
              Trending Retail Discussions ({country === 'IN' ? 'India' : 'US'})
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              {starterTopics.map((item) => (
                <button
                  key={item.topic}
                  type="button"
                  onClick={() => handleAnalyze(item.topic)}
                  className="flex items-center justify-between p-4 rounded-xl bg-terminal-panel hover:bg-terminal-panelHover border border-white/[0.08] hover:border-terminal-accent/45 text-left transition group"
                >
                  <div className="flex items-center gap-3 min-w-0">
                    <div className="p-2 rounded-lg bg-terminal-card border border-white/[0.08] text-slate-400 group-hover:text-terminal-accentSoft transition shrink-0">
                      <MessageSquare className="w-4 h-4" />
                    </div>
                    <div className="min-w-0">
                      <div className="text-sm font-semibold text-slate-100 group-hover:text-white truncate">
                        {item.topic}
                      </div>
                      <div className="text-[11px] font-mono text-slate-400 truncate">
                        {item.tag}
                      </div>
                    </div>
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
