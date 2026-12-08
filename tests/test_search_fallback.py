"""
Unit Tests for FallbackSearchEngine, SearchEngineFactory, Demerger Ticker Map,
and MarketDashboardService is_cached/stale flags (Milestone M2).
"""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.services.dashboard as dashboard_mod
from app.core.database import Base, DashboardCacheRecord, utcnow_naive
from app.domain.interfaces.search import SearchEngine
from app.domain.schemas.market import (
    MarketDashboardSnapshot,
    MarketIndex,
    PromptSuggestion,
    StockMover,
)
from app.domain.schemas.rag import SourceCitation
from app.infrastructure.market.yfinance_client import YFinanceMarketClient
from app.infrastructure.search.brave import BraveSearcher
from app.infrastructure.search.duckduckgo import DuckDuckGoSearcher
from app.infrastructure.search.factory import FallbackSearchEngine, SearchEngineFactory
from app.infrastructure.search.serper import SerperSearcher
from app.services.dashboard import MarketDashboardService
from tests.test_dashboard_service import StubDashboardLLM, StubDashboardMarket


class StubSearchProvider(SearchEngine):
    def __init__(self, results=None, raise_exc=None):
        self.results = list(results or [])
        self.raise_exc = raise_exc
        self.calls = []

    async def search(self, query: str, max_results: int = 5, country: str = "IN", timelimit=None):
        self.calls.append(("search", query, max_results, country, timelimit))
        if self.raise_exc:
            raise self.raise_exc
        return list(self.results)

    async def search_news(self, query: str, max_results: int = 5, country: str = "IN", timelimit=None):
        self.calls.append(("search_news", query, max_results, country, timelimit))
        if self.raise_exc:
            raise self.raise_exc
        return list(self.results)


def _cit(idx: int, url: str, title: str = "Source"):
    return SourceCitation(id=idx, title=f"{title} {idx}", url=url, snippet="Snippet")


@pytest.mark.asyncio
async def test_fallback_search_skips_fallbacks_when_primary_has_enough_results():
    primary = StubSearchProvider(
        results=[
            _cit(1, "https://a.com/1"),
            _cit(2, "https://b.com/2"),
            _cit(3, "https://c.com/3"),
        ]
    )
    fallback = StubSearchProvider(results=[_cit(1, "https://d.com/4")])

    engine = FallbackSearchEngine(primary=primary, fallbacks=[fallback], min_results=3)
    res = await engine.search("TCS revenue", max_results=5, country="IN", timelimit="m")

    assert len(res) == 3
    assert [c.id for c in res] == [1, 2, 3]
    assert len(primary.calls) == 1
    assert len(fallback.calls) == 0


@pytest.mark.asyncio
async def test_fallback_search_triggers_on_thin_results_deduplicates_and_reindexes():
    primary = StubSearchProvider(
        results=[
            _cit(9, "https://reuters.com/article-1/"),
            _cit(10, "https://reuters.com/article-1"),  # duplicate normalized URL
        ]
    )
    fb1 = StubSearchProvider(
        results=[
            _cit(1, "https://reuters.com/article-1"),  # already in primary
            _cit(2, "https://livemint.com/article-2"),
            _cit(3, "https://moneycontrol.com/article-3"),
        ]
    )
    fb2 = StubSearchProvider(results=[_cit(1, "https://should-not-be-called.com/4")])

    engine = FallbackSearchEngine(primary=primary, fallbacks=[fb1, fb2], min_results=3)
    res = await engine.search_news("Infosys Q4", max_results=5, country="IN", timelimit="w")

    assert [c.url for c in res] == [
        "https://reuters.com/article-1/",
        "https://livemint.com/article-2",
        "https://moneycontrol.com/article-3",
    ]
    assert [c.id for c in res] == [1, 2, 3]
    assert len(fb1.calls) == 1
    assert len(fb2.calls) == 0  # stopped once min_results=3 reached


@pytest.mark.asyncio
async def test_fallback_search_recovers_from_primary_exception():
    primary = StubSearchProvider(raise_exc=TimeoutError("DDG timed out"))
    fb1 = StubSearchProvider(raise_exc=RuntimeError("Serper 500"))
    fb2 = StubSearchProvider(
        results=[
            _cit(5, "https://example.com/1"),
            _cit(6, "https://example.com/2"),
            _cit(7, "https://example.com/3"),
        ]
    )

    engine = FallbackSearchEngine(primary=primary, fallbacks=[fb1, fb2], min_results=3)
    res = await engine.search("Nvidia earnings", max_results=5, country="US")

    assert len(res) == 3
    assert [c.id for c in res] == [1, 2, 3]
    assert len(fb1.calls) == 1
    assert len(fb2.calls) == 1


def test_search_engine_factory_fallback_and_placeholder_handling():
    # Placeholder keys should NOT activate FallbackSearchEngine
    placeholder_settings = SimpleNamespace(
        SEARCH_PROVIDER="duckduckgo",
        SERPER_API_KEY="your_serper_api_key_here",
        BRAVE_API_KEY="",
    )
    with patch("app.infrastructure.search.factory.get_settings", return_value=placeholder_settings):
        eng = SearchEngineFactory.get_search_engine()
        assert isinstance(eng, DuckDuckGoSearcher)

    # Configured keys with provider=None wrap DuckDuckGoSearcher in FallbackSearchEngine
    configured_settings = SimpleNamespace(
        SEARCH_PROVIDER="duckduckgo",
        SERPER_API_KEY="real-serper-key",
        BRAVE_API_KEY="real-brave-key",
        BRAVE_MIN_INTERVAL_SECONDS=1.05,
    )
    with patch("app.infrastructure.search.factory.get_settings", return_value=configured_settings):
        eng_default = SearchEngineFactory.get_search_engine()
        assert isinstance(eng_default, FallbackSearchEngine)
        assert isinstance(eng_default.primary, DuckDuckGoSearcher)
        assert len(eng_default.fallbacks) == 2
        assert isinstance(eng_default.fallbacks[0], SerperSearcher)
        assert isinstance(eng_default.fallbacks[1], BraveSearcher)

        # Explicit provider="duckduckgo" preserves pure DuckDuckGoSearcher
        eng_explicit = SearchEngineFactory.get_search_engine(provider="duckduckgo")
        assert isinstance(eng_explicit, DuckDuckGoSearcher)

        # Explicit enable_fallback=True wraps even when provider="duckduckgo"
        eng_forced = SearchEngineFactory.get_search_engine(provider="duckduckgo", enable_fallback=True)
        assert isinstance(eng_forced, FallbackSearchEngine)


def test_yfinance_demerger_tickers_mapping():
    assert YFinanceMarketClient.COMMON_TICKERS["tata motors"] == "TMPV.NS"
    assert YFinanceMarketClient.DEMERGER_TICKERS["tata motors"] == ["TMPV.NS", "TMCV.NS"]
    assert YFinanceMarketClient.DEMERGER_TICKERS["tatamotors"] == ["TMPV.NS", "TMCV.NS"]


@pytest_asyncio.fixture
async def dashboard_memory_db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(dashboard_mod, "async_session_factory", session_factory)
    yield session_factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_dashboard_snapshot_is_cached_and_stale_flags(dashboard_memory_db):
    # 1. Cold miss live success -> stale=False, is_cached=False
    svc_live = MarketDashboardService(
        market_client=StubDashboardMarket(),
        llm_client=StubDashboardLLM(),
    )
    res_live = await svc_live.get_snapshot("IN")
    assert res_live["stale"] is False
    assert res_live["is_cached"] is False

    # 2. Fresh DB cache hit -> stale=False, is_cached=True
    res_fresh_cache = await svc_live.get_snapshot("IN")
    assert res_fresh_cache["stale"] is False
    assert res_fresh_cache["is_cached"] is True

    # 3. Stale DB cache hit -> stale=True, is_cached=True
    seed = MarketDashboardSnapshot(
        country="US",
        indices=[MarketIndex(symbol="^GSPC", name="S&P 500", price=6000.0, change=10.0, change_percent=0.17)],
        top_gainers=[StockMover(ticker="NVDA", name="Nvidia", price=140.0, change_percent=2.0, summary="Up 2%")],
        top_losers=[],
        market_sentiment="Cached US brief.",
        prompt_suggestions=[
            PromptSuggestion(header="A", prompt="A?"),
            PromptSuggestion(header="B", prompt="B?"),
            PromptSuggestion(header="C", prompt="C?"),
            PromptSuggestion(header="D", prompt="D?"),
        ],
    )
    async with dashboard_memory_db() as session:
        session.add(
            DashboardCacheRecord(
                country="US",
                data_json=seed.model_dump_json(),
                updated_at=utcnow_naive() - timedelta(hours=3),
            )
        )
        await session.commit()

    # Hold lock so background revalidation task isn't spawned during assertion
    lock = svc_live._get_country_lock("US")
    async with lock:
        res_stale_cache = await svc_live.get_snapshot("US")
    assert res_stale_cache["stale"] is True
    assert res_stale_cache["is_cached"] is True

    # 4. Cold miss fallback on failure -> stale=True, is_cached=False
    svc_fail = MarketDashboardService(
        market_client=StubDashboardMarket(raise_on_fetch=True),
        llm_client=StubDashboardLLM(),
    )
    res_cold_fail = await svc_fail.get_snapshot("GB")
    assert res_cold_fail["stale"] is True
    assert res_cold_fail["is_cached"] is False
