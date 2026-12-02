import React, { useState } from 'react';
import {
  Download,
  Loader2,
  FileText,
  Building2,
  Calendar,
  AlertTriangle,
  Sparkles,
} from 'lucide-react';
import { DeepResearchReport } from '../../types/api';
import { api } from '../../lib/api';
import { MarkdownRenderer } from '../common/MarkdownRenderer';
import { CountrySelector, MarketRegion } from '../common/CountrySelector';
import { SourcesPopover } from '../chat/SourcesPopover';

interface DeepResearchViewProps {
  clientId: string;
  country: MarketRegion;
  onSelectCountry: (country: MarketRegion) => void;
}

export const DeepResearchView: React.FC<DeepResearchViewProps> = ({
  clientId,
  country,
  onSelectCountry,
}) => {
  const [customTicker, setCustomTicker] = useState<string | null>(null);
  const ticker = customTicker ?? (country === 'IN' ? 'RELIANCE.NS' : 'NVDA');
  const setTicker = (next: string) => setCustomTicker(next);
  const [sectionBySection, setSectionBySection] = useState(false);
  const [report, setReport] = useState<DeepResearchReport | null>(null);
  const [isGenerating, setIsGenerating] = useState(false);
  const [isDownloadingPdf, setIsDownloadingPdf] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pdfError, setPdfError] = useState<string | null>(null);

  const handleRegionChange = (nextCountry: MarketRegion) => {
    setCustomTicker(null);
    onSelectCountry(nextCountry);
  };

  const handleGenerate = async () => {
    if (!ticker.trim() || isGenerating) return;
    setIsGenerating(true);
    setError(null);
    setPdfError(null);

    try {
      const data = await api.generateResearchReport(
        ticker.trim(),
        country,
        sectionBySection,
        clientId
      );
      setReport(data);
    } catch (err: any) {
      setError(err.message || 'Failed to generate equity research report.');
    } finally {
      setIsGenerating(false);
    }
  };

  const handleDownloadPdf = async () => {
    if (!ticker.trim() || isDownloadingPdf) return;
    setIsDownloadingPdf(true);
    setPdfError(null);
    try {
      await api.downloadResearchPdf(ticker.trim(), country, sectionBySection, clientId);
    } catch (err: any) {
      setPdfError(err.message || 'Unable to download PDF report.');
    } finally {
      setIsDownloadingPdf(false);
    }
  };

  const presetTickers =
    country === 'IN'
      ? ['RELIANCE.NS', 'TCS.NS', 'HDFCBANK.NS', 'TATAMOTORS.NS']
      : ['NVDA', 'AAPL', 'MSFT', 'AMZN'];

  return (
    <div className="space-y-6 pb-8 max-w-5xl mx-auto w-full">
      {/* Header */}
      <div className="pb-4 border-b border-white/[0.08]">
        <h1
          data-view-heading
          tabIndex={-1}
          className="font-display text-xl sm:text-2xl font-bold text-white tracking-tight focus:outline-none"
        >
          Deep Equity Research
        </h1>
        <p className="text-xs text-slate-400 mt-1">
          Synthesize 7-section institutional coverage reports with fundamentals, web catalysts, and PDF export
        </p>
      </div>

      {/* Control Panel */}
      <div className="p-4 sm:p-5 rounded-xl bg-terminal-panel border border-white/[0.08] shadow-panel space-y-4">
        <div className="grid grid-cols-1 sm:grid-cols-12 gap-3 items-end">
          <div className="sm:col-span-4">
            <label className="block text-[10px] font-mono uppercase tracking-wider text-slate-400 mb-1.5">
              Market Region
            </label>
            <CountrySelector
              country={country}
              onChange={handleRegionChange}
              variant="dropdown"
            />
          </div>

          <div className="sm:col-span-3">
            <label
              htmlFor="research-ticker-input"
              className="block text-[10px] font-mono uppercase tracking-wider text-slate-400 mb-1.5"
            >
              Stock Ticker
            </label>
            <input
              id="research-ticker-input"
              type="text"
              value={ticker}
              onChange={(e) => setTicker(e.target.value.toUpperCase())}
              onKeyDown={(e) => {
                if (e.key === 'Enter') handleGenerate();
              }}
              placeholder="e.g. RELIANCE.NS, NVDA"
              className="w-full bg-terminal-card border border-white/[0.1] focus:border-terminal-accent/70 focus:shadow-violet-glow rounded-lg px-3 py-2 text-xs text-slate-100 font-mono focus:outline-none uppercase placeholder-slate-400/70 transition"
            />
          </div>

          <div className="sm:col-span-3 flex items-center pb-2">
            <label
              htmlFor="sectionBySection"
              className="inline-flex items-center gap-2.5 text-xs text-slate-200 cursor-pointer select-none"
            >
              <input
                type="checkbox"
                id="sectionBySection"
                checked={sectionBySection}
                onChange={(e) => setSectionBySection(e.target.checked)}
                className="w-4 h-4 rounded accent-[#9013fe] cursor-pointer"
              />
              <span>Modular 7-Pass Mode</span>
            </label>
          </div>

          <div className="sm:col-span-2">
            <button
              type="button"
              onClick={handleGenerate}
              disabled={isGenerating || !ticker.trim()}
              className="w-full inline-flex items-center justify-center gap-1.5 py-2 px-3.5 rounded-lg bg-terminal-accent hover:bg-terminal-accentHover text-white font-semibold text-xs transition disabled:opacity-50 whitespace-nowrap"
            >
              {isGenerating ? (
                <>
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  <span>Building...</span>
                </>
              ) : (
                <>
                  <Sparkles className="w-3.5 h-3.5" />
                  <span>Generate</span>
                </>
              )}
            </button>
          </div>
        </div>

        {/* Preset Ticker Chips */}
        <div className="flex items-center gap-2 text-xs scroll-fade-x scrollbar-none">
          <span className="text-[10px] font-mono text-slate-400 uppercase tracking-wider shrink-0">
            Presets:
          </span>
          {presetTickers.map((t) => (
            <button
              key={t}
              type="button"
              onClick={() => setTicker(t)}
              className={`px-2.5 py-1 rounded-md border font-mono text-[11px] transition shrink-0 whitespace-nowrap ${
                ticker === t
                  ? 'bg-terminal-accent/20 border-terminal-accent/50 text-terminal-accentSoft'
                  : 'bg-terminal-card hover:bg-terminal-panelHover border-white/[0.08] text-slate-300 hover:text-white'
              }`}
            >
              {t}
            </button>
          ))}
        </div>

        {(error || pdfError) && (
          <div className="p-3 rounded-lg bg-rose-950/40 border border-rose-500/35 text-xs text-rose-300 flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />
            <span>{error || pdfError}</span>
          </div>
        )}
      </div>

      {/* Report Display */}
      {report ? (
        <div className="rounded-xl bg-terminal-panel border border-white/[0.08] p-6 space-y-6 shadow-panel">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 pb-4 border-b border-white/[0.08]">
            <div>
              <div className="flex flex-wrap items-center gap-2.5">
                <span className="font-mono text-xs px-2.5 py-1 rounded-md bg-terminal-accent/15 text-terminal-accentSoft font-bold border border-terminal-accent/35 trim-cap">
                  {report.ticker}
                </span>
                <h2 className="font-display text-xl font-bold text-white tracking-tight">
                  {report.company_name}
                </h2>
                {report.recommendation && (
                  <span className="font-mono text-[11px] px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 uppercase">
                    {report.recommendation}
                  </span>
                )}
              </div>
              <p className="text-xs text-slate-400 mt-1.5 flex items-center gap-2">
                <Building2 className="w-3.5 h-3.5 text-slate-400" />
                <span>MarketMind Institutional Equity Research</span>
              </p>
            </div>

            <div className="flex items-center gap-3 shrink-0">
              <div className="flex items-center gap-1.5 text-xs text-slate-400 font-mono tabular-nums">
                <Calendar className="w-3.5 h-3.5 text-slate-400" />
                <span>{new Date(report.generated_at).toLocaleDateString()}</span>
              </div>

              <button
                type="button"
                onClick={handleDownloadPdf}
                disabled={isDownloadingPdf}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-400 border border-emerald-500/30 text-xs font-semibold transition disabled:opacity-50"
              >
                {isDownloadingPdf ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <Download className="w-3.5 h-3.5" />
                )}
                <span>{isDownloadingPdf ? 'Exporting...' : 'Download PDF'}</span>
              </button>
            </div>
          </div>

          <div className="text-slate-200 text-sm leading-relaxed">
            <MarkdownRenderer content={report.report_markdown} sources={report.sources} />
          </div>

          {report.sources && report.sources.length > 0 && (
            <div className="pt-4 border-t border-white/[0.08]">
              <SourcesPopover sources={report.sources} />
            </div>
          )}
        </div>
      ) : (
        !isGenerating && (
          <div className="p-10 text-center border border-dashed border-white/[0.1] rounded-xl bg-terminal-card/70 text-slate-400 space-y-2">
            <FileText className="w-8 h-8 mx-auto opacity-45 text-slate-400" />
            <p className="text-sm font-medium text-slate-200">No research report generated yet</p>
            <p className="text-xs text-slate-400 max-w-md mx-auto">
              Choose a ticker above and click <strong className="text-slate-200">Generate</strong> to
              compile a full coverage report. Once generated, you can export it as a formatted PDF.
            </p>
          </div>
        )
      )}
    </div>
  );
};
