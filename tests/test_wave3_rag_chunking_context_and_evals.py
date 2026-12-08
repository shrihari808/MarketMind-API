"""
Wave 3 Milestone M2 Acceptance & Unit Tests:
- #14 Shared structural & table-aware chunking wired into LanceVectorStore, DocumentVaultService, WebRAGService
- #13 Deterministic contextual chunk headers in WebRAGService (before reranking & LanceDB cache)
      and DocumentVaultService (including ENABLE_CONTEXTUAL_FILING_SUMMARIES & graceful fallback)
- #13 CRAG entity-coverage gate strips injected contextual headers
- #18 Post-generation citation validation, market_data_grounded, abstention_detected in RAGStageTimings
- #18 Expanded evals/stratified_queries.json with financial_trend_and_demerger stratum
"""

import asyncio
import json
import logging
import shutil
import tempfile
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple, Type, TypeVar

import pytest
from pydantic import BaseModel

from app.core.cache import get_ttl_cache
from app.core.config import get_settings
from app.domain.interfaces.llm import LLMClient
from app.domain.interfaces.market import MarketDataClient
from app.domain.interfaces.scraper import WebScraper
from app.domain.interfaces.search import SearchEngine
from app.domain.schemas.market import StockFundamentals, StockQuote
from app.domain.schemas.rag import (
    QueryAnalysisResult,
    RAGQueryRequest,
    ScrapedDocument,
    SourceCitation,
)
from app.infrastructure.vector_store.lance_store import LanceVectorStore
from app.services.filings_vault import DocumentVaultService
from app.services.reranker import FreshnessReranker
from app.services.web_rag import WebRAGService

T = TypeVar("T", bound=BaseModel)
REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Shared Stubs
# ---------------------------------------------------------------------------


class StubM2LLM(LLMClient):
    def __init__(
        self,
        analysis: Optional[QueryAnalysisResult] = None,
        stream_tokens: Optional[List[str]] = None,
        summary_response: str = "Covers Q3 revenue growth and operating margin trends.",
        fail_generate_text: bool = False,
    ):
        self.analysis = analysis or QueryAnalysisResult(is_financial=True)
        self.stream_tokens = stream_tokens if stream_tokens is not None else ["Revenue grew [1] with [Market Data]."]
        self.summary_response = summary_response
        self.fail_generate_text = fail_generate_text
        self.generate_text_calls: List[str] = []

    async def generate_stream(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None
    ) -> AsyncIterator[str]:
        for tok in self.stream_tokens:
            yield tok

    async def generate_text(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None
    ) -> str:
        self.generate_text_calls.append(prompt)
        if self.fail_generate_text:
            raise RuntimeError("Simulated Flash-Lite summary failure")
        return self.summary_response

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


class StubMarketClient(MarketDataClient):
    def __init__(self, quote: Optional[StockQuote] = None):
        self.quote = quote

    async def get_quote(self, ticker: str) -> Optional[StockQuote]:
        return self.quote

    async def get_quotes_batch(self, tickers: List[str]) -> List[StockQuote]:
        return []

    async def get_market_indices(self, country: str = "IN") -> List:
        return []

    async def get_top_movers(self, country: str = "IN") -> dict:
        return {"gainers": [], "losers": []}

    async def get_fundamentals(self, ticker: str) -> Optional[StockFundamentals]:
        return None

    async def resolve_ticker(self, query: str) -> Optional[str]:
        return self.quote.ticker if self.quote else None


class ScriptedSearchEngine(SearchEngine):
    def __init__(
        self,
        initial_citations: Optional[List[SourceCitation]] = None,
        corrective_citations: Optional[List[SourceCitation]] = None,
    ):
        self.initial_citations = initial_citations or []
        self.corrective_citations = corrective_citations or []
        self._calls = 0

    async def search(
        self, query: str, max_results: int = 5, country: str = "IN", timelimit: Optional[str] = None
    ) -> List[SourceCitation]:
        self._calls += 1
        if self._calls <= 3 and self.initial_citations:
            return list(self.initial_citations)
        return list(self.corrective_citations or self.initial_citations)

    async def search_news(
        self, query: str, max_results: int = 5, country: str = "IN", timelimit: Optional[str] = None
    ) -> List[SourceCitation]:
        return await self.search(query, max_results=max_results, country=country, timelimit=timelimit)


class StubScraper(WebScraper):
    def __init__(self, docs_by_url: Optional[Dict[str, ScrapedDocument]] = None):
        self.docs_by_url = docs_by_url or {}

    async def scrape(self, url: str) -> ScrapedDocument:
        if url in self.docs_by_url:
            return self.docs_by_url[url]
        return ScrapedDocument(
            url=url,
            title="Stub Article",
            content="Detailed company revenue, operating margin, and balance sheet discussion. " * 4,
            published_date="2026-12-01",
            success=True,
        )

    async def scrape_many(self, urls: List[str]) -> List[ScrapedDocument]:
        return [await self.scrape(u) for u in urls]


@pytest.fixture
def temp_lancedb_dir():
    temp_dir = tempfile.mkdtemp(prefix="marketmind_w3_m2_")
    yield temp_dir
    shutil.rmtree(temp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 1. #14 Shared Structural & Table-Aware Chunking Wiring
# ---------------------------------------------------------------------------


def test_all_three_chunkers_preserve_markdown_table_headers_across_splits(temp_lancedb_dir):
    rows = "\n".join(
        f"| FY20{10 + i} | INR {1000 + i * 100} Cr | {15 + i % 5}.2% |"
        for i in range(18)
    )
    table_text = (
        "### Extracted Data Tables:\n"
        "| Fiscal Year | Revenue | Margin |\n"
        "| --- | --- | --- |\n"
        f"{rows}"
    )

    # 1. WebRAGService._chunk_text (word budget)
    web_chunks = WebRAGService._chunk_text(table_text, chunk_size=35, overlap=5)
    assert len(web_chunks) >= 2
    for idx, ch in enumerate(web_chunks):
        if idx > 0:
            lines = ch.splitlines()
            assert lines[0] == "| Fiscal Year | Revenue | Margin |"
            assert lines[1] == "| --- | --- | --- |"

    # 2. DocumentVaultService._chunk_text (word budget)
    vault_chunks = DocumentVaultService._chunk_text(table_text, chunk_size=35, overlap=5)
    assert len(vault_chunks) >= 2
    for idx, ch in enumerate(vault_chunks):
        if idx > 0:
            lines = ch.splitlines()
            assert lines[0] == "| Fiscal Year | Revenue | Margin |"
            assert lines[1] == "| --- | --- | --- |"

    # 3. LanceVectorStore._chunk_text (char budget)
    store = LanceVectorStore(llm_client=StubM2LLM(), db_uri=temp_lancedb_dir)
    lance_chunks = store._chunk_text(table_text, chunk_size=220, overlap=40)
    assert len(lance_chunks) >= 2
    for idx, ch in enumerate(lance_chunks):
        if idx > 0:
            lines = ch.splitlines()
            assert lines[0] == "| Fiscal Year | Revenue | Margin |"
            assert lines[1] == "| --- | --- | --- |"


# ---------------------------------------------------------------------------
# 2. #13 Web RAG Contextual Headers & CRAG Header Stripping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web_rag_contextual_headers_before_rerank_and_cache_and_crag_stripping():
    await get_ttl_cache("search_results").clear()

    # Verify _format_contextual_header formats with and without entity_label
    cit_sample = SourceCitation(
        id=1,
        title="Nvidia Q4 Data Center Surge",
        url="https://www.reuters.com/tech/nvda-q4",
        publication_date="2026-11-25",
    )
    with_entity = WebRAGService._format_contextual_header(cit_sample, entity_label="Nvidia (NVDA)")
    assert with_entity == "[Entity: Nvidia (NVDA) | Source: reuters.com | Published: 2026-11-25 | Title: Nvidia Q4 Data Center Surge]"
    without_entity = WebRAGService._format_contextual_header(cit_sample, entity_label=None)
    assert without_entity == "[Source: reuters.com | Published: 2026-11-25 | Title: Nvidia Q4 Data Center Surge]"
    assert WebRAGService._strip_contextual_header(f"{with_entity}\nBody content") == "Body content"

    class SpyReranker(FreshnessReranker):
        def __init__(self):
            super().__init__()
            self.seen_texts: List[str] = []

        def rerank(self, query, passages, top_k=5, max_per_domain=2, query_intent=None):
            self.seen_texts.extend(p.text for p in passages)
            return super().rerank(query, passages, top_k=top_k, max_per_domain=max_per_domain, query_intent=query_intent)

    class SpyVectorStore:
        def __init__(self):
            self.cached_batches: List[List[Dict[str, Any]]] = []

        async def query_news_cache(self, *args, **kwargs):
            return []

        async def add_news_passages(self, passages, ticker=None, query_intent=None, ttl_hours=None):
            self.cached_batches.append(list(passages))
            return len(passages)

    citations = [
        SourceCitation(id=1, title="Nvidia Margin Update", url="https://reuters.com/nvda-1", snippet="Nvidia margin", domain="reuters.com", publication_date="2026-12-01"),
        SourceCitation(id=2, title="Nvidia Blackwell Demand", url="https://cnbc.com/nvda-2", snippet="Nvidia revenue", domain="cnbc.com", publication_date="2026-12-02"),
        SourceCitation(id=3, title="Nvidia Cloud Capex", url="https://livemint.com/nvda-3", snippet="Nvidia AI chips", domain="livemint.com", publication_date="2026-12-03"),
    ]
    docs = {
        c.url: ScrapedDocument(
            url=c.url,
            title=c.title,
            content="Nvidia data center revenue and gross margin expanded significantly in Q4. " * 3,
            published_date=c.publication_date,
            success=True,
        )
        for c in citations
    }
    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_ticker="NVDA",
        company_name="Nvidia",
        query_intent="financial_trend",
        search_timelimit="y",
        sub_queries=["Nvidia news", "Nvidia revenue", "Nvidia margin"],
    )
    spy_reranker = SpyReranker()
    spy_store = SpyVectorStore()
    svc = WebRAGService(
        llm_client=StubM2LLM(analysis=analysis),
        search_engine=ScriptedSearchEngine(initial_citations=citations),
        scraper=StubScraper(docs_by_url=docs),
        market_client=StubMarketClient(),
        vector_store=spy_store,  # type: ignore[arg-type]
    )
    svc.reranker = spy_reranker

    res = await svc.execute(
        RAGQueryRequest(query="Nvidia data center revenue trend", country="US"),
        debug=True,
    )
    await asyncio.sleep(0.05)

    assert len(spy_reranker.seen_texts) == 3
    for txt in spy_reranker.seen_texts:
        assert txt.startswith("[Entity: Nvidia (NVDA) | Source: ")
        assert "| Published: 2026-12-" in txt

    assert len(spy_store.cached_batches) == 1
    for item in spy_store.cached_batches[0]:
        assert item["text"].startswith("[Entity: Nvidia (NVDA) | Source: ")

    assert res.selected_passages is not None
    assert all(p.text.startswith("[Entity: Nvidia (NVDA) | Source: ") for p in res.selected_passages)


@pytest.mark.asyncio
async def test_crag_entity_coverage_not_fooled_by_injected_contextual_headers():
    await get_ttl_cache("search_results").clear()

    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_tickers=["TCS.NS", "INFY.NS"],
        company_name="TCS vs Infosys",
        query_intent="comparison",
        search_timelimit="y",
        sub_queries=["TCS vs Infosys news", "TCS vs Infosys margin", "TCS vs Infosys growth"],
    )

    # Initial passages cover ONLY TCS in body/title, even though header injects "TCS vs Infosys (TCS.NS, INFY.NS)"
    initial = [
        SourceCitation(id=1, title="TCS Margin Beat", url="https://reuters.com/tcs-1", snippet="TCS operating margin", domain="reuters.com"),
        SourceCitation(id=2, title="TCS Deal Pipeline", url="https://livemint.com/tcs-2", snippet="TCS Q3 revenue", domain="livemint.com"),
    ]
    corrective = [
        SourceCitation(id=3, title="Infosys FY26 Revenue Guidance", url="https://cnbc.com/infy-1", snippet="Infosys margin outlook", domain="cnbc.com"),
    ]
    docs = {
        "https://reuters.com/tcs-1": ScrapedDocument(
            url="https://reuters.com/tcs-1",
            title="TCS Margin Beat",
            content="TCS posted resilient operating margins and steady BFSI revenue growth. " * 3,
            success=True,
        ),
        "https://livemint.com/tcs-2": ScrapedDocument(
            url="https://livemint.com/tcs-2",
            title="TCS Deal Pipeline",
            content="TCS deal wins remained healthy in North America and Europe. " * 3,
            success=True,
        ),
        "https://cnbc.com/infy-1": ScrapedDocument(
            url="https://cnbc.com/infy-1",
            title="Infosys FY26 Revenue Guidance",
            content="Infosys raised constant currency revenue guidance and expanded EBIT margin. " * 3,
            success=True,
        ),
    }

    svc = WebRAGService(
        llm_client=StubM2LLM(analysis=analysis),
        search_engine=ScriptedSearchEngine(initial_citations=initial, corrective_citations=corrective),
        scraper=StubScraper(docs_by_url=docs),
        market_client=StubMarketClient(),
        vector_store=None,
    )

    # Verify direct _evaluate_retrieval_quality also rejects header-masked one-sided passages
    one_sided_passages = svc._build_passages_with_fallback(
        initial,
        [docs[c.url] for c in initial],
        entity_label="TCS vs Infosys (TCS.NS, INFY.NS)",
        include_context_header=True,
    )
    for p in one_sided_passages:
        p.score = 1.0
    ok, reason = svc._evaluate_retrieval_quality(
        query="Compare TCS vs Infosys",
        analysis=analysis,
        passages=one_sided_passages,
        tickers=["TCS.NS", "INFY.NS"],
    )
    assert ok is False
    assert reason == "missing_entity:INFY.NS"

    # End-to-end stream triggers CRAG and corrective passages also receive contextual headers
    res = await svc.execute(
        RAGQueryRequest(query="Compare TCS vs Infosys margins", country="IN"),
        debug=True,
    )
    assert res.stage_timings is not None
    assert res.stage_timings.crag_triggered is True
    assert any("cnbc.com/infy-1" in s.url for s in res.sources)
    infy_passages = [p for p in (res.selected_passages or []) if p.source and "infy-1" in p.source.url]
    assert infy_passages
    assert infy_passages[0].text.startswith("[Entity: TCS vs Infosys (TCS.NS, INFY.NS) |")


# ---------------------------------------------------------------------------
# 3. #13 DocumentVaultService Filing Headers & Optional Flash-Lite Summaries
# ---------------------------------------------------------------------------


def test_document_vault_format_filing_header_variants():
    assert (
        DocumentVaultService._format_filing_header("nvda", "Nvidia 10-K", "10-k", 2025, "q4", 7)
        == "[NVDA | Nvidia 10-K | 10-k | FY2025 Q4 | Page 7]"
    )
    assert (
        DocumentVaultService._format_filing_header("TATAMOTORS.NS", "Annual Report", "annual_report", 2024, None, 1)
        == "[TATAMOTORS.NS | Annual Report | annual_report | FY2024 | Page 1]"
    )
    assert (
        DocumentVaultService._format_filing_header("TCS.NS", "Q2 Deck", "presentation", None, "q2", 3)
        == "[TCS.NS | Q2 Deck | presentation | Q2 | Page 3]"
    )
    assert (
        DocumentVaultService._format_filing_header("INFY.NS", "Investor Note", "general", None, None, 2)
        == "[INFY.NS | Investor Note | general | General | Page 2]"
    )


@pytest.mark.asyncio
async def test_document_vault_contextual_headers_and_summary_fallback(temp_lancedb_dir, monkeypatch):
    content = (
        "Consolidated revenue for Q4 FY2025 reached USD 39.3 billion, up 78% YoY on Blackwell GPU demand. "
        "Gross margin stood at 73.5% with strong data center networking growth."
    ).encode("utf-8")

    # 1. Default (ENABLE_CONTEXTUAL_FILING_SUMMARIES=False) -> deterministic header only
    llm_off = StubM2LLM()
    store_off = LanceVectorStore(llm_client=llm_off, db_uri=temp_lancedb_dir)
    vault_off = DocumentVaultService(llm_client=llm_off, vector_store=store_off)
    await vault_off.index_document(
        file_bytes=content,
        filename="nvda_q4.txt",
        ticker="NVDA",
        title="Nvidia Q4 FY25 Filing",
        doc_type="10-Q",
        fiscal_year=2025,
        quarter="Q4",
    )
    assert llm_off.generate_text_calls == []
    passages_off = await vault_off.query_passages("Blackwell GPU revenue", ticker="NVDA")
    assert passages_off
    assert passages_off[0].text.startswith("[NVDA | Nvidia Q4 FY25 Filing | 10-q | FY2025 Q4 | Page 1]\nConsolidated revenue")

    # 2. Enabled (ENABLE_CONTEXTUAL_FILING_SUMMARIES=True) -> prepends Context: summary
    settings = get_settings()
    monkeypatch.setattr(settings, "ENABLE_CONTEXTUAL_FILING_SUMMARIES", True)

    llm_on = StubM2LLM(summary_response="Reports Q4 FY25 data center revenue and gross margin performance.")
    store_on = LanceVectorStore(llm_client=llm_on, db_uri=tempfile.mkdtemp(prefix="marketmind_w3_ctx_on_"))
    try:
        vault_on = DocumentVaultService(llm_client=llm_on, vector_store=store_on)
        await vault_on.index_document(
            file_bytes=content,
            filename="nvda_q4.txt",
            ticker="NVDA",
            title="Nvidia Q4 FY25 Filing",
            doc_type="10-Q",
            fiscal_year=2025,
            quarter="Q4",
        )
        assert len(llm_on.generate_text_calls) >= 1
        passages_on = await vault_on.query_passages("Blackwell GPU revenue", ticker="NVDA")
        assert passages_on
        assert passages_on[0].text.startswith(
            "[NVDA | Nvidia Q4 FY25 Filing | 10-q | FY2025 Q4 | Page 1]\n"
            "Context: Reports Q4 FY25 data center revenue and gross margin performance.\n"
            "Consolidated revenue"
        )
    finally:
        shutil.rmtree(store_on.db_uri, ignore_errors=True)

    # 3. Graceful fallback on LLM error -> still indexes with deterministic header without raising
    llm_err = StubM2LLM(fail_generate_text=True)
    store_err = LanceVectorStore(llm_client=llm_err, db_uri=tempfile.mkdtemp(prefix="marketmind_w3_ctx_err_"))
    try:
        vault_err = DocumentVaultService(llm_client=llm_err, vector_store=store_err)
        item = await vault_err.index_document(
            file_bytes=content,
            filename="nvda_q4.txt",
            ticker="NVDA",
            title="Nvidia Q4 Fallback",
            doc_type="10-Q",
            fiscal_year=2025,
            quarter="Q4",
        )
        assert item.total_chunks >= 1
        passages_err = await vault_err.query_passages("Blackwell GPU revenue", ticker="NVDA")
        assert passages_err
        assert passages_err[0].text.startswith("[NVDA | Nvidia Q4 Fallback | 10-q | FY2025 Q4 | Page 1]\nConsolidated revenue")
        assert "Context:" not in passages_err[0].text
    finally:
        shutil.rmtree(store_err.db_uri, ignore_errors=True)


# ---------------------------------------------------------------------------
# 4. #18 Post-Generation Citation Validation & Stage Timings
# ---------------------------------------------------------------------------


def test_validate_generation_unit_cases():
    sources = [
        SourceCitation(id=1, title="S1", url="https://a.com/1"),
        SourceCitation(id=2, title="S2", url="https://b.com/2"),
    ]

    # Clean grounded answer
    oor, mkt, abst = WebRAGService._validate_generation(
        answer="Revenue rose 15% [1, 2] while stock price gained [Market Data].",
        final_sources=sources,
        has_market_data=True,
    )
    assert oor == []
    assert mkt is True
    assert abst is False

    # Out-of-range citations + abstention + missing [Market Data] tag
    oor2, mkt2, abst2 = WebRAGService._validate_generation(
        answer="Due to insufficient information in the sources [1, 5, 9], revenue cannot be confirmed.",
        final_sources=sources,
        has_market_data=True,
    )
    assert oor2 == [5, 9]
    assert mkt2 is False
    assert abst2 is True

    # [Market Data] cited when has_market_data=False -> market_data_grounded stays False
    oor3, mkt3, abst3 = WebRAGService._validate_generation(
        answer="Analysis [Market Data] [1].",
        final_sources=sources,
        has_market_data=False,
    )
    assert oor3 == []
    assert mkt3 is False
    assert abst3 is False


@pytest.mark.asyncio
async def test_web_rag_stream_populates_post_generation_validation_timings(caplog):
    await get_ttl_cache("search_results").clear()

    analysis = QueryAnalysisResult(
        is_financial=True,
        detected_ticker="NVDA",
        company_name="Nvidia",
        requires_market_data=True,
        query_intent="fundamentals",
        search_timelimit="y",
        sub_queries=["Nvidia news", "Nvidia revenue", "Nvidia margin"],
    )
    citations = [
        SourceCitation(id=1, title="Nvidia Q4", url="https://reuters.com/nvda-q4", snippet="Nvidia revenue", domain="reuters.com"),
        SourceCitation(id=2, title="Nvidia Margin", url="https://cnbc.com/nvda-margin", snippet="Nvidia margin", domain="cnbc.com"),
    ]
    docs = {
        c.url: ScrapedDocument(
            url=c.url,
            title=c.title,
            content="Nvidia data center revenue and margin details. " * 4,
            success=True,
        )
        for c in citations
    }
    quote = StockQuote(
        ticker="NVDA",
        company_name="Nvidia",
        current_price=140.0,
        currency="USD",
        change=2.0,
        change_percent=1.45,
    )

    llm_alert = StubM2LLM(
        analysis=analysis,
        stream_tokens=[
            "Nvidia traded at $140 [Market Data]. ",
            "However there is lack of data for segment breakdown [1, 7].",
        ],
    )
    svc = WebRAGService(
        llm_client=llm_alert,
        search_engine=ScriptedSearchEngine(initial_citations=citations),
        scraper=StubScraper(docs_by_url=docs),
        market_client=StubMarketClient(quote=quote),
        vector_store=None,
    )

    with caplog.at_level(logging.WARNING):
        res = await svc.execute(
            RAGQueryRequest(query="Nvidia revenue and margin", country="US"),
            debug=True,
            retrieval_only=False,
        )

    assert res.stage_timings is not None
    assert res.stage_timings.out_of_range_citations == [7]
    assert res.stage_timings.market_data_grounded is True
    assert res.stage_timings.abstention_detected is True
    assert any("Post-generation validation alert" in rec.message for rec in caplog.records)


# ---------------------------------------------------------------------------
# 5. #18 Expanded evals/stratified_queries.json Stratum Integrity
# ---------------------------------------------------------------------------


def test_stratified_queries_json_includes_financial_trend_and_demerger_stratum():
    queries_path = REPO_ROOT / "evals" / "stratified_queries.json"
    data = json.loads(queries_path.read_text(encoding="utf-8"))
    assert isinstance(data, list)

    required_keys = {"id", "category", "expected_is_financial", "country", "query", "concepts"}
    ids = set()
    for row in data:
        assert required_keys.issubset(row.keys())
        assert isinstance(row["id"], str) and row["id"]
        assert row["id"] not in ids
        ids.add(row["id"])
        assert isinstance(row["category"], str) and row["category"]
        assert isinstance(row["expected_is_financial"], bool)
        assert row["country"] in {"IN", "US"}
        assert isinstance(row["query"], str) and len(row["query"].strip()) >= 5
        assert isinstance(row["concepts"], list)

    trend_rows = [r for r in data if r["category"] == "financial_trend_and_demerger"]
    assert 8 <= len(trend_rows) <= 10
    assert len(trend_rows) == 9
    assert all(r["expected_is_financial"] is True for r in trend_rows)

    trend_queries_lower = [r["query"].lower() for r in trend_rows]
    assert any("tata motors financial trend" in q for q in trend_queries_lower)
    assert any("compare tcs vs infosys financial trend" in q for q in trend_queries_lower)
    assert any("zomato / eternal financial trend" in q for q in trend_queries_lower)
