"""
Pydantic Schemas for Retrieval-Augmented Generation (RAG) Pipelines.
"""

from typing import List, Optional, Literal, Dict, Any
from pydantic import BaseModel, Field, model_validator


class RAGQueryRequest(BaseModel):
    """Incoming user query request for RAG."""
    query: str = Field(..., min_length=2, max_length=1000, description="The user's search or financial question")
    session_id: Optional[str] = Field(default=None, description="Client session ID for conversation memory")
    client_id: Optional[str] = Field(default=None, description="Anonymous client browser UUID for user-isolated history")
    country: str = Field(default="IN", description="ISO 2-letter country code (e.g. IN, US)")


class SourceCitation(BaseModel):
    """Metadata for a cited external source."""
    id: int = Field(..., description="Citation index (1, 2, ...)")
    title: str = Field(..., description="Title of the article or webpage")
    url: str = Field(..., description="Full source URL")
    snippet: Optional[str] = Field(default=None, description="Extracted snippet or summary")
    publication_date: Optional[str] = Field(default=None, description="Publication date if available")
    domain: Optional[str] = Field(default=None, description="Base domain name (e.g. moneycontrol.com)")


class ScrapedDocument(BaseModel):
    """Result of scraping an article or web page."""
    url: str
    title: str = ""
    content: str = ""
    published_date: Optional[str] = None
    success: bool = True
    error: Optional[str] = None


class PassageChunk(BaseModel):
    """Segmented passage extracted from a scraped document with citation linkage."""
    text: str
    source: SourceCitation
    score: float = 0.0
    chunk_index: int = 0


class RAGStageTimings(BaseModel):
    """Per-stage latency (ms) and retrieval funnel counts for Web RAG diagnostics."""
    query_analysis_ms: float = 0.0
    cache_lookup_ms: float = 0.0
    search_ms: float = 0.0
    pre_filter_ms: float = 0.0
    scrape_ms: float = 0.0
    chunk_extract_ms: float = 0.0
    rerank_ms: float = 0.0
    quote_ms: float = 0.0
    retrieval_total_ms: float = 0.0
    llm_ttft_ms: Optional[float] = None
    llm_total_ms: Optional[float] = None
    total_ms: float = 0.0
    cache_hit: bool = False
    search_cache_hit: bool = False
    retrieval_only: bool = False
    candidates_found: int = 0
    urls_scraped: int = 0
    scrape_success_count: int = 0
    passages_extracted: int = 0
    passages_selected: int = 0
    crag_triggered: bool = False
    crag_ms: float = 0.0
    vault_passages_count: int = 0
    llm_error: Optional[str] = None
    out_of_range_citations: List[int] = Field(
        default_factory=list,
        description="Inline [N] citation indices in the answer not present in emitted sources"
    )
    market_data_grounded: bool = Field(
        default=False,
        description="True when [Market Data] context was injected and referenced in the generated answer"
    )
    abstention_detected: bool = Field(
        default=False,
        description="True when deterministic check detects a lack-of-data / insufficient-information abstention"
    )


class RAGResult(BaseModel):
    """Final non-streaming RAG output object."""
    query: str
    answer: str
    sources: List[SourceCitation] = []
    tokens_used: int = 0
    duration_seconds: float = 0.0
    stage_timings: Optional[RAGStageTimings] = None
    selected_passages: Optional[List[PassageChunk]] = None
    market_context: Optional[str] = None


class SSEMessage(BaseModel):
    """Standardized Server-Sent Events (SSE) packet format."""
    event: Literal["status", "sources", "market_data", "token", "error", "complete"]
    data: Dict[str, Any]

    def to_sse(self) -> str:
        """Formats the object into the official SSE line protocol."""
        import json
        return f"event: {self.event}\ndata: {json.dumps(self.data)}\n\n"


QueryIntent = Literal[
    "breaking_news",
    "financial_trend",
    "fundamentals",
    "comparison",
    "macro",
    "general_finance",
]
SearchTimelimit = Literal["d", "w", "m", "y", "all"]


class QueryAnalysisResult(BaseModel):
    """Output of the financial query analyzer."""
    is_financial: bool = Field(default=True, description="Whether query relates to finance, stocks, economy, or business")
    financial_reason: Optional[str] = Field(default=None, description="Explanation for classification")
    detected_ticker: Optional[str] = Field(default=None, description="Resolved ticker symbol if found (e.g. RELIANCE.NS, AAPL)")
    detected_tickers: List[str] = Field(
        default_factory=list,
        description="Up to 3 resolved ticker symbols for single, demerged, or comparative queries",
    )
    company_name: Optional[str] = Field(default=None, description="Extracted company name if present")
    requires_market_data: bool = Field(default=False, description="True if real-time price or fundamentals are needed")
    query_intent: QueryIntent = Field(
        default="general_finance",
        description="Classified financial query intent for retrieval horizon and reranking"
    )
    search_timelimit: SearchTimelimit = Field(
        default="m",
        description="Recommended search freshness horizon: 'd' | 'w' | 'm' | 'y' | 'all'"
    )
    sub_queries: List[str] = Field(default_factory=list, description="Targeted sub-queries for multi-angle retrieval")
    target_date: Optional[str] = Field(default=None, description="Extracted date or time constraint if specified")
    reformulated_query: Optional[str] = Field(default=None, description="Context-enriched query if it was a follow-up")

    @model_validator(mode="after")
    def _sync_detected_tickers(self) -> "QueryAnalysisResult":
        cleaned: List[str] = []
        seen = set()
        for t in self.detected_tickers:
            val = (t or "").strip()
            if val and val not in seen:
                seen.add(val)
                cleaned.append(val)
            if len(cleaned) >= 3:
                break

        if self.detected_ticker is not None:
            primary = self.detected_ticker.strip()
            self.detected_ticker = primary or None

        if not cleaned and self.detected_ticker:
            cleaned = [self.detected_ticker]
        elif cleaned and not self.detected_ticker:
            self.detected_ticker = cleaned[0]

        self.detected_tickers = cleaned
        return self


class CommunitySentimentResult(BaseModel):
    """Synthesized sentiment report from retail community discussions."""
    topic: str
    overall_sentiment: str = Field(default="Neutral", description="Bullish | Bearish | Neutral | Mixed")
    sentiment_score: float = Field(default=0.0, description="Normalized score from -1.0 (very bearish) to +1.0 (very bullish)")
    summary: str = Field(default="", description="Executive narrative summary of community consensus")
    bullish_arguments: List[str] = Field(default_factory=list, description="Top positive points raised by community")
    bearish_arguments: List[str] = Field(default_factory=list, description="Top negative or risk points raised by community")
    top_discussions: List[SourceCitation] = Field(default_factory=list, description="Cited Reddit discussions or threads")


class DeepResearchResult(BaseModel):
    """Comprehensive institutional-grade equity research report."""
    ticker: str
    company_name: str
    executive_summary: str = ""
    markdown_report: str = ""
    recommendation: Optional[str] = Field(default=None, description="Analyst consensus or stance")
    sources: List[SourceCitation] = Field(default_factory=list)
    created_at: str = Field(default="")
    pdf_available: bool = False


class VaultDocumentItem(BaseModel):
    """Metadata of an indexed historical filing or document in the vault."""
    doc_id: str = Field(..., description="Unique document identifier")
    ticker: str = Field(..., description="Associated company ticker symbol")
    title: str = Field(..., description="Document title or description")
    doc_type: str = Field(default="general", description="10-K | 10-Q | annual_report | transcript | presentation | general")
    fiscal_year: Optional[int] = Field(default=None, description="Fiscal year (e.g. 2024)")
    quarter: Optional[str] = Field(default=None, description="Quarter if applicable (e.g. Q1, Q2, Q3, Q4)")
    file_name: str = Field(default="", description="Original file name")
    total_chunks: int = Field(default=0, description="Number of indexed passage vectors")
    created_at: str = Field(default="", description="ISO timestamp of indexing")


class VaultQueryRequest(BaseModel):
    """Query request for historical filings vault."""
    query: str = Field(..., min_length=2, max_length=1000, description="Financial research or filing question")
    ticker: Optional[str] = Field(default=None, description="Filter by company ticker (e.g. TATAMOTORS.NS, NVDA)")
    doc_type: Optional[str] = Field(default=None, description="Filter by document type (e.g. 10-K, 10-Q, annual_report, transcript)")
    fiscal_year: Optional[int] = Field(default=None, description="Filter by fiscal year (e.g. 2024)")
    top_k: int = Field(default=6, description="Number of passage chunks to retrieve")
    session_id: Optional[str] = Field(default=None)
    client_id: Optional[str] = Field(default=None)


class VaultPassageResult(BaseModel):
    """Passage chunk retrieved from the filings vault."""
    doc_id: str
    ticker: str
    title: str
    doc_type: str
    fiscal_year: Optional[int] = None
    quarter: Optional[str] = None
    page_number: Optional[int] = None
    text: str
    score: float = 0.0


class VaultRAGResult(BaseModel):
    """Non-streaming response from the historical document vault."""
    query: str
    answer: str
    passages: List[VaultPassageResult] = []
    tokens_used: int = 0
    duration_seconds: float = 0.0
