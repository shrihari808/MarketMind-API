import React, { useState, useEffect, useCallback, useRef, Suspense } from 'react';
import { Header } from './components/layout/Header';
import { Sidebar } from './components/layout/Sidebar';
import { Omnibar } from './components/omnibar/Omnibar';
import { MarketDashboardView } from './components/dashboard/MarketDashboardView';

import { useClientIdentity } from './hooks/useClientIdentity';
import { useSSEStream } from './hooks/useSSEStream';
import { api } from './lib/api';
import { ColdStartNotification } from './components/common/ColdStartNotification';
import {
  MarketDashboardResponse,
  MarketDataQuoteItem,
  ChatSessionSummary,
  ChatMessageItem,
  SourceCitation,
} from './types/api';

const loadFinancialChatView = () =>
  import('./components/chat/FinancialChatView').then((m) => ({
    default: m.FinancialChatView,
  }));
const loadDocumentAnalyzerView = () =>
  import('./components/document/DocumentAnalyzerView').then((m) => ({
    default: m.DocumentAnalyzerView,
  }));
const loadDeepResearchView = () =>
  import('./components/research/DeepResearchView').then((m) => ({
    default: m.DeepResearchView,
  }));
const loadRedditSentimentView = () =>
  import('./components/sentiment/RedditSentimentView').then((m) => ({
    default: m.RedditSentimentView,
  }));
const loadStockInspectorView = () =>
  import('./components/stocks/StockInspectorView').then((m) => ({
    default: m.StockInspectorView,
  }));

const FinancialChatView = React.lazy(loadFinancialChatView);
const DocumentAnalyzerView = React.lazy(loadDocumentAnalyzerView);
const DeepResearchView = React.lazy(loadDeepResearchView);
const RedditSentimentView = React.lazy(loadRedditSentimentView);
const StockInspectorView = React.lazy(loadStockInspectorView);

const VIEW_PRELOADERS: Record<string, () => Promise<unknown>> = {
  chat: loadFinancialChatView,
  document: loadDocumentAnalyzerView,
  research: loadDeepResearchView,
  sentiment: loadRedditSentimentView,
  stocks: loadStockInspectorView,
};

const ViewLoadingFallback: React.FC = () => (
  <div className="max-w-5xl mx-auto w-full py-8 space-y-4 animate-pulse" aria-busy="true">
    <div className="h-7 w-48 rounded-lg bg-white/[0.07]" />
    <div className="h-4 w-72 rounded bg-white/[0.05]" />
    <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-2">
      <div className="h-36 rounded-xl bg-terminal-panel border border-white/[0.08]" />
      <div className="h-36 rounded-xl bg-terminal-panel border border-white/[0.08]" />
    </div>
  </div>
);

const CACHE_KEY_PREFIX = 'marketmind_dashboard_cache_';
const CACHE_VERSION = 2;
const CACHE_TTL_MS = 2 * 60 * 60 * 1000;

interface CachedDashboardEntry {
  version: number;
  cachedAt: number;
  data: MarketDashboardResponse;
}

function getCachedDashboard(c: 'IN' | 'US'): MarketDashboardResponse | null {
  const key = `${CACHE_KEY_PREFIX}${c}`;
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<CachedDashboardEntry> | null;
    if (
      parsed &&
      typeof parsed === 'object' &&
      parsed.version === CACHE_VERSION &&
      typeof parsed.cachedAt === 'number' &&
      Number.isFinite(parsed.cachedAt) &&
      Date.now() - parsed.cachedAt < CACHE_TTL_MS &&
      parsed.data &&
      typeof parsed.data === 'object' &&
      Array.isArray(parsed.data.indices)
    ) {
      return {
        ...parsed.data,
        is_cached: true,
        stale: false,
      };
    }
    localStorage.removeItem(key);
  } catch {
    try {
      localStorage.removeItem(key);
    } catch {
      // ignore
    }
  }
  return null;
}

export function App() {
  // 1. Client Identity & Region State
  const { clientId } = useClientIdentity();
  const [country, setCountry] = useState<'IN' | 'US'>('IN');

  // 2. Active View State
  const [activeView, setActiveView] = useState<string>('dashboard');
  const [omnibarFocusTrigger, setOmnibarFocusTrigger] = useState(0);

  // 3. Responsive Sidebar State
  const [isSidebarCollapsed, setIsSidebarCollapsed] = useState(false);
  const [isMobileSidebarOpen, setIsMobileSidebarOpen] = useState(false);

  // 4. Market Dashboard State
  const [dashboardData, setDashboardData] = useState<MarketDashboardResponse | null>(() =>
    getCachedDashboard('IN')
  );
  const [isDashboardLoading, setIsDashboardLoading] = useState(false);

  // Cold Start Detection State
  const [isColdStarting, setIsColdStarting] = useState(false);
  const [coldStartSeconds, setColdStartSeconds] = useState(0);
  const [isBackendConnected, setIsBackendConnected] = useState(false);
  const isBackendConnectedRef = useRef(false);
  const retryTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const coldStartTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const elapsedIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const markBackendConnected = useCallback(() => {
    isBackendConnectedRef.current = true;
    setIsBackendConnected(true);
    setIsColdStarting(false);
    if (coldStartTimerRef.current) clearTimeout(coldStartTimerRef.current);
    if (elapsedIntervalRef.current) clearInterval(elapsedIntervalRef.current);
    if (retryTimeoutRef.current) clearTimeout(retryTimeoutRef.current);
  }, []);

  // 5. Chat & Conversation State
  const [sessions, setSessions] = useState<ChatSessionSummary[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string>(() => `session-${Date.now()}`);
  const [messages, setMessages] = useState<ChatMessageItem[]>([]);

  // 6. Stock Inspector target ticker + selection nonce so re-clicking triggers load
  const [inspectedTicker, setInspectedTicker] = useState<string>('');
  const [tickerSelectionNonce, setTickerSelectionNonce] = useState(0);

  // 7. SSE Streaming Hook for Web RAG
  const {
    isStreaming,
    statusMessage,
    streamedText,
    sources: streamingSources,
    marketData: streamingMarketData,
    error: streamingError,
    startStream,
    stopStreaming,
  } = useSSEStream(clientId);

  const loadDashboardRef = useRef<
    (targetCountry?: 'IN' | 'US', forceRefresh?: boolean) => Promise<void>
  >(() => Promise.resolve());
  const dashboardAbortRef = useRef<AbortController | null>(null);
  const dashboardRequestSeqRef = useRef(0);

  // --- Progressive View Transition Helper with Accessible Focus Routing ---
  const navigateToView = useCallback((nextView: string, afterUpdate?: () => void) => {
    const apply = () => {
      setActiveView(nextView);
      afterUpdate?.();
    };

    const routeFocus = () => {
      requestAnimationFrame(() => {
        const heading = document.querySelector<HTMLElement>('[data-view-heading]');
        heading?.focus({ preventScroll: true });
      });
    };

    const doc = document as Document & {
      startViewTransition?: (cb: () => void) => { finished: Promise<void> };
    };

    if (typeof doc.startViewTransition === 'function') {
      const transition = doc.startViewTransition(apply);
      transition.finished.finally(routeFocus);
    } else {
      apply();
      routeFocus();
    }
  }, []);

  // --- Global Keyboard Shortcut: ⌘K / Ctrl+K jumps to AI Chat ---
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        navigateToView('chat', () => {
          setOmnibarFocusTrigger((n) => n + 1);
        });
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [navigateToView]);

  // --- Fetch Dashboard Data ---
  const loadDashboard = useCallback(
    async (targetCountry: 'IN' | 'US' = country, forceRefresh: boolean = false) => {
      if (retryTimeoutRef.current) {
        clearTimeout(retryTimeoutRef.current);
        retryTimeoutRef.current = null;
      }
      dashboardAbortRef.current?.abort();
      const controller = new AbortController();
      dashboardAbortRef.current = controller;
      const seq = ++dashboardRequestSeqRef.current;

      setIsDashboardLoading(true);
      try {
        const data = await api.getDashboard(
          targetCountry,
          forceRefresh,
          clientId,
          controller.signal
        );
        if (seq !== dashboardRequestSeqRef.current) return;
        setDashboardData(data);
        try {
          const cacheEntry: CachedDashboardEntry = {
            version: CACHE_VERSION,
            cachedAt: Date.now(),
            data,
          };
          localStorage.setItem(`${CACHE_KEY_PREFIX}${targetCountry}`, JSON.stringify(cacheEntry));
        } catch {
          // ignore storage errors
        }
        markBackendConnected();
      } catch (err: unknown) {
        if (
          typeof err === 'object' &&
          err !== null &&
          (err as { name?: string }).name === 'AbortError'
        ) {
          return;
        }
        if (seq !== dashboardRequestSeqRef.current) return;
        console.error('Failed to load dashboard:', err);
        if (!isBackendConnectedRef.current) {
          if (retryTimeoutRef.current) clearTimeout(retryTimeoutRef.current);
          retryTimeoutRef.current = setTimeout(() => {
            if (seq === dashboardRequestSeqRef.current) {
              loadDashboardRef.current(targetCountry, false);
            }
          }, 5000);
        }
      } finally {
        if (seq === dashboardRequestSeqRef.current && !controller.signal.aborted) {
          setIsDashboardLoading(false);
        }
      }
    },
    [country, clientId, markBackendConnected]
  );

  useEffect(() => {
    loadDashboardRef.current = loadDashboard;
  }, [loadDashboard]);

  // Initial Cold Start Probe & Elapsed Timer
  useEffect(() => {
    coldStartTimerRef.current = setTimeout(() => {
      if (!isBackendConnectedRef.current) {
        setIsColdStarting(true);
        elapsedIntervalRef.current = setInterval(() => {
          setColdStartSeconds((prev) => prev + 1);
        }, 1000);
      }
    }, 2500);

    api
      .getHealth()
      .then(() => {
        markBackendConnected();
      })
      .catch(() => {
        // Expected during deep cold start; loadDashboard retry loop handles reconnection
      });

    return () => {
      dashboardRequestSeqRef.current += 1;
      dashboardAbortRef.current?.abort();
      if (coldStartTimerRef.current) clearTimeout(coldStartTimerRef.current);
      if (elapsedIntervalRef.current) clearInterval(elapsedIntervalRef.current);
      if (retryTimeoutRef.current) clearTimeout(retryTimeoutRef.current);
    };
  }, [markBackendConnected]);

  // Load dashboard on initial mount & country switch
  useEffect(() => {
    const timer = setTimeout(() => {
      loadDashboard(country);
    }, 0);
    return () => {
      clearTimeout(timer);
      dashboardAbortRef.current?.abort();
    };
  }, [country, loadDashboard]);

  // --- Fetch Chat Sessions ---
  const loadSessions = useCallback(async () => {
    try {
      const data = await api.getSessions(clientId);
      setSessions(data || []);
    } catch (err) {
      console.warn('Could not load sessions:', err);
    }
  }, [clientId]);

  useEffect(() => {
    const timer = setTimeout(() => {
      loadSessions();
    }, 0);
    return () => clearTimeout(timer);
  }, [loadSessions]);

  // --- Handle Country Selection ---
  const handleSelectCountry = (newCountry: 'IN' | 'US') => {
    if (newCountry === country) return;
    setCountry(newCountry);
    const cached = getCachedDashboard(newCountry);
    setDashboardData(cached);
  };

  const handleSelectCountryRef = useRef(handleSelectCountry);
  useEffect(() => {
    handleSelectCountryRef.current = handleSelectCountry;
  });
  const stableSelectCountry = useCallback((newCountry: 'IN' | 'US') => {
    handleSelectCountryRef.current(newCountry);
  }, []);

  // --- Handle Typed Prompt Submission from Omnibar ---
  const handleSubmitPrompt = useCallback(
    (promptText: string) => {
      if (!promptText.trim()) return;

      navigateToView('chat');

      const userTurn: ChatMessageItem = {
        role: 'user',
        content: promptText,
        created_at: new Date().toISOString(),
      };
      setMessages((prev) => [...prev, userTurn]);

      startStream({
        endpoint: '/api/v2/rag/web',
        body: {
          query: promptText,
          country,
          session_id: activeSessionId,
        },
        onComplete: (
          fullText: string,
          finalSources: SourceCitation[],
          finalMarketData: MarketDataQuoteItem[]
        ) => {
          const assistantTurn: ChatMessageItem = {
            role: 'assistant',
            content: fullText,
            sources: finalSources,
            market_data: finalMarketData.length > 0 ? finalMarketData : undefined,
            created_at: new Date().toISOString(),
          };
          setMessages((prev) => [...prev, assistantTurn]);
          loadSessions();
        },
      });
    },
    [navigateToView, startStream, country, activeSessionId, loadSessions]
  );

  // --- Handle Suggested Prompt Click (Spawns a fresh chat session) ---
  const handleSuggestedPrompt = useCallback(
    (promptText: string) => {
      if (!promptText.trim()) return;

      if (isStreaming) stopStreaming();

      const newId = `session-${Date.now()}`;
      setActiveSessionId(newId);
      navigateToView('chat');

      const userTurn: ChatMessageItem = {
        role: 'user',
        content: promptText,
        created_at: new Date().toISOString(),
      };
      setMessages([userTurn]);

      startStream({
        endpoint: '/api/v2/rag/web',
        body: {
          query: promptText,
          country,
          session_id: newId,
        },
        onComplete: (
          fullText: string,
          finalSources: SourceCitation[],
          finalMarketData: MarketDataQuoteItem[]
        ) => {
          const assistantTurn: ChatMessageItem = {
            role: 'assistant',
            content: fullText,
            sources: finalSources,
            market_data: finalMarketData.length > 0 ? finalMarketData : undefined,
            created_at: new Date().toISOString(),
          };
          setMessages((prev) => [...prev, assistantTurn]);
          loadSessions();
        },
      });
    },
    [isStreaming, stopStreaming, navigateToView, startStream, country, loadSessions]
  );

  // --- Start Fresh Chat ---
  const handleNewChat = useCallback(() => {
    if (isStreaming) stopStreaming();
    const newId = `session-${Date.now()}`;
    setActiveSessionId(newId);
    setMessages([]);
    navigateToView('chat', () => setOmnibarFocusTrigger((n) => n + 1));
  }, [isStreaming, stopStreaming, navigateToView]);

  // --- Select Past Session ---
  const handleSelectSession = useCallback(
    async (sessionId: string) => {
      if (isStreaming) stopStreaming();
      setActiveSessionId(sessionId);
      navigateToView('chat');
      try {
        const history = await api.getSessionMessages(sessionId, clientId);
        setMessages(Array.isArray(history) ? history : (history as any)?.messages || []);
      } catch (err) {
        console.error('Failed to load session messages:', err);
        setMessages([]);
      }
    },
    [isStreaming, stopStreaming, navigateToView, clientId]
  );

  // --- Delete Session ---
  const handleDeleteSession = useCallback(
    async (sessionId: string, e: React.MouseEvent) => {
      e.stopPropagation();
      try {
        await api.deleteSession(sessionId, clientId);
        setSessions((prev) => prev.filter((s) => s.session_id !== sessionId));
        if (activeSessionId === sessionId) {
          handleNewChat();
        }
      } catch (err) {
        console.error('Failed to delete session:', err);
      }
    },
    [clientId, activeSessionId, handleNewChat]
  );

  // --- Ticker Selection from Dashboard or Header Marquee ---
  const handleSelectTicker = useCallback(
    (ticker: string) => {
      setInspectedTicker(ticker);
      setTickerSelectionNonce((n) => n + 1);
      navigateToView('stocks');
    },
    [navigateToView]
  );

  const preloadView = useCallback((view: string) => {
    const loader = VIEW_PRELOADERS[view];
    if (loader) {
      void loader();
    }
  }, []);

  const handleSelectView = useCallback(
    (view: string) => {
      navigateToView(view);
    },
    [navigateToView]
  );

  const handleToggleSidebarCollapse = useCallback(() => {
    setIsSidebarCollapsed((prev) => !prev);
  }, []);

  const handleCloseMobileSidebar = useCallback(() => {
    setIsMobileSidebarOpen(false);
  }, []);

  const handleToggleMobileSidebar = useCallback(() => {
    setIsMobileSidebarOpen((prev) => !prev);
  }, []);

  const handleOpenQuickChat = useCallback(() => {
    navigateToView('chat', () => setOmnibarFocusTrigger((n) => n + 1));
  }, [navigateToView]);

  const showGlobalOmnibar = activeView === 'chat' || activeView === 'dashboard';
  const hideOmnibarSuggestions =
    activeView === 'chat' && messages.length === 0 && !isStreaming && !streamingError;

  return (
    <div className="flex h-[100dvh] w-screen overflow-hidden bg-terminal-bg text-slate-100 font-sans fixed inset-0">
      {/* 1. Persistent Responsive Sidebar */}
      <Sidebar
        activeView={activeView}
        onSelectView={handleSelectView}
        onPreloadView={preloadView}
        sessions={sessions}
        activeSessionId={activeSessionId}
        onSelectSession={handleSelectSession}
        onNewChat={handleNewChat}
        onDeleteSession={handleDeleteSession}
        clientId={clientId}
        isCollapsed={isSidebarCollapsed}
        onToggleCollapse={handleToggleSidebarCollapse}
        isMobileOpen={isMobileSidebarOpen}
        onCloseMobile={handleCloseMobileSidebar}
      />

      {/* 2. Main Content Column */}
      <div className="flex-1 flex flex-col h-full min-h-0 overflow-hidden relative min-w-0">
        {/* Top Header with Scroll-Fade Marquee & Single Unified Country Switcher */}
        <Header
          indices={dashboardData?.indices}
          country={country}
          onSelectCountry={stableSelectCountry}
          onSelectTicker={handleSelectTicker}
          onOpenQuickChat={handleOpenQuickChat}
          onToggleMobileSidebar={handleToggleMobileSidebar}
        />

        {/* Dismissible Cold Start Status Notification */}
        <ColdStartNotification
          isColdStarting={isColdStarting}
          elapsedSeconds={coldStartSeconds}
          isBackendConnected={isBackendConnected}
          hasCachedData={dashboardData !== null}
          onDismiss={() => setIsColdStarting(false)}
        />

        {/* Scrollable Workspace Viewport */}
        <main className="flex-1 min-h-0 overflow-y-auto px-3 sm:px-6 lg:px-8 py-4 sm:py-6 relative">
          {activeView === 'dashboard' && (
            <MarketDashboardView
              country={country}
              dashboardData={dashboardData}
              isLoading={isDashboardLoading}
              onRefresh={() => loadDashboard(country, true)}
              onSelectTicker={handleSelectTicker}
              onAskFollowUp={handleSuggestedPrompt}
            />
          )}

          <Suspense fallback={<ViewLoadingFallback />}>
            {activeView === 'chat' && (
              <FinancialChatView
                messages={messages}
                isStreaming={isStreaming}
                streamingText={streamedText}
                streamingStatus={statusMessage}
                streamingSources={streamingSources}
                streamingMarketData={streamingMarketData}
                streamingError={streamingError}
                onSuggestionClick={handleSuggestedPrompt}
                suggestions={dashboardData?.prompt_suggestions}
              />
            )}

            {activeView === 'document' && <DocumentAnalyzerView clientId={clientId} />}

            {activeView === 'research' && (
              <DeepResearchView
                clientId={clientId}
                country={country}
                onSelectCountry={stableSelectCountry}
              />
            )}

            {activeView === 'sentiment' && (
              <RedditSentimentView clientId={clientId} country={country} />
            )}

            {activeView === 'stocks' && (
              <StockInspectorView
                initialTicker={inspectedTicker}
                selectionNonce={tickerSelectionNonce}
                country={country}
                onAskAboutStock={handleSubmitPrompt}
                clientId={clientId}
              />
            )}
          </Suspense>
        </main>

        {/* 3. Scoped Omnibar (Chat & Dashboard only — no double input bars on tool views) */}
        {showGlobalOmnibar && (
          <div className="shrink-0 w-full z-30 pointer-events-auto">
            <Omnibar
              country={country}
              onSubmitPrompt={handleSubmitPrompt}
              onSelectSuggestion={handleSuggestedPrompt}
              isStreaming={isStreaming}
              onStopStreaming={stopStreaming}
              suggestions={dashboardData?.prompt_suggestions}
              hideSuggestions={hideOmnibarSuggestions}
              focusTrigger={omnibarFocusTrigger}
            />
          </div>
        )}
      </div>
    </div>
  );
}

export default App;
