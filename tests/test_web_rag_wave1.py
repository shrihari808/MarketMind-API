"""
Wave 1 Acceptance & Integration Tests for WebRAGService, Search Adapters,
DeepResearchService, RedditRAGService, and Frontend/Vercel Configuration.
"""

from pathlib import Path
from typing import AsyncIterator, List, Optional, Tuple, Type, TypeVar
from unittest.mock import MagicMock, patch

import pytest
from pydantic import BaseModel

from app.core.cache import get_ttl_cache
from app.core.config import get_settings
from app.domain.interfaces.llm import LLMClient
from app.domain.interfaces.market import MarketDataClient
from app.domain.interfaces.scraper import WebScraper
from app.domain.interfaces.search import SearchEngine
from app.domain.schemas.market import (
    FinancialPeriodRow,
    StockFinancialSummary,
    StockFundamentals,
    StockQuote,
)
from app.domain.schemas.rag import (
    QueryAnalysisResult,
    RAGQueryRequest,
    ScrapedDocument,
    SourceCitation,
)
from app.infrastructure.search.brave import BraveSearcher
from app.infrastructure.search.duckduckgo import DuckDuckGoSearcher
from app.infrastructure.search.serper import SerperSearcher
from app.services.deep_research import DeepResearchService
from app.services.reddit_rag import RedditRAGService
from app.services.web_rag import WebRAGService

T = TypeVar("T", bound=BaseModel)
REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Shared Stubs
# ---------------------------------------------------------------------------


class RecordingSearchEngine(SearchEngine):
    def __init__(self, citations: Optional[List[SourceCitation]] = None):
        self.calls: List[Tuple[str, str, Optional[str]]] = []
        self._citations = citations

    async def search(
        self, query: str, max_results: int = 5, country: str = "IN", timelimit: Optional[str] = None
    ) -> List[SourceCitation]:
        self.calls.append(("web", query, timelimit))
        if self._citations is not None:
            return list(self._citations)
        return [
            SourceCitation(
                id=1,
                title="Web Fundamental Source",
                url=f"https://example.com/web/{len(self.calls)}",
                snippet="Detailed multi-year revenue and operating margin trends.",
                publication_date="2026-10-01",
                domain="example.com",
            )
        ]

    async def search_news(
        self, query: str, max_results: int = 5, country: str = "IN", timelimit: Optional[str] = None
    ) -> List[SourceCitation]:
        self.calls.append(("news", query, timelimit))
        if self._citations is not None:
            return list(self._citations)
        return [
            SourceCitation(
                id=1,
                title="Recent News Source",
                url=f"https://news.example.com/{len(self.calls)}",
                snippet="Latest quarterly update and management commentary.",
                publication_date="2026-12-01",
                domain="news.example.com",
            )
        ]


class RecordingLLM(LLMClient):
    def __init__(self, analysis_result: QueryAnalysisResult):
        self.analysis_result = analysis_result
        self.captured_prompts: List[Tuple[str, Optional[str]]] = []

    async def generate_stream(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None
    ) -> AsyncIterator[str]:
        self.captured_prompts.append((prompt, system_prompt))
        yield "Analysis grounded in [Market Data] and [1]."

    async def generate_text(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None
    ) -> str:
        self.captured_prompts.append((prompt, system_prompt))
        return "Report text."

    async def generate_structured(
        self, prompt: str, response_schema: Type[T], system_prompt: Optional[str] = None
    ) -> T:
        if response_schema is QueryAnalysisResult:
            return self.analysis_result  # type: ignore[return-value]
        return response_schema.model_validate(
            {
                "topic": "Tata Motors",
                "overall_sentiment": "Bullish",
                "sentiment_score": 0.6,
                "summary": "Positive retail sentiment.",
                "bullish_arguments": ["EV growth"],
                "bearish_arguments": ["Margin pressure"],
            }
        )

    async def generate_multimodal_stream(
        self, prompt: str, file_bytes: bytes, mime_type: str = "application/pdf", system_prompt: Optional[str] = None
    ) -> AsyncIterator[str]:
        yield ""

    async def get_embeddings(self, texts: List[str], batch_size: Optional[int] = None) -> List[List[float]]:
        return [[0.1] * 4 for _ in texts]


class RecordingMarketClient(MarketDataClient):
    def __init__(self, summary: Optional[StockFinancialSummary] = None, quote: Optional[StockQuote] = None):
        self.summary = summary
        self.quote = quote
        self.summary_calls: List[str] = []
        self.quote_calls: List[str] = []

    async def get_quote(self, ticker: str) -> Optional[StockQuote]:
        self.quote_calls.append(ticker)
        return self.quote

    async def get_financial_summary(self, ticker: str) -> Optional[StockFinancialSummary]:
        self.summary_calls.append(ticker)
        return self.summary

    async def get_quotes_batch(self, tickers: List[str]) -> List[StockQuote]:
        return []

    async def get_market_indices(self, country: str = "IN") -> List:
        return []

    async def get_top_movers(self, country: str = "IN") -> dict:
        return {"gainers": [], "losers": []}

    async def get_fundamentals(self, ticker: str) -> Optional[StockFundamentals]:
        return None

    async def resolve_ticker(self, query: str) -> Optional[str]:
        return self.summary.ticker if self.summary else (self.quote.ticker if self.quote else None)


class StubRichScraper(WebScraper):
    def __init__(self, docs_by_url: Optional[dict] = None):
        self.docs_by_url = docs_by_url or {}

    async def scrape(self, url: str) -> ScrapedDocument:
        if url in self.docs_by_url:
            return self.docs_by_url[url]
        return ScrapedDocument(
            url=url,
            title="Full Article",
            content="Long enough extracted body content " * 10,
            success=True,
        )

    async def scrape_many(self, urls: List[str]) -> List[ScrapedDocument]:
        return [await self.scrape(u) for u in urls]


# ---------------------------------------------------------------------------
# 1. Per-Slot Search Horizon Routing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "intent,timelimit,expected_slots",
    [
        ("breaking_news", "d", [("news", "q0", "d"), ("news", "q1", "w"), ("web", "q2", "w")]),
        ("breaking_news", "w", [("news", "q0", "w"), ("news", "q1", "w"), ("web", "q2", "w")]),
        ("financial_trend", "y", [("news", "q0", "m"), ("web", "q1", "y"), ("web", "q2", "y")]),
        ("financial_trend", "all", [("news", "q0", "m"), ("web", "q1", "all"), ("web", "q2", "all")]),
        ("fundamentals", "y", [("news", "q0", "m"), ("web", "q1", "y"), ("web", "q2", "y")]),
        ("comparison", "y", [("news", "q0", "m"), ("web", "q1", "y"), ("web", "q2", "y")]),
        ("macro", "m", [("news", "q0", "m"), ("web", "q1", "m"), ("web", "q2", "m")]),
        ("macro", "y", [("news", "q0", "m"), ("web", "q1", "y"), ("web", "q2", "y")]),
        ("general_finance", "m", [("news", "q0", "m"), ("web", "q1", "m"), ("web", "q2", "m")]),
        ("general_finance", "y", [("news", "q0", "m"), ("web", "q1", "y"), ("web", "q2", "y")]),
    ],
)
async def test_web_rag_per_slot_search_horizon_routing(intent, timelimit, expected_slots):
    await get_ttl_cache("search_results").clear()
    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_ticker=None,
        query_intent=intent,
        search_timelimit=timelimit,
        sub_queries=["q0", "q1", "q2"],
    )
    search_engine = RecordingSearchEngine()
    svc = WebRAGService(
        llm_client=RecordingLLM(analysis),
        search_engine=search_engine,
        scraper=StubRichScraper(),
        market_client=RecordingMarketClient(),
        vector_store=None,
    )

    await svc.execute(RAGQueryRequest(query=f"test {intent} {timelimit}", country="IN"), retrieval_only=True)
    assert search_engine.calls == expected_slots


# ---------------------------------------------------------------------------
# 2. Search Adapter timelimit="all" vs None Normalization
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_duckduckgo_timelimit_all_vs_none():
    ddg = DuckDuckGoSearcher()
    recorded_text = []
    recorded_news = []

    class FakeDDGS:
        def __init__(self, timeout=3):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def text(self, query, region=None, timelimit=None, max_results=5):
            recorded_text.append(timelimit)
            return [{"title": "T", "href": "https://example.com/1", "body": "B"}]

        def news(self, query, region=None, timelimit=None, max_results=5):
            recorded_news.append(timelimit)
            return [
                {"title": f"N{i}", "url": f"https://example.com/{i}", "body": "B", "date": "2026-12-01"}
                for i in range(1, 4)
            ]

    with patch("app.infrastructure.search.duckduckgo.DDGS", FakeDDGS):
        await ddg.search("q", timelimit="all")
        await ddg.search("q", timelimit=None)
        await ddg.search_news("q", timelimit="all")
        await ddg.search_news("q", timelimit=None)

    settings = get_settings()
    assert recorded_text == [None, settings.SEARCH_TIMELIMIT]
    assert recorded_news == [None, settings.SEARCH_TIMELIMIT]


@pytest.mark.asyncio
async def test_brave_timelimit_all_vs_none():
    brave = BraveSearcher(api_key="test-key", min_interval_seconds=0.0)
    captured_params = []

    async def fake_throttled_get(headers, params):
        captured_params.append(dict(params))
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"web": {"results": []}, "news": {"results": []}}
        return resp

    with patch.object(brave, "_throttled_get", side_effect=fake_throttled_get):
        await brave.search("q", timelimit="all")
        await brave.search("q", timelimit=None)
        await brave.search_news("q", timelimit="all")
        await brave.search_news("q", timelimit=None)

    assert "freshness" not in captured_params[0]
    assert captured_params[1]["freshness"] == "pw"
    assert "freshness" not in captured_params[2]
    assert captured_params[3]["freshness"] == "pw"


@pytest.mark.asyncio
async def test_serper_timelimit_all_vs_none():
    serper = SerperSearcher(api_key="test-key")
    captured_payloads = []

    class FakeAsyncClient:
        def __init__(self, timeout=10):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            captured_payloads.append((url, dict(json)))
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {"organic": [], "news": []}
            return resp

    with patch("app.infrastructure.search.serper.httpx.AsyncClient", FakeAsyncClient):
        await serper.search("q", timelimit="all")
        await serper.search("q", timelimit=None)
        await serper.search_news("q", timelimit="all")
        await serper.search_news("q", timelimit=None)

    assert "tbs" not in captured_payloads[0][1]
    assert captured_payloads[1][1]["tbs"] == "qdr:w"
    assert "tbs" not in captured_payloads[2][1]
    assert captured_payloads[3][1]["tbs"] == "qdr:w"


# ---------------------------------------------------------------------------
# 3. DeepResearchService & RedditRAGService Explicit Timelimits
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_deep_research_and_reddit_rag_explicit_timelimits():
    search_dr = RecordingSearchEngine()
    analysis_unused = QueryAnalysisResult(is_financial=True)
    dr = DeepResearchService(
        llm_client=RecordingLLM(analysis_unused),
        market_client=RecordingMarketClient(
            quote=StockQuote(
                ticker="TMPV.NS",
                company_name="Tata Motors",
                current_price=720.0,
                currency="INR",
                change=5.0,
                change_percent=0.7,
            )
        ),
        search_engine=search_dr,
        scraper=StubRichScraper(),
    )
    await dr.generate_research_report("TMPV.NS", country="IN", section_by_section=False)
    news_tls = [tl for kind, _, tl in search_dr.calls if kind == "news"]
    web_tls = [tl for kind, _, tl in search_dr.calls if kind == "web"]
    assert news_tls == ["m", "m"]
    assert web_tls == ["y", "y"]

    search_reddit = RecordingSearchEngine()
    reddit = RedditRAGService(
        llm_client=RecordingLLM(analysis_unused),
        search_engine=search_reddit,
        scraper=StubRichScraper(),
    )
    await reddit.analyze_sentiment("Tata Motors", country="IN")
    assert search_reddit.calls[0][0] == "web"
    assert search_reddit.calls[0][2] == "m"

    search_reddit.calls.clear()
    events = [ev async for ev in reddit.stream_sentiment("Tata Motors", country="IN")]
    assert len(events) > 0
    assert all(tl == "m" for _, _, tl in search_reddit.calls)


# ---------------------------------------------------------------------------
# 4. Dual-Pathway Financial Summary Injection & Fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web_rag_financial_summary_injection_without_duplicate_quote():
    await get_ttl_cache("search_results").clear()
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
        returns_pct={
            "1M": -3.2,
            "3M": -8.5,
            "6M": -14.1,
            "YTD": -18.0,
            "1Y": -22.4,
            "2Y": 15.6,
            "drawdown_from_2y_high": -32.35,
        },
        high_2y=1065.0,
        high_2y_date="2024-09-10",
        fundamentals={"sector": "Consumer Cyclical", "pe_ratio": 12.4, "roe": 0.22},
        annual_financials=[
            FinancialPeriodRow(period="2026-03-31", revenue=4.4e12, operating_income=5.2e11, net_income=3.1e11)
        ],
        quarterly_financials=[
            FinancialPeriodRow(period="2026-09-30", revenue=1.1e12, operating_income=1.3e11, net_income=7.5e10)
        ],
    )
    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_ticker="TMPV.NS",
        company_name="Tata Motors",
        requires_market_data=True,
        query_intent="financial_trend",
        search_timelimit="y",
        sub_queries=["TMPV news", "TMPV trajectory", "TMPV fundamentals"],
    )
    llm = RecordingLLM(analysis)
    market = RecordingMarketClient(summary=summary)
    svc = WebRAGService(
        llm_client=llm,
        search_engine=RecordingSearchEngine(),
        scraper=StubRichScraper(),
        market_client=market,
        vector_store=None,
    )

    res = await svc.execute(RAGQueryRequest(query="How has Tata Motors performed over the last 2 years?", country="IN"))
    assert "[Market Data]" in res.answer
    assert market.summary_calls == ["TMPV.NS"]
    assert market.quote_calls == []  # No duplicate get_quote when summary succeeded

    user_prompt, system_prompt = llm.captured_prompts[0]
    assert "[Market Data]" in user_prompt
    assert "Multi-Horizon Price Returns" in user_prompt
    assert "Annual Income Statement" in user_prompt
    assert "Quarterly Income Statement" in user_prompt
    assert "Drawdown from 2Y High: -32.35%" in user_prompt
    assert "[Market Data]" in system_prompt
    assert "do NOT open with defensive disclaimers" in system_prompt


@pytest.mark.asyncio
async def test_web_rag_falls_back_to_get_quote_when_summary_is_none():
    await get_ttl_cache("search_results").clear()
    fallback_quote = StockQuote(
        ticker="TMPV.NS",
        company_name="Tata Motors",
        current_price=720.0,
        currency="INR",
        change=5.0,
        change_percent=0.7,
    )
    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_ticker="TMPV.NS",
        company_name="Tata Motors",
        requires_market_data=True,
        query_intent="fundamentals",
        search_timelimit="y",
        sub_queries=["TMPV news", "TMPV valuation", "TMPV balance sheet"],
    )
    llm = RecordingLLM(analysis)
    market = RecordingMarketClient(summary=None, quote=fallback_quote)
    svc = WebRAGService(
        llm_client=llm,
        search_engine=RecordingSearchEngine(),
        scraper=StubRichScraper(),
        market_client=market,
        vector_store=None,
    )

    await svc.execute(RAGQueryRequest(query="Tata Motors valuation", country="IN"))
    assert market.summary_calls == ["TMPV.NS"]
    assert market.quote_calls == ["TMPV.NS"]
    user_prompt, _ = llm.captured_prompts[0]
    assert "[Market Data] Real-Time Market Quote for Tata Motors (TMPV.NS)" in user_prompt


# ---------------------------------------------------------------------------
# 5. Per-Citation Snippet Fallback & Scraper Timeout
# ---------------------------------------------------------------------------


def test_scraper_timeout_bumped_to_5_seconds():
    from app.core.config import Settings

    assert Settings.model_fields["SCRAPER_TIMEOUT_SECONDS"].default == 5.0
    assert Settings(_env_file=None).SCRAPER_TIMEOUT_SECONDS == 5.0


@pytest.mark.asyncio
async def test_per_citation_snippet_fallback_and_redirect_matching():
    await get_ttl_cache("search_results").clear()

    c1_good = SourceCitation(
        id=1,
        title="Long Body Source",
        url="https://good.example.com/article",
        snippet="Short snippet 1",
        domain="good.example.com",
    )
    c2_short_with_snippet = SourceCitation(
        id=2,
        title="Paywalled Source",
        url="https://short.example.com/article",
        snippet="Meaningful fallback snippet about Q3 operating margin expansion.",
        domain="short.example.com",
    )
    c3_failed_with_snippet = SourceCitation(
        id=3,
        title="Blocked Source",
        url="https://fail.example.com/article",
        snippet="Fallback snippet from blocked source covering capex guidance.",
        domain="fail.example.com",
    )
    c4_short_empty_snippet = SourceCitation(
        id=4,
        title="No Snippet Short",
        url="https://shortnosnip.example.com/article",
        snippet="",
        domain="shortnosnip.example.com",
    )
    c5_redirected = SourceCitation(
        id=5,
        title="Redirected Source",
        url="https://orig.example.com/go",
        snippet="Redirect fallback snippet",
        domain="orig.example.com",
    )

    class RedirectDoc(ScrapedDocument):
        final_url: Optional[str] = None

    docs = {
        "https://good.example.com/article": ScrapedDocument(
            url="https://good.example.com/article",
            title="Long Body",
            content="A" * 150,
            success=True,
        ),
        "https://short.example.com/article": ScrapedDocument(
            url="https://short.example.com/article",
            title="Paywalled",
            content="Subscribe now",  # < 100 chars -> replaced cleanly by Title + Snippet
            success=True,
        ),
        "https://fail.example.com/article": ScrapedDocument(
            url="https://fail.example.com/article",
            title="Blocked",
            content="",
            success=False,
            error="403 Forbidden",
        ),
        "https://shortnosnip.example.com/article": ScrapedDocument(
            url="https://shortnosnip.example.com/article",
            title="Short No Snip",
            content="Short retained body under 100 chars",
            success=True,
        ),
        "https://orig.example.com/go": RedirectDoc(
            url="https://dest.example.com/final-article",
            final_url="https://orig.example.com/go",
            title="Final Redirected",
            content="Redirected full body content " * 10,
            success=True,
        ),
    }

    analysis = QueryAnalysisResult(
        is_financial=True,
        query_intent="fundamentals",
        search_timelimit="y",
        sub_queries=["q1", "q2", "q3"],
    )
    svc = WebRAGService(
        llm_client=RecordingLLM(analysis),
        search_engine=RecordingSearchEngine(
            citations=[c1_good, c2_short_with_snippet, c3_failed_with_snippet, c4_short_empty_snippet, c5_redirected]
        ),
        scraper=StubRichScraper(docs_by_url=docs),
        market_client=RecordingMarketClient(),
        vector_store=None,
    )

    res = await svc.execute(
        RAGQueryRequest(query="operating margin expansion capex", country="IN"),
        debug=True,
        retrieval_only=True,
    )

    # scrape_success_count preserves count of docs with doc.success and doc.content (c1, c2, c4, c5 = 4)
    assert res.stage_timings.scrape_success_count == 4

    passages = svc._build_passages_with_fallback(
        [c1_good, c2_short_with_snippet, c3_failed_with_snippet, c4_short_empty_snippet, c5_redirected],
        [docs[u] for u in [c1_good.url, c2_short_with_snippet.url, c3_failed_with_snippet.url, c4_short_empty_snippet.url, c5_redirected.url]],
    )
    by_url = {p.source.url: [x.text for x in passages if x.source.url == p.source.url] for p in passages}

    assert by_url[c1_good.url] == ["A" * 150]
    # < 100 chars replaced (not duplicated) by Title + Snippet
    assert by_url[c2_short_with_snippet.url] == [
        "Title: Paywalled Source\nMeaningful fallback snippet about Q3 operating margin expansion."
    ]
    assert by_url[c3_failed_with_snippet.url] == [
        "Title: Blocked Source\nFallback snippet from blocked source covering capex guidance."
    ]
    assert by_url[c4_short_empty_snippet.url] == ["Short retained body under 100 chars"]
    assert by_url[c5_redirected.url] == [("Redirected full body content " * 10).strip()]


# ---------------------------------------------------------------------------
# 6. Lightweight Structural Assertions for Frontend & Vercel Wave 1 Fixes
# ---------------------------------------------------------------------------


def test_frontend_and_vercel_wave1_structural_contracts():
    import json

    md_text = (REPO_ROOT / "frontend/src/components/common/MarkdownRenderer.tsx").read_text(encoding="utf-8")
    assert "defaultUrlTransform" in md_text
    assert "/^cite:\\d+$/.test(url)" in md_text
    assert "defaultUrlTransform(source.url" in md_text
    assert "urlTransform={(url) => url}" not in md_text

    dr_text = (REPO_ROOT / "frontend/src/components/research/DeepResearchView.tsx").read_text(encoding="utf-8")
    assert "'TMPV.NS'" in dr_text
    assert "'TATAMOTORS.NS'" not in dr_text

    vercel_cfg = json.loads((REPO_ROOT / "frontend/vercel.json").read_text(encoding="utf-8"))
    assert vercel_cfg["ignoreCommand"] == "git diff --quiet HEAD^ HEAD -- ."
    headers_by_source = {entry["source"]: {h["key"]: h["value"] for h in entry["headers"]} for entry in vercel_cfg["headers"]}
    assert headers_by_source["/"]["Cache-Control"] == "no-cache"
    assert headers_by_source["/index.html"]["Cache-Control"] == "no-cache"
    assert "immutable" in headers_by_source["/assets/(.*)"]["Cache-Control"]
    root_sec = headers_by_source["/(.*)"]
    assert "frame-src 'self' blob:" in root_sec["Content-Security-Policy"]
    assert root_sec["X-Content-Type-Options"] == "nosniff"
    assert root_sec["X-Frame-Options"] == "DENY"
    assert root_sec["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "Permissions-Policy" in root_sec

    api_ts = (REPO_ROOT / "frontend/src/lib/api.ts").read_text(encoding="utf-8")
    assert "signal?: AbortSignal" in api_ts
    assert "{ signal }" in api_ts

    app_tsx = (REPO_ROOT / "frontend/src/App.tsx").read_text(encoding="utf-8")
    assert "CACHE_VERSION = 2" in app_tsx
    assert "CACHE_TTL_MS = 2 * 60 * 60 * 1000" in app_tsx
    assert "dashboardAbortRef" in app_tsx
    assert "dashboardRequestSeqRef" in app_tsx
    assert "if (newCountry === country) return;" in app_tsx
    # handleSelectCountry should not invoke loadDashboard directly (only useEffect fetches on country switch)
    select_country_block = app_tsx.split("const handleSelectCountry")[1].split("};")[0]
    assert "loadDashboard(" not in select_country_block
