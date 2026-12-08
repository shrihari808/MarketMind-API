"""
Unit Tests for Freshness-Aware Reranker, Date Parsing, and Decay Scoring.
"""

from datetime import datetime, timezone, timedelta
import pytest
from app.core.config import get_settings
from app.domain.schemas.rag import SourceCitation, PassageChunk
from app.services.reranker import FreshnessReranker


def test_config_freshness_parameters():
    settings = get_settings()
    assert settings.SEARCH_TIMELIMIT in ("d", "w", "m", "y", None)
    assert settings.MAX_SEARCH_CANDIDATES >= settings.MAX_SCRAPED_SOURCES
    assert settings.MAX_SCRAPED_SOURCES == 12
    assert settings.RAG_HALF_LIFE_DAYS > 0
    assert 0.0 < settings.RAG_RELEVANCE_FLOOR < 1.0


def test_date_parsing_various_formats():
    reranker = FreshnessReranker()

    # ISO 8601
    dt_iso = reranker.parse_date("2026-09-30T15:30:00+00:00")
    assert dt_iso is not None
    assert dt_iso.year == 2026 and dt_iso.month == 9 and dt_iso.day == 30

    # RFC 2822
    dt_rfc = reranker.parse_date("Wed, 30 Sep 2026 15:30:00 +0000")
    assert dt_rfc is not None
    assert dt_rfc.year == 2026 and dt_rfc.month == 9

    # YYYY-MM-DD
    dt_std = reranker.parse_date("2026-08-15")
    assert dt_std is not None
    assert dt_std.year == 2026 and dt_std.month == 8 and dt_std.day == 15

    # Relative formats
    dt_rel_hours = reranker.parse_date("4 hours ago")
    assert dt_rel_hours is not None
    assert abs((datetime.now(timezone.utc) - dt_rel_hours).total_seconds() - 4 * 3600) < 60

    dt_rel_days = reranker.parse_date("3 days ago")
    assert dt_rel_days is not None
    assert abs((datetime.now(timezone.utc) - dt_rel_days).total_seconds() - 3 * 86400) < 60

    # Empty / None
    assert reranker.parse_date(None) is None
    assert reranker.parse_date("") is None


def test_freshness_decay_curve():
    reranker = FreshnessReranker(half_life_days=7.0, relevance_floor=0.25)
    now = datetime.now(timezone.utc)

    # 0 days (now)
    score_now = reranker.calculate_freshness(now.isoformat())
    assert 0.99 <= score_now <= 1.0

    # Exactly 7 days (half-life) -> should be 0.5
    seven_days_ago = now - timedelta(days=7.0)
    score_7d = reranker.calculate_freshness(seven_days_ago.isoformat())
    assert pytest.approx(score_7d, rel=1e-2) == 0.5

    # 14 days -> 1 / (1 + 2) = 0.333
    fourteen_days_ago = now - timedelta(days=14.0)
    score_14d = reranker.calculate_freshness(fourteen_days_ago.isoformat())
    assert pytest.approx(score_14d, rel=1e-2) == 0.333

    # Unknown date -> neutral prior (0.35)
    score_none = reranker.calculate_freshness(None)
    assert score_none == 0.35


def test_pre_filter_citations():
    reranker = FreshnessReranker(half_life_days=7.0)
    now = datetime.now(timezone.utc)

    citations = [
        SourceCitation(
            id=1,
            title="Nvidia Q3 Earnings Surge",
            url="https://reuters.com/1",
            snippet="Nvidia reports record data center revenue and high margin growth",
            publication_date=(now - timedelta(days=1)).isoformat()
        ),
        SourceCitation(
            id=2,
            title="Historical 2021 Nvidia Overview",
            url="https://oldfinance.com/2",
            snippet="Nvidia graphics cards and gaming market analysis",
            publication_date=(now - timedelta(days=500)).isoformat()
        ),
        SourceCitation(
            id=3,
            title="Unrelated Recipe Blog",
            url="https://food.com/3",
            snippet="How to make apple pie and delicious pastries",
            publication_date=now.isoformat()
        ),
        SourceCitation(
            id=4,
            title="Nvidia AI chips analysis",
            url="https://bloomberg.com/4",
            snippet="Nvidia data center chip market demand remains at record high",
            publication_date=(now - timedelta(days=3)).isoformat()
        ),
    ]

    filtered = reranker.pre_filter_citations(query="Nvidia revenue and data center", citations=citations, top_k=2)
    assert len(filtered) == 2
    # The two recent and relevant citations (reuters and bloomberg) should be selected
    urls = [c.url for c in filtered]
    assert "https://reuters.com/1" in urls
    assert "https://bloomberg.com/4" in urls
    assert "https://food.com/3" not in urls


def test_passage_reranking_freshness_bias_and_diversification():
    reranker = FreshnessReranker(half_life_days=7.0, relevance_floor=0.25)
    now = datetime.now(timezone.utc)

    cit_fresh = SourceCitation(
        id=1,
        title="Fresh Source C",
        url="https://source-c.com/news1",
        publication_date=(now - timedelta(days=1)).isoformat()
    )
    cit_old = SourceCitation(
        id=2,
        title="Old Source B",
        url="https://source-b.com/news2",
        publication_date=(now - timedelta(days=120)).isoformat()
    )
    cit_dup_a = SourceCitation(
        id=3,
        title="Duplicate Source A",
        url="https://source-a.com/news3",
        publication_date=now.isoformat()
    )
    cit_dup_a_3 = SourceCitation(
        id=4,
        title="Duplicate Source A 3",
        url="https://source-a.com/news4",
        publication_date=now.isoformat()
    )

    passages = [
        PassageChunk(
            text="Quarterly revenue for the company exceeded consensus estimates with strong operating margins.",
            source=cit_old,
            score=0.0
        ),
        PassageChunk(
            text="Quarterly revenue for the company exceeded consensus estimates with strong operating margins.",
            source=cit_fresh,
            score=0.0
        ),
        PassageChunk(
            text="Quarterly revenue for the company exceeded consensus estimates with strong operating margins.",
            source=cit_dup_a,
            score=0.0
        ),
        PassageChunk(
            text="Quarterly revenue for the company exceeded consensus estimates with strong operating margins.",
            source=cit_dup_a_3,
            score=0.0
        ),
    ]

    reranked = reranker.rerank(
        query="quarterly revenue consensus operating margins",
        passages=passages,
        top_k=3,
        max_per_domain=2
    )

    # 1. Fresh source from source-c should score higher than identical old source from source-b
    scores = {p.source.url: p.score for p in reranked}
    assert scores["https://source-c.com/news1"] > scores.get("https://source-b.com/news2", 0.0)

    # 2. Domain diversification: source-a should appear at most 2 times
    source_a_count = sum(1 for p in reranked if "source-a.com" in p.source.url)
    assert source_a_count <= 2


# ---------------------------------------------------------------------------
# Wave 1 Acceptance Tests: Intent-Aware Relevance Floor & HybridReranker
# ---------------------------------------------------------------------------


def test_effective_floor_by_query_intent():
    default_reranker = FreshnessReranker()
    assert default_reranker._effective_floor("any query", query_intent="breaking_news") == default_reranker.relevance_floor
    assert default_reranker._effective_floor("any query", query_intent="financial_trend") >= 0.94
    assert default_reranker._effective_floor("any query", query_intent="fundamentals") >= 0.94
    assert default_reranker._effective_floor("any query", query_intent="comparison") >= 0.94
    assert default_reranker._effective_floor("any query", query_intent="macro") >= 0.90
    assert default_reranker._effective_floor("general company overview", query_intent="general_finance") >= 0.92
    assert default_reranker._effective_floor("latest breaking news", query_intent="general_finance") == default_reranker.relevance_floor

    explicit_reranker = FreshnessReranker(relevance_floor=0.40)
    assert explicit_reranker._effective_floor("any query", query_intent="financial_trend") == 0.40


def test_pre_filter_and_rerank_respect_query_intent():
    reranker = FreshnessReranker(half_life_days=7.0)
    now = datetime.now(timezone.utc)

    # For fundamentals/financial_trend, a high-relevance older/annual report should NOT be beaten by
    # a weakly-relevant brand-new breaking article.
    cit_deep_old = SourceCitation(
        id=1,
        title="Tata Motors Annual Revenue Margin and Free Cash Flow Analysis",
        url="https://annualfilings.com/tmpv",
        snippet="Tata Motors annual revenue margin free cash flow balance sheet fundamentals",
        publication_date=(now - timedelta(days=365)).isoformat(),
    )
    cit_weak_fresh = SourceCitation(
        id=2,
        title="Tata Motors Stock Today",
        url="https://dailywire.com/tmpv",
        snippet="Market chatter today on auto sector",
        publication_date=now.isoformat(),
    )

    filtered = reranker.pre_filter_citations(
        query="Tata Motors annual revenue margin free cash flow",
        citations=[cit_weak_fresh, cit_deep_old],
        top_k=1,
        query_intent="fundamentals",
    )
    assert len(filtered) == 1
    assert filtered[0].url == "https://annualfilings.com/tmpv"

    passages = [
        PassageChunk(
            text="Market chatter today on auto sector.",
            source=cit_weak_fresh,
            score=0.0,
        ),
        PassageChunk(
            text="Tata Motors annual revenue margin free cash flow balance sheet fundamentals grew steadily.",
            source=cit_deep_old,
            score=0.0,
        ),
    ]
    reranked = reranker.rerank(
        query="Tata Motors annual revenue margin free cash flow",
        passages=passages,
        top_k=2,
        query_intent="financial_trend",
    )
    assert reranked[0].source.url == "https://annualfilings.com/tmpv"


@pytest.mark.asyncio
async def test_hybrid_reranker_passes_query_intent():
    from app.services.reranker import HybridReranker

    now = datetime.now(timezone.utc)
    c1 = SourceCitation(
        id=1,
        title="Deep Fundamentals",
        url="https://a.com/1",
        publication_date=(now - timedelta(days=180)).isoformat(),
    )
    c2 = SourceCitation(
        id=2,
        title="Fresh Blurb",
        url="https://b.com/2",
        publication_date=now.isoformat(),
    )
    passages = [
        PassageChunk(text="Company revenue growth and ROE fundamentals analysis.", source=c1),
        PassageChunk(text="Quick market update today.", source=c2),
    ]

    class StubEmbedLLM:
        async def get_embeddings(self, texts, batch_size=None):
            # Query + 2 passages: passage 1 closely aligned, passage 2 orthogonal
            return [[1.0, 0.0], [0.99, 0.01], [0.2, 0.9]]

    hybrid = HybridReranker(llm_client=StubEmbedLLM(), alpha=0.4)
    ranked = await hybrid.rerank(
        query="revenue growth ROE fundamentals",
        passages=passages,
        top_k=2,
        query_intent="fundamentals",
    )
    assert len(ranked) == 2
    assert ranked[0].source.url == "https://a.com/1"

    hybrid_no_llm = HybridReranker(llm_client=None)
    ranked_bm25 = await hybrid_no_llm.rerank(
        query="revenue growth ROE fundamentals",
        passages=passages,
        top_k=2,
        query_intent="financial_trend",
    )
    assert ranked_bm25[0].source.url == "https://a.com/1"


# ---------------------------------------------------------------------------
# Wave 2 Acceptance Tests: Domain Quality Priors & Asymmetric HybridReranker
# ---------------------------------------------------------------------------


def test_pre_filter_citations_domain_priors_and_anti_promo():
    reranker = FreshnessReranker(half_life_days=7.0)
    now = datetime.now(timezone.utc)

    citations = [
        SourceCitation(
            id=1,
            title="Tata Motors EV Price On Road Features Mileage",
            url="https://www.carwale.com/tata-cars/nexon-ev/",
            snippet="Tata Motors financial performance revenue profit share price dealership offers",
            domain="carwale.com",
            publication_date=now.isoformat(),
        ),
        SourceCitation(
            id=2,
            title="Tata Motors Car Review Specs Booking",
            url="https://www.cardekho.com/cars/Tata",
            snippet="Tata Motors financial performance revenue profit share price showroom",
            domain="cardekho.com",
            publication_date=now.isoformat(),
        ),
        SourceCitation(
            id=3,
            title="Tata Motors Share Price Revenue Profit Screener",
            url="https://www.screener.in/company/TATAMOTORS/",
            snippet="Tata Motors financial performance revenue profit operating margin ROCE",
            domain="screener.in",
            publication_date=(now - timedelta(days=5)).isoformat(),
        ),
        SourceCitation(
            id=4,
            title="Tata Motors Q3 Earnings Moneycontrol",
            url="https://www.moneycontrol.com/india/stockpricequote/auto/tatamotors/TM03",
            snippet="Tata Motors financial performance revenue profit share price results",
            domain="moneycontrol.com",
            publication_date=(now - timedelta(days=2)).isoformat(),
        ),
    ]

    filtered = reranker.pre_filter_citations(
        query="Tata Motors financial performance revenue profit",
        citations=citations,
        top_k=2,
        query_intent="fundamentals",
    )
    assert len(filtered) == 2
    urls = [c.url for c in filtered]
    assert "https://www.screener.in/company/TATAMOTORS/" in urls
    assert "https://www.moneycontrol.com/india/stockpricequote/auto/tatamotors/TM03" in urls

    # Fast-path preserved when len(citations) <= top_k
    assert reranker.pre_filter_citations("any", citations, top_k=4, query_intent="fundamentals") == citations


@pytest.mark.asyncio
async def test_hybrid_reranker_asymmetric_task_type_dispatch():
    from app.services.reranker import HybridReranker

    now = datetime.now(timezone.utc)
    c1 = SourceCitation(id=1, title="Source A", url="https://reuters.com/a", publication_date=now.isoformat())
    c2 = SourceCitation(id=2, title="Source B", url="https://livemint.com/b", publication_date=now.isoformat())
    passages = [
        PassageChunk(text="Company operating margin expanded by 120 bps.", source=c1),
        PassageChunk(text="Retail sales remained stable across domestic markets.", source=c2),
    ]

    class AsymmetricEmbedLLM:
        def __init__(self):
            self.calls = []

        async def get_embeddings(self, texts, batch_size=None, task_type=None, title=None):
            self.calls.append((list(texts), task_type))
            if task_type == "RETRIEVAL_QUERY":
                return [[1.0, 0.0]]
            return [[0.98, 0.02], [0.1, 0.9]]

    llm = AsymmetricEmbedLLM()
    hybrid = HybridReranker(llm_client=llm, alpha=0.4)
    ranked = await hybrid.rerank(
        query="operating margin expansion",
        passages=passages,
        top_k=2,
        query_intent="fundamentals",
    )

    assert len(ranked) == 2
    assert ranked[0].source.url == "https://reuters.com/a"
    task_types = {tt for _, tt in llm.calls}
    assert task_types == {"RETRIEVAL_QUERY", "RETRIEVAL_DOCUMENT"}
