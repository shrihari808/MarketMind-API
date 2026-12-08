import React, { useState, useRef, useEffect } from 'react';
import {
  UploadCloud,
  Sparkles,
  Send,
  Loader2,
  AlertCircle,
  FileCheck,
  User,
  X,
} from 'lucide-react';
import { useSSEStream } from '../../hooks/useSSEStream';
import { MarkdownRenderer } from '../common/MarkdownRenderer';

interface DocumentAnalyzerViewProps {
  clientId: string;
}

const MAX_FILE_SIZE_MB = 20;

export const DocumentAnalyzerView: React.FC<DocumentAnalyzerViewProps> = ({ clientId }) => {
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [filePreviewUrl, setFilePreviewUrl] = useState<string | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [query, setQuery] = useState('');
  const [cacheId, setCacheId] = useState<string | null>(null);
  const [history, setHistory] = useState<Array<{ role: 'user' | 'assistant'; text: string }>>([]);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const { isStreaming, statusMessage, streamedText, error, startStream } = useSSEStream(clientId);

  // Revoke object URL whenever preview changes or component unmounts
  useEffect(() => {
    return () => {
      if (filePreviewUrl) URL.revokeObjectURL(filePreviewUrl);
    };
  }, [filePreviewUrl]);

  const loadPdfFile = (file?: File | null) => {
    if (!file) return;
    setFileError(null);

    const isPdf =
      file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf');
    if (!isPdf) {
      setFileError('Please select a valid PDF document (.pdf).');
      return;
    }

    if (file.size > MAX_FILE_SIZE_MB * 1024 * 1024) {
      setFileError(`File exceeds the ${MAX_FILE_SIZE_MB} MB limit.`);
      return;
    }

    setSelectedFile(file);
    setFilePreviewUrl(URL.createObjectURL(file));
    setCacheId(null);
    setHistory([]);
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    loadPdfFile(e.target.files?.[0]);
    e.target.value = '';
  };

  const handleDragOver = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    if (!isDragging) setIsDragging(true);
  };

  const handleDragLeave = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragging(false);
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragging(false);
    loadPdfFile(e.dataTransfer.files?.[0]);
  };

  const handleClearFile = () => {
    setSelectedFile(null);
    setFilePreviewUrl(null);
    setFileError(null);
    setCacheId(null);
    setHistory([]);
  };

  const runDocumentStream = (
    endpoint: string,
    queryText: string | null,
    useCacheId: string | null,
    retried: boolean
  ) => {
    if (!selectedFile) return;

    const formData = new FormData();
    if (useCacheId) {
      formData.append('cache_id', useCacheId);
      formData.append('filename', selectedFile.name);
    } else {
      formData.append('file', selectedFile);
      formData.append('filename', selectedFile.name);
    }
    if (queryText !== null) {
      formData.append('query', queryText);
    }

    void startStream({
      endpoint,
      body: formData,
      isFormData: true,
      onComplete: (fullText, _sources, _marketData, completePayload) => {
        if (completePayload?.cache_id) {
          setCacheId(completePayload.cache_id);
        }
        setHistory((prev) => [...prev, { role: 'assistant', text: fullText }]);
      },
      onError: (errPayload) => {
        if (errPayload.code === 'CACHE_EXPIRED' && useCacheId && !retried) {
          setCacheId(null);
          runDocumentStream(endpoint, queryText, null, true);
          return true;
        }
        return false;
      },
    });
  };

  const handleAskQuestion = (questionText: string) => {
    if (!selectedFile || !questionText.trim() || isStreaming) return;

    setHistory((prev) => [...prev, { role: 'user', text: questionText }]);
    setQuery('');
    runDocumentStream('/api/v2/rag/document', questionText, cacheId, false);
  };

  const handleGenerateSummary = () => {
    if (!selectedFile || isStreaming) return;

    setHistory((prev) => [...prev, { role: 'user', text: 'Generate Executive Financial Summary' }]);
    runDocumentStream('/api/v2/rag/document/summary', null, cacheId, false);
  };

  return (
    <div className="flex-1 flex flex-col space-y-5 pb-6 max-w-6xl mx-auto w-full min-h-[calc(100dvh-7.5rem)]">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-4 border-b border-white/[0.08]">
        <div>
          <h1
            data-view-heading
            tabIndex={-1}
            className="font-display text-xl sm:text-2xl font-bold text-white tracking-tight focus:outline-none"
          >
            Document Analyzer
          </h1>
          <p className="text-xs text-slate-400 mt-1">
            Upload a 10-K, 10-Q, annual report, or investor deck to query charts, tables, and disclosures
          </p>
        </div>

        {selectedFile && (
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={handleGenerateSummary}
              disabled={isStreaming}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-terminal-accent/15 hover:bg-terminal-accent/25 text-terminal-accentSoft border border-terminal-accent/35 text-xs font-semibold transition disabled:opacity-50"
            >
              <Sparkles className="w-3.5 h-3.5 text-terminal-accentLight" />
              <span>Executive Summary</span>
            </button>
            <button
              type="button"
              onClick={handleClearFile}
              className="text-xs text-slate-400 hover:text-white px-2.5 py-1.5 rounded-lg hover:bg-white/[0.06] transition"
            >
              Clear
            </button>
          </div>
        )}
      </div>

      {/* Inline File Validation Error Banner */}
      {fileError && (
        <div className="flex items-center justify-between gap-3 p-3 rounded-xl bg-rose-950/40 border border-rose-500/35 text-xs text-rose-300">
          <div className="flex items-center gap-2">
            <AlertCircle className="w-4 h-4 text-rose-400 shrink-0" />
            <span>{fileError}</span>
          </div>
          <button
            type="button"
            onClick={() => setFileError(null)}
            aria-label="Dismiss error"
            className="p-1 text-rose-300 hover:text-white rounded"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Main Content Area */}
      {!selectedFile ? (
        <div
          role="button"
          tabIndex={0}
          onClick={() => fileInputRef.current?.click()}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              fileInputRef.current?.click();
            }
          }}
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
          className={`flex-1 min-h-[380px] border-2 border-dashed rounded-2xl flex flex-col items-center justify-center p-8 transition cursor-pointer text-center group focus:outline-none focus-visible:border-terminal-accent ${
            isDragging
              ? 'border-terminal-accent bg-terminal-accent/10 shadow-violet-glow'
              : 'border-white/[0.12] hover:border-terminal-accent/55 bg-terminal-panel/60 hover:bg-terminal-panel'
          }`}
        >
          <input
            ref={fileInputRef}
            type="file"
            accept="application/pdf,.pdf"
            onChange={handleFileChange}
            className="hidden"
          />
          <div
            className={`w-16 h-16 rounded-2xl border flex items-center justify-center mb-4 transition shadow-panel ${
              isDragging
                ? 'bg-terminal-accent/20 border-terminal-accent text-terminal-accentSoft scale-105'
                : 'bg-terminal-card border-white/[0.1] group-hover:border-terminal-accent/40 text-slate-400 group-hover:text-terminal-accentSoft'
            }`}
          >
            <UploadCloud className="w-8 h-8" />
          </div>
          <h2 className="font-display text-base font-bold text-white mb-1.5">
            {isDragging ? 'Drop your PDF here' : 'Upload PDF Document'}
          </h2>
          <p className="text-xs text-slate-400 max-w-sm mb-4 leading-relaxed">
            Drag and drop a 10-K, 10-Q, annual report, or investor pitch deck, or click to browse.
          </p>
          <span className="text-[11px] font-mono px-3 py-1 rounded-md bg-terminal-card border border-white/[0.08] text-slate-400 trim-cap">
            PDF up to {MAX_FILE_SIZE_MB} MB
          </span>
        </div>
      ) : (
        /* Split View: Left Document Preview, Right Unified Conversation */
        <div className="flex-1 grid grid-cols-1 lg:grid-cols-2 gap-4 min-h-[540px]">
          {/* Left: PDF Preview */}
          <div className="rounded-xl bg-terminal-panel border border-white/[0.08] flex flex-col overflow-hidden">
            <div className="p-3 border-b border-white/[0.08] bg-terminal-card flex items-center justify-between text-xs">
              <div className="flex items-center gap-2 truncate">
                <FileCheck className="w-4 h-4 text-emerald-400 shrink-0" />
                <span className="font-medium text-slate-200 truncate">{selectedFile.name}</span>
              </div>
              <span className="font-mono tabular-nums text-slate-400 text-[10px] shrink-0 ml-2">
                {(selectedFile.size / (1024 * 1024)).toFixed(1)} MB
              </span>
            </div>

            <div className="flex-1 p-2 bg-terminal-bg/60 min-h-[420px]">
              {filePreviewUrl ? (
                <iframe
                  src={filePreviewUrl}
                  title="PDF Preview"
                  className="w-full h-full rounded-lg border border-white/[0.08]"
                />
              ) : (
                <div className="flex items-center justify-center h-full text-xs text-slate-400">
                  Preview unavailable
                </div>
              )}
            </div>
          </div>

          {/* Right: Interactive Document Q&A (Unified chat treatment) */}
          <div className="rounded-xl bg-terminal-panel border border-white/[0.08] flex flex-col overflow-hidden min-h-[460px]">
            <div className="p-3 border-b border-white/[0.08] bg-terminal-card text-xs font-semibold text-slate-200 flex items-center gap-2">
              <Sparkles className="w-3.5 h-3.5 text-terminal-accentLight" />
              <span>Document Q&amp;A</span>
            </div>

            {/* Conversation Flow */}
            <div className="flex-1 p-4 overflow-y-auto space-y-5">
              {history.length === 0 && !isStreaming && (
                <div className="text-center py-12 space-y-3">
                  <p className="text-xs font-medium text-slate-300">
                    Document ready for multimodal analysis
                  </p>
                  <div className="flex flex-wrap justify-center gap-2">
                    {[
                      'Summarize key revenue drivers',
                      'List major risk factors',
                      'Extract cash flow & margin figures',
                    ].map((q) => (
                      <button
                        key={q}
                        type="button"
                        onClick={() => handleAskQuestion(q)}
                        className="px-2.5 py-1 rounded-full bg-terminal-card hover:bg-terminal-panelHover border border-white/[0.08] hover:border-terminal-accent/50 text-[11px] text-slate-300 hover:text-white transition"
                      >
                        {q}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {history.map((turn, i) =>
                turn.role === 'user' ? (
                  <div key={i} className="flex items-start gap-2.5 justify-end">
                    <div className="max-w-[85%] rounded-2xl rounded-tr-sm bg-terminal-accent/20 border border-terminal-accent/35 text-slate-100 px-3.5 py-2.5 text-xs leading-relaxed">
                      {turn.text}
                    </div>
                    <div className="w-7 h-7 rounded-full bg-terminal-card border border-white/[0.1] flex items-center justify-center text-slate-300 shrink-0">
                      <User className="w-3.5 h-3.5" />
                    </div>
                  </div>
                ) : (
                  <div key={i} className="flex items-start gap-2.5">
                    <div className="w-7 h-7 rounded-full bg-terminal-accent/15 border border-terminal-accent/30 flex items-center justify-center text-terminal-accentSoft shrink-0 mt-0.5">
                      <Sparkles className="w-3.5 h-3.5" />
                    </div>
                    <div className="flex-1 min-w-0 text-xs text-slate-200 leading-relaxed">
                      <MarkdownRenderer content={turn.text} />
                    </div>
                  </div>
                )
              )}

              {isStreaming && (
                <div className="flex items-start gap-2.5">
                  <div className="w-7 h-7 rounded-full bg-terminal-accent/15 border border-terminal-accent/30 flex items-center justify-center text-terminal-accentSoft shrink-0 mt-0.5">
                    <Sparkles className="w-3.5 h-3.5 animate-spin" />
                  </div>
                  <div className="flex-1 min-w-0 space-y-2">
                    <div className="inline-flex items-center gap-2 text-terminal-accentSoft font-mono text-[11px]">
                      <Loader2 className="w-3 h-3 animate-spin" />
                      <span>{statusMessage || 'Analyzing document...'}</span>
                    </div>
                    {streamedText && <MarkdownRenderer content={streamedText} isStreaming />}
                  </div>
                </div>
              )}

              {error && (
                <div className="p-3 rounded-lg bg-rose-950/40 border border-rose-500/35 text-xs text-rose-300 flex items-center gap-2">
                  <AlertCircle className="w-4 h-4 text-rose-400 shrink-0" />
                  <span>{error}</span>
                </div>
              )}
            </div>

            {/* Dedicated Document Input Bar (no competing global Omnibar) */}
            <div className="p-3 border-t border-white/[0.08] bg-terminal-card flex items-center gap-2">
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') handleAskQuestion(query);
                }}
                disabled={isStreaming}
                placeholder="Ask anything about charts, revenue, or disclosures..."
                aria-label="Ask a question about this document"
                className="flex-1 bg-terminal-panel border border-white/[0.1] focus:border-terminal-accent/70 focus:shadow-violet-glow rounded-lg px-3 py-2 text-xs text-slate-100 placeholder-slate-400/70 focus:outline-none transition"
              />
              <button
                type="button"
                onClick={() => handleAskQuestion(query)}
                disabled={!query.trim() || isStreaming}
                aria-label="Send document question"
                className="p-2 rounded-lg bg-terminal-accent hover:bg-terminal-accentHover text-white disabled:opacity-30 transition shrink-0"
              >
                <Send className="w-4 h-4" />
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
