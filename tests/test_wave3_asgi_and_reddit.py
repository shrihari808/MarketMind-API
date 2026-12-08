"""
Wave 3 Milestone M4 Tests — Pure ASGI IPRateLimitMiddleware & Single-Search RedditRAGService (#21).
"""

import asyncio
import inspect
from typing import Any, AsyncIterator, Dict, List, Optional, Type, TypeVar
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import StreamingResponse
from starlette.routing import Route
from starlette.applications import Starlette

import app.core.rate_limiter as rate_limiter_module
from app.core.config import get_settings
from app.core.rate_limiter import IPRateLimitMiddleware, SlidingWindowRateLimiter, rate_limiter
from app.domain.interfaces.llm import LLMClient
from app.domain.interfaces.scraper import WebScraper
from app.domain.interfaces.search import SearchEngine
from app.domain.schemas.rag import (
    CommunitySentimentResult,
    ScrapedDocument,
    SourceCitation,
)
from app.services.reddit_rag import RedditRAGService

T = TypeVar("T", bound=BaseModel)


# ---------------------------------------------------------------------------
# Stubs for RedditRAGService Tests (Zero external network/LLM calls)
# ---------------------------------------------------------------------------


class StubSearchEngine(SearchEngine):
    def __init__(self, results: List[SourceCitation]):
        self.results = results
        self.search_calls: List[Dict[str, Any]] = []

    async def search(
        self,
        query: str,
        max_results: int = 5,
        country: str = "IN",
        timelimit: Optional[str] = None,
    ) -> List[SourceCitation]:
        self.search_calls.append(
            {
                "query": query,
                "max_results": max_results,
                "country": country,
                "timelimit": timelimit,
            }
        )
        return list(self.results)

    async def search_news(
        self,
        query: str,
        max_results: int = 5,
        country: str = "IN",
        timelimit: Optional[str] = None,
    ) -> List[SourceCitation]:
        return []


class StubLLMClient(LLMClient):
    def __init__(self):
        self.structured_calls = 0

    async def generate_stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
    ) -> AsyncIterator[str]:
        yield "stub"

    async def generate_text(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
    ) -> str:
        return "stub"

    async def generate_structured(
        self,
        prompt: str,
        response_schema: Type[T],
        system_prompt: Optional[str] = None,
    ) -> T:
        self.structured_calls += 1
        return CommunitySentimentResult(
            topic="Tata Motors",
            overall_sentiment="Bullish",
            sentiment_score=0.62,
            summary="Retail investors highlight EV growth and debt reduction.",
            bullish_arguments=["Strong EV pipeline", "Improving margins"],
            bearish_arguments=["JLR cyclicality"],
        )  # type: ignore[return-value]

    async def generate_multimodal_stream(
        self,
        prompt: str,
        file_bytes: bytes,
        mime_type: str = "application/pdf",
        system_prompt: Optional[str] = None,
    ) -> AsyncIterator[str]:
        yield "stub"

    async def get_embeddings(
        self,
        texts: List[str],
        batch_size: Optional[int] = None,
        task_type: Optional[str] = None,
        title: Optional[str] = None,
    ) -> List[List[float]]:
        return [[0.0] * 4 for _ in texts]


class StubScraper(WebScraper):
    async def scrape(self, url: str) -> ScrapedDocument:
        return ScrapedDocument(
            url=url,
            title="Reddit Thread",
            content="Retail discussion about Tata Motors margin expansion.",
            success=True,
        )

    async def scrape_many(self, urls: List[str]) -> List[ScrapedDocument]:
        return [await self.scrape(u) for u in urls]


# ---------------------------------------------------------------------------
# 1. Single-Search RedditRAGService Tests
# ---------------------------------------------------------------------------


def _sample_citations() -> List[SourceCitation]:
    return [
        SourceCitation(
            id=1,
            title="Non-Reddit News",
            url="https://example.com/news/tata-motors",
            snippet="General article",
        ),
        SourceCitation(
            id=2,
            title="Tata Motors EV discussion",
            url="https://www.reddit.com/r/IndianStockMarket/comments/111/tata_ev/",
            snippet="Bullish on EVs",
        ),
        SourceCitation(
            id=3,
            title="Tata Motors Q4 view",
            url="https://www.reddit.com/r/IndianStreetBets/comments/222/tata_q4/",
            snippet="Watch JLR numbers",
        ),
        SourceCitation(
            id=4,
            title="Reddit profile link",
            url="https://www.reddit.com/user/analyst123",
            snippet="User post",
        ),
        SourceCitation(
            id=5,
            title="DalalStreetBets view",
            url="https://www.reddit.com/r/dalalstreetbets/comments/333/tata/",
            snippet="Long term hold",
        ),
        SourceCitation(
            id=6,
            title="Fourth subreddit post",
            url="https://www.reddit.com/r/stocks/comments/444/tata/",
            snippet="Valuation check",
        ),
        SourceCitation(
            id=7,
            title="Fifth subreddit post",
            url="https://www.reddit.com/r/investing/comments/555/tata/",
            snippet="Should be truncated past 4",
        ),
    ]


def test_select_reddit_citations_prioritization():
    citations = _sample_citations()
    selected = RedditRAGService._select_reddit_citations(citations)
    assert len(selected) == 4
    assert all("reddit.com/r/" in c.url for c in selected)
    assert [c.id for c in selected] == [2, 3, 5, 6]

    # Fallback to general reddit.com links when no /r/ links exist
    general_reddit = [
        SourceCitation(id=1, title="Other", url="https://example.com/a"),
        SourceCitation(id=2, title="Reddit home", url="https://www.reddit.com/search?q=tata"),
    ]
    selected_general = RedditRAGService._select_reddit_citations(general_reddit)
    assert [c.id for c in selected_general] == [2]

    # Final fallback to top 3 citations when no Reddit links exist
    no_reddit = [
        SourceCitation(id=i, title=f"Doc {i}", url=f"https://example.com/{i}")
        for i in range(1, 6)
    ]
    selected_fallback = RedditRAGService._select_reddit_citations(no_reddit)
    assert [c.id for c in selected_fallback] == [1, 2, 3]


@pytest.mark.asyncio
async def test_reddit_stream_sentiment_calls_search_once_and_matches_sources():
    citations = _sample_citations()
    search_engine = StubSearchEngine(citations)
    llm = StubLLMClient()
    service = RedditRAGService(
        llm_client=llm,
        search_engine=search_engine,
        scraper=StubScraper(),
    )

    with patch.object(
        service,
        "_fetch_reddit_thread",
        new=AsyncMock(return_value={"title": "Thread", "content": "Bullish retail sentiment", "url": "https://reddit.com/r/test"}),
    ):
        events = [ev async for ev in service.stream_sentiment("Tata Motors", country="IN")]

    assert len(search_engine.search_calls) == 1
    call = search_engine.search_calls[0]
    assert call["max_results"] == get_settings().MAX_SEARCH_RESULTS
    assert call["country"] == "IN"
    assert call["timelimit"] == "m"

    sources_events = [ev for ev in events if ev.event == "sources"]
    complete_events = [ev for ev in events if ev.event == "complete"]
    assert len(sources_events) == 1
    assert len(complete_events) == 1

    emitted_sources = sources_events[0].data["sources"]
    top_discussions = complete_events[0].data["sentiment"]["top_discussions"]
    assert emitted_sources == top_discussions
    assert len(emitted_sources) == 4
    assert all("reddit.com/r/" in item["url"] for item in emitted_sources)


@pytest.mark.asyncio
async def test_analyze_sentiment_skips_search_with_prefetched_citations():
    citations = _sample_citations()
    search_engine = StubSearchEngine(citations)
    llm = StubLLMClient()
    service = RedditRAGService(
        llm_client=llm,
        search_engine=search_engine,
        scraper=StubScraper(),
    )

    with patch.object(
        service,
        "_fetch_reddit_thread",
        new=AsyncMock(return_value={"title": "Thread", "content": "Retail content", "url": "https://reddit.com/r/test"}),
    ):
        result = await service.analyze_sentiment(
            "Tata Motors",
            country="IN",
            prefetched_citations=citations,
        )

    assert len(search_engine.search_calls) == 0
    assert [c.id for c in result.top_discussions] == [2, 3, 5, 6]


# ---------------------------------------------------------------------------
# 2. Pure ASGI IPRateLimitMiddleware Tests
# ---------------------------------------------------------------------------


def test_rate_limiter_has_no_base_http_middleware():
    assert not issubclass(IPRateLimitMiddleware, BaseHTTPMiddleware)
    source = inspect.getsource(rate_limiter_module)
    assert "BaseHTTPMiddleware" not in source


def test_get_client_ip_from_scope_extraction_order():
    limiter = SlidingWindowRateLimiter()

    # 1. X-Forwarded-For wins (first comma-separated trimmed IP)
    scope_xff = {
        "type": "http",
        "headers": [
            (b"x-real-ip", b"198.51.100.10"),
            (b"x-forwarded-for", b" 203.0.113.5 , 70.41.3.18 "),
        ],
        "client": ("10.0.0.1", 5000),
    }
    assert limiter.get_client_ip_from_scope(scope_xff) == "203.0.113.5"

    # 2. X-Real-IP next
    scope_real = {
        "type": "http",
        "headers": [(b"x-real-ip", b" 198.51.100.42 ")],
        "client": ("10.0.0.1", 5000),
    }
    assert limiter.get_client_ip_from_scope(scope_real) == "198.51.100.42"

    # 3. scope["client"][0] fallback
    scope_client = {
        "type": "http",
        "headers": [],
        "client": ("192.0.2.99", 8080),
    }
    assert limiter.get_client_ip_from_scope(scope_client) == "192.0.2.99"

    # 4. Default fallback when no headers or client
    assert limiter.get_client_ip_from_scope({"type": "http", "headers": []}) == "127.0.0.1"


@pytest.mark.asyncio
async def test_asgi_rate_limiter_passthrough_exempts_and_429_headers():
    orig_enabled = rate_limiter.is_enabled
    orig_limit = rate_limiter.limit_per_minute
    rate_limiter.reset()

    downstream_scopes: List[str] = []

    async def dummy_asgi_app(scope, receive, send):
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

    wrapped = IPRateLimitMiddleware(dummy_asgi_app)

    try:
        rate_limiter.set_enabled(True)
        rate_limiter.set_limit(2)

        # Non-HTTP scope passes straight through without touching rate limiter
        async def noop_receive():
            return {"type": "websocket.connect"}

        async def noop_send(message):
            pass

        await wrapped({"type": "websocket", "path": "/ws"}, noop_receive, noop_send)
        assert downstream_scopes == ["websocket"]

        transport = httpx.ASGITransport(app=wrapped)
        headers = {"X-Forwarded-For": "198.51.100.77"}
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/api/v2/rag/web", headers=headers)).status_code == 200
            assert (await client.get("/api/v2/rag/web", headers=headers)).status_code == 200

            # 3rd request blocked with 429 JSON + Retry-After
            blocked = await client.get("/api/v2/rag/web", headers=headers)
            assert blocked.status_code == 429
            assert "Retry-After" in blocked.headers
            assert int(blocked.headers["Retry-After"]) >= 1
            body = blocked.json()
            assert body["error"] == "Too Many Requests"
            assert "Rate limit exceeded" in body["detail"]
            assert body["retry_after_seconds"] == int(blocked.headers["Retry-After"])

            # Exempt paths and /api/v2/health* still bypass even after limit exceeded
            for exempt in list(IPRateLimitMiddleware.EXEMPT_PATHS) + ["/api/v2/health/deep-check"]:
                resp = await client.get(exempt, headers=headers)
                assert resp.status_code == 200, f"Expected exempt path {exempt} to pass"
    finally:
        rate_limiter.reset()
        rate_limiter.set_enabled(orig_enabled)
        rate_limiter.set_limit(orig_limit)


@pytest.mark.asyncio
async def test_asgi_rate_limiter_streams_sse_without_buffering():
    orig_enabled = rate_limiter.is_enabled
    orig_limit = rate_limiter.limit_per_minute
    rate_limiter.reset()

    release_second_chunk = asyncio.Event()
    received_messages: List[Dict[str, Any]] = []
    first_chunk_forwarded = asyncio.Event()

    async def sse_endpoint(request):
        async def event_gen():
            yield b"event: status\ndata: {\"step\":\"start\"}\n\n"
            await release_second_chunk.wait()
            yield b"event: complete\ndata: {\"done\":true}\n\n"

        return StreamingResponse(event_gen(), media_type="text/event-stream")

    starlette_app = Starlette(routes=[Route("/stream", sse_endpoint)])
    middleware = IPRateLimitMiddleware(starlette_app)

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
            and b"\"step\":\"start\"" in message.get("body", b"")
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
        "headers": [(b"x-real-ip", b"203.0.113.88")],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    try:
        rate_limiter.set_enabled(True)
        rate_limiter.set_limit(10)

        task = asyncio.create_task(middleware(scope, receive, send))

        # Wait for the first SSE chunk to be sent BEFORE the generator can emit the second chunk.
        # Under BaseHTTPMiddleware or buffered middleware, this would deadlock/timeout.
        await asyncio.wait_for(first_chunk_forwarded.wait(), timeout=2.0)

        assert any(
            m["type"] == "http.response.start" and m["status"] == 200
            for m in received_messages
        )
        assert not task.done()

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
        rate_limiter.reset()
        rate_limiter.set_enabled(orig_enabled)
        rate_limiter.set_limit(orig_limit)
