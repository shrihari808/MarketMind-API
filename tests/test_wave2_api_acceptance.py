"""
Black-Box Wave 2 API Acceptance Tests for FastAPI v2 Entrypoints:
- POST /api/v2/rag/web (SSE streaming):
  - Contiguous post-rerank `event: sources` (1..K) matching inline citations
  - `event: market_data` with `quotes` array for single-ticker and multi-ticker queries
  - Multi-turn `chat_history` persistence/loading and `effective_query` propagation
- GET /api/v2/dashboard:
  - Accurate `is_cached` and `stale` flags across fresh live, fresh cached, and stale cached responses
"""

import asyncio
import json
from datetime import timedelta
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple, Type, TypeVar

import httpx
import pytest
import pytest_asyncio
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.core.database as db_mod
import app.services.dashboard as dashboard_mod
from app.api.deps import get_dashboard_service, get_db, get_web_rag_service
from app.core.cache import get_ttl_cache
from app.core.database import Base, DashboardCacheRecord, utcnow_naive
from app.domain.interfaces.llm import LLMClient
from app.domain.interfaces.market import MarketDataClient
from app.domain.interfaces.scraper import WebScraper
from app.domain.interfaces.search import SearchEngine
from app.domain.schemas.market import (
    FinancialPeriodRow,
    MarketIndex,
    StockFinancialSummary,
    StockFundamentals,
    StockMover,
    StockQuote,
)
from app.domain.schemas.rag import (
    QueryAnalysisResult,
    ScrapedDocument,
    SourceCitation,
)
from app.main import app
from app.services.dashboard import MarketDashboardService
from app.services.reranker import FreshnessReranker
from app.services.web_rag import WebRAGService

T = TypeVar("T", bound=BaseModel)


# ---------------------------------------------------------------------------
# SSE Parser Helper
# ---------------------------------------------------------------------------


def parse_sse_events(raw_text: str) -> List[Tuple[str, Dict[str, Any]]]:
    """Parses raw SSE wire payload into [(event_name, json_data), ...]."""
    events: List[Tuple[str, Dict[str, Any]]] = []
    normalized = raw_text.replace("\r\n", "\n")
    for block in normalized.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        event_name = "message"
        data_lines: List[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        if data_lines:
            payload = json.loads("\n".join(data_lines))
            events.append((event_name, payload))
    return events


# ---------------------------------------------------------------------------
# Deterministic Zero-Network Test Doubles
# ---------------------------------------------------------------------------


class AcceptanceLLMClient(LLMClient):
    """Deterministic LLM stub supporting per-call QueryAnalysisResult sequence and prompt capture."""

    def __init__(self, analyses: List[QueryAnalysisResult], answer_text: str = "Grounded answer [1]."):
        self.analyses = list(analyses)
        self.answer_text = answer_text
        self.structured_prompts: List[Tuple[str, Optional[str]]] = []
        self.stream_prompts: List[Tuple[str, Optional[str]]] = []

    async def generate_stream(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None
    ) -> AsyncIterator[str]:
        self.stream_prompts.append((prompt, system_prompt))
        for token in self.answer_text.split(" "):
            yield token + " "

    async def generate_text(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None
    ) -> str:
        return self.answer_text

    async def generate_structured(
        self, prompt: str, response_schema: Type[T], system_prompt: Optional[str] = None
    ) -> T:
        self.structured_prompts.append((prompt, system_prompt))
        if len(self.analyses) > 1:
            return self.analyses.pop(0)  # type: ignore[return-value]
        return self.analyses[0]  # type: ignore[return-value]

    async def generate_multimodal_stream(
        self, prompt: str, file_bytes: bytes, mime_type: str = "application/pdf", system_prompt: Optional[str] = None
    ) -> AsyncIterator[str]:
        yield ""

    async def get_embeddings(
        self,
        texts: List[str],
        batch_size: Optional[int] = None,
        task_type: Optional[str] = None,
        title: Optional[str] = None,
    ) -> List[List[float]]:
        return [[0.25] * 768 for _ in texts]


class AcceptanceSearchEngine(SearchEngine):
    def __init__(self, citations: List[SourceCitation]):
        self.citations = citations

    async def search(
        self, query: str, max_results: int = 5, country: str = "IN", timelimit: Optional[str] = None
    ) -> List[SourceCitation]:
        return list(self.citations)

    async def search_news(
        self, query: str, max_results: int = 5, country: str = "IN", timelimit: Optional[str] = None
    ) -> List[SourceCitation]:
        return list(self.citations)


class AcceptanceScraper(WebScraper):
    def __init__(self, docs_by_url: Dict[str, ScrapedDocument]):
        self.docs_by_url = docs_by_url

    async def scrape(self, url: str) -> ScrapedDocument:
        return self.docs_by_url.get(
            url,
            ScrapedDocument(url=url, title="Fallback", content="Financial report summary.", success=True),
        )

    async def scrape_many(self, urls: List[str]) -> List[ScrapedDocument]:
        return [await self.scrape(u) for u in urls]


class AcceptanceMarketClient(MarketDataClient):
    def __init__(
        self,
        summaries: Optional[Dict[str, StockFinancialSummary]] = None,
        quotes: Optional[Dict[str, StockQuote]] = None,
        raise_dashboard: bool = False,
    ):
        self.summaries = summaries or {}
        self.quotes = quotes or {}
        self.raise_dashboard = raise_dashboard
        self.index_calls = 0

    async def get_financial_summary(self, ticker: str) -> Optional[StockFinancialSummary]:
        return self.summaries.get(ticker)

    async def get_quote(self, ticker: str) -> Optional[StockQuote]:
        return self.quotes.get(ticker)

    async def get_quotes_batch(self, tickers: List[str]) -> List[StockQuote]:
        return []

    async def get_market_indices(self, country: str = "IN") -> List[MarketIndex]:
        self.index_calls += 1
        if self.raise_dashboard:
            raise RuntimeError("Simulated upstream Yahoo Finance failure")
        return [
            MarketIndex(symbol="^NSEI", name="NIFTY 50", price=24650.0, change=145.0, change_percent=0.59),
            MarketIndex(symbol="^BSESN", name="BSE SENSEX", price=81100.0, change=420.0, change_percent=0.52),
        ]

    async def fetch_top_movers_with_status(self, country: str = "IN"):
        if self.raise_dashboard:
            raise RuntimeError("Simulated upstream Yahoo Finance failure")
        return (
            {
                "gainers": [
                    StockMover(ticker="TCS.NS", name="TCS", price=4120.0, change_percent=2.1, summary="Up 2.1%")
                ],
                "losers": [
                    StockMover(ticker="INFY.NS", name="Infosys", price=1850.0, change_percent=-1.1, summary="Down 1.1%")
                ],
            },
            True,
        )

    async def get_top_movers(self, country: str = "IN") -> dict:
        movers, _ = await self.fetch_top_movers_with_status(country)
        return movers

    async def get_fundamentals(self, ticker: str) -> Optional[StockFundamentals]:
        return None

    async def resolve_ticker(self, query: str) -> Optional[str]:
        return query


class AcceptanceDashboardLLM(LLMClient):
    async def generate_stream(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None
    ) -> AsyncIterator[str]:
        yield ""

    async def generate_text(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None
    ) -> str:
        return ""

    async def generate_structured(
        self, prompt: str, response_schema: Type[T], system_prompt: Optional[str] = None
    ) -> T:
        return response_schema.model_validate(
            {
                "market_sentiment": "Indian equities closed higher led by IT and financials.",
                "prompt_suggestions": [
                    {"header": "Nifty Trend", "prompt": "Analyze Nifty 50 outlook"},
                    {"header": "TCS Rally", "prompt": "Analyze TCS Q3 earnings"},
                    {"header": "Infosys Dip", "prompt": "Why did Infosys decline today?"},
                    {"header": "Bank Margins", "prompt": "Review HDFC Bank NIM trends"},
                ],
            }
        )

    async def generate_multimodal_stream(
        self, prompt: str, file_bytes: bytes, mime_type: str = "application/pdf", system_prompt: Optional[str] = None
    ) -> AsyncIterator[str]:
        yield ""

    async def get_embeddings(
        self, texts: List[str], batch_size: Optional[int] = None, task_type: Optional[str] = None, title: Optional[str] = None
    ) -> List[List[float]]:
        return []


# ---------------------------------------------------------------------------
# Isolated In-Memory SQLite Fixture & Dependency Cleanup
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def isolated_db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    monkeypatch.setattr(db_mod, "async_session_factory", session_factory)
    monkeypatch.setattr(dashboard_mod, "async_session_factory", session_factory)

    async def override_get_db():
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield session_factory
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


# ---------------------------------------------------------------------------
# 1. POST /api/v2/rag/web SSE Acceptance Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rag_web_sse_contiguous_sources_and_single_ticker_market_data(isolated_db):
    await get_ttl_cache("search_results").clear()

    # Candidate 1 is off-topic so Top2Reranker drops it; candidates 2 & 3 (original ids 2 & 3) survive
    # and MUST be re-indexed contiguously to [1, 2] in event: sources and prompt context.
    citations = [
        SourceCitation(
            id=1,
            title="Unrelated Lifestyle Blog",
            url="https://example.com/lifestyle",
            snippet="Cooking recipes and travel tips",
            publication_date="2026-11-01",
            domain="example.com",
        ),
        SourceCitation(
            id=2,
            title="Tata Motors Q3 Profit Jump",
            url="https://reuters.com/tata-motors-q3",
            snippet="Tata Motors Q3 revenue and JLR profit margin surged.",
            publication_date="2026-12-01",
            domain="reuters.com",
        ),
        SourceCitation(
            id=3,
            title="Tata Motors Free Cash Flow",
            url="https://livemint.com/tata-motors-fcf",
            snippet="Tata Motors automotive debt dropped on strong cash flow.",
            publication_date="2026-12-02",
            domain="livemint.com",
        ),
    ]
    docs = {
        "https://example.com/lifestyle": ScrapedDocument(
            url="https://example.com/lifestyle",
            title="Unrelated Lifestyle Blog",
            content="Pasta recipes and weekend travel itineraries.",
            success=True,
        ),
        "https://reuters.com/tata-motors-q3": ScrapedDocument(
            url="https://reuters.com/tata-motors-q3",
            title="Tata Motors Q3 Profit Jump",
            content=("Tata Motors Q3 revenue growth and JLR operating profit margin beat estimates. " * 10).strip(),
            published_date="2026-12-01",
            success=True,
        ),
        "https://livemint.com/tata-motors-fcf": ScrapedDocument(
            url="https://livemint.com/tata-motors-fcf",
            title="Tata Motors Free Cash Flow",
            content="Tata Motors consolidated free cash flow and revenue outlook strengthened in Q3.",
            published_date="2026-12-02",
            success=True,
        ),
    }

    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_ticker="TMPV.NS",
        company_name="Tata Motors",
        requires_market_data=True,
        query_intent="fundamentals",
        search_timelimit="y",
        sub_queries=["Tata Motors Q3 profit", "Tata Motors revenue margin", "Tata Motors free cash flow"],
    )
    llm = AcceptanceLLMClient([analysis], answer_text="Tata Motors Q3 margin expanded [1] with strong cash flow [2].")
    summary = StockFinancialSummary(
        ticker="TMPV.NS",
        company_name="Tata Motors",
        currency="INR",
        current_price=720.5,
        change=-12.5,
        change_percent=-1.71,
        day_low=715.0,
        day_high=735.0,
        year_low=650.0,
        year_high=1065.0,
        returns_pct={"1M": -3.2, "1Y": -22.4, "2Y": 15.6},
        fundamentals={"market_cap": 2650000000000, "pe_ratio": 12.4},
        annual_financials=[FinancialPeriodRow(period="2026-03-31", revenue=4.4e12, operating_income=4.5e11, net_income=3.1e11)],
    )

    class Top2Reranker(FreshnessReranker):
        def rerank(self, query, passages, top_k=5, max_per_domain=2, query_intent=None):
            return super().rerank(query, passages, top_k=2, max_per_domain=max_per_domain, query_intent=query_intent)

    svc = WebRAGService(
        llm_client=llm,
        search_engine=AcceptanceSearchEngine(citations),
        scraper=AcceptanceScraper(docs),
        market_client=AcceptanceMarketClient(summaries={"TMPV.NS": summary}),
        vector_store=None,
        query_analyzer_llm_client=llm,
    )
    svc.reranker = Top2Reranker()
    app.dependency_overrides[get_web_rag_service] = lambda: svc

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post(
            "/api/v2/rag/web?stream=true",
            json={
                "query": "Tata Motors Q3 profit and free cash flow",
                "country": "IN",
                "client_id": "acc-client-1",
                "session_id": "acc-sess-1",
            },
        )

    assert res.status_code == 200
    assert "text/event-stream" in res.headers["content-type"]

    events = parse_sse_events(res.text)
    event_names = [name for name, _ in events]

    # Single contiguous sources event followed by market_data, tokens, and complete
    assert event_names.count("sources") == 1
    assert event_names.count("market_data") == 1
    assert event_names.index("market_data") == event_names.index("sources") + 1
    assert event_names[-1] == "complete"

    sources_payload = next(data for name, data in events if name == "sources")
    emitted_sources = sources_payload["sources"]
    assert len(emitted_sources) == 2
    assert [s["id"] for s in emitted_sources] == [1, 2]
    assert all("lifestyle" not in s["url"] for s in emitted_sources)

    # Inline citations emitted in streamed tokens match the contiguous 1..K source IDs
    streamed_answer = "".join(data["token"] for name, data in events if name == "token")
    for s in emitted_sources:
        assert f"[{s['id']}]" in streamed_answer

    # Prompt passed to synthesis LLM also uses the exact contiguous [Source 1]..[Source K]
    synth_prompt, _ = llm.stream_prompts[0]
    for s in emitted_sources:
        assert f"[Source {s['id']}]:" in synth_prompt

    # Market data SSE payload structure for single ticker
    mkt_payload = next(data for name, data in events if name == "market_data")
    assert isinstance(mkt_payload.get("quotes"), list)
    assert len(mkt_payload["quotes"]) == 1
    q = mkt_payload["quotes"][0]
    assert q["ticker"] == "TMPV.NS"
    assert q["current_price"] == 720.5
    assert q["pe_ratio"] == 12.4
    assert q["returns_pct"] == {"1M": -3.2, "1Y": -22.4, "2Y": 15.6}


@pytest.mark.asyncio
async def test_rag_web_sse_multi_ticker_market_data_and_chat_history_effective_query(isolated_db):
    await get_ttl_cache("search_results").clear()

    # Turn 1: single entity query persisted into DB via FastAPI endpoint
    turn1_analysis = QueryAnalysisResult(
        is_financial=True,
        detected_tickers=["TCS.NS"],
        company_name="TCS",
        requires_market_data=True,
        query_intent="fundamentals",
        search_timelimit="y",
        sub_queries=["TCS Q3 earnings", "TCS operating margin", "TCS revenue"],
    )
    # Turn 2: comparative follow-up relying on chat_history + reformulated effective_query + multi-ticker
    turn2_analysis = QueryAnalysisResult(
        is_financial=True,
        detected_tickers=["TCS.NS", "INFY.NS"],
        company_name="TCS vs Infosys",
        requires_market_data=True,
        query_intent="comparison",
        search_timelimit="y",
        reformulated_query="Compare TCS and Infosys Q3 operating margins and valuation",
        sub_queries=["TCS vs Infosys margins", "TCS vs Infosys revenue", "TCS vs Infosys valuation"],
    )

    llm = AcceptanceLLMClient(
        [turn1_analysis, turn2_analysis],
        answer_text="TCS operating margin stood at 25% [1] compared with Infosys [2].",
    )
    citations = [
        SourceCitation(
            id=1,
            title="TCS Q3 Margin Analysis",
            url="https://reuters.com/tcs-margins",
            snippet="TCS Q3 operating margin and valuation multiples",
            publication_date="2026-12-01",
            domain="reuters.com",
        ),
        SourceCitation(
            id=2,
            title="Infosys Q3 Margin & Guidance",
            url="https://livemint.com/infy-margins",
            snippet="Infosys Q3 operating margin and FY26 valuation outlook",
            publication_date="2026-12-01",
            domain="livemint.com",
        ),
    ]
    docs = {
        "https://reuters.com/tcs-margins": ScrapedDocument(
            url="https://reuters.com/tcs-margins",
            title="TCS Q3 Margin Analysis",
            content="TCS posted 25% operating margin and resilient Q3 revenue growth.",
            success=True,
        ),
        "https://livemint.com/infy-margins": ScrapedDocument(
            url="https://livemint.com/infy-margins",
            title="Infosys Q3 Margin & Guidance",
            content="Infosys posted 21% operating margin with raised revenue valuation guidance.",
            success=True,
        ),
    }
    tcs_summary = StockFinancialSummary(
        ticker="TCS.NS",
        company_name="Tata Consultancy Services",
        currency="INR",
        current_price=4120.5,
        change=35.0,
        change_percent=0.86,
        day_low=4080.0,
        day_high=4150.0,
        year_low=3590.0,
        year_high=4592.0,
        returns_pct={"1Y": 12.4},
        fundamentals={"market_cap": 15000000000000, "pe_ratio": 29.5},
        annual_financials=[FinancialPeriodRow(period="2026-03-31", revenue=2.5e12, operating_income=6.1e11, net_income=4.8e11)],
    )
    infy_quote = StockQuote(
        ticker="INFY.NS",
        company_name="Infosys",
        currency="INR",
        current_price=1890.0,
        change=-15.0,
        change_percent=-0.79,
        day_low=1875.0,
        day_high=1910.0,
        year_low=1358.0,
        year_high=2006.0,
        market_cap=7800000000000,
        pe_ratio=27.2,
    )

    class SpyReranker(FreshnessReranker):
        def __init__(self):
            super().__init__()
            self.rerank_queries: List[str] = []

        def rerank(self, query, passages, top_k=5, max_per_domain=2, query_intent=None):
            self.rerank_queries.append(query)
            return super().rerank(query, passages, top_k=top_k, max_per_domain=max_per_domain, query_intent=query_intent)

    spy_reranker = SpyReranker()
    svc = WebRAGService(
        llm_client=llm,
        search_engine=AcceptanceSearchEngine(citations),
        scraper=AcceptanceScraper(docs),
        market_client=AcceptanceMarketClient(summaries={"TCS.NS": tcs_summary}, quotes={"INFY.NS": infy_quote}),
        vector_store=None,
        query_analyzer_llm_client=llm,
    )
    svc.reranker = spy_reranker
    app.dependency_overrides[get_web_rag_service] = lambda: svc

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Turn 1
        r1 = await client.post(
            "/api/v2/rag/web?stream=true",
            json={
                "query": "Tell me about TCS Q3 earnings",
                "country": "IN",
                "client_id": "acc-client-mt",
                "session_id": "acc-sess-mt",
            },
        )
        assert r1.status_code == 200

        # Clear search TTL cache so Turn 2 exercises full pipeline cleanly
        await get_ttl_cache("search_results").clear()

        # Turn 2 follow-up using same client_id & session_id
        r2 = await client.post(
            "/api/v2/rag/web?stream=true",
            json={
                "query": "compare its margins with Infosys",
                "country": "IN",
                "client_id": "acc-client-mt",
                "session_id": "acc-sess-mt",
            },
        )
        assert r2.status_code == 200

    events_t2 = parse_sse_events(r2.text)

    # 1. Multi-ticker market_data event emitted with both quotes
    mkt_payload = next(data for name, data in events_t2 if name == "market_data")
    quotes = mkt_payload["quotes"]
    assert [q["ticker"] for q in quotes] == ["TCS.NS", "INFY.NS"]
    assert quotes[0]["returns_pct"] == {"1Y": 12.4}
    assert quotes[1]["pe_ratio"] == 27.2
    assert quotes[1]["returns_pct"] == {}

    # 2. Contiguous sources 1..K emitted
    sources_payload = next(data for name, data in events_t2 if name == "sources")
    assert [s["id"] for s in sources_payload["sources"]] == [1, 2]

    # 3. effective_query propagated to reranker and Turn 2 synthesis prompt
    assert spy_reranker.rerank_queries[-1] == "Compare TCS and Infosys Q3 operating margins and valuation"
    turn2_synth_prompt, _ = llm.stream_prompts[1]
    assert "Question: Compare TCS and Infosys Q3 operating margins and valuation" in turn2_synth_prompt

    # 4. Prior Turn 1 chat_history loaded from DB and passed into QueryAnalyzer & synthesis prompt
    turn2_analyzer_prompt, _ = llm.structured_prompts[1]
    assert "Tell me about TCS Q3 earnings" in turn2_analyzer_prompt
    assert "Recent Conversation Context:" in turn2_synth_prompt
    assert "Tell me about TCS Q3 earnings" in turn2_synth_prompt
    assert "TCS operating margin stood at 25%" in turn2_synth_prompt


# ---------------------------------------------------------------------------
# 2. GET /api/v2/dashboard Freshness Flags Acceptance Test
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashboard_endpoint_is_cached_and_stale_flags(isolated_db):
    market = AcceptanceMarketClient()
    llm = AcceptanceDashboardLLM()
    svc = MarketDashboardService(market_client=market, llm_client=llm)
    app.dependency_overrides[get_dashboard_service] = lambda: svc

    real_create_task = asyncio.create_task
    bg_tasks: List[asyncio.Task] = []

    def track_bg_task(coro, *args, **kwargs):
        task = real_create_task(coro, *args, **kwargs)
        if getattr(getattr(coro, "cr_code", None), "co_name", "") == "_safe_background_revalidate":
            bg_tasks.append(task)
        return task

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Cold miss -> fresh live fetch: is_cached=False, stale=False
        res_live = await client.get("/api/v2/dashboard?country=IN")
        assert res_live.status_code == 200
        live_body = res_live.json()
        assert live_body["enabled"] is True
        assert live_body["is_cached"] is False
        assert live_body["stale"] is False
        assert len(live_body["data"]["indices"]) == 2
        assert market.index_calls == 1

        # 2. Subsequent call within TTL -> fresh DB cache hit: is_cached=True, stale=False
        res_cached = await client.get("/api/v2/dashboard?country=IN")
        assert res_cached.status_code == 200
        cached_body = res_cached.json()
        assert cached_body["enabled"] is True
        assert cached_body["is_cached"] is True
        assert cached_body["stale"] is False
        assert market.index_calls == 1  # No extra live fetch

        # 3a. Age DB record beyond TTL -> stale SWR response: is_cached=True, stale=True
        async with isolated_db() as session:
            from sqlalchemy import select

            rec = (
                await session.execute(select(DashboardCacheRecord).where(DashboardCacheRecord.country == "IN"))
            ).scalar_one()
            rec.updated_at = utcnow_naive() - timedelta(hours=3)
            await session.commit()

        import unittest.mock as mock

        with mock.patch("app.services.dashboard.asyncio.create_task", side_effect=track_bg_task):
            res_stale_swr = await client.get("/api/v2/dashboard?country=IN")
        assert res_stale_swr.status_code == 200
        stale_swr_body = res_stale_swr.json()
        assert stale_swr_body["enabled"] is True
        assert stale_swr_body["is_cached"] is True
        assert stale_swr_body["stale"] is True

        # Wait for background revalidation to finish cleanly before testing force_refresh failure
        if bg_tasks:
            await asyncio.gather(*bg_tasks)

        # 3b. force_refresh=true when upstream fails with valid DB cache -> is_cached=True, stale=True
        market.raise_dashboard = True
        res_stale_fallback = await client.get("/api/v2/dashboard?country=IN&force_refresh=true")
        assert res_stale_fallback.status_code == 200
        stale_fb_body = res_stale_fallback.json()
        assert stale_fb_body["enabled"] is True
        assert stale_fb_body["is_cached"] is True
        assert stale_fb_body["stale"] is True
        assert len(stale_fb_body["data"]["indices"]) == 2
