import React, { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown } from 'lucide-react';
import { CountryFlag } from './CountryFlag';

export type MarketRegion = 'IN' | 'US';

interface CountrySelectorProps {
  country: MarketRegion;
  onChange: (country: MarketRegion) => void;
  variant?: 'segmented' | 'dropdown';
  className?: string;
  compactLabelsOnMobile?: boolean;
}

const REGIONS: Array<{ code: MarketRegion; label: string; shortLabel: string; exchanges: string }> = [
  { code: 'IN', label: 'India', shortLabel: 'IN', exchanges: 'NSE / BSE' },
  { code: 'US', label: 'United States', shortLabel: 'US', exchanges: 'NYSE / NASDAQ' },
];

export const CountrySelector: React.FC<CountrySelectorProps> = ({
  country,
  onChange,
  variant = 'segmented',
  className = '',
  compactLabelsOnMobile = true,
}) => {
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const handleClickOutside = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', handleClickOutside);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [open]);

  if (variant === 'segmented') {
    return (
      <div
        role="group"
        aria-label="Market Region"
        className={`inline-flex items-center rounded-lg bg-terminal-bg/90 p-0.5 border border-white/[0.08] shrink-0 ${className}`}
      >
        {REGIONS.map((region) => {
          const isActive = country === region.code;
          return (
            <button
              key={region.code}
              type="button"
              onClick={() => onChange(region.code)}
              aria-pressed={isActive}
              title={`Switch to ${region.label} (${region.exchanges})`}
              className={`flex items-center space-x-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition whitespace-nowrap ${
                isActive
                  ? 'bg-terminal-accent text-white shadow-sm'
                  : 'text-slate-400 hover:text-slate-100'
              }`}
            >
              <CountryFlag country={region.code} className="w-4 h-3 rounded-sm" />
              <span className={`trim-cap ${compactLabelsOnMobile ? 'hidden sm:inline' : 'inline'}`}>
                {region.code === 'IN' ? 'India' : 'US'}
              </span>
            </button>
          );
        })}
      </div>
    );
  }

  const activeRegion = REGIONS.find((r) => r.code === country) || REGIONS[0];

  return (
    <div ref={containerRef} className={`relative ${className}`}>
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        aria-haspopup="listbox"
        aria-expanded={open}
        className="w-full flex items-center justify-between gap-2 px-3 py-2 rounded-lg bg-terminal-card hover:bg-terminal-panelHover border border-white/[0.1] hover:border-white/[0.18] focus:outline-none focus-visible:border-terminal-accent text-xs font-medium text-slate-100 transition"
      >
        <span className="flex items-center gap-2 min-w-0">
          <CountryFlag country={activeRegion.code} className="w-4 h-3 rounded-sm shrink-0" />
          <span className="truncate">{activeRegion.label}</span>
          <span className="text-[11px] font-mono text-slate-400 hidden sm:inline shrink-0">
            ({activeRegion.exchanges})
          </span>
        </span>
        <ChevronDown
          className={`w-3.5 h-3.5 text-slate-400 shrink-0 transition-transform duration-150 ${
            open ? 'rotate-180' : ''
          }`}
        />
      </button>

      {open && (
        <div
          role="listbox"
          aria-label="Select Market Region"
          className="overlay-enter absolute left-0 top-full mt-1.5 min-w-[210px] w-full rounded-xl bg-terminal-panel border border-white/[0.12] shadow-panel py-1 z-50"
        >
          {REGIONS.map((region) => {
            const isSelected = country === region.code;
            return (
              <button
                key={region.code}
                type="button"
                role="option"
                aria-selected={isSelected}
                onClick={() => {
                  onChange(region.code);
                  setOpen(false);
                }}
                className={`w-full flex items-center justify-between gap-3 px-3 py-2 text-left text-xs transition whitespace-nowrap ${
                  isSelected
                    ? 'bg-terminal-accent/15 text-terminal-accentSoft font-semibold'
                    : 'text-slate-300 hover:bg-white/[0.05] hover:text-white'
                }`}
              >
                <span className="flex items-center gap-2.5 min-w-0">
                  <CountryFlag country={region.code} className="w-4 h-3 rounded-sm shrink-0" />
                  <span>
                    <span className="block leading-tight">{region.label}</span>
                    <span className="block text-[10px] font-mono text-slate-400">{region.exchanges}</span>
                  </span>
                </span>
                {isSelected && <Check className="w-3.5 h-3.5 text-terminal-accentLight shrink-0" />}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
};
