import { MarketDataQuoteItem, SourceCitation } from './api';

export type SSEEventType = 'status' | 'sources' | 'market_data' | 'token' | 'complete' | 'error';

export interface SSEStatusPayload {
  step: string;
  message: string;
}

export interface SSESourcesPayload {
  sources: SourceCitation[];
}

export interface SSEMarketDataPayload {
  quotes: MarketDataQuoteItem[];
}

export interface SSETokenPayload {
  token?: string;
  text?: string;
}

export interface SSECompletePayload {
  total_tokens?: number;
  tokens_used?: number;
  latency?: number;
  duration_seconds?: number;
  session_id?: string;
  cache_id?: string | null;
  cached?: boolean;
  filename?: string;
}

export interface SSEErrorPayload {
  code?: string;
  message?: string;
  error?: string;
  detail?: string;
}
