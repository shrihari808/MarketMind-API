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

export interface MacroIndicator {
  key: string;
  series_id: string;
  label: string;
  value: number;
  previous_value?: number | null;
  delta?: number | null;
  unit: string;
  observation_date: string;
  frequency: string;
  description?: string | null;
}

export interface MacroPulseResponse {
  enabled: boolean;
  country: string;
  source: string;
  indicators: MacroIndicator[];
  updated_at?: string | null;
}

export interface FinancialPeriodRow {
  period: string;
  revenue?: number | null;
  operating_income?: number | null;
  net_income?: number | null;
  gross_profit?: number | null;
  ebitda?: number | null;
  ebit?: number | null;
  interest_expense?: number | null;
  tax_provision?: number | null;
}

export interface BalanceSheetRow {
  period: string;
  total_assets?: number | null;
  total_liabilities?: number | null;
  stockholders_equity?: number | null;
  cash_and_equivalents?: number | null;
  total_debt?: number | null;
  net_debt?: number | null;
  current_assets?: number | null;
  current_liabilities?: number | null;
  invested_capital?: number | null;
  ordinary_shares?: number | null;
}

export interface CashFlowRow {
  period: string;
  operating_cash_flow?: number | null;
  capital_expenditure?: number | null;
  free_cash_flow?: number | null;
  dividends_paid?: number | null;
  share_repurchases?: number | null;
  stock_based_compensation?: number | null;
  depreciation_amortization?: number | null;
}

export interface AnalystConsensus {
  strong_buy: number;
  buy: number;
  hold: number;
  sell: number;
  strong_sell: number;
  total_analysts: number;
  target_low?: number | null;
  target_mean?: number | null;
  target_median?: number | null;
  target_high?: number | null;
  current_price?: number | null;
  implied_upside_pct?: number | null;
  recommendation_key?: string | null;
}

export interface OwnershipBreakdown {
  insiders_percent?: number | null;
  institutions_percent?: number | null;
  institutions_float_percent?: number | null;
  institutions_count?: number | null;
}

export interface EarningsSchedule {
  next_earnings_date?: string | null;
  ex_dividend_date?: string | null;
  eps_estimate_low?: number | null;
  eps_estimate_avg?: number | null;
  eps_estimate_high?: number | null;
  revenue_estimate_low?: number | null;
  revenue_estimate_avg?: number | null;
  revenue_estimate_high?: number | null;
}

export interface PiotroskiCriterion {
  name: string;
  category: 'Profitability' | 'Leverage' | 'Efficiency' | string;
  passed?: boolean | null;
  detail: string;
}

export interface ComputedValuationMetrics {
  roic?: number | null;
  ev_to_ebitda?: number | null;
  fcf_yield?: number | null;
  net_debt_to_ebitda?: number | null;
  interest_coverage?: number | null;
  current_ratio?: number | null;
  revenue_cagr_3y?: number | null;
  fcf_cagr_3y?: number | null;
  piotroski_score?: number | null;
  piotroski_max_score: number;
  piotroski_criteria: PiotroskiCriterion[];
  dcf_applicable: boolean;
  dcf_intrinsic_value?: number | null;
  dcf_upside_pct?: number | null;
  dcf_assumptions: Record<string, string | number | null | undefined>;
  sector_note?: string | null;
}

export interface StockDeepFundamentals {
  ticker: string;
  company_name: string;
  currency: string;
  current_price?: number | null;
  sector?: string | null;
  industry?: string | null;
  annual_income: FinancialPeriodRow[];
  annual_balance_sheet: BalanceSheetRow[];
  annual_cash_flow: CashFlowRow[];
  analyst_consensus?: AnalystConsensus | null;
  ownership?: OwnershipBreakdown | null;
  earnings_schedule?: EarningsSchedule | null;
  valuation?: ComputedValuationMetrics | null;
  updated_at?: string;
}

export interface MarketDashboardResponse {
  country: string;
  last_updated: string;
  indices: MarketIndexQuote[];
  gainers: StockQuote[];
  losers: StockQuote[];
  macro_indicators?: MacroIndicator[];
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
