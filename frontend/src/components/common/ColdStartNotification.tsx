import React, { useState, useEffect } from 'react';
import { Zap, CheckCircle2, Clock, X, RefreshCw } from 'lucide-react';

interface ColdStartNotificationProps {
  isColdStarting: boolean;
  elapsedSeconds: number;
  isBackendConnected: boolean;
  hasCachedData: boolean;
  onDismiss?: () => void;
}

export const ColdStartNotification: React.FC<ColdStartNotificationProps> = ({
  isColdStarting,
  elapsedSeconds,
  isBackendConnected,
  hasCachedData,
  onDismiss,
}) => {
  const [isDismissed, setIsDismissed] = useState(false);
  const [showSuccessToast, setShowSuccessToast] = useState(false);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let raf: number | undefined;
    if (isBackendConnected && elapsedSeconds > 0) {
      raf = requestAnimationFrame(() => {
        setShowSuccessToast(true);
      });
      timer = setTimeout(() => {
        setShowSuccessToast(false);
      }, 3000);
    }
    return () => {
      if (raf) cancelAnimationFrame(raf);
      if (timer) clearTimeout(timer);
    };
  }, [isBackendConnected, elapsedSeconds]);

  if (isDismissed) return null;

  if (showSuccessToast) {
    return (
      <aside
        aria-label="Server status alert"
        className="w-full bg-emerald-950/60 border-b border-emerald-500/25 text-emerald-300 px-4 py-2 transition-all duration-300"
      >
        <div className="max-w-7xl mx-auto flex items-center justify-between text-xs">
          <div className="flex items-center space-x-2 font-medium">
            <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />
            <span>Market data engine connected. Live pipelines active.</span>
          </div>
          <span className="font-mono tabular-nums text-[11px] text-emerald-300 bg-emerald-950/80 px-2 py-0.5 rounded border border-emerald-500/25 whitespace-nowrap">
            Ready in {elapsedSeconds}s
          </span>
        </div>
      </aside>
    );
  }

  if (isColdStarting) {
    const progressPercent = Math.min(95, Math.round((elapsedSeconds / 45) * 100));

    return (
      <aside
        aria-label="Server status alert"
        className="w-full bg-amber-950/35 border-b border-amber-500/25 text-slate-200 px-4 py-2.5 transition-all duration-300 relative overflow-hidden"
      >
        {/* Animated micro progress line at the bottom of the banner */}
        <div className="absolute bottom-0 left-0 right-0 h-0.5 bg-amber-950/80">
          <div
            className="h-full bg-gradient-to-r from-amber-500 to-terminal-accentLight transition-all duration-1000 ease-out"
            style={{ width: `${progressPercent}%` }}
          />
        </div>

        <div className="max-w-7xl mx-auto flex flex-col md:flex-row md:items-center justify-between gap-2">
          <div className="flex items-start sm:items-center space-x-2.5">
            <div className="p-1.5 rounded-lg bg-amber-500/10 border border-amber-500/25 text-amber-400 shrink-0 mt-0.5 sm:mt-0">
              <Zap className="w-3.5 h-3.5 animate-pulse" />
            </div>

            <div>
              <div className="flex items-center space-x-2">
                <span className="font-semibold text-xs text-amber-300">
                  Waking up data engine
                </span>
                <span className="hidden sm:inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-mono bg-amber-500/15 text-amber-300 border border-amber-500/25 whitespace-nowrap trim-cap">
                  Cold Start
                </span>
              </div>
              <p className="text-[11px] text-slate-400 mt-0.5">
                {hasCachedData
                  ? 'Showing cached market snapshot while the backend wakes up (~35–50s).'
                  : 'Backend container is booting from idle sleep (~35–50s). Live data will appear automatically.'}
              </p>
            </div>
          </div>

          <div className="flex items-center justify-between sm:justify-end space-x-2.5 text-xs shrink-0 pl-7 sm:pl-0">
            <div className="flex items-center space-x-1.5 font-mono tabular-nums text-amber-300 bg-terminal-bg/80 px-2.5 py-1 rounded-md border border-amber-500/25">
              <Clock className="w-3.5 h-3.5 text-amber-400" />
              <span>{elapsedSeconds}s</span>
              <span className="text-slate-400 text-[10px] hidden sm:inline">/ ~45s</span>
            </div>

            <div className="flex items-center space-x-1">
              <RefreshCw className="w-3 h-3 text-amber-400 animate-spin" />
              <span className="text-[11px] text-amber-300 font-medium">Connecting</span>
            </div>

            <button
              type="button"
              onClick={() => {
                setIsDismissed(true);
                onDismiss?.();
              }}
              className="p-1 text-slate-400 hover:text-white rounded hover:bg-white/10 transition"
              title="Dismiss banner"
              aria-label="Dismiss server status alert"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </aside>
    );
  }

  return null;
};
