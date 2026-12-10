"""
Application Configuration Module.
Type-safe configuration using Pydantic Settings with zero import-time side-effects.
"""

from functools import lru_cache
from typing import List, Optional
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Global application settings."""

    # Project metadata
    APP_NAME: str = "MarketMind-API"
    VERSION: str = "2.0.0"
    ENVIRONMENT: str = Field(default="development", description="development | production | staging")
    DEBUG: bool = Field(default=False)
    API_V1_PREFIX: str = "/api/v1"

    # CORS Configuration
    CORS_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://localhost:5173",
        "https://*.vercel.app"
    ]

    # API Security
    REQUIRE_API_KEY: bool = Field(default=False)
    API_KEY: Optional[str] = Field(default=None)

    # Google Gemini Configuration
    GEMINI_API_KEY: Optional[str] = Field(default=None, description="Google AI Studio Gemini API Key")
    GEMINI_MODEL: str = Field(default="gemini-3.5-flash-lite", description="Default model for synthesis")
    GEMINI_QUERY_ANALYZER_MODEL: str = Field(
        default="gemini-3.5-flash-lite",
        description="Dedicated fast model for QueryAnalyzer intent classification and sub-query generation"
    )
    GEMINI_THINKING_LEVEL: Optional[str] = Field(
        default="medium",
        description="Thinking level for Gemini 3.x/4.x models (minimal|low|medium|high|xhigh; auto-clamped per model)"
    )
    GEMINI_TIMEOUT_MS: int = Field(
        default=300_000,
        description="HTTP timeout in milliseconds for Gemini API calls (300,000 ms = 5 min for Hydrogen/long reports)"
    )
    GEMINI_EMBEDDING_MODEL: str = Field(default="gemini-embedding-001", description="Default embedding model")
    LLM_TEMPERATURE: float = Field(
        default=0.2,
        description="Legacy default temperature (only applied to older Gemini models; omitted on Gemini 3.5+ and 4.x)"
    )
    EMBEDDING_BATCH_SIZE: int = Field(default=32, description="Batch size for generating embeddings")

    # Database Configuration (Serverless PostgreSQL: Neon / Supabase)
    DATABASE_URL: Optional[str] = Field(
        default=None,
        description="Async PostgreSQL connection string (postgresql+asyncpg://...)"
    )

    # Search & Scraping Parameters
    SEARCH_PROVIDER: str = Field(
        default="duckduckgo",
        description="Search provider to use: 'duckduckgo', 'serper', or 'brave'"
    )
    DEFAULT_COUNTRY: str = "IN"

    # Search Freshness Horizon / Time Limit:
    # -------------------------------------------------------------------------
    # Value | Description | DuckDuckGo | Brave Search | Google Serper
    # ------|-------------|------------|--------------|--------------
    # 'd'   | Past 24h    | timelimit=d| freshness=pd | tbs=qdr:d
    # 'w'   | Past week   | timelimit=w| freshness=pw | tbs=qdr:w (Default)
    # 'm'   | Past month  | timelimit=m| freshness=pm | tbs=qdr:m
    # 'y'   | Past year   | timelimit=y| freshness=py | tbs=qdr:y
    # None  | All-time    | None       | None         | None
    # -------------------------------------------------------------------------
    SEARCH_TIMELIMIT: Optional[str] = Field(
        default="w",
        description="Search freshness horizon: 'd' (day), 'w' (week), 'm' (month), 'y' (year), or None (all-time)"
    )
    MAX_SEARCH_CANDIDATES: int = Field(
        default=20,
        description="Raw search results retrieved prior to pre-filtering"
    )
    MAX_SEARCH_RESULTS: int = Field(default=7, description="Maximum search citations retained in final context")
    MAX_SCRAPED_SOURCES: int = Field(
        default=12,
        description="Maximum number of candidate URLs scraped concurrently by Trafilatura"
    )
    SCRAPER_TIMEOUT_SECONDS: float = Field(
        default=5.0,
        description="Hard per-URL timeout (seconds) for fetching and extracting web articles"
    )
    SCRAPER_MAX_CONCURRENCY: int = Field(
        default=12,
        description="Maximum concurrent URL scrapes allowed by semaphore"
    )
    QUOTE_TIMEOUT_SECONDS: float = Field(
        default=2.5,
        description="Hard timeout (seconds) for live market quote fetch in Web RAG"
    )
    FINANCIAL_SUMMARY_CACHE_TTL_SECONDS: int = Field(
        default=900,
        description="TTL (seconds) for cached structured financial summaries (15 mins)"
    )
    FINANCIAL_SUMMARY_TIMEOUT_SECONDS: float = Field(
        default=8.0,
        description="Hard timeout (seconds) for structured financial summary fetch in Web RAG"
    )
    RAG_CHUNK_SIZE: int = Field(default=400, description="Word chunk size for document passages")
    RAG_CHUNK_OVERLAP: int = Field(default=50, description="Overlap between consecutive passage chunks")

    # RAG Freshness & Decay Scoring Parameters
    RAG_HALF_LIFE_DAYS: float = Field(
        default=7.0,
        description="Characteristic half-life (in days) for rational time-decay scoring"
    )
    RAG_RELEVANCE_FLOOR: float = Field(
        default=0.85,
        description="Bounded relevance floor (0.0 to 1.0) preserving evergreen/undated docs with recency tie-breaking"
    )

    # Short-TTL Response & Retrieval Caches (Redis optional, bounded in-memory fallback)
    REDIS_URL: Optional[str] = Field(default=None, description="Optional Redis connection URL for distributed caching")
    QUOTE_CACHE_TTL_SECONDS: int = Field(default=300, description="TTL (seconds) for cached stock quotes (5 mins)")
    SCRAPER_CACHE_TTL_SECONDS: int = Field(default=3600, description="TTL (seconds) for cached scraped articles (1 hour)")
    SEARCH_CACHE_TTL_SECONDS: int = Field(default=300, description="TTL (seconds) for cached web search candidates (5 mins)")
    
    # Search Engine API Keys & Rate Spacing
    SERPER_API_KEY: Optional[str] = Field(default=None, description="Serper.dev API Key")
    BRAVE_API_KEY: Optional[str] = Field(default=None, description="Brave Search API Key")
    BRAVE_MIN_INTERVAL_SECONDS: float = Field(
        default=1.05,
        description="Minimum spacing (seconds) between Brave Search requests (1.05s protects 1 req/s free tier)"
    )
    TAVILY_API_KEY: Optional[str] = Field(default=None, description="Tavily API Key")

    # Vector Store & LanceDB
    CHROMA_PERSIST_DIRECTORY: str = "./data/chroma"
    LANCEDB_URI: str = Field(default="./data/lancedb", description="Local directory path for LanceDB vector storage")
    SEMANTIC_CACHE_ENABLED: bool = Field(default=True, description="Enable semantic caching for web news RAG")
    SEMANTIC_CACHE_TTL_HOURS: float = Field(default=24.0, description="Semantic cache expiration in hours")
    SEMANTIC_CACHE_SIMILARITY_THRESHOLD: float = Field(default=0.90, description="Minimum cosine similarity for cache hit (0.0 to 1.0)")
    SEMANTIC_CACHE_MIN_DOMAINS: int = Field(
        default=3,
        description="Minimum unique domains required in selected passages before writing to semantic cache"
    )
    CRAG_MIN_UNIQUE_SOURCES: int = Field(
        default=2,
        description="Minimum unique surviving sources before CRAG triggers corrective search"
    )
    CRAG_SCORE_FLOOR: float = Field(
        default=0.25,
        description="Minimum top reranker score before CRAG triggers corrective search"
    )

    # Market Dashboard Configuration
    DASHBOARD_ENABLED: bool = Field(default=True, description="Enable or disable market dashboard services")
    DASHBOARD_CACHE_TTL_HOURS: float = Field(default=1.0, description="Dashboard cache TTL in hours (e.g. 0.25, 1.0, 4.0)")

    # FRED Macroeconomic Data API & Deep Fundamentals Configuration
    FRED_API_KEY: Optional[str] = Field(
        default=None,
        description="Federal Reserve Economic Data (FRED) API Key for symmetric IN/US macro data"
    )
    FRED_TIMEOUT_SECONDS: float = Field(
        default=5.0,
        description="Per-request HTTP timeout (seconds) for FRED API calls"
    )
    FRED_CACHE_TTL_HOURS: float = Field(
        default=6.0,
        description="Persistent DB cache TTL (hours) for country macro snapshots"
    )
    DEEP_FUNDAMENTALS_CACHE_TTL_SECONDS: int = Field(
        default=21600,
        description="TTL (seconds) for cached deep yfinance fundamentals & valuation (6 hours)"
    )

    # Deep Equity Research Configuration
    RESEARCH_SECTION_BY_SECTION: bool = Field(
        default=False,
        description="Generate equity report section-by-section via modular prompts (True) or cohesive single-pass (False)"
    )

    # Rate Limiting Configuration
    RATE_LIMIT_ENABLED: bool = Field(default=True, description="Enable or disable IP rate limiting")
    RATE_LIMIT_PER_MINUTE: int = Field(default=25, description="Maximum allowed requests per minute per IP")

    # Contextual Retrieval (#13)
    ENABLE_CONTEXTUAL_FILING_SUMMARIES: bool = Field(
        default=False,
        description="When True, uses Flash-Lite during DocumentVaultService.index_document() to prepend a 1-2 sentence situated context summary per chunk (falls back to deterministic header on error)"
    )

    # Gemini PDF Server-Side Context Caching (#16)
    PDF_CONTEXT_CACHE_ENABLED: bool = Field(
        default=True,
        description="Enable Gemini server-side explicit context caching for multi-turn PDF Q&A"
    )
    PDF_CONTEXT_CACHE_MIN_BYTES: int = Field(
        default=100_000,
        description="Minimum PDF payload size in bytes before attempting server-side context caching"
    )
    PDF_CONTEXT_CACHE_TTL_SECONDS: int = Field(
        default=1800,
        description="Server-side Gemini CachedContent TTL in seconds (default 30 mins)"
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Returns cached settings instance with zero side-effects on import."""
    return Settings()
