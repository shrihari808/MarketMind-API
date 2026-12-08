"""
Unit tests for MarketDashboardService:
- Per-country asyncio.Lock anti-stampede & double-checked DB re-read on cold-cache miss
- Never overwriting good DB cache on failed live/movers fetch
- Serving last-known-good DB snapshot with stale=True on force_refresh failure
- Safe empty fallback on cold miss / force_refresh failure with no DB snapshot (no UnboundLocalError)
- Stale SWR background revalidation skipping duplicate tasks when lock is already held
"""

import asyncio
from datetime import timedelta
from typing import AsyncIterator, List, Optional, Type, TypeVar
from unittest.mock import patch

import pytest
import pytest_asyncio
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.services.dashboard as dashboard_mod
from app.core.database import Base, DashboardCacheRecord, utcnow_naive
from app.domain.interfaces.llm import LLMClient
from app.domain.interfaces.market import MarketDataClient
from app.domain.schemas.market import (
    MarketDashboardSnapshot,
    MarketIndex,
    PromptSuggestion,
    StockFundamentals,
    StockMover,
    StockQuote,
)
from app.services.dashboard import MarketDashboardService

T = TypeVar("T", bound=BaseModel)


class StubDashboardLLM(LLMClient):
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = 0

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
        self.calls += 1
        if self.fail:
            raise RuntimeError("LLM unavailable")
        return response_schema.model_validate(
            {
                "market_sentiment": "Markets advanced broadly across large-cap equities today.\n\nFinancials and industrials led gains.",
                "prompt_suggestions": [
                    {"header": "Nifty Rally", "prompt": "What drove today's Nifty 50 rally?"},
                    {"header": "Auto Outlook", "prompt": "Analyze Tata Motors domestic EV growth."},
                    {"header": "Bank Margins", "prompt": "Evaluate HDFC Bank net interest margins."},
                    {"header": "IT Valuations", "prompt": "Compare Indian IT sector valuation multiples."},
                ],
            }
        )

    async def generate_multimodal_stream(
        self, prompt: str, file_bytes: bytes, mime_type: str = "application/pdf", system_prompt: Optional[str] = None
    ) -> AsyncIterator[str]:
        yield ""

    async def get_embeddings(self, texts: List[str], batch_size: Optional[int] = None) -> List[List[float]]:
        return []


class StubDashboardMarket(MarketDataClient):
    def __init__(
        self,
        *,
        indices: Optional[List[MarketIndex]] = None,
        movers_ok: bool = True,
        raise_on_fetch: bool = False,
        delay_seconds: float = 0.0,
    ):
        self._indices = (
            indices
            if indices is not None
            else [
                MarketIndex(symbol="^NSEI", name="NIFTY 50", price=24500.0, change=120.0, change_percent=0.49),
                MarketIndex(symbol="^BSESN", name="BSE SENSEX", price=80500.0, change=350.0, change_percent=0.44),
            ]
        )
        self.movers_ok = movers_ok
        self.raise_on_fetch = raise_on_fetch
        self.delay_seconds = delay_seconds
        self.index_calls = 0
        self.mover_calls = 0

    async def get_quote(self, ticker: str) -> Optional[StockQuote]:
        return None

    async def get_quotes_batch(self, tickers: List[str]) -> List[StockQuote]:
        return []

    async def get_market_indices(self, country: str = "IN") -> List[MarketIndex]:
        self.index_calls += 1
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        if self.raise_on_fetch:
            raise RuntimeError("Yahoo Finance 429")
        return list(self._indices)

    async def fetch_top_movers_with_status(self, country: str = "IN"):
        self.mover_calls += 1
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        if self.raise_on_fetch:
            raise RuntimeError("Yahoo Finance 429")
        if not self.movers_ok:
            return {"gainers": [], "losers": []}, False
        return (
            {
                "gainers": [
                    StockMover(
                        ticker="TMPV.NS",
                        name="Tata Motors",
                        price=720.0,
                        change_percent=3.2,
                        summary="Up 3.2% today",
                    )
                ],
                "losers": [
                    StockMover(
                        ticker="INFY.NS",
                        name="Infosys",
                        price=1820.0,
                        change_percent=-1.4,
                        summary="Down 1.4% today",
                    )
                ],
            },
            True,
        )

    async def get_top_movers(self, country: str = "IN") -> dict:
        movers, _ = await self.fetch_top_movers_with_status(country)
        return movers

    async def get_fundamentals(self, ticker: str) -> Optional[StockFundamentals]:
        return None

    async def resolve_ticker(self, query: str) -> Optional[str]:
        return None


@pytest_asyncio.fixture
async def in_memory_db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(dashboard_mod, "async_session_factory", session_factory)
    yield session_factory
    await engine.dispose()


def _make_good_snapshot(country: str = "IN", index_price: float = 24000.0) -> MarketDashboardSnapshot:
    return MarketDashboardSnapshot(
        country=country,
        indices=[
            MarketIndex(symbol="^NSEI", name="NIFTY 50", price=index_price, change=100.0, change_percent=0.42)
        ],
        top_gainers=[
            StockMover(ticker="RELIANCE.NS", name="Reliance Industries", price=1350.0, change_percent=2.1, summary="Up 2.1% today")
        ],
        top_losers=[
            StockMover(ticker="TCS.NS", name="TCS", price=4100.0, change_percent=-0.9, summary="Down 0.9% today")
        ],
        market_sentiment="Good cached market brief.",
        prompt_suggestions=[
            PromptSuggestion(header="Nifty Trend", prompt="Analyze Nifty trend"),
            PromptSuggestion(header="Reliance", prompt="Analyze Reliance"),
            PromptSuggestion(header="TCS", prompt="Analyze TCS"),
            PromptSuggestion(header="Banks", prompt="Analyze Banks"),
        ],
    )


@pytest.mark.asyncio
async def test_cold_cache_stampede_single_refresh_via_double_checked_lock(in_memory_db):
    market = StubDashboardMarket(delay_seconds=0.05)
    llm = StubDashboardLLM()
    svc1 = MarketDashboardService(market_client=market, llm_client=llm)
    svc2 = MarketDashboardService(market_client=market, llm_client=llm)
    svc3 = MarketDashboardService(market_client=market, llm_client=llm)

    results = await asyncio.gather(
        svc1.get_snapshot("IN"),
        svc2.get_snapshot("IN"),
        svc3.get_snapshot("IN"),
    )

    assert all(r["enabled"] is True and r["stale"] is False for r in results)
    assert all(r["data"]["indices"][0]["price"] == 24500.0 for r in results)
    # Anti-stampede lock + double-checked DB re-read ensures only 1 Yahoo/LLM refresh
    assert market.index_calls == 1
    assert market.mover_calls == 1
    assert llm.calls == 1


@pytest.mark.asyncio
async def test_failed_fetch_or_bad_movers_never_overwrites_good_db_cache(in_memory_db):
    # Seed a good DB snapshot
    seed = _make_good_snapshot("IN", index_price=24123.0)
    async with in_memory_db() as session:
        session.add(
            DashboardCacheRecord(
                country="IN",
                data_json=seed.model_dump_json(),
                updated_at=utcnow_naive(),
            )
        )
        await session.commit()

    # 1. movers_ok=False should not overwrite good DB snapshot, and force_refresh returns cached data with stale=True
    bad_movers_svc = MarketDashboardService(
        market_client=StubDashboardMarket(movers_ok=False),
        llm_client=StubDashboardLLM(),
    )
    res_bad_movers = await bad_movers_svc.get_snapshot("IN", force_refresh=True)
    assert res_bad_movers["enabled"] is True
    assert res_bad_movers["stale"] is True
    assert res_bad_movers["data"]["indices"][0]["price"] == 24123.0

    # 2. Zeroed/empty indices should not overwrite good DB snapshot
    zero_indices_svc = MarketDashboardService(
        market_client=StubDashboardMarket(
            indices=[MarketIndex(symbol="^NSEI", name="NIFTY 50", price=0.0, change=0.0, change_percent=0.0)]
        ),
        llm_client=StubDashboardLLM(),
    )
    res_zero = await zero_indices_svc.get_snapshot("IN", force_refresh=True)
    assert res_zero["stale"] is True
    assert res_zero["data"]["indices"][0]["price"] == 24123.0

    # 3. Exception during force_refresh should serve last-known-good DB snapshot with stale=True
    exc_svc = MarketDashboardService(
        market_client=StubDashboardMarket(raise_on_fetch=True),
        llm_client=StubDashboardLLM(),
    )
    res_exc = await exc_svc.get_snapshot("IN", force_refresh=True)
    assert res_exc["stale"] is True
    assert res_exc["data"]["indices"][0]["price"] == 24123.0


@pytest.mark.asyncio
async def test_cold_miss_and_force_refresh_exception_without_cache_returns_safe_empty_snapshot(in_memory_db):
    exc_svc = MarketDashboardService(
        market_client=StubDashboardMarket(raise_on_fetch=True),
        llm_client=StubDashboardLLM(),
    )

    res_miss = await exc_svc.get_snapshot("US", force_refresh=False)
    assert res_miss["enabled"] is True
    assert res_miss["stale"] is True
    assert res_miss["data"]["country"] == "US"
    assert res_miss["data"]["indices"] == []

    res_force = await exc_svc.get_snapshot("US", force_refresh=True)
    assert res_force["enabled"] is True
    assert res_force["stale"] is True
    assert res_force["data"]["country"] == "US"
    assert res_force["data"]["indices"] == []


@pytest.mark.asyncio
async def test_stale_swr_skips_duplicate_background_task_when_lock_is_held(in_memory_db):
    seed = _make_good_snapshot("IN", index_price=24050.0)
    stale_time = utcnow_naive() - timedelta(hours=3)
    async with in_memory_db() as session:
        session.add(
            DashboardCacheRecord(
                country="IN",
                data_json=seed.model_dump_json(),
                updated_at=stale_time,
            )
        )
        await session.commit()

    svc = MarketDashboardService(
        market_client=StubDashboardMarket(),
        llm_client=StubDashboardLLM(),
    )

    lock = svc._get_country_lock("IN")
    real_create_task = asyncio.create_task
    bg_tasks = []

    def spy_create_task(coro, *args, **kwargs):
        task = real_create_task(coro, *args, **kwargs)
        if getattr(getattr(coro, "cr_code", None), "co_name", "") == "_safe_background_revalidate":
            bg_tasks.append(task)
        return task

    # Hold lock to simulate active background revalidation -> no background task scheduled
    async with lock:
        with patch("app.services.dashboard.asyncio.create_task", side_effect=spy_create_task):
            res = await svc.get_snapshot("IN")

    assert res["stale"] is True
    assert res["data"]["indices"][0]["price"] == 24050.0
    assert bg_tasks == []

    # When lock is NOT held, stale SWR schedules exactly 1 background task
    with patch("app.services.dashboard.asyncio.create_task", side_effect=spy_create_task):
        res2 = await svc.get_snapshot("IN")

    assert res2["stale"] is True
    assert len(bg_tasks) == 1
    await asyncio.gather(*bg_tasks)
