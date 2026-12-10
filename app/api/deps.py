"""
FastAPI Dependency Injection Layer.
Provides injectable dependencies for database sessions, anonymous client identity,
external service adapters, and domain RAG orchestrators.
"""

import threading
import weakref
from typing import Any, AsyncGenerator, Callable, Dict, Optional, TypeVar
from fastapi import Request, Query, Header, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db_session
from app.core.security import verify_api_key
from app.domain.interfaces.llm import LLMClient
from app.domain.interfaces.macro import MacroDataClient
from app.domain.interfaces.market import MarketDataClient
from app.domain.interfaces.search import SearchEngine
from app.domain.interfaces.scraper import WebScraper

from app.infrastructure.llm.gemini import GeminiLLMClient
from app.infrastructure.macro.fred_client import FREDMacroClient
from app.infrastructure.market.yfinance_client import YFinanceMarketClient
from app.infrastructure.search.factory import SearchEngineFactory
from app.infrastructure.scrapers.web_scraper import TrafilaturaWebScraper
from app.infrastructure.vector_store.lance_store import LanceVectorStore

from app.services.web_rag import WebRAGService
from app.services.document_rag import DocumentRAGService
from app.services.reddit_rag import RedditRAGService
from app.services.dashboard import MarketDashboardService
from app.services.deep_research import DeepResearchService
from app.services.filings_vault import DocumentVaultService

T = TypeVar("T")

_SINGLETON_ATTRS = (
    "llm_client",
    "query_analyzer_llm_client",
    "market_client",
    "macro_client",
    "search_engine",
    "scraper",
    "vector_store",
)

_singleton_lock = threading.RLock()
_fallback_singletons: Dict[str, Any] = {}
_fallback_attached_states: "weakref.WeakSet[Any]" = weakref.WeakSet()


# --- Anonymous Client Identity Dependency ---

def get_client_id(
    request: Request,
    x_client_id: Optional[str] = Header(default=None, alias="X-Client-ID"),
    client_id: Optional[str] = Query(default=None, alias="client_id")
) -> str:
    """
    Extracts the anonymous browser client UUID.
    Checks:
    1. 'X-Client-ID' HTTP header
    2. 'client_id' query parameter
    3. Fallback to 'anonymous_client'
    """
    if x_client_id and x_client_id.strip():
        return x_client_id.strip()
    if client_id and client_id.strip():
        return client_id.strip()
    return "anonymous_client"


# --- Database Dependency ---

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Yields an active asynchronous SQLAlchemy session."""
    async for session in get_db_session():
        yield session


# --- Infrastructure Adapters (Lifespan Singletons with Thread-Safe Lazy Fallback) ---

def _get_app_state(request: Optional[Request]) -> Optional[Any]:
    """Safely extracts app.state from a FastAPI/Starlette Request or its ASGI scope."""
    if request is None:
        return None
    app_obj = None
    try:
        app_obj = request.app
    except Exception:
        if hasattr(request, "scope") and isinstance(request.scope, dict):
            app_obj = request.scope.get("app")
    if app_obj is None:
        return None
    return getattr(app_obj, "state", None)


def _get_singleton(
    request: Optional[Request],
    attr_name: str,
    factory: Callable[[], T],
) -> T:
    """
    Resolves a shared infrastructure adapter from `request.app.state` when lifespan
    is active, falling back cleanly to a thread-safe (`RLock`) lazy singleton cache.
    """
    state = _get_app_state(request)
    if state is not None:
        existing = getattr(state, attr_name, None)
        if existing is not None:
            return existing

    with _singleton_lock:
        if state is not None:
            existing = getattr(state, attr_name, None)
            if existing is not None:
                return existing

        if attr_name in _fallback_singletons:
            instance = _fallback_singletons[attr_name]
        else:
            instance = factory()
            _fallback_singletons[attr_name] = instance

        if state is not None:
            setattr(state, attr_name, instance)
            try:
                _fallback_attached_states.add(state)
            except TypeError:
                pass

        return instance


def reset_dependency_singletons(app_instance: Optional[Any] = None) -> None:
    """
    Clears lazy fallback singletons and (optionally) singleton references on `app_instance.state`.
    Intended for lifespan shutdown and deterministic unit test isolation.
    """
    with _singleton_lock:
        _fallback_singletons.clear()
        for state in list(_fallback_attached_states):
            for attr_name in _SINGLETON_ATTRS:
                if getattr(state, attr_name, None) is not None:
                    setattr(state, attr_name, None)
        _fallback_attached_states.clear()

        if app_instance is not None:
            target_state = getattr(app_instance, "state", None)
            if target_state is not None:
                for attr_name in _SINGLETON_ATTRS:
                    if getattr(target_state, attr_name, None) is not None:
                        setattr(target_state, attr_name, None)


def get_llm_client(request: Request = None) -> LLMClient:  # type: ignore[assignment]
    """Provides the shared primary Gemini LLM client instance."""
    return _get_singleton(request, "llm_client", GeminiLLMClient)


def get_query_analyzer_llm_client(request: Request = None) -> LLMClient:  # type: ignore[assignment]
    """Provides the shared lightweight Gemini client for QueryAnalyzer (pinned to Flash-Lite)."""
    def _factory() -> LLMClient:
        settings = get_settings()
        return GeminiLLMClient(
            model_name=settings.GEMINI_QUERY_ANALYZER_MODEL,
            thinking_level="minimal",
            timeout_ms=20_000,
        )

    return _get_singleton(request, "query_analyzer_llm_client", _factory)


def get_market_client(request: Request = None) -> MarketDataClient:  # type: ignore[assignment]
    """Provides the shared YFinance market data client instance."""
    return _get_singleton(request, "market_client", YFinanceMarketClient)


def get_macro_client(request: Request = None) -> MacroDataClient:  # type: ignore[assignment]
    """Provides the shared FRED macroeconomic data client instance."""
    return _get_singleton(request, "macro_client", FREDMacroClient)


def get_search_engine(request: Request = None) -> SearchEngine:  # type: ignore[assignment]
    """Provides the shared configured search engine instance (DuckDuckGo/Serper/Brave)."""
    return _get_singleton(request, "search_engine", SearchEngineFactory.get_search_engine)


def get_scraper(request: Request = None) -> WebScraper:  # type: ignore[assignment]
    """Provides the shared lightweight HTML scraper with table extraction."""
    def _factory() -> WebScraper:
        settings = get_settings()
        return TrafilaturaWebScraper(timeout_seconds=settings.SCRAPER_TIMEOUT_SECONDS)

    return _get_singleton(request, "scraper", _factory)


def get_vector_store(request: Request = None) -> LanceVectorStore:  # type: ignore[assignment]
    """Provides the shared embedded LanceDB vector store singleton."""
    def _factory() -> LanceVectorStore:
        llm_client = get_llm_client(request)
        return LanceVectorStore(llm_client=llm_client)

    return _get_singleton(request, "vector_store", _factory)


# --- Business Services Dependencies ---

def get_web_rag_service(
    llm: LLMClient = Depends(get_llm_client),
    query_analyzer_llm: LLMClient = Depends(get_query_analyzer_llm_client),
    search: SearchEngine = Depends(get_search_engine),
    scraper: WebScraper = Depends(get_scraper),
    market: MarketDataClient = Depends(get_market_client),
    macro: MacroDataClient = Depends(get_macro_client),
    vector_store: LanceVectorStore = Depends(get_vector_store),
) -> WebRAGService:
    """Injects configured WebRAGService."""
    return WebRAGService(
        llm_client=llm,
        search_engine=search,
        scraper=scraper,
        market_client=market,
        macro_client=macro,
        vector_store=vector_store,
        query_analyzer_llm_client=query_analyzer_llm,
    )


def get_document_rag_service(
    llm: LLMClient = Depends(get_llm_client)
) -> DocumentRAGService:
    """Injects configured DocumentRAGService."""
    return DocumentRAGService(llm_client=llm)


def get_reddit_rag_service(
    llm: LLMClient = Depends(get_llm_client),
    search: SearchEngine = Depends(get_search_engine),
    scraper: WebScraper = Depends(get_scraper)
) -> RedditRAGService:
    """Injects configured RedditRAGService."""
    return RedditRAGService(
        llm_client=llm,
        search_engine=search,
        scraper=scraper
    )


def get_dashboard_service(
    market: MarketDataClient = Depends(get_market_client),
    llm: LLMClient = Depends(get_llm_client),
    macro: MacroDataClient = Depends(get_macro_client),
) -> MarketDashboardService:
    """Injects configured MarketDashboardService."""
    return MarketDashboardService(
        market_client=market,
        llm_client=llm,
        macro_client=macro,
    )


def get_deep_research_service(
    llm: LLMClient = Depends(get_llm_client),
    market: MarketDataClient = Depends(get_market_client),
    macro: MacroDataClient = Depends(get_macro_client),
    search: SearchEngine = Depends(get_search_engine),
    scraper: WebScraper = Depends(get_scraper)
) -> DeepResearchService:
    """Injects configured DeepResearchService."""
    return DeepResearchService(
        llm_client=llm,
        market_client=market,
        macro_client=macro,
        search_engine=search,
        scraper=scraper
    )


def get_document_vault_service(
    llm: LLMClient = Depends(get_llm_client),
    vector_store: LanceVectorStore = Depends(get_vector_store),
) -> DocumentVaultService:
    """Injects configured DocumentVaultService backed by shared LanceDB singleton."""
    return DocumentVaultService(
        llm_client=llm,
        vector_store=vector_store,
    )
