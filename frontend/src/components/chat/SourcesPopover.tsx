import React, { useState, useRef, useEffect } from 'react';
import { ChevronDown, ExternalLink, Globe, BookOpen } from 'lucide-react';
import { SourceCitation } from '../../types/api';
import { getDomain } from '../../lib/utils';

interface SourcesPopoverProps {
  sources: SourceCitation[];
}

export const SourcesPopover: React.FC<SourcesPopoverProps> = ({ sources }) => {
  const [isOpen, setIsOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!isOpen) return;
    const handleClickOutside = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setIsOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setIsOpen(false);
    };
    document.addEventListener('mousedown', handleClickOutside);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [isOpen]);

  if (!sources || sources.length === 0) return null;

  const previewSources = sources.slice(0, 3);

  return (
    <div ref={containerRef} className="relative inline-block text-left select-none">
      {/* Click-only Toggle Button (no hover/click collision) */}
      <button
        type="button"
        onClick={() => setIsOpen((prev) => !prev)}
        aria-expanded={isOpen}
        aria-haspopup="dialog"
        className="flex items-center gap-2 px-3 py-1 rounded-full bg-terminal-card hover:bg-terminal-panelHover border border-white/[0.1] hover:border-terminal-accent/50 transition group"
      >
        <div className="flex items-center -space-x-1.5">
          {previewSources.map((src, i) => {
            const domain = getDomain(src.url);
            const faviconUrl = `https://www.google.com/s2/favicons?domain=${encodeURIComponent(domain)}&sz=64`;
            return (
              <div
                key={src.id || i}
                className="w-4 h-4 rounded-full bg-terminal-panel border border-white/[0.12] flex items-center justify-center p-0.5 overflow-hidden"
                title={domain}
              >
                <img
                  src={faviconUrl}
                  alt={domain}
                  className="w-3 h-3 object-contain rounded-full"
                  onError={(e) => {
                    const target = e.currentTarget;
                    target.style.display = 'none';
                    if (target.nextElementSibling) {
                      (target.nextElementSibling as HTMLElement).style.display = 'block';
                    }
                  }}
                />
                <Globe className="w-2.5 h-2.5 text-slate-400 hidden" />
              </div>
            );
          })}
        </div>

        <span className="text-[11px] font-semibold text-slate-300 group-hover:text-white transition trim-cap">
          Sources ({sources.length})
        </span>

        <ChevronDown
          className={`w-3.5 h-3.5 text-slate-400 group-hover:text-terminal-accentSoft transition-transform duration-150 ${
            isOpen ? 'rotate-180' : ''
          }`}
        />
      </button>

      {/* Expanded Sources Popover with @starting-style animation */}
      {isOpen && (
        <div
          role="dialog"
          aria-label="Cited Web Sources"
          className="overlay-enter absolute left-0 bottom-full mb-2 w-80 sm:w-96 max-w-[calc(100vw-2rem)] rounded-xl bg-terminal-panel border border-white/[0.12] shadow-panel z-50 overflow-hidden"
        >
          <div className="px-3.5 py-2.5 bg-terminal-card border-b border-white/[0.08] flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-200">
              <BookOpen className="w-3.5 h-3.5 text-terminal-accentLight" />
              <span>Cited Sources ({sources.length})</span>
            </div>
            <span className="text-[10px] font-mono text-slate-400">Open in new tab</span>
          </div>

          <div className="p-2 space-y-1 max-h-64 overflow-y-auto">
            {sources.map((src, idx) => {
              const domain = getDomain(src.url);
              const faviconUrl = `https://www.google.com/s2/favicons?domain=${encodeURIComponent(domain)}&sz=64`;
              return (
                <a
                  key={src.id || idx}
                  href={src.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="flex items-start gap-2.5 p-2 rounded-lg hover:bg-white/[0.05] transition group text-left"
                >
                  <div className="w-5 h-5 rounded-sm bg-terminal-card border border-white/[0.08] flex items-center justify-center shrink-0 mt-0.5 p-0.5">
                    <img
                      src={faviconUrl}
                      alt={domain}
                      className="w-3.5 h-3.5 object-contain rounded-sm"
                      onError={(e) => {
                        const target = e.currentTarget;
                        target.style.display = 'none';
                        if (target.nextElementSibling) {
                          (target.nextElementSibling as HTMLElement).style.display = 'block';
                        }
                      }}
                    />
                    <Globe className="w-3 h-3 text-slate-400 hidden" />
                  </div>

                  <div className="min-w-0 flex-1">
                    <p className="text-xs font-medium text-slate-200 group-hover:text-terminal-accentSoft transition line-clamp-1">
                      {src.title || domain}
                    </p>
                    <div className="flex items-center gap-1.5 text-[10px] text-slate-400 mt-0.5">
                      <span className="font-mono text-terminal-accentSoft/80">
                        [{src.id || idx + 1}]
                      </span>
                      <span className="truncate">{domain}</span>
                    </div>
                  </div>

                  <ExternalLink className="w-3 h-3 text-slate-400 group-hover:text-white shrink-0 mt-1 transition" />
                </a>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
};
