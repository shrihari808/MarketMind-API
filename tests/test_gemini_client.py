"""
Unit tests for GeminiLLMClient model compatibility (Gemini 4 Hydrogen & Gemini 3.5 Flash-Lite),
thinking_level resolution/clamping, timeout configuration, and QueryAnalyzer model pinning.
"""

from typing import AsyncIterator, List, Optional, Type, TypeVar
from unittest.mock import MagicMock, patch
from pydantic import BaseModel
import pytest

from app.core.config import get_settings
from app.domain.interfaces.llm import LLMClient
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
