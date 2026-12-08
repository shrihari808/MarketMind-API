"""
Unit & API Acceptance Tests for Milestone M3:
End-to-End Gemini Server-Side PDF Context Caching (#16).
"""

import json
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple, Type, TypeVar
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from pydantic import BaseModel

from app.api.deps import get_document_rag_service
from app.core.config import get_settings
from app.domain.interfaces.llm import LLMClient, PDFCacheExpiredError
from app.infrastructure.llm.gemini import GeminiLLMClient
from app.main import app
from app.services.document_rag import DocumentRAGService

T = TypeVar("T", bound=BaseModel)


# ---------------------------------------------------------------------------
# Helpers & Test Doubles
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
            events.append((event_name, json.loads("\n".join(data_lines))))
    return events


async def _async_chunk_iter(texts: List[str]):
    for text in texts:
        chunk = MagicMock()
        chunk.text = text
        yield chunk


class StubCachingLLM(LLMClient):
    """Deterministic LLMClient double for DocumentRAGService & API acceptance tests."""

    def __init__(
        self,
        cache_to_return: Optional[str] = "cachedContents/pdf-123",
        expired_cache_ids: Optional[set[str]] = None,
        cached_error: Optional[Exception] = None,
        inline_tokens: Optional[List[str]] = None,
        cached_tokens: Optional[List[str]] = None,
    ):
        self.cache_to_return = cache_to_return
        self.expired_cache_ids = expired_cache_ids or set()
        self.cached_error = cached_error
        self.inline_tokens = inline_tokens or ["Inline ", "answer."]
        self.cached_tokens = cached_tokens or ["Cached ", "answer."]
        self.create_calls: List[Dict[str, Any]] = []
        self.cached_stream_calls: List[Tuple[str, str]] = []
        self.inline_stream_calls: List[Dict[str, Any]] = []

    async def generate_stream(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None
    ) -> AsyncIterator[str]:
        yield "ok"

    async def generate_text(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: Optional[float] = None
    ) -> str:
        return "ok"

    async def generate_structured(
        self, prompt: str, response_schema: Type[T], system_prompt: Optional[str] = None
    ) -> T:
        raise NotImplementedError

    async def generate_multimodal_stream(
        self,
        prompt: str,
        file_bytes: bytes,
        mime_type: str = "application/pdf",
        system_prompt: Optional[str] = None,
    ) -> AsyncIterator[str]:
        self.inline_stream_calls.append(
            {
                "prompt": prompt,
                "size": len(file_bytes),
                "mime_type": mime_type,
                "system_prompt": system_prompt,
            }
        )
        for tok in self.inline_tokens:
            yield tok

    async def get_embeddings(
        self,
        texts: List[str],
        batch_size: Optional[int] = None,
        task_type: Optional[str] = None,
        title: Optional[str] = None,
    ) -> List[List[float]]:
        return [[0.0] * 4 for _ in texts]

    async def get_or_create_pdf_cache(
        self,
        file_bytes: bytes,
        mime_type: str = "application/pdf",
        system_prompt: Optional[str] = None,
        ttl_seconds: Optional[int] = None,
        display_name: Optional[str] = None,
    ) -> Optional[str]:
        self.create_calls.append(
            {
                "size": len(file_bytes),
                "mime_type": mime_type,
                "system_prompt": system_prompt,
                "display_name": display_name,
            }
        )
        return self.cache_to_return

    async def generate_cached_multimodal_stream(
        self,
        prompt: str,
        cache_id: str,
    ) -> AsyncIterator[str]:
        self.cached_stream_calls.append((prompt, cache_id))
        if cache_id in self.expired_cache_ids:
            raise PDFCacheExpiredError(f"404 NOT_FOUND: {cache_id}")
        if self.cached_error is not None:
            raise self.cached_error
        for tok in self.cached_tokens:
            yield tok


# ---------------------------------------------------------------------------
# 1. GeminiLLMClient Unit Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gemini_pdf_cache_create_dedup_and_aclose(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("PDF_CONTEXT_CACHE_ENABLED", "true")
    monkeypatch.setenv("PDF_CONTEXT_CACHE_MIN_BYTES", "100")
    monkeypatch.setenv("PDF_CONTEXT_CACHE_TTL_SECONDS", "900")
    get_settings.cache_clear()

    try:
        fake_cache_1 = MagicMock()
        fake_cache_1.name = "cachedContents/doc-alpha"
        fake_cache_2 = MagicMock()
        fake_cache_2.name = "cachedContents/doc-beta"

        mock_sdk = MagicMock()
        mock_sdk.aio.caches.create = AsyncMock(side_effect=[fake_cache_1, fake_cache_2])
        mock_sdk.aio.aclose = AsyncMock()
        mock_sdk.close = MagicMock()

        with patch("app.infrastructure.llm.gemini.genai.Client", return_value=mock_sdk):
            client = GeminiLLMClient(model_name="gemini-3.5-flash-lite", thinking_level="minimal")
            pdf_bytes = b"%PDF-1.4 " + (b"A" * 200)

            # First creation calls caches.create
            h1 = await client.get_or_create_pdf_cache(
                file_bytes=pdf_bytes,
                mime_type="application/pdf",
                system_prompt="System prompt A",
                display_name="annual-report.pdf",
            )
            assert h1 == "cachedContents/doc-alpha"
            assert mock_sdk.aio.caches.create.call_count == 1
            create_kwargs = mock_sdk.aio.caches.create.call_args.kwargs
            assert create_kwargs["model"] == "gemini-3.5-flash-lite"
            assert create_kwargs["config"].ttl == "900s"
            assert create_kwargs["config"].system_instruction == "System prompt A"
            assert create_kwargs["config"].display_name == "annual-report.pdf"

            # Same bytes + model + system_prompt reuses registry handle without API call
            h1_dup = await client.get_or_create_pdf_cache(
                file_bytes=pdf_bytes,
                mime_type="application/pdf",
                system_prompt="System prompt A",
            )
            assert h1_dup == "cachedContents/doc-alpha"
            assert mock_sdk.aio.caches.create.call_count == 1

            # Different system_prompt creates a distinct cache entry
            h2 = await client.get_or_create_pdf_cache(
                file_bytes=pdf_bytes,
                mime_type="application/pdf",
                system_prompt="System prompt B",
            )
            assert h2 == "cachedContents/doc-beta"
            assert mock_sdk.aio.caches.create.call_count == 2

            # aclose() closes SDK clients, clears _client and _pdf_cache_registry
            await client.aclose()
            mock_sdk.aio.aclose.assert_awaited_once()
            mock_sdk.close.assert_called_once()
            assert client._client is None
            assert client._pdf_cache_registry == {}
    finally:
        get_settings.cache_clear()


def test_build_generation_config_omits_system_instruction_with_cached_content():
    client = GeminiLLMClient(model_name="gemini-3.5-flash-lite", thinking_level="minimal")
    cfg = client._build_generation_config(
        system_prompt="Should be omitted",
        cached_content="cachedContents/doc-123",
    )
    assert cfg.cached_content == "cachedContents/doc-123"
    assert cfg.system_instruction is None


@pytest.mark.asyncio
async def test_gemini_pdf_cache_fallbacks_when_disabled_small_or_error(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("PDF_CONTEXT_CACHE_ENABLED", "true")
    monkeypatch.setenv("PDF_CONTEXT_CACHE_MIN_BYTES", "500")
    get_settings.cache_clear()

    try:
        mock_sdk = MagicMock()
        mock_sdk.aio.caches.create = AsyncMock(side_effect=RuntimeError("Minimum token count not met"))

        with patch("app.infrastructure.llm.gemini.genai.Client", return_value=mock_sdk):
            client = GeminiLLMClient(model_name="gemini-3.5-flash-lite")

            # 1. Below threshold -> returns None without calling caches.create
            small_res = await client.get_or_create_pdf_cache(file_bytes=b"%PDF-1.4 small")
            assert small_res is None
            assert mock_sdk.aio.caches.create.call_count == 0

            # 2. Above threshold, caches.create raises -> returns None gracefully
            large_bytes = b"%PDF-1.4 " + (b"X" * 600)
            err_res = await client.get_or_create_pdf_cache(file_bytes=large_bytes)
            assert err_res is None
            assert mock_sdk.aio.caches.create.call_count == 1

            # 3. Disabled via config -> returns None without calling caches.create
            monkeypatch.setenv("PDF_CONTEXT_CACHE_ENABLED", "false")
            get_settings.cache_clear()
            disabled_res = await client.get_or_create_pdf_cache(file_bytes=large_bytes)
            assert disabled_res is None
            assert mock_sdk.aio.caches.create.call_count == 1
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_gemini_cached_stream_happy_path_and_expiry_eviction(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("PDF_CONTEXT_CACHE_ENABLED", "true")
    monkeypatch.setenv("PDF_CONTEXT_CACHE_MIN_BYTES", "10")
    get_settings.cache_clear()

    try:
        fake_cache = MagicMock()
        fake_cache.name = "cachedContents/doc-exp"

        mock_sdk = MagicMock()
        mock_sdk.aio.caches.create = AsyncMock(return_value=fake_cache)
        mock_sdk.aio.models.generate_content_stream = AsyncMock(
            side_effect=[
                _async_chunk_iter(["Revenue ", "grew 12%."]),
                RuntimeError("404 NOT_FOUND: CachedContent cachedContents/doc-exp not found or expired"),
            ]
        )

        with patch("app.infrastructure.llm.gemini.genai.Client", return_value=mock_sdk):
            client = GeminiLLMClient(model_name="gemini-3.5-flash-lite", thinking_level="minimal")
            handle = await client.get_or_create_pdf_cache(
                file_bytes=b"%PDF-1.4 " + (b"Z" * 100),
                system_prompt="Audit prompt",
            )
            assert handle == "cachedContents/doc-exp"
            assert len(client._pdf_cache_registry) == 1

            # Happy stream
            tokens = [
                tok
                async for tok in client.generate_cached_multimodal_stream(
                    prompt="What is revenue?",
                    cache_id="cachedContents/doc-exp",
                )
            ]
            assert tokens == ["Revenue ", "grew 12%."]
            stream_cfg = mock_sdk.aio.models.generate_content_stream.call_args.kwargs["config"]
            assert stream_cfg.cached_content == "cachedContents/doc-exp"
            assert stream_cfg.system_instruction is None

            # Expired cache raises PDFCacheExpiredError and evicts registry entry
            with pytest.raises(PDFCacheExpiredError):
                async for _ in client.generate_cached_multimodal_stream(
                    prompt="Follow up",
                    cache_id="cachedContents/doc-exp",
                ):
                    pass
            assert client._pdf_cache_registry == {}
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 2. DocumentRAGService Unit Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_document_rag_service_paths_and_fallbacks():
    pdf_bytes = b"%PDF-1.4 sample content"

    # A. Path 2 happy path: creates cache and emits cache_id + cached=True
    llm_cached = StubCachingLLM(cache_to_return="cachedContents/c1")
    svc = DocumentRAGService(llm_client=llm_cached)
    msgs = [m async for m in svc.stream_query(query="Summarize", file_bytes=pdf_bytes, filename="q3.pdf")]
    assert msgs[-1].event == "complete"
    assert msgs[-1].data["cache_id"] == "cachedContents/c1"
    assert msgs[-1].data["cached"] is True
    assert len(llm_cached.inline_stream_calls) == 0

    # B. Path 2 inline fallback when get_or_create_pdf_cache returns None
    llm_none = StubCachingLLM(cache_to_return=None)
    svc_none = DocumentRAGService(llm_client=llm_none)
    msgs_none = [m async for m in svc_none.stream_query(query="Summarize", file_bytes=pdf_bytes, filename="q3.pdf")]
    assert msgs_none[-1].event == "complete"
    assert msgs_none[-1].data["cache_id"] is None
    assert msgs_none[-1].data["cached"] is False
    assert len(llm_none.inline_stream_calls) == 1

    # C. Path 2 inline fallback when cached stream fails before first token
    llm_err = StubCachingLLM(cache_to_return="cachedContents/bad", expired_cache_ids={"cachedContents/bad"})
    svc_err = DocumentRAGService(llm_client=llm_err)
    msgs_fb = [m async for m in svc_err.stream_query(query="Summarize", file_bytes=pdf_bytes, filename="q3.pdf")]
    assert msgs_fb[-1].event == "complete"
    assert msgs_fb[-1].data["cache_id"] is None
    assert msgs_fb[-1].data["cached"] is False
    assert len(llm_err.inline_stream_calls) == 1

    # D. Path 1 cache_id-only follow-up (file_bytes=None)
    llm_followup = StubCachingLLM()
    svc_followup = DocumentRAGService(llm_client=llm_followup)
    msgs_fu = [
        m
        async for m in svc_followup.stream_query(
            query="What is net income?",
            file_bytes=None,
            filename="q3.pdf",
            cache_id="cachedContents/c1",
        )
    ]
    assert msgs_fu[-1].event == "complete"
    assert msgs_fu[-1].data["cache_id"] == "cachedContents/c1"
    assert msgs_fu[-1].data["cached"] is True

    # E. Path 1 cache_id expired without file_bytes -> SSE error with code CACHE_EXPIRED
    llm_exp = StubCachingLLM(expired_cache_ids={"cachedContents/expired-1"})
    svc_exp = DocumentRAGService(llm_client=llm_exp)
    msgs_exp = [
        m
        async for m in svc_exp.stream_query(
            query="Follow-up",
            file_bytes=None,
            filename="q3.pdf",
            cache_id="cachedContents/expired-1",
        )
    ]
    assert msgs_exp[-1].event == "error"
    assert msgs_exp[-1].data["code"] == "CACHE_EXPIRED"

    # F. Missing both file_bytes and cache_id -> MISSING_INPUT error
    msgs_missing = [m async for m in svc_exp.stream_query(query="Hello", file_bytes=None, cache_id=None)]
    assert msgs_missing[-1].event == "error"
    assert msgs_missing[-1].data["code"] == "MISSING_INPUT"


# ---------------------------------------------------------------------------
# 3. API Acceptance Tests (/api/v2/rag/document & /api/v2/rag/document/summary)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_document_endpoints_pdf_context_caching_lifecycle():
    llm = StubCachingLLM(
        cache_to_return="cachedContents/api-cache-1",
        expired_cache_ids={"cachedContents/expired-api"},
    )
    doc_service = DocumentRAGService(llm_client=llm)
    app.dependency_overrides[get_document_rag_service] = lambda: doc_service

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Both file and cache_id missing -> 422
            res_missing_doc = await client.post("/api/v2/rag/document", data={"query": "Revenue?"})
            assert res_missing_doc.status_code == 422

            res_missing_sum = await client.post("/api/v2/rag/document/summary", data={})
            assert res_missing_sum.status_code == 422

            # 2. Non-PDF upload -> 400
            res_bad_ext = await client.post(
                "/api/v2/rag/document",
                data={"query": "Revenue?"},
                files={"file": ("notes.txt", b"hello", "text/plain")},
            )
            assert res_bad_ext.status_code == 400

            # 3. Initial PDF upload -> emits cache_id & cached=True
            res_upload = await client.post(
                "/api/v2/rag/document",
                data={"query": "Summarize Q3 revenue"},
                files={"file": ("report.pdf", b"%PDF-1.4 report content", "application/pdf")},
            )
            assert res_upload.status_code == 200
            events_upload = parse_sse_events(res_upload.text)
            complete_upload = next(data for ev, data in events_upload if ev == "complete")
            assert complete_upload["cache_id"] == "cachedContents/api-cache-1"
            assert complete_upload["cached"] is True
            assert complete_upload["filename"] == "report.pdf"

            # 4. Follow-up Q&A with cache_id + filename (no file)
            res_followup = await client.post(
                "/api/v2/rag/document",
                data={
                    "query": "List debt covenants",
                    "cache_id": "cachedContents/api-cache-1",
                    "filename": "report.pdf",
                },
            )
            assert res_followup.status_code == 200
            events_fu = parse_sse_events(res_followup.text)
            complete_fu = next(data for ev, data in events_fu if ev == "complete")
            assert complete_fu["cache_id"] == "cachedContents/api-cache-1"
            assert complete_fu["cached"] is True
            assert complete_fu["filename"] == "report.pdf"

            # 5. Summary endpoint with cache_id + filename (no file)
            res_sum_cached = await client.post(
                "/api/v2/rag/document/summary",
                data={
                    "cache_id": "cachedContents/api-cache-1",
                    "filename": "report.pdf",
                },
            )
            assert res_sum_cached.status_code == 200
            events_sum = parse_sse_events(res_sum_cached.text)
            complete_sum = next(data for ev, data in events_sum if ev == "complete")
            assert complete_sum["cache_id"] == "cachedContents/api-cache-1"
            assert complete_sum["cached"] is True

            # 6. Expired cache_id without file -> SSE error with code CACHE_EXPIRED
            res_expired = await client.post(
                "/api/v2/rag/document",
                data={
                    "query": "Any risks?",
                    "cache_id": "cachedContents/expired-api",
                    "filename": "report.pdf",
                },
            )
            assert res_expired.status_code == 200
            events_exp = parse_sse_events(res_expired.text)
            err_exp = next(data for ev, data in events_exp if ev == "error")
            assert err_exp["code"] == "CACHE_EXPIRED"
    finally:
        app.dependency_overrides.clear()
