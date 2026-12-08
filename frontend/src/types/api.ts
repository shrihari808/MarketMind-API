export interface SourceCitation {
  id: number;
  url: string;
  title: string;
  snippet?: string | null;
  publisher?: string;
  domain?: string | null;
  published_date?: string | null;
  publication_date?: string | null;
}

export interface MarketIndexQuote {
  ticker: string;
  name: string;
  price: number;
  change: number;
  change_percent: number;
  currency: string;
}

export interface StockQuote {
  ticker: string;
  name: string;
  company_name?: string;
  price: number;
  current_price?: number;
  change: number;
  change_percent: number;
  currency: string;
  market_cap?: number | null;
  pe_ratio?: number | null;
  volume?: number | null;
  day_high?: number | null;
  day_low?: number | null;
  year_high?: number | null;
  year_low?: number | null;
  timestamp?: string;
}

export interface FinancialFundamentals {
  ticker?: string;
  company_name?: string;
  pe_ratio?: number | null;
  pb_ratio?: number | null;
  market_cap?: number | null;
  eps?: number | null;
  roe?: number | null;
  debt_to_equity?: number | null;
  dividend_yield?: number | null;
  revenue?: number | null;
  net_income?: number | null;
  revenue_growth?: number | null;
  free_cash_flow?: number | null;
  ebitda?: number | null;
  currency?: string | null;
  sector?: string | null;
  industry?: string | null;
  description?: string | null;
}

export interface ConsolidatedStockProfile {
  ticker: string;
  quote?: StockQuote | null;
  fundamentals?: FinancialFundamentals | null;
}

export interface PromptSuggestion {
  header: string;
  prompt: string;
}

export interface MarketDashboardResponse {
  country: string;
  last_updated: string;
  indices: MarketIndexQuote[];
  gainers: StockQuote[];
  losers: StockQuote[];
  market_summary: string;
  prompt_suggestions?: PromptSuggestion[];
  is_cached?: boolean;
  stale?: boolean;
}

export interface MarketDataQuoteItem {
  ticker: string;
  company_name?: string;
  currency?: string;
  current_price?: number | null;
  change?: number | null;
  change_percent?: number | null;
  day_low?: number | null;
  day_high?: number | null;
  year_low?: number | null;
  year_high?: number | null;
  market_cap?: number | null;
  pe_ratio?: number | null;
  returns_pct?: Record<string, number>;
}

export interface ChatSessionSummary {
  session_id: string;
  title: string;
  message_count: number;
  created_at: string;
  last_activity: string;
}

export interface ChatMessageItem {
  id?: number;
  role: 'user' | 'assistant';
  content: string;
  created_at?: string;
  sources?: SourceCitation[];
  detected_ticker?: string | null;
  live_quote?: StockQuote | null;
  market_data?: MarketDataQuoteItem[];
}

export interface RedditSentimentReport {
  topic: string;
  sentiment?: 'Bullish' | 'Bearish' | 'Neutral' | 'Mixed' | string;
  overall_sentiment?: string;
  sentiment_score?: number | null;
  bullish_arguments?: string[];
  bearish_arguments?: string[];
  summary?: string;
  threads_analyzed?: number;
  thread_links?: string[];
  top_discussions?: SourceCitation[];
}

export interface DeepResearchReport {
  ticker: string;
  company_name: string;
  country?: string;
  generated_at: string;
  report_markdown: string;
  executive_summary?: string;
  recommendation?: string | null;
  sources?: SourceCitation[];
  pdf_available?: boolean;
  sections?: Record<string, string>;
}

export interface HealthStatusResponse {
  status: string;
  version: string;
  environment: string;
  database: string;
  search_provider: string;
  rate_limiting: {
    enabled: boolean;
    limit_per_minute: number;
  };
}
