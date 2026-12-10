"""
MarketMind Intelligence API v2.
High-Performance Financial RAG, Real-Time Market Intelligence & Multimodal Analytics Engine.
Clean Architecture, SOLID principles, and strict 512 MB RAM footprint.
"""

import inspect
import os
import re
import sys
import time
from typing import Any

# Enforce single-thread BLAS/math execution to eliminate OpenBLAS memory retry errors
# and guarantee low memory footprint (<512 MB RAM) on Windows and cloud hosts
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"

from contextlib import asynccontextmanager
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.deps import reset_dependency_singletons
from app.core.config import get_settings
from app.core.database import init_db, close_db
from app.core.logging import logger
from app.core.rate_limiter import IPRateLimitMiddleware
from app.api.v2.router import api_v2_router
from app.infrastructure.llm.gemini import GeminiLLMClient
from app.infrastructure.macro.fred_client import FREDMacroClient
from app.infrastructure.market.yfinance_client import YFinanceMarketClient
from app.infrastructure.scrapers.web_scraper import TrafilaturaWebScraper
from app.infrastructure.search.factory import SearchEngineFactory
from app.infrastructure.vector_store.lance_store import LanceVectorStore


class NormalizePathMiddleware:
    """
    Normalizes consecutive slashes in HTTP request paths (e.g. '//api/v2/...' -> '/api/v2/...')
    so requests route correctly even if clients send URLs with extra slashes.
    """
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = scope.get("path", "")
            if "//" in path:
                normalized_path = re.sub(r"/+", "/", path)
                scope["path"] = normalized_path
                if "raw_path" in scope:
                    scope["raw_path"] = normalized_path.encode("ascii")
        await self.app(scope, receive, send)


class ProcessTimeMiddleware:
    """
    Pure ASGI middleware measuring request processing time and injecting
    `X-Process-Time` on `http.response.start` without buffering streaming bodies.
    """
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        start_time = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                duration = time.perf_counter() - start_time
                if "headers" not in message:
                    message["headers"] = []
                headers = MutableHeaders(scope=message)
                headers["X-Process-Time"] = f"{duration:.3f}s"
            await send(message)

        await self.app(scope, receive, send_wrapper)


async def _close_adapter(adapter: Any) -> None:
    """Best-effort non-fatal cleanup for async/sync infrastructure adapters."""
    try:
        aclose_fn = getattr(adapter, "aclose", None)
        if callable(aclose_fn):
            result = aclose_fn()
            if inspect.isawaitable(result):
                await result
            return
        close_fn = getattr(adapter, "close", None)
        if callable(close_fn):
            result = close_fn()
            if inspect.isawaitable(result):
                await result
    except Exception as exc:
        logger.debug(f"[Lifespan] Non-fatal cleanup notice for {type(adapter).__name__}: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Manages application startup and shutdown events.
    Initializes database tables, shared infrastructure singletons, and releases connection pools cleanly.
    """
    logger.info("Initializing MarketMind API v2 application...")
    await init_db()

    settings = get_settings()
    llm_client = GeminiLLMClient()
    app.state.llm_client = llm_client
    app.state.query_analyzer_llm_client = GeminiLLMClient(
        model_name=settings.GEMINI_QUERY_ANALYZER_MODEL,
        thinking_level="minimal",
        timeout_ms=20_000,
    )
    app.state.market_client = YFinanceMarketClient()
    app.state.macro_client = FREDMacroClient()
    app.state.search_engine = SearchEngineFactory.get_search_engine()
    app.state.scraper = TrafilaturaWebScraper(timeout_seconds=settings.SCRAPER_TIMEOUT_SECONDS)
    app.state.vector_store = LanceVectorStore(llm_client=app.state.llm_client)

    logger.info("MarketMind API v2 startup complete. Ready for requests.")
    try:
        yield
    finally:
        logger.info("Shutting down MarketMind API v2 application...")
        singleton_attrs = (
            "vector_store",
            "scraper",
            "search_engine",
            "macro_client",
            "market_client",
            "query_analyzer_llm_client",
            "llm_client",
        )
        seen_ids: set[int] = set()
        for attr_name in singleton_attrs:
            client = getattr(app.state, attr_name, None)
            if client is None:
                continue
            obj_id = id(client)
            if obj_id not in seen_ids:
                seen_ids.add(obj_id)
                await _close_adapter(client)
            setattr(app.state, attr_name, None)

        reset_dependency_singletons(app)
        await close_db()
        logger.info("MarketMind API v2 shutdown complete.")


# Initialize FastAPI application
settings = get_settings()
app = FastAPI(
    title="MarketMind Intelligence API v2",
    version="2.0.0",
    description=(
        "Institutional-grade Financial Intelligence API featuring streaming Web RAG, "
        "native Multimodal Document analysis, Reddit community sentiment, "
        "real-time market dashboards (SWR cached), and deep equity research PDF generation."
    ),
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan
)

# --- 1. Path Normalization Middleware (prevents 404 on URLs with consecutive slashes) ---
app.add_middleware(NormalizePathMiddleware)

# --- 2. IP Rate Limiting Middleware (25 req/min) ---
app.add_middleware(IPRateLimitMiddleware)

# --- 3. CORS Middleware ---
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://.*",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"]
)


# --- 4. Request Timing & Process Monitoring Middleware (Pure ASGI) ---
app.add_middleware(ProcessTimeMiddleware)


# --- 5. Global Exception Handler ---
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception(f"[GlobalException] Unhandled error during request to {request.url.path}: {exc}")
    return JSONResponse(
        status_code=500,
        content={
            "error": "Internal Server Error",
            "detail": str(exc) if settings.DEBUG else "An unexpected server error occurred."
        }
    )


# --- 6. Mount API v2 Master Router ---
app.include_router(api_v2_router)


# --- 7. Mount Frontend Static Distribution (Hybrid Host Support) ---
frontend_dist_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "dist")
frontend_assets_dir = os.path.join(frontend_dist_dir, "assets")

if os.path.exists(frontend_assets_dir):
    from fastapi.staticfiles import StaticFiles
    app.mount("/assets", StaticFiles(directory=frontend_assets_dir), name="frontend-assets")


# --- 8. Root Landing Endpoint ---
@app.api_route("/", methods=["GET", "HEAD"], tags=["Root"], summary="MarketMind v2 API Gateway Welcome & Web Terminal")
async def root_gateway(request: Request):
    accept_header = request.headers.get("accept", "")
    index_file = os.path.join(frontend_dist_dir, "index.html")

    # If browser requests HTML and frontend distribution is built, serve the web terminal
    if "text/html" in accept_header and os.path.exists(index_file):
        from fastapi.responses import FileResponse
        return FileResponse(index_file)

    return {
        "service": "MarketMind Intelligence API",
        "version": "2.0.0",
        "status": "online",
        "documentation": "/docs",
        "v2_endpoints": "/api/v2",
        "web_terminal": "https://market-mind-api.vercel.app",
        "architecture": "Clean Architecture & SOLID",
        "memory_optimized": True
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)

