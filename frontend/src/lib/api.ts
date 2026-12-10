import {
  MarketDashboardResponse,
  MacroIndicator,
  MacroPulseResponse,
  PromptSuggestion,
  MarketIndexQuote,
  ConsolidatedStockProfile,
  StockDeepFundamentals,
  StockQuote,
  FinancialFundamentals,
  ChatSessionSummary,
  ChatMessageItem,
  RedditSentimentReport,
  DeepResearchReport,
  HealthStatusResponse,
} from '../types/api';

const RAW_API_BASE = import.meta.env.VITE_API_BASE_URL || '';
export const API_BASE = RAW_API_BASE.replace(/\/+$/, '');

export function buildApiUrl(endpoint: string): string {
  const cleanEndpoint = endpoint.replace(/^\/+/, '/');
  return `${API_BASE}${cleanEndpoint}`;
}

export class ApiError extends Error {
  status: number;
  data: any;

  constructor(message: string, status: number, data?: any) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.data = data;
  }
}

async function request<T>(endpoint: string, options: RequestInit = {}, clientId?: string): Promise<T> {
  const headers: Record<string, string> = {
    Accept: 'application/json',
    ...((options.headers as Record<string, string>) || {}),
  };

  if (clientId) {
    headers['X-Client-ID'] = clientId;
  }

  const url = buildApiUrl(endpoint);
  const response = await fetch(url, { ...options, headers });

  if (response.status === 429) {
    const retryAfter = response.headers.get('Retry-After') || '60';
    throw new ApiError(`Rate limit reached (25 req/min). Please wait ${retryAfter}s.`, 429);
  }

  if (!response.ok) {
    let errorDetail = response.statusText;
    try {
      const errJson = await response.json();
      errorDetail = errJson.detail || errJson.error || JSON.stringify(errJson);
    } catch {
      // ignore
    }
    throw new ApiError(errorDetail || `Request failed with status ${response.status}`, response.status);
  }

  return response.json() as Promise<T>;
}

function toFiniteNumber(val: unknown): number | null {
  if (typeof val === 'number' && Number.isFinite(val)) return val;
  if (typeof val === 'string' && val.trim() !== '') {
    const n = Number(val);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

function normalizeQuote(rawQuote: any, fallbackTicker: string, fallbackName?: string): StockQuote | null {
  if (!rawQuote || typeof rawQuote !== 'object') return null;

  const ticker = rawQuote.ticker || rawQuote.symbol || fallbackTicker;
  const resolvedName =
    rawQuote.company_name ||
    rawQuote.name ||
    fallbackName ||
    ticker;
  const resolvedPrice =
    toFiniteNumber(rawQuote.current_price) ??
    toFiniteNumber(rawQuote.price) ??
    0;

  return {
    ticker,
    name: resolvedName,
    company_name: resolvedName,
    price: resolvedPrice,
    current_price: resolvedPrice,
    change: toFiniteNumber(rawQuote.change) ?? 0,
    change_percent: toFiniteNumber(rawQuote.change_percent) ?? 0,
    currency: rawQuote.currency || (ticker.endsWith('.NS') || ticker.endsWith('.BO') ? 'INR' : 'USD'),
    market_cap: toFiniteNumber(rawQuote.market_cap),
    pe_ratio: toFiniteNumber(rawQuote.pe_ratio),
    volume: toFiniteNumber(rawQuote.volume),
    day_high: toFiniteNumber(rawQuote.day_high),
    day_low: toFiniteNumber(rawQuote.day_low),
    year_high: toFiniteNumber(rawQuote.year_high),
    year_low: toFiniteNumber(rawQuote.year_low),
    timestamp: rawQuote.timestamp,
  };
}

export const api = {
  // --- Market Dashboard ---
  getDashboard: async (
    country: string = 'IN',
    forceRefresh: boolean = false,
    clientId?: string,
    signal?: AbortSignal
  ): Promise<MarketDashboardResponse> => {
    const refreshParam = forceRefresh ? '&force_refresh=true' : '';
    const raw = await request<any>(
      `/api/v2/dashboard?country=${encodeURIComponent(country)}${refreshParam}`,
      { signal },
      clientId
    );
    const snapshot = raw?.data || raw || {};
    const isIndia = (snapshot?.country || country).toUpperCase() === 'IN';
    const currency = isIndia ? 'INR' : 'USD';

    const indices: MarketIndexQuote[] = (snapshot?.indices || []).map((idx: any) => ({
      ticker: idx.symbol || idx.ticker || '',
      name: idx.name || idx.symbol || '',
      price: toFiniteNumber(idx.price) ?? 0,
      change: toFiniteNumber(idx.change) ?? 0,
      change_percent: toFiniteNumber(idx.change_percent) ?? 0,
      currency: idx.currency || currency,
    }));

    const mapMovers = (list: any[]): StockQuote[] =>
      (list || []).map((item: any) => ({
        ticker: item.ticker || item.symbol || '',
        name: item.name || item.company_name || item.ticker || '',
        price: toFiniteNumber(item.price ?? item.current_price) ?? 0,
        change: toFiniteNumber(item.change) ?? 0,
        change_percent: toFiniteNumber(item.change_percent) ?? 0,
        currency: item.currency || currency,
        volume: toFiniteNumber(item.volume),
      }));

    const prompt_suggestions: PromptSuggestion[] = (snapshot?.prompt_suggestions || [])
      .map((p: any) => ({
        header: (p.header || p.label || p.title || '').trim(),
        prompt: (p.prompt || p.query || p.desc || '').trim(),
      }))
      .filter((p: PromptSuggestion) => p.header.length > 0 && p.prompt.length > 0);

    const macro_indicators: MacroIndicator[] = (snapshot?.macro_indicators || [])
      .filter((m: any) => m && typeof m.value === 'number' && Number.isFinite(m.value))
      .map((m: any) => ({
        key: String(m.key || ''),
        series_id: String(m.series_id || ''),
        label: String(m.label || ''),
        value: Number(m.value),
        previous_value: toFiniteNumber(m.previous_value),
        delta: toFiniteNumber(m.delta),
        unit: String(m.unit || '%'),
        observation_date: String(m.observation_date || ''),
        frequency: String(m.frequency || ''),
        description: m.description ? String(m.description) : null,
      }));

    return {
      country: snapshot?.country || country,
      last_updated: snapshot?.updated_at || snapshot?.last_updated || new Date().toISOString(),
      indices,
      gainers: mapMovers(snapshot?.top_gainers || snapshot?.gainers || []),
      losers: mapMovers(snapshot?.top_losers || snapshot?.losers || []),
      macro_indicators,
      market_summary: snapshot?.market_sentiment || snapshot?.market_summary || '',
      prompt_suggestions,
      is_cached: Boolean(raw?.is_cached ?? false),
      stale: Boolean(raw?.stale),
    };
  },

  getMacroPulse: (
    country: string = 'IN',
    forceRefresh: boolean = false,
    clientId?: string,
    signal?: AbortSignal
  ): Promise<MacroPulseResponse> => {
    const refreshParam = forceRefresh ? '&force_refresh=true' : '';
    return request<MacroPulseResponse>(
      `/api/v2/dashboard/macro?country=${encodeURIComponent(country)}${refreshParam}`,
      { signal },
      clientId
    );
  },

  // --- Stocks & Fundamentals (Normalized against backend StockQuote / StockFundamentals schemas) ---
  getStockProfile: async (ticker: string, clientId?: string): Promise<ConsolidatedStockProfile> => {
    const raw = await request<any>(`/api/v2/stocks/${encodeURIComponent(ticker)}`, {}, clientId);
    const resolvedTicker = raw?.ticker || ticker.toUpperCase();
    const rawFunds = raw?.fundamentals || null;
    const quote = normalizeQuote(raw?.quote, resolvedTicker, rawFunds?.company_name);

    const fundamentals: FinancialFundamentals | null = rawFunds
      ? {
          ticker: rawFunds.ticker || resolvedTicker,
          company_name: rawFunds.company_name || quote?.name,
          pe_ratio: toFiniteNumber(rawFunds.pe_ratio) ?? quote?.pe_ratio ?? null,
          pb_ratio: toFiniteNumber(rawFunds.pb_ratio),
          market_cap: toFiniteNumber(rawFunds.market_cap) ?? quote?.market_cap ?? null,
          eps: toFiniteNumber(rawFunds.eps),
          roe: toFiniteNumber(rawFunds.roe),
          debt_to_equity: toFiniteNumber(rawFunds.debt_to_equity),
          dividend_yield: toFiniteNumber(rawFunds.dividend_yield),
          revenue: toFiniteNumber(rawFunds.revenue),
          net_income: toFiniteNumber(rawFunds.net_income),
          revenue_growth: toFiniteNumber(rawFunds.revenue_growth),
          free_cash_flow: toFiniteNumber(rawFunds.free_cash_flow),
          ebitda: toFiniteNumber(rawFunds.ebitda),
          currency: rawFunds.currency || quote?.currency || null,
          sector: rawFunds.sector || null,
          industry: rawFunds.industry || null,
          description: rawFunds.description || null,
        }
      : null;

    return {
      ticker: resolvedTicker,
      quote,
      fundamentals,
    };
  },

  getStockQuote: async (ticker: string, clientId?: string): Promise<StockQuote> => {
    const raw = await request<any>(`/api/v2/stocks/${encodeURIComponent(ticker)}/quote`, {}, clientId);
    return normalizeQuote(raw, ticker.toUpperCase()) as StockQuote;
  },

  getStockFundamentals: (ticker: string, clientId?: string) =>
    request<FinancialFundamentals>(`/api/v2/stocks/${encodeURIComponent(ticker)}/fundamentals`, {}, clientId),

  getStockDeepFundamentals: (
    ticker: string,
    clientId?: string,
    signal?: AbortSignal
  ): Promise<StockDeepFundamentals> =>
    request<StockDeepFundamentals>(
      `/api/v2/stocks/${encodeURIComponent(ticker)}/deep`,
      { signal },
      clientId
    ),

  // --- Chat History (Anonymous Client UUID) ---
  getSessions: (clientId: string) =>
    request<ChatSessionSummary[]>('/api/v2/chat/sessions', {}, clientId),

  getSessionMessages: async (sessionId: string, clientId: string): Promise<ChatMessageItem[]> => {
    const res = await request<any>(`/api/v2/chat/sessions/${encodeURIComponent(sessionId)}`, {}, clientId);
    if (Array.isArray(res)) return res;
    if (res && Array.isArray(res.messages)) return res.messages;
    return [];
  },

  deleteSession: (sessionId: string, clientId: string) =>
    request<{ success: boolean; message: string }>(
      `/api/v2/chat/sessions/${encodeURIComponent(sessionId)}`,
      { method: 'DELETE' },
      clientId
    ),

  // --- Reddit Sentiment ---
  getRedditSentiment: (topic: string, clientId?: string) =>
    request<RedditSentimentReport>(
      '/api/v2/rag/reddit',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ topic }),
      },
      clientId
    ),

  // --- Deep Equity Research (Normalized against backend DeepResearchResult schema) ---
  generateResearchReport: async (
    ticker: string,
    country: string = 'IN',
    sectionBySection: boolean = false,
    clientId?: string
  ): Promise<DeepResearchReport> => {
    const raw = await request<any>(
      '/api/v2/research',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ company_name: ticker, ticker, country, section_by_section: sectionBySection }),
      },
      clientId
    );

    return {
      ticker: raw?.ticker || ticker.toUpperCase(),
      company_name: raw?.company_name || raw?.ticker || ticker.toUpperCase(),
      country: raw?.country || country,
      generated_at: raw?.generated_at || raw?.created_at || new Date().toISOString(),
      report_markdown: raw?.report_markdown || raw?.markdown_report || raw?.executive_summary || '',
      executive_summary: raw?.executive_summary || '',
      recommendation: raw?.recommendation || null,
      sources: Array.isArray(raw?.sources) ? raw.sources : [],
      pdf_available: Boolean(raw?.pdf_available ?? true),
      sections: raw?.sections,
    };
  },

  downloadResearchPdf: async (
    ticker: string,
    country: string = 'IN',
    sectionBySection: boolean = false,
    clientId?: string
  ) => {
    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      Accept: 'application/pdf',
    };
    if (clientId) headers['X-Client-ID'] = clientId;

    const response = await fetch(buildApiUrl('/api/v2/research/pdf'), {
      method: 'POST',
      headers,
      body: JSON.stringify({ company_name: ticker, ticker, country, section_by_section: sectionBySection }),
    });

    if (!response.ok) {
      let detail = response.statusText;
      try {
        const err = await response.json();
        detail = err.detail || err.error || detail;
      } catch {
        // ignore
      }
      throw new Error(`Failed to generate PDF: ${detail}`);
    }

    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${ticker.replace(/[^a-zA-Z0-9]/g, '_')}_Research_Report.pdf`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    window.URL.revokeObjectURL(url);
  },

  // --- System Health & Rate Limiter Control ---
  getHealth: () => request<HealthStatusResponse>('/api/v2/health'),

  getRateLimitStatus: () =>
    request<{
      enabled: boolean;
      limit_per_minute: number;
      tracked_ips_count: number;
      client_ip?: string;
      remaining_requests?: number;
    }>('/api/v2/health/rate-limit'),
};
