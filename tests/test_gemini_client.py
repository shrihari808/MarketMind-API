"""
Unit tests for GeminiLLMClient model compatibility (Gemini 4 Hydrogen & Gemini 3.5 Flash-Lite),
thinking_level resolution/clamping, timeout configuration, and QueryAnalyzer model pinning.
"""

import asyncio
from typing import AsyncIterator, List, Optional, Type, TypeVar
from unittest.mock import AsyncMock, MagicMock, patch
from pydantic import BaseModel
import pytest

from app.core.config import Settings, get_settings
from app.domain.interfaces.llm import LLMClient
from app.domain.schemas.rag import QueryAnalysisResult, RAGStageTimings, SSEMessage
from app.infrastructure.llm.gemini import GeminiLLMClient
from app.services.query_analyzer import QueryAnalyzer
from app.services.web_rag import WebRAGService

T = TypeVar("T", bound=BaseModel)


class _DummySchema(BaseModel):
    answer: str


class _StubCustomLLM(LLMClient):
    async def generate_stream(self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None) -> AsyncIterator[str]:
        yield "ok"

    async def generate_text(self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None) -> str:
        return "ok"

    async def generate_structured(self, prompt: str, response_schema: Type[T], system_prompt: Optional[str] = None) -> T:
        return response_schema.model_validate({"answer": "ok"})

    async def generate_multimodal_stream(self, prompt: str, file_bytes: bytes, mime_type: str = "application/pdf", system_prompt: Optional[str] = None) -> AsyncIterator[str]:
        yield "ok"

    async def get_embeddings(self, texts: List[str], batch_size: Optional[int] = None) -> List[List[float]]:
        return [[0.0] * 4 for _ in texts]


def _thinking_level_str(config) -> Optional[str]:
    if not config.thinking_config or config.thinking_config.thinking_level is None:
        return None
    val = config.thinking_config.thinking_level
    return str(val.value if hasattr(val, "value") else val).lower()


def test_supports_sampling_params_by_model_generation():
    assert GeminiLLMClient._supports_sampling_params("gemini-4-hydrogen") is False
    assert GeminiLLMClient._supports_sampling_params("gemini-4-argon") is False
    assert GeminiLLMClient._supports_sampling_params("gemini-3.5-flash-lite") is False
    assert GeminiLLMClient._supports_sampling_params("gemini-3.6-flash") is False
    assert GeminiLLMClient._supports_sampling_params("gemini-3.8-flash") is False

    # Older generations still support temperature
    assert GeminiLLMClient._supports_sampling_params("gemini-3.1-flash-lite-preview") is True
    assert GeminiLLMClient._supports_sampling_params("gemini-2.0-flash") is True
    assert GeminiLLMClient._supports_sampling_params("gemini-2.5-pro") is True


def test_resolve_thinking_level_clamping():
    # Gemini 4 Hydrogen: supports low, medium, high, xhigh; rejects minimal
    assert GeminiLLMClient._resolve_thinking_level("gemini-4-hydrogen", "low") == "low"
    assert GeminiLLMClient._resolve_thinking_level("gemini-4-hydrogen", "MEDIUM") == "medium"
    assert GeminiLLMClient._resolve_thinking_level("gemini-4-hydrogen", "high") == "high"
    assert GeminiLLMClient._resolve_thinking_level("gemini-4-hydrogen", "xhigh") == "xhigh"
    assert GeminiLLMClient._resolve_thinking_level("gemini-4-hydrogen", "minimal") == "low"
    assert GeminiLLMClient._resolve_thinking_level("gemini-4-hydrogen", "invalid") == "medium"
    assert GeminiLLMClient._resolve_thinking_level("gemini-4-hydrogen", None) is None

    # Gemini 3.5 Flash-Lite: supports minimal, low, medium, high; clamps xhigh -> high
    assert GeminiLLMClient._resolve_thinking_level("gemini-3.5-flash-lite", "minimal") == "minimal"
    assert GeminiLLMClient._resolve_thinking_level("gemini-3.5-flash-lite", "low") == "low"
    assert GeminiLLMClient._resolve_thinking_level("gemini-3.5-flash-lite", "medium") == "medium"
    assert GeminiLLMClient._resolve_thinking_level("gemini-3.5-flash-lite", "high") == "high"
    assert GeminiLLMClient._resolve_thinking_level("gemini-3.5-flash-lite", "xhigh") == "high"

    # Gemini 3.8 Flash: clamps minimal -> low and xhigh -> high
    assert GeminiLLMClient._resolve_thinking_level("gemini-3.8-flash", "minimal") == "low"
    assert GeminiLLMClient._resolve_thinking_level("gemini-3.8-flash", "xhigh") == "high"

    # Gemini 2.x: thinking_level omitted
    assert GeminiLLMClient._resolve_thinking_level("gemini-2.0-flash", "medium") is None


def test_build_generation_config_for_hydrogen():
    client = GeminiLLMClient(model_name="gemini-4-hydrogen", thinking_level="medium", timeout_ms=300_000)
    config = client._build_generation_config(
        system_prompt="Be concise.",
        temperature=0.2,
        response_mime_type="application/json",
        response_schema=_DummySchema,
    )
    assert config.temperature is None
    assert config.system_instruction == "Be concise."
    assert config.response_mime_type == "application/json"
    assert config.response_schema is _DummySchema
    assert _thinking_level_str(config) == "medium"


def test_build_generation_config_for_hydrogen_xhigh():
    client = GeminiLLMClient(model_name="gemini-4-hydrogen", thinking_level="xhigh")
    config = client._build_generation_config(temperature=0.0)
    assert config.temperature is None
    assert _thinking_level_str(config) == "xhigh"


def test_build_generation_config_for_flash_lite_omits_temperature():
    client = GeminiLLMClient(model_name="gemini-3.5-flash-lite", thinking_level="minimal")
    config = client._build_generation_config(temperature=0.2)
    assert config.temperature is None
    assert _thinking_level_str(config) == "minimal"


def test_build_generation_config_for_legacy_model_keeps_temperature():
    client = GeminiLLMClient(model_name="gemini-2.0-flash", thinking_level="medium")
    config = client._build_generation_config(temperature=0.2)
    assert config.temperature == 0.2
    assert config.thinking_config is None


def test_client_passes_configured_timeout_to_sdk(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-123")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("GEMINI_THINKING_LEVEL", "medium")
    monkeypatch.setenv("GEMINI_TIMEOUT_MS", "450000")
    get_settings.cache_clear()

    try:
        with patch("app.infrastructure.llm.gemini.genai.Client") as mock_sdk_client:
            mock_sdk_client.return_value = MagicMock()
            client = GeminiLLMClient()
            assert client.model_name == "gemini-4-hydrogen"
            assert client.thinking_level == "medium"
            assert client.timeout_ms == 450_000

            mock_sdk_client.assert_called_once()
            _, kwargs = mock_sdk_client.call_args
            assert kwargs["http_options"].timeout == 450_000
    finally:
        get_settings.cache_clear()


def test_query_analyzer_stays_pinned_to_flash_lite_when_primary_is_hydrogen(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("GEMINI_THINKING_LEVEL", "high")
    monkeypatch.setenv("GEMINI_QUERY_ANALYZER_MODEL", "gemini-3.5-flash-lite")
    get_settings.cache_clear()

    try:
        analyzer = QueryAnalyzer()
        assert isinstance(analyzer.llm, GeminiLLMClient)
        assert analyzer.llm.model_name == "gemini-3.5-flash-lite"
        assert analyzer.llm.thinking_level == "minimal"
        assert analyzer.llm.timeout_ms == 20_000

        # WebRAGService with default Gemini client keeps synthesis on Hydrogen and QueryAnalyzer on Flash-Lite
        web_rag = WebRAGService(vector_store=None)
        assert isinstance(web_rag.llm, GeminiLLMClient)
        assert web_rag.llm.model_name == "gemini-4-hydrogen"
        assert web_rag.llm.thinking_level == "high"
        assert isinstance(web_rag.query_analyzer.llm, GeminiLLMClient)
        assert web_rag.query_analyzer.llm.model_name == "gemini-3.5-flash-lite"
        assert web_rag.query_analyzer.llm.thinking_level == "minimal"

        # WebRAGService with injected stub LLM preserves the stub on QueryAnalyzer
        stub = _StubCustomLLM()
        web_rag_stubbed = WebRAGService(llm_client=stub, vector_store=None)
        assert web_rag_stubbed.query_analyzer.llm is stub
    finally:
        get_settings.cache_clear()


def test_wave2_settings_defaults():
    cfg = Settings(_env_file=None)
    assert cfg.SEMANTIC_CACHE_SIMILARITY_THRESHOLD == 0.90
    assert cfg.SEMANTIC_CACHE_MIN_DOMAINS == 3
    assert cfg.CRAG_MIN_UNIQUE_SOURCES == 2
    assert cfg.CRAG_SCORE_FLOOR == 0.25


def test_get_embeddings_passes_task_type_and_title_to_embed_config(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-123")
    get_settings.cache_clear()

    try:
        fake_emb = MagicMock()
        fake_emb.values = [0.1, 0.2, 0.3]
        fake_resp = MagicMock()
        fake_resp.embeddings = [fake_emb]

        mock_embed_content = AsyncMock(return_value=fake_resp)
        mock_sdk_client = MagicMock()
        mock_sdk_client.aio.models.embed_content = mock_embed_content

        with patch("app.infrastructure.llm.gemini.genai.Client", return_value=mock_sdk_client):
            client = GeminiLLMClient()

            # 1. RETRIEVAL_DOCUMENT includes task_type and truncated title
            long_title = "A" * 300
            vecs_doc = asyncio.run(
                client.get_embeddings(
                    ["Revenue grew 18% YoY."],
                    task_type="RETRIEVAL_DOCUMENT",
                    title=f"  {long_title}  ",
                )
            )
            assert vecs_doc == [[0.1, 0.2, 0.3]]
            cfg_doc = mock_embed_content.call_args.kwargs["config"]
            assert cfg_doc.output_dimensionality == 768
            assert cfg_doc.task_type == "RETRIEVAL_DOCUMENT"
            assert cfg_doc.title == "A" * 256

            # 2. RETRIEVAL_QUERY omits title even if provided
            mock_embed_content.reset_mock()
            vecs_query = asyncio.run(
                client.get_embeddings(
                    ["What is the Q3 revenue?"],
                    task_type="RETRIEVAL_QUERY",
                    title="Should Be Ignored",
                )
            )
            assert vecs_query == [[0.1, 0.2, 0.3]]
            cfg_query = mock_embed_content.call_args.kwargs["config"]
            assert cfg_query.output_dimensionality == 768
            assert cfg_query.task_type == "RETRIEVAL_QUERY"
            assert cfg_query.title is None

            # 3. Fallback model path preserves EmbedContentConfig with task_type and title
            mock_embed_content.reset_mock()
            mock_embed_content.side_effect = [RuntimeError("model unavailable"), fake_resp]
            client.embedding_model_name = "custom-embedding-preview"
            vecs_fb = asyncio.run(
                client.get_embeddings(
                    ["Annual filing text"],
                    task_type="RETRIEVAL_DOCUMENT",
                    title="Annual Report FY25",
                )
            )
            assert vecs_fb == [[0.1, 0.2, 0.3]]
            assert mock_embed_content.call_count == 2
            fallback_kwargs = mock_embed_content.call_args_list[1].kwargs
            assert fallback_kwargs["model"] == "gemini-embedding-001"
            assert fallback_kwargs["config"].task_type == "RETRIEVAL_DOCUMENT"
            assert fallback_kwargs["config"].title == "Annual Report FY25"
    finally:
        get_settings.cache_clear()


def test_query_analysis_result_ticker_sync_and_cap():
    # Single detected_ticker populates detected_tickers
    single = QueryAnalysisResult(detected_ticker=" RELIANCE.NS ")
    assert single.detected_ticker == "RELIANCE.NS"
    assert single.detected_tickers == ["RELIANCE.NS"]

    # detected_tickers populates detected_ticker, deduplicates, and caps at 3
    multi = QueryAnalysisResult(
        detected_tickers=[" TCS.NS ", "INFY.NS", "TCS.NS", "WIPRO.NS", "HCLTECH.NS"]
    )
    assert multi.detected_tickers == ["TCS.NS", "INFY.NS", "WIPRO.NS"]
    assert multi.detected_ticker == "TCS.NS"

    # Empty defaults remain empty
    empty = QueryAnalysisResult()
    assert empty.detected_ticker is None
    assert empty.detected_tickers == []


def test_rag_schemas_wave2_additions():
    msg = SSEMessage(event="market_data", data={"quotes": [{"ticker": "TMPV.NS"}]})
    assert msg.event == "market_data"
    assert "event: market_data\n" in msg.to_sse()

    timings = RAGStageTimings()
    assert timings.crag_triggered is False
    assert timings.crag_ms == 0.0
    assert timings.vault_passages_count == 0
