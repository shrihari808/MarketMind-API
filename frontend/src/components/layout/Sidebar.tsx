import React, { useEffect } from 'react';
import {
  LayoutDashboard,
  MessageSquare,
  FileText,
  BarChart3,
  TrendingUp,
  Search,
  PlusCircle,
  Trash2,
  ChevronLeft,
  ChevronRight,
  X,
  Copy,
  Check,
} from 'lucide-react';
import { ChatSessionSummary } from '../../types/api';
import logoImg from '../../assets/logo.png';

interface SidebarProps {
  activeView: string;
  onSelectView: (view: string) => void;
  onPreloadView?: (view: string) => void;
  sessions: ChatSessionSummary[];
  activeSessionId?: string;
  onSelectSession: (sessionId: string) => void;
  onNewChat: () => void;
  onDeleteSession: (sessionId: string, e: React.MouseEvent) => void;
  clientId?: string;
  isCollapsed?: boolean;
  onToggleCollapse?: () => void;
  isMobileOpen?: boolean;
  onCloseMobile?: () => void;
}

export const Sidebar: React.FC<SidebarProps> = React.memo(({
  activeView,
  onSelectView,
  onPreloadView,
  sessions,
  activeSessionId,
  onSelectSession,
  onNewChat,
  onDeleteSession,
  clientId,
  isCollapsed = false,
  onToggleCollapse,
  isMobileOpen = false,
  onCloseMobile,
}) => {
  const [copied, setCopied] = React.useState(false);

  // Close mobile drawer on Escape
  useEffect(() => {
    if (!isMobileOpen || !onCloseMobile) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCloseMobile();
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [isMobileOpen, onCloseMobile]);

  const copyClientId = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (clientId) {
      navigator.clipboard.writeText(clientId);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    }
  };

  const navItems = [
    { id: 'dashboard', label: 'Market Dashboard', icon: LayoutDashboard },
    { id: 'chat', label: 'AI Search & Chat', icon: MessageSquare },
    { id: 'document', label: 'Document Analyzer', icon: FileText },
    { id: 'research', label: 'Deep Equity Research', icon: BarChart3 },
    { id: 'sentiment', label: 'Reddit Sentiment', icon: TrendingUp },
    { id: 'stocks', label: 'Stock Inspector', icon: Search },
  ];

  const renderSidebarInner = (collapsed: boolean) => (
    <div className="flex flex-col h-full bg-terminal-sidebar border-r border-white/[0.08] select-none">
      {/* 1. Brand Header — cleanly adapts to 64px rail without logo distortion */}
      <div
        className={`border-b border-white/[0.08] flex items-center ${
          collapsed
            ? 'flex-col justify-center gap-2 py-3 px-2'
            : 'justify-between py-2.5 px-3.5 min-h-[60px]'
        }`}
      >
        <button
          type="button"
          onClick={() => {
            onSelectView('dashboard');
            if (isMobileOpen && onCloseMobile) onCloseMobile();
          }}
          className="flex items-center gap-2.5 min-w-0 focus:outline-none group"
          title="MarketMind Dashboard"
        >
          <img
            src={logoImg}
            alt="MarketMind Logo"
            className={`object-contain shrink-0 drop-shadow transition-all ${
              collapsed ? 'w-9 h-9' : 'w-10 h-10'
            }`}
          />
          {!collapsed && (
            <div className="min-w-0 text-left">
              <span className="font-display font-bold tracking-tight text-white text-base truncate block leading-tight group-hover:text-terminal-accentSoft transition">
                MarketMind
              </span>
              <span className="font-mono text-[10px] text-slate-400 tracking-wider uppercase block">
                Terminal v2
              </span>
            </div>
          )}
        </button>

        {/* Mobile Close Button */}
        {isMobileOpen && onCloseMobile && (
          <button
            type="button"
            onClick={onCloseMobile}
            aria-label="Close navigation menu"
            className="lg:hidden p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-white/[0.08] transition"
          >
            <X className="w-4 h-4" />
          </button>
        )}

        {/* Desktop Collapse Toggle */}
        {!isMobileOpen && onToggleCollapse && (
          <button
            type="button"
            onClick={onToggleCollapse}
            title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            className="hidden lg:flex items-center justify-center w-7 h-7 rounded-lg text-slate-400 hover:text-white hover:bg-white/[0.08] transition shrink-0"
          >
            {collapsed ? (
              <ChevronRight className="w-4 h-4" />
            ) : (
              <ChevronLeft className="w-4 h-4" />
            )}
          </button>
        )}
      </div>

      {/* 2. Primary Action: New AI Conversation */}
      <div className="p-2.5">
        <button
          type="button"
          onClick={() => {
            onNewChat();
            if (isMobileOpen && onCloseMobile) onCloseMobile();
          }}
          title="New AI Conversation"
          aria-label="New AI Conversation"
          className={`w-full flex items-center justify-center gap-2 py-2 rounded-lg bg-terminal-accent hover:bg-terminal-accentHover text-white font-semibold text-xs transition shadow-sm active:scale-[0.98] ${
            collapsed ? 'px-0' : 'px-3'
          }`}
        >
          <PlusCircle className="w-4 h-4 shrink-0" />
          {!collapsed && <span className="truncate trim-cap">New Conversation</span>}
        </button>
      </div>

      {/* 3. Terminal Navigation */}
      <div className="px-2.5 py-1.5">
        {!collapsed && (
          <div className="text-[10px] font-mono uppercase tracking-wider text-slate-400 px-2.5 mb-1.5 font-medium">
            Workspace
          </div>
        )}
        <nav className="space-y-0.5" aria-label="Terminal Views">
          {navItems.map((item) => {
            const Icon = item.icon;
            const isActive = activeView === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  onSelectView(item.id);
                  if (isMobileOpen && onCloseMobile) onCloseMobile();
                }}
                onMouseEnter={() => onPreloadView?.(item.id)}
                onFocus={() => onPreloadView?.(item.id)}
                title={item.label}
                aria-current={isActive ? 'page' : undefined}
                className={`relative w-full flex items-center ${
                  collapsed ? 'justify-center px-0' : 'justify-between px-2.5'
                } py-2 rounded-lg text-xs font-medium transition group ${
                  isActive
                    ? 'bg-terminal-accent/15 text-terminal-accentSoft'
                    : 'text-slate-300 hover:text-white hover:bg-white/[0.05]'
                }`}
              >
                {/* Crisp 3px left accent indicator on active item */}
                {isActive && (
                  <span
                    className="absolute left-0 top-1.5 bottom-1.5 w-[3px] rounded-r-full bg-terminal-accent"
                    aria-hidden="true"
                  />
                )}
                <div className="flex items-center gap-2.5 min-w-0">
                  <Icon
                    className={`w-4 h-4 shrink-0 transition ${
                      isActive
                        ? 'text-terminal-accentLight'
                        : 'text-slate-400 group-hover:text-slate-200'
                    }`}
                  />
                  {!collapsed && <span className="truncate">{item.label}</span>}
                </div>
              </button>
            );
          })}
        </nav>
      </div>

      {/* 4. Chat History */}
      {!collapsed && (
        <div className="flex-1 flex flex-col min-h-0 px-2.5 py-2.5 border-t border-white/[0.08] mt-2">
          <div className="flex items-center justify-between px-2.5 mb-1.5">
            <span className="text-[10px] font-mono uppercase tracking-wider text-slate-400 font-medium">
              Recent Chats
            </span>
            <span className="text-[10px] font-mono tabular-nums text-slate-400">
              {sessions.length}
            </span>
          </div>

          <div className="flex-1 overflow-y-auto space-y-0.5 pr-1">
            {sessions.length === 0 ? (
              <div className="px-3 py-6 text-center text-slate-400 text-xs">
                <MessageSquare className="w-4 h-4 mx-auto mb-1.5 opacity-40" />
                <span className="block text-slate-400">No saved chats yet</span>
              </div>
            ) : (
              sessions.map((sess) => {
                const isSelected = activeView === 'chat' && activeSessionId === sess.session_id;
                return (
                  <div
                    key={sess.session_id}
                    className={`group relative flex items-center rounded-lg transition border ${
                      isSelected
                        ? 'bg-terminal-panel text-terminal-accentSoft border-white/[0.08]'
                        : 'hover:bg-white/[0.04] text-slate-300 hover:text-white border-transparent'
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => {
                        onSelectSession(sess.session_id);
                        if (isMobileOpen && onCloseMobile) onCloseMobile();
                      }}
                      className="flex-1 flex items-center gap-2 px-2.5 py-2 text-left text-xs min-w-0 pr-8 focus:outline-none focus-visible:ring-1 focus-visible:ring-terminal-accent rounded-lg"
                    >
                      <MessageSquare className="w-3.5 h-3.5 shrink-0 opacity-60 text-slate-400" />
                      <span className="truncate">{sess.title || 'Conversation'}</span>
                    </button>

                    <button
                      type="button"
                      onClick={(e) => onDeleteSession(sess.session_id, e)}
                      title="Delete conversation"
                      aria-label={`Delete conversation ${sess.title || ''}`}
                      className="absolute right-1.5 opacity-75 lg:opacity-0 lg:group-hover:opacity-100 lg:group-focus-within:opacity-100 focus:opacity-100 p-1 hover:text-rose-400 text-slate-400 rounded-md hover:bg-white/[0.06] transition"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                );
              })
            )}
          </div>
        </div>
      )}

      {/* 5. Footer: Free Tier Guard, Session ID & Repo Link */}
      <div className="p-2.5 border-t border-white/[0.08] bg-terminal-card/70 text-[11px] text-slate-400 mt-auto">
        {!collapsed ? (
          <div className="space-y-2">
            <div className="flex items-center justify-between text-[11px]">
              <div className="flex items-center gap-1.5 min-w-0">
                <span className="w-2 h-2 rounded-full bg-emerald-400 shrink-0" />
                <span className="text-slate-300 truncate">Free Tier Guard</span>
              </div>
              <span className="font-mono tabular-nums text-[10px] text-emerald-400 shrink-0">
                &lt;512 MB
              </span>
            </div>

            {clientId && (
              <div className="flex items-center justify-between text-[11px] pt-1.5 border-t border-white/[0.06]">
                <span className="text-slate-400 truncate">Session</span>
                <button
                  type="button"
                  onClick={copyClientId}
                  title={`Session ID: ${clientId} (Click to copy)`}
                  className="font-mono text-[10px] text-slate-300 hover:text-white flex items-center gap-1 transition bg-terminal-panel px-1.5 py-0.5 rounded border border-white/[0.08] hover:border-terminal-accent/60"
                >
                  <span>{clientId.slice(0, 8)}</span>
                  {copied ? (
                    <Check className="w-2.5 h-2.5 text-emerald-400" />
                  ) : (
                    <Copy className="w-2.5 h-2.5 text-slate-400" />
                  )}
                </button>
              </div>
            )}

            <div className="flex items-center justify-between text-[11px] text-slate-400 pt-1.5 border-t border-white/[0.06]">
              <span className="truncate">Shrihari &copy; 2026</span>
              <a
                href="https://github.com/shrihari808/MarketMind-API"
                target="_blank"
                rel="noopener noreferrer"
                title="View GitHub Repository"
                aria-label="View GitHub Repository"
                className="text-slate-400 hover:text-white transition p-1 rounded-md hover:bg-white/[0.06] shrink-0"
              >
                <svg className="w-3.5 h-3.5 fill-current" viewBox="0 0 24 24" aria-hidden="true">
                  <path
                    fillRule="evenodd"
                    clipRule="evenodd"
                    d="M12 2C6.477 2 2 6.484 2 12.017c0 4.425 2.865 8.18 6.839 9.504.5.092.682-.217.682-.483 0-.237-.008-.868-.013-1.703-2.782.605-3.369-1.343-3.369-1.343-.454-1.158-1.11-1.466-1.11-1.466-.908-.62.069-.608.069-.608 1.003.07 1.53 1.032 1.53 1.032.892 1.53 2.341 1.088 2.91.832.092-.647.35-1.088.636-1.338-2.22-.253-4.555-1.113-4.555-4.951 0-1.093.39-1.988 1.029-2.688-.103-.253-.446-1.272.098-2.65 0 0 .84-.27 2.75 1.026A9.564 9.564 0 0112 6.844c.85.004 1.705.115 2.504.337 1.909-1.296 2.747-1.027 2.747-1.027.546 1.379.202 2.398.1 2.651.64.7 1.028 1.595 1.028 2.688 0 3.848-2.339 4.695-4.566 4.943.359.309.678.92.678 1.855 0 1.338-.012 2.419-.012 2.747 0 .268.18.58.688.482A10.019 10.019 0 0022 12.017C22 6.484 17.522 2 12 2z"
                  />
                </svg>
              </a>
            </div>
          </div>
        ) : (
          <div className="flex flex-col items-center gap-2">
            <span
              className="w-2 h-2 rounded-full bg-emerald-400"
              title="Free Tier Guard (<512 MB RAM)"
            />
            <a
              href="https://github.com/shrihari808/MarketMind-API"
              target="_blank"
              rel="noopener noreferrer"
              title="View GitHub Repository"
              aria-label="View GitHub Repository"
              className="text-slate-400 hover:text-white transition p-1.5 rounded-lg hover:bg-white/[0.06]"
            >
              <svg className="w-4 h-4 fill-current" viewBox="0 0 24 24" aria-hidden="true">
                <path
                  fillRule="evenodd"
                  clipRule="evenodd"
                  d="M12 2C6.477 2 2 6.484 2 12.017c0 4.425 2.865 8.18 6.839 9.504.5.092.682-.217.682-.483 0-.237-.008-.868-.013-1.703-2.782.605-3.369-1.343-3.369-1.343-.454-1.158-1.11-1.466-1.11-1.466-.908-.62.069-.608.069-.608 1.003.07 1.53 1.032 1.53 1.032.892 1.53 2.341 1.088 2.91.832.092-.647.35-1.088.636-1.338-2.22-.253-4.555-1.113-4.555-4.951 0-1.093.39-1.988 1.029-2.688-.103-.253-.446-1.272.098-2.65 0 0 .84-.27 2.75 1.026A9.564 9.564 0 0112 6.844c.85.004 1.705.115 2.504.337 1.909-1.296 2.747-1.027 2.747-1.027.546 1.379.202 2.398.1 2.651.64.7 1.028 1.595 1.028 2.688 0 3.848-2.339 4.695-4.566 4.943.359.309.678.92.678 1.855 0 1.338-.012 2.419-.012 2.747 0 .268.18.58.688.482A10.019 10.019 0 0022 12.017C22 6.484 17.522 2 12 2z"
                />
              </svg>
            </a>
          </div>
        )}
      </div>
    </div>
  );

  return (
    <>
      {/* Desktop Persistent Sidebar */}
      <aside
        className={`hidden lg:flex flex-col h-screen select-none shrink-0 sticky top-0 transition-[width] duration-200 z-30 ${
          isCollapsed ? 'w-16' : 'w-64'
        }`}
      >
        {renderSidebarInner(isCollapsed)}
      </aside>

      {/* Mobile Navigation Drawer (100svh, Escape + Backdrop dismiss, @starting-style animation) */}
      {isMobileOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Navigation menu"
          className="fixed inset-0 z-50 lg:hidden flex overscroll-none"
        >
          <div
            className="backdrop-enter fixed inset-0 bg-black/65 backdrop-blur-sm"
            onClick={onCloseMobile}
            aria-hidden="true"
          />
          <div className="drawer-enter relative w-72 max-w-[82vw] h-[100svh] shadow-2xl z-10 overscroll-contain">
            {renderSidebarInner(false)}
          </div>
        </div>
      )}
    </>
  );
});
