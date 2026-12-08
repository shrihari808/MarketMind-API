"""
Wave 3 Milestone M5 Tests — Lifespan Singleton DI (#19) & Pure ASGI ProcessTimeMiddleware (#21).
"""

import asyncio
import concurrent.futures
import inspect
import re
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import Depends, FastAPI
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import StreamingResponse
from starlette.routing import Route
from starlette.applications import Starlette

import app.main as main_module
from app.api.deps import (
    get_document_vault_service,
    get_llm_client,
    get_market_client,
    get_query_analyzer_llm_client,
    get_scraper,
    get_search_engine,
    get_vector_store,
    get_web_rag_service,
    reset_dependency_singletons,
)
from app.core.config import get_settings
from app.main import ProcessTimeMiddleware, app, lifespan


# ---------------------------------------------------------------------------
# Helpers & Lightweight Stubs (Zero external network / Gemini / disk calls)
# ---------------------------------------------------------------------------


class _FakeLLM:
    def __init__(self, model_name: str = "gemini-3.5-flash-lite", thinking_level: str = "medium", timeout_ms: int = 30000):
        self.model_name = model_name
        self.thinking_level = thinking_level
        self.timeout_ms = timeout_ms
        self.aclose_calls = 0

    async def aclose(self) -> None:
        self.aclose_calls += 1


class _FakeMarket:
    def __init__(self):
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1


class _FakeSearch:
    def __init__(self):
        self.aclose_calls = 0

    async def aclose(self) -> None:
        self.aclose_calls += 1


class _FakeScraper:
    def __init__(self, timeout_seconds: float = 5.0):
        self.timeout_seconds = timeout_seconds
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1


class _FakeVectorStore:
    def __init__(self, llm_client=None, db_uri=None):
        self.llm_client = llm_client
        self.db_uri = db_uri
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1


@pytest.fixture(autouse=True)
def _clean_singletons():
    reset_dependency_singletons(app)
    app.dependency_overrides.clear()
    yield
    reset_dependency_singletons(app)
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 1. Lifespan Singleton Initialization, Reuse & Shutdown Cleanup
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lifespan_initializes_reuses_and_cleans_up_all_six_singletons(tmp_path):
    settings = get_settings()
    created_llms: List[_FakeLLM] = []
    created_stores: List[_FakeVectorStore] = []

    def llm_factory(*args, **kwargs):
        inst = _FakeLLM(*args, **kwargs)
        created_llms.append(inst)
        return inst

    def store_factory(llm_client=None, db_uri=None):
        inst = _FakeVectorStore(llm_client=llm_client, db_uri=db_uri or str(tmp_path))
        created_stores.append(inst)
        return inst

    fake_market = _FakeMarket()
    fake_search = _FakeSearch()
    fake_scraper = _FakeScraper(timeout_seconds=settings.SCRAPER_TIMEOUT_SECONDS)

    test_app = FastAPI(lifespan=lifespan)

    @test_app.get("/_test/deps")
    async def inspect_deps(
        request: Request,
        llm=Depends(get_llm_client),
        qa_llm=Depends(get_query_analyzer_llm_client),
        market=Depends(get_market_client),
        search=Depends(get_search_engine),
        scraper=Depends(get_scraper),
        vector_store=Depends(get_vector_store),
        web_rag=Depends(get_web_rag_service),
        vault=Depends(get_document_vault_service),
    ):
        return {
            "llm_id": id(llm),
            "qa_llm_id": id(qa_llm),
            "market_id": id(market),
            "search_id": id(search),
            "scraper_id": id(scraper),
            "vector_store_id": id(vector_store),
            "web_rag_store_id": id(web_rag.vector_store),
            "vault_store_id": id(vault.vector_store),
            "qa_model": qa_llm.model_name,
            "qa_thinking": qa_llm.thinking_level,
            "qa_timeout": qa_llm.timeout_ms,
        }

    with (
        patch.object(main_module, "init_db", new=AsyncMock()) as mock_init_db,
        patch.object(main_module, "close_db", new=AsyncMock()) as mock_close_db,
        patch.object(main_module, "GeminiLLMClient", side_effect=llm_factory),
        patch.object(main_module, "YFinanceMarketClient", return_value=fake_market),
        patch.object(main_module.SearchEngineFactory, "get_search_engine", return_value=fake_search),
        patch.object(main_module, "TrafilaturaWebScraper", return_value=fake_scraper),
        patch.object(main_module, "LanceVectorStore", side_effect=store_factory),
    ):
        async with lifespan(test_app):
            mock_init_db.assert_awaited_once()
            assert len(created_llms) == 2
            assert len(created_stores) == 1

            primary_llm = test_app.state.llm_client
            qa_llm = test_app.state.query_analyzer_llm_client
            assert qa_llm.model_name == settings.GEMINI_QUERY_ANALYZER_MODEL
            assert qa_llm.thinking_level == "minimal"
            assert qa_llm.timeout_ms == 20_000
            assert test_app.state.market_client is fake_market
            assert test_app.state.search_engine is fake_search
            assert test_app.state.scraper is fake_scraper
            assert test_app.state.vector_store is created_stores[0]
            assert test_app.state.vector_store.llm_client is primary_llm

            transport = httpx.ASGITransport(app=test_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                r1 = await client.get("/_test/deps")
                r2 = await client.get("/_test/deps")

            assert r1.status_code == 200
            assert r2.status_code == 200
            d1, d2 = r1.json(), r2.json()

            # Exact same singleton instances across multiple requests
            assert d1 == d2
            assert d1["llm_id"] == id(primary_llm)
            assert d1["qa_llm_id"] == id(qa_llm)
            assert d1["market_id"] == id(fake_market)
            assert d1["search_id"] == id(fake_search)
            assert d1["scraper_id"] == id(fake_scraper)
            assert d1["vector_store_id"] == id(created_stores[0])
            # Shared LanceVectorStore wired into BOTH WebRAGService and DocumentVaultService
            assert d1["web_rag_store_id"] == id(created_stores[0])
            assert d1["vault_store_id"] == id(created_stores[0])

            # Still only 1 LanceVectorStore and 2 LLM clients constructed across requests
            assert len(created_stores) == 1
            assert len(created_llms) == 2

        # Shutdown teardown assertions
        mock_close_db.assert_awaited_once()
        assert created_llms[0].aclose_calls == 1
        assert created_llms[1].aclose_calls == 1
        assert fake_market.close_calls == 1
        assert fake_search.aclose_calls == 1
        assert fake_scraper.close_calls == 1
        assert created_stores[0].close_calls == 1

        for attr in (
            "llm_client",
            "query_analyzer_llm_client",
            "market_client",
            "search_engine",
            "scraper",
            "vector_store",
        ):
            assert getattr(test_app.state, attr, None) is None


@pytest.mark.asyncio
async def test_lifespan_lance_vector_store_connects_once_across_web_and_vault_requests(tmp_path):
    """
    Verifies real LanceVectorStore initialization (os.makedirs + lancedb.connect)
    runs once at startup and is shared across both get_web_rag_service and get_document_vault_service.
    """
    fake_db = MagicMock()
    lance_uri = str(tmp_path / "lancedb_shared")
    test_app = FastAPI(lifespan=lifespan)

    @test_app.get("/_test/services")
    async def services_endpoint(
        web_rag=Depends(get_web_rag_service),
        vault=Depends(get_document_vault_service),
    ):
        return {
            "web_store": id(web_rag.vector_store),
            "vault_store": id(vault.vector_store),
        }

    real_settings = get_settings()
    patched_settings = SimpleNamespace(
        **{
            **real_settings.model_dump(),
            "LANCEDB_URI": lance_uri,
            "GEMINI_API_KEY": "",
        }
    )

    with (
        patch.object(main_module, "init_db", new=AsyncMock()),
        patch.object(main_module, "close_db", new=AsyncMock()),
        patch.object(main_module, "get_settings", return_value=patched_settings),
        patch("app.infrastructure.vector_store.lance_store.get_settings", return_value=patched_settings),
        patch("app.infrastructure.vector_store.lance_store.os.makedirs") as mock_makedirs,
        patch("app.infrastructure.vector_store.lance_store.lancedb.connect", return_value=fake_db) as mock_connect,
    ):
        async with lifespan(test_app):
            transport = httpx.ASGITransport(app=test_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                r1 = await client.get("/_test/services")
                r2 = await client.get("/_test/services")

            assert r1.status_code == 200
            assert r2.status_code == 200
            assert r1.json()["web_store"] == r1.json()["vault_store"]
            assert r2.json()["web_store"] == r1.json()["web_store"]
            assert mock_makedirs.call_count == 1
            assert mock_connect.call_count == 1


@pytest.mark.asyncio
async def test_lifespan_shutdown_is_non_fatal_when_adapter_aclose_raises():
    class _ExplodingAdapter:
        async def aclose(self):
            raise RuntimeError("boom during cleanup")

    test_app = FastAPI(lifespan=lifespan)

    with (
        patch.object(main_module, "init_db", new=AsyncMock()),
        patch.object(main_module, "close_db", new=AsyncMock()) as mock_close_db,
        patch.object(main_module, "GeminiLLMClient", side_effect=[_ExplodingAdapter(), _FakeLLM()]),
        patch.object(main_module, "YFinanceMarketClient", return_value=_FakeMarket()),
        patch.object(main_module.SearchEngineFactory, "get_search_engine", return_value=_FakeSearch()),
        patch.object(main_module, "TrafilaturaWebScraper", return_value=_FakeScraper()),
        patch.object(main_module, "LanceVectorStore", return_value=_FakeVectorStore()),
    ):
        async with lifespan(test_app):
            pass

        mock_close_db.assert_awaited_once()
        assert getattr(test_app.state, "llm_client", None) is None


# ---------------------------------------------------------------------------
# 2. Lazy Fallback (No Lifespan), RLock Re-Entrancy, Reset & Overrides
# ---------------------------------------------------------------------------


def test_lazy_fallback_get_vector_store_first_no_deadlock_and_shared_llm(tmp_path):
    created_llms: List[_FakeLLM] = []
    created_stores: List[_FakeVectorStore] = []

    def llm_factory(*args, **kwargs):
        inst = _FakeLLM(*args, **kwargs)
        created_llms.append(inst)
        return inst

    def store_factory(llm_client=None, db_uri=None):
        inst = _FakeVectorStore(llm_client=llm_client, db_uri=db_uri or str(tmp_path))
        created_stores.append(inst)
        return inst

    with (
        patch("app.api.deps.GeminiLLMClient", side_effect=llm_factory),
        patch("app.api.deps.LanceVectorStore", side_effect=store_factory),
    ):
        # Call get_vector_store() BEFORE get_llm_client() — must not deadlock under RLock
        store_1 = get_vector_store()
        store_2 = get_vector_store()
        llm_1 = get_llm_client()
        llm_2 = get_llm_client()

    assert store_1 is store_2
    assert llm_1 is llm_2
    assert store_1.llm_client is llm_1
    assert len(created_stores) == 1
    assert len(created_llms) == 1


def test_lazy_fallback_thread_safety_and_reset_dependency_singletons():
    with (
        patch("app.api.deps.GeminiLLMClient", side_effect=lambda *a, **kw: _FakeLLM(*a, **kw)),
        patch("app.api.deps.LanceVectorStore", side_effect=lambda llm_client=None: _FakeVectorStore(llm_client=llm_client)),
    ):
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            stores = list(pool.map(lambda _: get_vector_store(), range(12)))

        first_store = stores[0]
        assert all(s is first_store for s in stores)

        # Reset clears fallback singletons so next call creates a new instance
        reset_dependency_singletons()
        new_store = get_vector_store()
        assert new_store is not first_store


@pytest.mark.asyncio
async def test_lazy_fallback_via_http_without_lifespan_and_dependency_overrides():
    created_stores: List[_FakeVectorStore] = []

    def store_factory(llm_client=None):
        inst = _FakeVectorStore(llm_client=llm_client)
        created_stores.append(inst)
        return inst

    # Ensure app.state starts without singletons (no lifespan run)
    reset_dependency_singletons(app)

    with (
        patch("app.api.deps.GeminiLLMClient", side_effect=lambda *a, **kw: _FakeLLM(*a, **kw)),
        patch("app.api.deps.YFinanceMarketClient", side_effect=_FakeMarket),
        patch("app.api.deps.SearchEngineFactory.get_search_engine", side_effect=_FakeSearch),
        patch("app.api.deps.TrafilaturaWebScraper", side_effect=_FakeScraper),
        patch("app.api.deps.LanceVectorStore", side_effect=store_factory),
    ):
        # Calling FastAPI app without lifespan triggers lazy fallback and reuses singletons
        s1 = get_web_rag_service(
            llm=get_llm_client(),
            query_analyzer_llm=get_query_analyzer_llm_client(),
            search=get_search_engine(),
            scraper=get_scraper(),
            market=get_market_client(),
            vector_store=get_vector_store(),
        )
        v1 = get_document_vault_service(
            llm=get_llm_client(),
            vector_store=get_vector_store(),
        )
        assert s1.vector_store is v1.vector_store
        assert len(created_stores) == 1

    # Verify HTTP requests through `app` without lifespan resolve and reuse singletons
    http_markets: List[_FakeMarket] = []

    def market_factory():
        m = _FakeMarket()
        m.get_quote = AsyncMock(return_value=None)
        m.resolve_ticker = AsyncMock(return_value="NONEXISTENT999")
        http_markets.append(m)
        return m

    reset_dependency_singletons(app)
    with patch("app.api.deps.YFinanceMarketClient", side_effect=market_factory):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r1 = await client.get("/api/v2/stocks/NONEXISTENT999/quote")
            r2 = await client.get("/api/v2/stocks/NONEXISTENT999/quote")
        assert r1.status_code == 404
        assert r2.status_code == 404
        assert len(http_markets) == 1
        assert http_markets[0].get_quote.await_count == 2

    # Verify app.dependency_overrides still intercepts Depends(...) cleanly
    override_market = MagicMock()
    override_market.get_quote = AsyncMock(return_value=None)
    override_market.resolve_ticker = AsyncMock(return_value="NONEXISTENT999")
    app.dependency_overrides[get_market_client] = lambda: override_market

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/api/v2/stocks/NONEXISTENT999/quote")
    assert res.status_code == 404
    override_market.get_quote.assert_awaited_once()


# ---------------------------------------------------------------------------
# 3. Pure ASGI ProcessTimeMiddleware Tests
# ---------------------------------------------------------------------------


def test_main_has_no_base_http_middleware():
    assert not issubclass(ProcessTimeMiddleware, BaseHTTPMiddleware)
    source = inspect.getsource(main_module)
    assert "BaseHTTPMiddleware" not in source
    assert '@app.middleware("http")' not in source


@pytest.mark.asyncio
async def test_process_time_middleware_injects_header_and_passes_non_http_scopes():
    downstream_scopes: List[str] = []

    async def dummy_app(scope, receive, send):
        downstream_scopes.append(scope["type"])
        if scope["type"] == "http":
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send({"type": "http.response.body", "body": b'{"ok":true}'})

    wrapped = ProcessTimeMiddleware(dummy_app)

    async def noop_receive():
        return {"type": "websocket.connect"}

    async def noop_send(msg):
        pass

    await wrapped({"type": "websocket", "path": "/ws"}, noop_receive, noop_send)
    assert downstream_scopes == ["websocket"]

    transport = httpx.ASGITransport(app=wrapped)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/ping")

    assert resp.status_code == 200
    assert "X-Process-Time" in resp.headers
    assert re.match(r"^\d+\.\d{3}s$", resp.headers["X-Process-Time"])


@pytest.mark.asyncio
async def test_process_time_middleware_streams_sse_incrementally_without_buffering():
    release_second_chunk = asyncio.Event()
    first_chunk_forwarded = asyncio.Event()
    received_messages: List[Dict[str, Any]] = []

    async def sse_endpoint(request):
        async def event_gen():
            yield b'event: status\ndata: {"step":"start"}\n\n'
            await release_second_chunk.wait()
            yield b'event: complete\ndata: {"done":true}\n\n'

        return StreamingResponse(event_gen(), media_type="text/event-stream")

    starlette_app = Starlette(routes=[Route("/stream", sse_endpoint)])
    middleware = ProcessTimeMiddleware(starlette_app)

    disconnect_event = asyncio.Event()
    request_sent = False

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect_event.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        received_messages.append(message)
        if (
            message["type"] == "http.response.body"
            and b'"step":"start"' in message.get("body", b"")
        ):
            first_chunk_forwarded.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/stream",
        "raw_path": b"/stream",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    try:
        task = asyncio.create_task(middleware(scope, receive, send))

        # First chunk MUST be delivered before the second chunk is released
        await asyncio.wait_for(first_chunk_forwarded.wait(), timeout=2.0)
        assert not task.done()

        start_msgs = [m for m in received_messages if m["type"] == "http.response.start"]
        assert len(start_msgs) == 1
        header_dict = {k.lower(): v for k, v in start_msgs[0]["headers"]}
        assert b"x-process-time" in header_dict
        assert re.match(rb"^\d+\.\d{3}s$", header_dict[b"x-process-time"])

        release_second_chunk.set()
        await asyncio.wait_for(task, timeout=2.0)

        body_bytes = b"".join(
            m.get("body", b"")
            for m in received_messages
            if m["type"] == "http.response.body"
        )
        assert b"event: status" in body_bytes
        assert b"event: complete" in body_bytes
    finally:
        release_second_chunk.set()
        disconnect_event.set()
