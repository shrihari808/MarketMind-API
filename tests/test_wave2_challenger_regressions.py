"""
Gate 2 Empirical Challenger Regression Tests for Wave 2.
Covers reproducible edge-case bugs uncovered during adversarial probing.
"""

import shutil
import tempfile
from typing import Any, AsyncIterator, List, Optional, Type, TypeVar

import pytest
from pydantic import BaseModel

from app.domain.interfaces.llm import LLMClient
from app.domain.schemas.rag import QueryAnalysisResult
from app.infrastructure.vector_store.lance_store import LanceVectorStore
from app.services.query_analyzer import QueryAnalyzer

T = TypeVar("T", bound=BaseModel)


class _StubEmbedLLM(LLMClient):
    def __init__(self, structured_result: Optional[QueryAnalysisResult] = None):
        self.structured_result = structured_result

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
        return self.structured_result  # type: ignore[return-value]

    async def generate_multimodal_stream(
        self,
        prompt: str,
        file_bytes: bytes,
        mime_type: str = "application/pdf",
        system_prompt: Optional[str] = None,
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


@pytest.fixture
def temp_lancedb_dir():
    temp_dir = tempfile.mkdtemp(prefix="marketmind_challenger_")
    yield temp_dir
    shutil.rmtree(temp_dir, ignore_errors=True)


@pytest.mark.asyncio
async def test_lance_add_news_passages_none_fields_do_not_poison_schema(temp_lancedb_dir):
    """
    First write containing explicit None for optional passage fields (url/title/domain)
    must coerce to empty/default strings rather than inferring Arrow null type and
    breaking subsequent string writes with ArrowNotImplementedError (cast_null).
    """
    store = LanceVectorStore(llm_client=_StubEmbedLLM(), db_uri=temp_lancedb_dir)

    first_count = await store.add_news_passages(
        passages=[{"text": "Initial passage with null metadata.", "url": None, "title": None, "domain": None}],
        ticker="AAPL",
    )
    assert first_count == 1

    second_count = await store.add_news_passages(
        passages=[
            {
                "text": "Follow-up passage with string metadata.",
                "url": "https://reuters.com/aapl",
                "title": "Apple Update",
                "domain": "reuters.com",
            }
        ],
        ticker="AAPL",
    )
    assert second_count == 1
    assert store.db.open_table(store.NEWS_CACHE_TABLE).count_rows() == 2


@pytest.mark.asyncio
async def test_lance_add_filing_chunks_none_metadata_fields(temp_lancedb_dir):
    """
    add_filing_chunks must tolerate None values in optional metadata keys (ticker, doc_type,
    quarter, title, file_name) without raising TypeError in _sanitize().
    """
    store = LanceVectorStore(llm_client=_StubEmbedLLM(), db_uri=temp_lancedb_dir)

    inserted = await store.add_filing_chunks(
        chunks=[{"page_number": 1, "text": "Consolidated lease disclosures under IND-AS 116."}],
        metadata={
            "doc_id": "doc-none-meta",
            "ticker": None,
            "title": None,
            "doc_type": None,
            "quarter": None,
            "file_name": None,
        },
    )
    assert inserted == 1


@pytest.mark.asyncio
async def test_query_analyzer_llm_demerger_cv_narrowing():
    """
    When user specifically queries Tata Motors commercial vehicles, QueryAnalyzer.analyze()
    must resolve to ['TMCV.NS'] even if the LLM emits legacy 'TATAMOTORS.NS' or both
    ['TMPV.NS', 'TMCV.NS'].
    """
    qa_legacy = QueryAnalyzer(
        llm_client=_StubEmbedLLM(
            structured_result=QueryAnalysisResult(
                is_financial=True,
                detected_tickers=["TATAMOTORS.NS"],
                company_name="Tata Motors",
                query_intent="fundamentals",
                search_timelimit="y",
                sub_queries=["q1", "q2", "q3"],
            )
        )
    )
    res_legacy = await qa_legacy.analyze("Tata Motors commercial vehicle margin outlook")
    assert res_legacy.detected_tickers == ["TMCV.NS"]

    qa_both = QueryAnalyzer(
        llm_client=_StubEmbedLLM(
            structured_result=QueryAnalysisResult(
                is_financial=True,
                detected_tickers=["TMPV.NS", "TMCV.NS"],
                company_name="Tata Motors",
                query_intent="fundamentals",
                search_timelimit="y",
                sub_queries=["q1", "q2", "q3"],
            )
        )
    )
    res_both = await qa_both.analyze("Tata Motors commercial vehicle margin outlook")
    assert res_both.detected_tickers == ["TMCV.NS"]
