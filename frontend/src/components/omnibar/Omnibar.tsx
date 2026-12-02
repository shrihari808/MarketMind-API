import React, { useState, useRef, useEffect } from 'react';
import { Send, Square, Sparkles } from 'lucide-react';
import { CountryFlag } from '../common/CountryFlag';
import { PromptSuggestion } from '../../types/api';

interface OmnibarProps {
  country: 'IN' | 'US';
  onSubmitPrompt: (prompt: string) => void;
  onSelectSuggestion?: (prompt: string) => void;
  isStreaming?: boolean;
  onStopStreaming?: () => void;
  placeholder?: string;
  suggestions?: PromptSuggestion[];
  hideSuggestions?: boolean;
  focusTrigger?: number;
}

export const Omnibar: React.FC<OmnibarProps> = ({
  country,
  onSubmitPrompt,
  onSelectSuggestion,
  isStreaming = false,
  onStopStreaming,
  placeholder = "Ask any financial question (e.g. 'Tata Motors EV outlook', 'Nvidia Blackwell demand')...",
  suggestions,
  hideSuggestions = false,
  focusTrigger = 0,
}) => {
  const [prompt, setPrompt] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (focusTrigger > 0) {
      inputRef.current?.focus();
    }
  }, [focusTrigger]);

  const handleSend = () => {
    const trimmed = prompt.trim();
    if (!trimmed || isStreaming) return;
    onSubmitPrompt(trimmed);
    setPrompt('');
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const handleSuggestionClick = (suggestion: string) => {
    if (onSelectSuggestion) {
      onSelectSuggestion(suggestion);
    } else {
      onSubmitPrompt(suggestion);
    }
  };

  const defaultSuggestions: PromptSuggestion[] =
    country === 'IN'
      ? [
          { header: 'Tata Motors EV', prompt: 'What is Tata Motors valuation outlook and EV strategy?' },
          { header: 'Reliance Capex', prompt: 'Analyze Reliance Industries capex and debt levels' },
          { header: 'HDFC Bank Margins', prompt: 'What is the latest NIM margin trend for HDFC Bank?' },
          { header: 'Nifty IT Sector', prompt: 'Analyze the valuation multiples and earnings growth outlook for Indian IT majors' },
        ]
      : [
          { header: 'Nvidia Blackwell', prompt: 'What is the demand outlook for Nvidia Blackwell AI chips?' },
          { header: 'Apple Services', prompt: 'Analyze Apple Services revenue growth and ecosystem moat' },
          { header: 'S&P 500 Fed Cuts', prompt: 'How will Fed interest rate cuts impact the S&P 500 tech sector?' },
          { header: 'Cloud Capex ROI', prompt: 'Evaluate cloud capex trends and AI infrastructure returns for Microsoft, Google, and Amazon' },
        ];

  const activeSuggestions =
    suggestions && suggestions.length > 0 ? suggestions.slice(0, 4) : defaultSuggestions;

  return (
    <div className="w-full bg-terminal-bg/90 backdrop-blur-xl border-t border-white/[0.08] px-3 py-2.5 sm:px-5 sm:py-3 pb-[max(0.65rem,env(safe-area-inset-bottom))] sm:pb-3">
      <div className="max-w-4xl mx-auto">
        {/* Horizontal Suggestion Strip with Pure-CSS Scroll Fade */}
        {!hideSuggestions && (
          <div className="flex items-center gap-2 scroll-fade-x scrollbar-none pb-2 text-xs">
            <span className="text-[10px] font-mono text-slate-400 uppercase tracking-wider shrink-0 flex items-center gap-1">
              <Sparkles className="w-3 h-3 text-terminal-accentLight" />
              <span className="trim-cap">Try:</span>
            </span>
            {activeSuggestions.map((item, idx) => (
              <button
                key={idx}
                type="button"
                onClick={() => handleSuggestionClick(item.prompt)}
                className="shrink-0 px-2.5 py-1 rounded-full bg-terminal-card hover:bg-terminal-panelHover border border-white/[0.08] hover:border-terminal-accent/50 text-slate-300 hover:text-white transition text-xs font-medium whitespace-nowrap"
                title={item.prompt}
              >
                {item.header}
              </button>
            ))}
          </div>
        )}

        {/* Input Bar: Persistent violet border + ambient purple glow, intensifying on focus */}
        <div className="relative flex items-center gap-1.5 rounded-xl bg-terminal-panel border border-terminal-accent/70 shadow-[0_0_24px_-6px_rgba(144,19,254,0.48)] focus-within:border-terminal-accent focus-within:ring-2 focus-within:ring-terminal-accent/25 focus-within:shadow-[0_0_32px_-4px_rgba(144,19,254,0.68)] transition-all p-1.5">
          {/* Compact Region Context Badge (controlled from unified Header toggle) */}
          <div
            className="flex items-center gap-1.5 px-2 py-1.5 rounded-lg bg-terminal-card border border-white/[0.06] text-[11px] font-mono text-slate-300 shrink-0 select-none"
            title={`Active market region: ${country === 'IN' ? 'India' : 'United States'}`}
          >
            <CountryFlag country={country} className="w-4 h-3 rounded-sm" />
            <span className="hidden sm:inline trim-cap">{country}</span>
          </div>

          <input
            ref={inputRef}
            type="text"
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            onKeyDown={handleKeyDown}
            disabled={isStreaming}
            placeholder={placeholder}
            aria-label="Ask a financial question"
            className="flex-1 bg-transparent px-2.5 py-1.5 text-sm text-slate-100 placeholder-slate-400/70 focus:outline-none disabled:opacity-50 min-w-0"
          />

          {isStreaming ? (
            <button
              type="button"
              onClick={onStopStreaming}
              title="Stop streaming"
              aria-label="Stop streaming"
              className="p-2 rounded-lg bg-rose-500/15 hover:bg-rose-500/25 text-rose-400 border border-rose-500/35 transition shrink-0"
            >
              <Square className="w-4 h-4 fill-current" />
            </button>
          ) : (
            <button
              type="button"
              onClick={handleSend}
              disabled={!prompt.trim()}
              title="Send question"
              aria-label="Send question"
              className="p-2 rounded-lg bg-terminal-accent hover:bg-terminal-accentHover text-white disabled:opacity-30 disabled:hover:bg-terminal-accent transition shrink-0"
            >
              <Send className="w-4 h-4" />
            </button>
          )}
        </div>
      </div>
    </div>
  );
};
