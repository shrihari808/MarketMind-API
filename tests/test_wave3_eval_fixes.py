"""Regression tests for post-Wave-3 live eval fixes:
1. LanceDB market_news_cache vector-dim schema self-healing
2. QueryAnalyzer deterministic OOD fast-reject & single-turn TTL cache
3. Debug market_context propagation into citation faithfulness judge
"""

from typing import Any, List, Optional, Type, TypeVar
from pydantic import BaseModel
import pytest

from app.domain.interfaces.llm import LLMClient
from app.domain.schemas.rag import QueryAnalysisResult
from app.infrastructure.vector_store.lance_store import LanceVectorStore
from app.services.query_analyzer import QueryAnalyzer
from evals.evaluate_faithfulness import FaithfulnessJudgment, judge_answer_faithfulness

T = TypeVar("T", bound=BaseModel)


class _StubDimLLM(LLMClient):
    def __init__(self, dim: int):
        self.dim = dim

    async def generate_text(self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None) -> str:
        return "ok"

    async def generate_stream(self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None):
        yield "ok"

    async def generate_structured(self, prompt: str, response_schema: Type[T], system_prompt: Optional[str] = None) -> T:
        raise NotImplementedError

    async def generate_multimodal_stream(self, prompt: str, file_bytes: bytes, mime_type: str = "application/pdf", system_prompt: Optional[str] = None):
        yield "ok"

    async def get_embeddings(self, texts: List[str], task_type: Optional[str] = None, title: Optional[str] = None) -> List[List[float]]:
        return [[0.25] * self.dim for _ in texts]


class _CountingQueryLLM(LLMClient):
    def __init__(self):
        self.structured_calls = 0
        self.last_prompt = ""

    async def generate_text(self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None) -> str:
        return "ok"

    async def generate_stream(self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None):
        yield "ok"

    async def generate_structured(self, prompt: str, response_schema: Type[T], system_prompt: Optional[str] = None) -> T:
        self.structured_calls += 1
        self.last_prompt = prompt
        if response_schema is QueryAnalysisResult:
            return QueryAnalysisResult(
                is_financial=True,
                financial_reason="Financial query",
                detected_ticker="TCS.NS",
                detected_tickers=["TCS.NS"],
                company_name="TCS",
                requires_market_data=True,
                query_intent="financial_trend",
                search_timelimit="y",
                sub_queries=["tcs latest news", "tcs financial trajectory", "tcs earnings history"],
                reformulated_query="TCS financial trend",
            )  # type: ignore[return-value]
        return FaithfulnessJudgment(total_claims=2, supported_claims=2, verdicts=[])  # type: ignore[return-value]

    async def generate_multimodal_stream(self, prompt: str, file_bytes: bytes, mime_type: str = "application/pdf", system_prompt: Optional[str] = None):
        yield "ok"

    async def get_embeddings(self, texts: List[str], task_type: Optional[str] = None, title: Optional[str] = None) -> List[List[float]]:
        return [[0.1] * 8 for _ in texts]


@pytest.mark.asyncio
async def test_lance_news_cache_self_heals_mismatched_vector_dim(tmp_path):
    db_dir = str(tmp_path / "lancedb_dim_heal")
    store_8 = LanceVectorStore(llm_client=_StubDimLLM(dim=8), db_uri=db_dir)
    n1 = await store_8.add_news_passages(
        passages=[{"text": "Old 8-dim cached passage", "url": "https://a.example/1", "title": "Old", "domain": "a.example"}],
        ticker="TCS.NS",
        query_intent="fundamentals",
    )
    assert n1 == 1

    # Switch to 16-dim embeddings (simulating stale 8-dim test table vs 768-dim Gemini live embeddings)
    store_16 = LanceVectorStore(llm_client=_StubDimLLM(dim=16), db_uri=db_dir)

    # Read must cleanly return [] instead of crashing
    miss = await store_16.query_news_cache(
        query="TCS fundamentals",
        min_timestamp=0.0,
        ticker="TCS.NS",
        query_intent="fundamentals",
    )
    assert miss == []

    # Write must self-heal by recreating the ephemeral cache table with 16-dim vectors
    n2 = await store_16.add_news_passages(
        passages=[{"text": "Fresh 16-dim TCS revenue margin passage", "url": "https://b.example/1", "title": "Fresh", "domain": "b.example"}],
        ticker="TCS.NS",
        query_intent="fundamentals",
    )
    assert n2 == 1

    # Subsequent query must hit the recreated 16-dim cache
    hits = await store_16.query_news_cache(
        query="TCS fundamentals",
        min_timestamp=0.0,
        ticker="TCS.NS",
        query_intent="fundamentals",
    )
    assert len(hits) == 1
    assert "Fresh 16-dim" in hits[0]["text"]


@pytest.mark.asyncio
async def test_query_analyzer_deterministic_ood_fast_reject_and_financial_passthrough():
    llm = _CountingQueryLLM()
    analyzer = QueryAnalyzer(llm_client=llm)

    r1 = await analyzer.analyze("Nvidia RTX 5090 gaming FPS benchmark in Cyberpunk 2077", country="US")
    assert r1.is_financial is False
    assert llm.structured_calls == 0

    r2 = await analyzer.analyze("Microsoft Xbox Game Pass workout fitness games list", country="US")
    assert r2.is_financial is False
    assert llm.structured_calls == 0

    # Mixed query containing an explicit financial keyword MUST still go through LLM
    r3 = await analyzer.analyze("Nvidia RTX 5090 revenue impact on gross margin", country="US")
    assert r3.is_financial is True
    assert llm.structured_calls == 1


@pytest.mark.asyncio
async def test_query_analyzer_single_turn_ttl_cache_skips_repeat_llm_call():
    llm = _CountingQueryLLM()
    analyzer = QueryAnalyzer(llm_client=llm)

    first = await analyzer.analyze("TCS financial trend", country="IN")
    second = await analyzer.analyze("  TCS Financial Trend  ", country="IN")
    assert first.detected_tickers == second.detected_tickers == ["TCS.NS"]
    assert llm.structured_calls == 1

    # Follow-up with chat_history must bypass the single-turn cache
    await analyzer.analyze(
        "TCS financial trend",
        country="IN",
        chat_history=[{"role": "user", "content": "Tell me about Infosys"}],
    )
    assert llm.structured_calls == 2


@pytest.mark.asyncio
async def test_faithfulness_judge_includes_market_context():
    llm = _CountingQueryLLM()
    judgment = await judge_answer_faithfulness(
        llm=llm,
        query="TCS valuation",
        answer="TCS trades at INR 2,667.10 with ROE of 45.57%.",
        passages=[{"source": {"id": 1, "url": "https://example.com/tcs"}, "text": "TCS reported steady deal wins."}],
        market_context="[Market Data] Live Price: INR 2667.10 | ROE: 45.57%",
    )
    assert judgment.supported_claims == 2
    assert "Structured [Market Data] Context" in llm.last_prompt
    assert "INR 2667.10" in llm.last_prompt
