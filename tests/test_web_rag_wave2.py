"""
Wave 2 Acceptance & Integration Tests for WebRAGService Orchestration:
- #6 effective_query & condensed chat_history continuity
- #7 Multi-ticker concurrent market data
- #8 Lightweight CRAG quality gate & seen_urls TTL cache-hit safety
- #9 Parallel filings_vault enrichment
- #11 Contiguous 1..K post-rerank citation re-indexing & single event: sources emission
- #12 query_intent propagation to pre_filter_citations
- #17 Semantic cache domain gating (>= 3 unique domains) & intent-scoped lookup
- #23 event: market_data SSE emission
"""

import asyncio
import shutil
import tempfile
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple, Type, TypeVar

import pytest
from pydantic import BaseModel

from app.core.cache import get_ttl_cache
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
from app.infrastructure.vector_store.lance_store import LanceVectorStore
from app.services.reranker import FreshnessReranker
from app.services.web_rag import WebRAGService

T = TypeVar("T", bound=BaseModel)


# ---------------------------------------------------------------------------
# Shared Stubs
# ---------------------------------------------------------------------------


class RecordingWave2LLM(LLMClient):
    def __init__(self, analysis: QueryAnalysisResult):
        self.analysis = analysis
        self.prompts: List[Tuple[str, Optional[str]]] = []

    async def generate_stream(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None
    ) -> AsyncIterator[str]:
        self.prompts.append((prompt, system_prompt))
        yield "Grounded analysis [Market Data] [Filing Vault] [1]."

    async def generate_text(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None
    ) -> str:
        self.prompts.append((prompt, system_prompt))
        return "Grounded summary."

    async def generate_structured(
        self, prompt: str, response_schema: Type[T], system_prompt: Optional[str] = None
    ) -> T:
        return self.analysis  # type: ignore[return-value]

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
        return [[0.5] * 768 for _ in texts]


class MultiMarketClient(MarketDataClient):
    def __init__(
        self,
        summaries: Optional[Dict[str, StockFinancialSummary]] = None,
        quotes: Optional[Dict[str, StockQuote]] = None,
    ):
        self.summaries = summaries or {}
        self.quotes = quotes or {}
        self.summary_calls: List[str] = []
        self.quote_calls: List[str] = []

    async def get_financial_summary(self, ticker: str) -> Optional[StockFinancialSummary]:
        self.summary_calls.append(ticker)
        return self.summaries.get(ticker)

    async def get_quote(self, ticker: str) -> Optional[StockQuote]:
        self.quote_calls.append(ticker)
        return self.quotes.get(ticker)

    async def get_quotes_batch(self, tickers: List[str]) -> List[StockQuote]:
        return []

    async def get_market_indices(self, country: str = "IN") -> List:
        return []

    async def get_top_movers(self, country: str = "IN") -> dict:
        return {"gainers": [], "losers": []}

    async def get_fundamentals(self, ticker: str) -> Optional[StockFundamentals]:
        return None

    async def resolve_ticker(self, query: str) -> Optional[str]:
        return query


class ScriptedSearchEngine(SearchEngine):
    def __init__(
        self,
        initial_citations: Optional[List[SourceCitation]] = None,
        corrective_citations: Optional[List[SourceCitation]] = None,
    ):
        self.initial_citations = initial_citations or []
        self.corrective_citations = corrective_citations or []
        self.calls: List[Tuple[str, str, Optional[str]]] = []
        self._slot_calls = 0

    async def search(
        self, query: str, max_results: int = 5, country: str = "IN", timelimit: Optional[str] = None
    ) -> List[SourceCitation]:
        self.calls.append(("web", query, timelimit))
        self._slot_calls += 1
        # First 3 slot calls return initial_citations; subsequent corrective call returns corrective_citations
        if self._slot_calls <= 3 and self.initial_citations:
            return list(self.initial_citations)
        return list(self.corrective_citations or self.initial_citations)

    async def search_news(
        self, query: str, max_results: int = 5, country: str = "IN", timelimit: Optional[str] = None
    ) -> List[SourceCitation]:
        self.calls.append(("news", query, timelimit))
        self._slot_calls += 1
        if self._slot_calls <= 3 and self.initial_citations:
            return list(self.initial_citations)
        return list(self.corrective_citations or self.initial_citations)


class StubScraper(WebScraper):
    def __init__(self, docs_by_url: Optional[Dict[str, ScrapedDocument]] = None):
        self.docs_by_url = docs_by_url or {}

    async def scrape(self, url: str) -> ScrapedDocument:
        if url in self.docs_by_url:
            return self.docs_by_url[url]
        return ScrapedDocument(
            url=url,
            title="Financial Article",
            content="Detailed financial revenue, profit, operating margin, and balance sheet coverage. " * 4,
            published_date="2026-12-01",
            success=True,
        )

    async def scrape_many(self, urls: List[str]) -> List[ScrapedDocument]:
        return [await self.scrape(u) for u in urls]


@pytest.fixture
def temp_lancedb_dir():
    temp_dir = tempfile.mkdtemp(prefix="marketmind_w2_test_")
    yield temp_dir
    shutil.rmtree(temp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 1. #6 effective_query & Condensed chat_history Continuity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web_rag_uses_reformulated_query_and_condenses_chat_history():
    await get_ttl_cache("search_results").clear()

    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_ticker="TMPV.NS",
        company_name="Tata Motors",
        query_intent="fundamentals",
        search_timelimit="y",
        sub_queries=["Tata Motors debt news", "Tata Motors debt free cash flow", "Tata Motors balance sheet"],
        reformulated_query="Tata Motors net automotive debt and free cash flow analysis",
    )
    llm = RecordingWave2LLM(analysis)
    citations = [
        SourceCitation(
            id=1,
            title="Tata Motors Debt Reduction",
            url="https://reuters.com/tata-debt",
            snippet="Tata Motors net automotive debt and free cash flow analysis.",
            publication_date="2026-11-20",
            domain="reuters.com",
        ),
        SourceCitation(
            id=2,
            title="Tata Motors Cash Flow",
            url="https://livemint.com/tata-fcf",
            snippet="Tata Motors free cash flow and balance sheet deleveraging.",
            publication_date="2026-11-22",
            domain="livemint.com",
        ),
    ]
    docs = {
        c.url: ScrapedDocument(
            url=c.url,
            title=c.title,
            content="Tata Motors net automotive debt dropped sharply supported by strong free cash flow.",
            published_date=c.publication_date,
            success=True,
        )
        for c in citations
    }

    class SpyReranker(FreshnessReranker):
        def __init__(self):
            super().__init__()
            self.prefilter_queries: List[Tuple[str, Optional[str]]] = []
            self.rerank_queries: List[Tuple[str, Optional[str]]] = []

        def pre_filter_citations(self, query, citations, top_k=12, query_intent=None):
            self.prefilter_queries.append((query, query_intent))
            return super().pre_filter_citations(query, citations, top_k=top_k, query_intent=query_intent)

        def rerank(self, query, passages, top_k=5, max_per_domain=2, query_intent=None):
            self.rerank_queries.append((query, query_intent))
            return super().rerank(query, passages, top_k=top_k, max_per_domain=max_per_domain, query_intent=query_intent)

    spy_reranker = SpyReranker()
    svc = WebRAGService(
        llm_client=llm,
        search_engine=ScriptedSearchEngine(initial_citations=citations),
        scraper=StubScraper(docs_by_url=docs),
        market_client=MultiMarketClient(),
        vector_store=None,
    )
    svc.reranker = spy_reranker

    long_content = "X" * 500
    chat_history = [
        {"role": "user", "content": "Old turn 1 should be dropped"},
        {"role": "assistant", "content": "Old turn 2 should be dropped"},
        {"role": "user", "content": "Tell me about Tata Motors Q2 earnings"},
        {"role": "assistant", "content": long_content},
        {"role": "user", "content": "How is JLR performing?"},
        {"role": "assistant", "content": "JLR EBIT margins expanded to 8.5%."},
    ]

    await svc.execute(
        RAGQueryRequest(query="what about its debt?", country="IN"),
        chat_history=chat_history,
    )

    assert spy_reranker.prefilter_queries[0] == ("Tata Motors net automotive debt and free cash flow analysis", "fundamentals")
    assert spy_reranker.rerank_queries[0] == ("Tata Motors net automotive debt and free cash flow analysis", "fundamentals")

    user_prompt, _ = llm.prompts[0]
    assert "Question: Tata Motors net automotive debt and free cash flow analysis" in user_prompt
    assert "Recent Conversation Context:" in user_prompt
    assert "Old turn 1 should be dropped" not in user_prompt
    assert "Old turn 2 should be dropped" not in user_prompt
    assert "Tell me about Tata Motors Q2 earnings" in user_prompt
    assert "JLR EBIT margins expanded to 8.5%." in user_prompt
    assert ("X" * 401) not in user_prompt  # 400-char per-message cap enforced


# ---------------------------------------------------------------------------
# 2. #7 & #23 Multi-Ticker Concurrent Market Data & SSE market_data Emission
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web_rag_multi_ticker_concurrent_market_data_and_sse_event():
    await get_ttl_cache("search_results").clear()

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
        returns_pct={"1Y": 12.4, "2Y": 24.1},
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

    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_tickers=["TCS.NS", "INFY.NS"],
        company_name="TCS vs Infosys",
        requires_market_data=True,
        query_intent="comparison",
        search_timelimit="y",
        sub_queries=["TCS vs Infosys news", "TCS vs Infosys margins", "TCS vs Infosys valuation"],
    )
    llm = RecordingWave2LLM(analysis)
    market = MultiMarketClient(
        summaries={"TCS.NS": tcs_summary},  # INFY.NS summary=None -> falls back to get_quote
        quotes={"INFY.NS": infy_quote},
    )
    citations = [
        SourceCitation(id=1, title="TCS Q3 Results", url="https://livemint.com/tcs", snippet="TCS revenue growth", domain="livemint.com"),
        SourceCitation(id=2, title="Infosys Q3 Results", url="https://reuters.com/infy", snippet="Infosys margin outlook", domain="reuters.com"),
    ]
    docs = {
        "https://livemint.com/tcs": ScrapedDocument(url="https://livemint.com/tcs", title="TCS", content="TCS revenue and operating margin trends.", success=True),
        "https://reuters.com/infy": ScrapedDocument(url="https://reuters.com/infy", title="Infosys", content="Infosys revenue and margin guidance.", success=True),
    }

    svc = WebRAGService(
        llm_client=llm,
        search_engine=ScriptedSearchEngine(initial_citations=citations),
        scraper=StubScraper(docs_by_url=docs),
        market_client=market,
        vector_store=None,
    )

    events = [ev async for ev in svc.stream(RAGQueryRequest(query="Compare TCS vs Infosys", country="IN"))]
    event_names = [e.event for e in events]

    assert set(market.summary_calls) == {"TCS.NS", "INFY.NS"}
    assert market.quote_calls == ["INFY.NS"]

    assert "sources" in event_names
    assert "market_data" in event_names
    src_idx = event_names.index("sources")
    mkt_idx = event_names.index("market_data")
    assert mkt_idx == src_idx + 1

    mkt_payload = events[mkt_idx].data
    assert "quotes" in mkt_payload and len(mkt_payload["quotes"]) == 2
    q_tcs, q_infy = mkt_payload["quotes"]
    assert q_tcs["ticker"] == "TCS.NS"
    assert q_tcs["market_cap"] == 15000000000000
    assert q_tcs["pe_ratio"] == 29.5
    assert q_tcs["returns_pct"] == {"1Y": 12.4, "2Y": 24.1}
    assert q_infy["ticker"] == "INFY.NS"
    assert q_infy["pe_ratio"] == 27.2
    assert q_infy["returns_pct"] == {}

    user_prompt, _ = llm.prompts[0]
    assert "Tata Consultancy Services (TCS.NS)" in user_prompt
    assert "Infosys (INFY.NS)" in user_prompt


# ---------------------------------------------------------------------------
# 3. #9 Parallel Filings Vault Enrichment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web_rag_parallel_filings_vault_enrichment(temp_lancedb_dir):
    await get_ttl_cache("search_results").clear()

    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_tickers=["TMPV.NS", "TMCV.NS"],
        company_name="Tata Motors",
        query_intent="fundamentals",
        search_timelimit="y",
        sub_queries=["Tata Motors IND-AS 116", "Tata Motors lease liabilities", "Tata Motors debt"],
    )
    llm = RecordingWave2LLM(analysis)
    store = LanceVectorStore(llm_client=llm, db_uri=temp_lancedb_dir)

    await store.add_filing_chunks(
        chunks=[
            {"page_number": 12, "text": "In Q2 FY27, lease liabilities under IND-AS 116 stood at INR 8,420 crore."},
            {"page_number": 18, "text": "Consolidated free cash flow remained positive at INR 11,200 crore."},
        ],
        metadata={
            "doc_id": "tata-q2-fy27",
            "ticker": "TATAMOTORS.NS",
            "title": "Tata Motors Q2 FY27 Filing",
            "doc_type": "quarterly_report",
            "fiscal_year": 2027,
        },
    )

    citations = [
        SourceCitation(id=1, title="Tata Motors Filing Coverage", url="https://moneycontrol.com/tata", snippet="Tata Motors Q2 FY27 results", domain="moneycontrol.com"),
        SourceCitation(id=2, title="Tata Motors Debt Note", url="https://reuters.com/tata", snippet="Tata Motors IND-AS 116 lease note", domain="reuters.com"),
    ]
    docs = {
        c.url: ScrapedDocument(
            url=c.url,
            title=c.title,
            content="Tata Motors reported Q2 FY27 performance and IND-AS 116 disclosures.",
            success=True,
        )
        for c in citations
    }

    svc = WebRAGService(
        llm_client=llm,
        search_engine=ScriptedSearchEngine(initial_citations=citations),
        scraper=StubScraper(docs_by_url=docs),
        market_client=MultiMarketClient(),
        vector_store=store,
    )

    res = await svc.execute(
        RAGQueryRequest(query="Tata Motors Q2 FY27 IND-AS 116 lease liabilities", country="IN"),
        debug=True,
    )

    assert res.stage_timings is not None
    assert res.stage_timings.vault_passages_count >= 1
    assert res.stage_timings.vault_passages_count <= 4

    user_prompt, system_prompt = llm.prompts[0]
    assert "[Filing Vault: Tata Motors Q2 FY27 Filing | Ticker: TATAMOTORS.NS | FY: 2027 | Page:" in user_prompt
    assert "IND-AS 116" in user_prompt
    assert "[Filing Vault]" in system_prompt


# ---------------------------------------------------------------------------
# 4. #8 Lightweight CRAG Quality Gate & TTL Search Cache seen_urls Safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web_rag_crag_triggers_on_one_sided_comparison_and_preserves_retrieval_only():
    await get_ttl_cache("search_results").clear()

    # One-sided initial retrieval: only TCS is mentioned, INFY is completely absent
    initial = [
        SourceCitation(
            id=1,
            title="TCS Q3 Margin Beat",
            url="https://livemint.com/tcs-only",
            snippet="TCS delivered 25% operating margin in Q3.",
            publication_date="2026-12-01",
            domain="livemint.com",
        )
    ]
    corrective = [
        SourceCitation(
            id=1,
            title="TCS Q3 Margin Beat",
            url="https://livemint.com/tcs-only",  # duplicate URL should be skipped
            snippet="Duplicate",
            domain="livemint.com",
        ),
        SourceCitation(
            id=2,
            title="Infosys FY26 Revenue Guidance & Margin",
            url="https://reuters.com/infosys-guidance",
            snippet="Infosys raised FY26 revenue growth guidance with strong deal TCV.",
            publication_date="2026-12-01",
            domain="reuters.com",
        ),
    ]
    docs = {
        "https://livemint.com/tcs-only": ScrapedDocument(
            url="https://livemint.com/tcs-only",
            title="TCS Q3 Margin Beat",
            content="TCS posted steady revenue growth and industry-leading operating margins.",
            success=True,
        ),
        "https://reuters.com/infosys-guidance": ScrapedDocument(
            url="https://reuters.com/infosys-guidance",
            title="Infosys FY26 Revenue Guidance & Margin",
            content="Infosys revenue growth accelerated and profit margins remained resilient.",
            success=True,
        ),
    }

    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_tickers=["TCS.NS", "INFY.NS"],
        company_name="TCS vs Infosys",
        query_intent="comparison",
        search_timelimit="y",
        sub_queries=["TCS vs Infosys news", "TCS vs Infosys margins", "TCS vs Infosys valuation"],
    )

    # 1. retrieval_only=True MUST NOT trigger CRAG
    search_ret = ScriptedSearchEngine(initial_citations=initial, corrective_citations=corrective)
    svc_ret = WebRAGService(
        llm_client=RecordingWave2LLM(analysis),
        search_engine=search_ret,
        scraper=StubScraper(docs_by_url=docs),
        market_client=MultiMarketClient(),
        vector_store=None,
    )
    res_ret = await svc_ret.execute(
        RAGQueryRequest(query="Compare TCS vs Infosys margins", country="IN"),
        debug=True,
        retrieval_only=True,
    )
    assert res_ret.stage_timings.crag_triggered is False
    assert len(search_ret.calls) == 3

    # 2. Full run (retrieval_only=False) with TTL search cache hit -> CRAG triggers safely without NameError on seen_urls!
    search_full = ScriptedSearchEngine(initial_citations=[], corrective_citations=corrective)
    svc_full = WebRAGService(
        llm_client=RecordingWave2LLM(analysis),
        search_engine=search_full,
        scraper=StubScraper(docs_by_url=docs),
        market_client=MultiMarketClient(),
        vector_store=None,
    )
    res_full = await svc_full.execute(
        RAGQueryRequest(query="Compare TCS vs Infosys margins", country="IN"),
        debug=True,
        retrieval_only=False,
    )
    assert res_full.stage_timings.search_cache_hit is True
    assert res_full.stage_timings.crag_triggered is True
    assert res_full.stage_timings.crag_ms >= 0.0
    assert len(search_full.calls) == 1
    kind, corr_q, corr_tl = search_full.calls[0]
    assert kind == "web"
    assert corr_tl == "all"  # broadened from "y" -> "all"
    assert "comparison" in corr_q.lower()
    assert {s.url for s in res_full.sources} == {
        "https://livemint.com/tcs-only",
        "https://reuters.com/infosys-guidance",
    }

    # 3. 2 unique sources both mentioning only TCS -> entity coverage gate triggers CRAG!
    await get_ttl_cache("search_results").clear()
    two_tcs_initial = [
        initial[0],
        SourceCitation(
            id=2,
            title="TCS Deal Pipeline Strong",
            url="https://moneycontrol.com/tcs-deals",
            snippet="TCS order book and margin outlook.",
            publication_date="2026-12-01",
            domain="moneycontrol.com",
        ),
    ]
    docs_two = dict(docs)
    docs_two["https://moneycontrol.com/tcs-deals"] = ScrapedDocument(
        url="https://moneycontrol.com/tcs-deals",
        title="TCS Deal Pipeline Strong",
        content="TCS deal wins and operating margins improved steadily.",
        success=True,
    )
    search_entity = ScriptedSearchEngine(initial_citations=two_tcs_initial, corrective_citations=corrective)
    svc_entity = WebRAGService(
        llm_client=RecordingWave2LLM(analysis),
        search_engine=search_entity,
        scraper=StubScraper(docs_by_url=docs_two),
        market_client=MultiMarketClient(),
        vector_store=None,
    )
    res_entity = await svc_entity.execute(
        RAGQueryRequest(query="Compare TCS vs Infosys margins", country="IN"),
        debug=True,
        retrieval_only=False,
    )
    assert res_entity.stage_timings.crag_triggered is True
    assert "https://reuters.com/infosys-guidance" in {s.url for s in res_entity.sources}


# ---------------------------------------------------------------------------
# 5. #11 Contiguous 1..K Post-Rerank Citation Re-indexing & Single Sources Event
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web_rag_post_rerank_contiguous_sources_and_single_emission():
    await get_ttl_cache("search_results").clear()

    # c1 has irrelevant text so reranker drops/ranks it below c2 and c3; c2 & c3 have IDs 2 & 3 before rerank
    citations = [
        SourceCitation(id=1, title="Off-topic", url="https://example.com/irrelevant", snippet="Unrelated story", domain="example.com"),
        SourceCitation(id=2, title="Reliance Retail Expansion", url="https://reuters.com/rel-retail/", snippet="Reliance revenue EBITDA", domain="reuters.com"),
        SourceCitation(id=3, title="Reliance Jio ARPU", url="https://livemint.com/rel-jio", snippet="Reliance Jio EBITDA growth", domain="livemint.com"),
    ]
    docs = {
        "https://example.com/irrelevant": ScrapedDocument(
            url="https://example.com/irrelevant",
            title="Off-topic",
            content="Weather and sports update with zero company details.",
            success=True,
        ),
        "https://reuters.com/rel-retail/": ScrapedDocument(
            url="https://reuters.com/rel-retail/",
            title="Reliance Retail Expansion",
            content=("Reliance EBITDA margin and revenue growth accelerated in retail. " * 20).strip(),
            success=True,
        ),
        "https://livemint.com/rel-jio": ScrapedDocument(
            url="https://livemint.com/rel-jio",
            title="Reliance Jio ARPU",
            content="Reliance Jio EBITDA and revenue expanded on tariff hikes.",
            success=True,
        ),
    }

    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_ticker="RELIANCE.NS",
        company_name="Reliance",
        query_intent="fundamentals",
        search_timelimit="y",
        sub_queries=["Reliance news", "Reliance EBITDA", "Reliance revenue"],
    )
    llm = RecordingWave2LLM(analysis)

    class Top2Reranker(FreshnessReranker):
        def rerank(self, query, passages, top_k=5, max_per_domain=2, query_intent=None):
            return super().rerank(query, passages, top_k=2, max_per_domain=max_per_domain, query_intent=query_intent)

    svc = WebRAGService(
        llm_client=llm,
        search_engine=ScriptedSearchEngine(initial_citations=citations),
        scraper=StubScraper(docs_by_url=docs),
        market_client=MultiMarketClient(),
        vector_store=None,
    )
    svc.reranker = Top2Reranker()

    events = [
        ev
        async for ev in svc.stream(
            RAGQueryRequest(query="Reliance EBITDA revenue", country="IN"),
            debug=True,
        )
    ]

    sources_events = [e for e in events if e.event == "sources"]
    assert len(sources_events) == 1
    emitted_sources = sources_events[0].data["sources"]
    assert [s["id"] for s in emitted_sources] == list(range(1, len(emitted_sources) + 1))
    assert all("irrelevant" not in s["url"] for s in emitted_sources)

    user_prompt, _ = llm.prompts[0]
    for s in emitted_sources:
        assert f"[Source {s['id']}]:" in user_prompt


# ---------------------------------------------------------------------------
# 6. #17 Semantic Cache Domain Gating (>= 3 Unique Domains) & Intent Scoping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web_rag_semantic_cache_domain_gating_and_intent_scoping():
    await get_ttl_cache("search_results").clear()

    class SpyVectorStore:
        def __init__(self):
            self.query_calls: List[Dict[str, Any]] = []
            self.add_calls: List[Dict[str, Any]] = []

        async def query_news_cache(
            self,
            query: str,
            min_timestamp: float,
            ticker: Optional[str] = None,
            top_k: int = 5,
            max_distance: float = 0.10,
            query_intent: Optional[str] = None,
        ) -> List[Dict[str, Any]]:
            self.query_calls.append(
                {
                    "query": query,
                    "ticker": ticker,
                    "max_distance": max_distance,
                    "query_intent": query_intent,
                }
            )
            return []

        async def add_news_passages(
            self,
            passages: List[Dict[str, Any]],
            ticker: Optional[str] = None,
            query_intent: Optional[str] = None,
            ttl_hours: Optional[float] = None,
        ) -> int:
            self.add_calls.append(
                {
                    "passages": passages,
                    "ticker": ticker,
                    "query_intent": query_intent,
                }
            )
            return len(passages)

    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_ticker="NVDA",
        company_name="Nvidia",
        query_intent="financial_trend",
        search_timelimit="y",
        sub_queries=["Nvidia news", "Nvidia revenue", "Nvidia margins"],
    )

    # 1. Only 2 unique domains -> semantic cache write MUST be skipped
    two_domain_citations = [
        SourceCitation(id=1, title="Nvidia A", url="https://reuters.com/nvda-1", snippet="Nvidia revenue", domain="reuters.com"),
        SourceCitation(id=2, title="Nvidia B", url="https://cnbc.com/nvda-2", snippet="Nvidia margin", domain="cnbc.com"),
    ]
    two_domain_docs = {
        c.url: ScrapedDocument(url=c.url, title=c.title, content="Nvidia revenue and profit growth trajectory.", success=True)
        for c in two_domain_citations
    }
    spy_store_2 = SpyVectorStore()
    svc_2 = WebRAGService(
        llm_client=RecordingWave2LLM(analysis),
        search_engine=ScriptedSearchEngine(initial_citations=two_domain_citations),
        scraper=StubScraper(docs_by_url=two_domain_docs),
        market_client=MultiMarketClient(),
        vector_store=spy_store_2,  # type: ignore[arg-type]
    )
    await svc_2.execute(RAGQueryRequest(query="Nvidia revenue growth trajectory", country="US"))
    await asyncio.sleep(0)  # let any scheduled tasks run

    from app.core.config import get_settings
    expected_max_dist = max(0.0, 1.0 - get_settings().SEMANTIC_CACHE_SIMILARITY_THRESHOLD)
    assert len(spy_store_2.query_calls) == 1
    assert spy_store_2.query_calls[0]["query_intent"] == "financial_trend"
    assert spy_store_2.query_calls[0]["max_distance"] == pytest.approx(expected_max_dist, abs=1e-6)
    assert len(spy_store_2.add_calls) == 0  # Gated out because < 3 unique domains!

    # 2. 3 unique domains -> semantic cache write MUST be dispatched with ticker & query_intent
    await get_ttl_cache("search_results").clear()
    three_domain_citations = two_domain_citations + [
        SourceCitation(id=3, title="Nvidia C", url="https://livemint.com/nvda-3", snippet="Nvidia AI chips", domain="livemint.com"),
    ]
    three_domain_docs = {
        c.url: ScrapedDocument(url=c.url, title=c.title, content="Nvidia revenue and profit growth trajectory.", success=True)
        for c in three_domain_citations
    }
    spy_store_3 = SpyVectorStore()
    svc_3 = WebRAGService(
        llm_client=RecordingWave2LLM(analysis),
        search_engine=ScriptedSearchEngine(initial_citations=three_domain_citations),
        scraper=StubScraper(docs_by_url=three_domain_docs),
        market_client=MultiMarketClient(),
        vector_store=spy_store_3,  # type: ignore[arg-type]
    )
    await svc_3.execute(RAGQueryRequest(query="Nvidia revenue growth trajectory", country="US"))
    await asyncio.sleep(0.05)

    assert len(spy_store_3.add_calls) == 1
    assert spy_store_3.add_calls[0]["ticker"] == "NVDA"
    assert spy_store_3.add_calls[0]["query_intent"] == "financial_trend"
