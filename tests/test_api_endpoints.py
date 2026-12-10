"""
Integration Tests for MarketMind API v2 REST Endpoints.
Covers Gateway, Health, Rate Limit Configuration, Chat Sessions, Stocks, Dashboard, and Reddit Sentiment.
"""

import pytest
import httpx
from datetime import datetime, timezone
from app.main import app
from app.api.deps import (
    get_market_client,
    get_macro_client,
    get_dashboard_service,
    get_reddit_rag_service,
)
from app.domain.schemas.market import (
    BalanceSheetRow,
    CashFlowRow,
    ComputedValuationMetrics,
    FinancialPeriodRow,
    MacroIndicator,
    MacroSnapshot,
    MarketIndex,
    StockDeepFundamentals,
    StockFundamentals,
    StockMover,
    StockQuote,
)
from app.domain.schemas.rag import CommunitySentimentResult


class MockMarketClient:
    """Mock market client returning deterministic quotes and fundamentals."""
    async def get_quote(self, ticker: str):
        if ticker.upper() in ("RELIANCE.NS", "AAPL"):
            return StockQuote(
                ticker=ticker.upper(),
                company_name="Reliance Industries" if "RELIANCE" in ticker else "Apple",
                current_price=2950.0,
                currency="INR" if "NS" in ticker else "USD",
                change=15.0,
                change_percent=0.51,
                market_cap=2000000000000,
                day_high=2970.0,
                day_low=2935.0
            )
        return None

    async def resolve_ticker(self, query: str):
        if query.upper() == "RELIANCE":
            return "RELIANCE.NS"
        return query.upper()

    async def get_fundamentals(self, ticker: str):
        if ticker.upper() in ("RELIANCE.NS", "AAPL"):
            return StockFundamentals(
                ticker=ticker.upper(),
                company_name="Reliance Industries" if "RELIANCE" in ticker else "Apple",
                sector="Energy",
                industry="Oil & Gas",
                market_cap=2000000000000,
                pe_ratio=26.4,
                pb_ratio=2.1,
                roe=0.095,
                debt_to_equity=0.42
            )
        return None

    async def get_deep_fundamentals(self, ticker: str, risk_free_rate=None):
        if ticker.upper() in ("RELIANCE.NS", "AAPL"):
            return StockDeepFundamentals(
                ticker=ticker.upper(),
                company_name="Reliance Industries" if "RELIANCE" in ticker else "Apple",
                currency="INR" if "NS" in ticker else "USD",
                current_price=2950.0,
                sector="Energy" if "RELIANCE" in ticker else "Technology",
                annual_income=[
                    FinancialPeriodRow(period="2025-03-31", revenue=900000.0, operating_income=150000.0, net_income=80000.0)
                ],
                annual_balance_sheet=[
                    BalanceSheetRow(period="2025-03-31", total_assets=1500000.0, total_debt=300000.0, net_debt=100000.0)
                ],
                annual_cash_flow=[
                    CashFlowRow(period="2025-03-31", operating_cash_flow=160000.0, capital_expenditure=-80000.0, free_cash_flow=80000.0)
                ],
                valuation=ComputedValuationMetrics(
                    roic=0.14,
                    ev_to_ebitda=12.5,
                    piotroski_score=7,
                    piotroski_max_score=9,
                    dcf_applicable=True,
                    dcf_intrinsic_value=3150.0,
                    dcf_upside_pct=6.78,
                    dcf_assumptions={"risk_free_rate_pct": round((risk_free_rate or 0.07) * 100, 2)},
                ),
            )
        return None


class MockMacroClient:
    """Mock FRED macro client returning deterministic IN/US indicators."""
    @property
    def is_configured(self) -> bool:
        return True

    async def get_macro_snapshot(self, country: str = "IN", force_refresh: bool = False):
        c = country.upper()
        return MacroSnapshot(
            country=c,
            indicators=[
                MacroIndicator(
                    key="bond_yield_10y",
                    series_id="INDIRLTLT01STM" if c == "IN" else "DGS10",
                    label="10Y G-Sec Yield" if c == "IN" else "10Y Treasury Yield",
                    value=7.38 if c == "IN" else 5.01,
                    previous_value=7.06 if c == "IN" else 4.95,
                    delta=0.32 if c == "IN" else 0.06,
                    unit="%",
                    observation_date="2026-10-01",
                    frequency="Monthly" if c == "IN" else "Daily",
                )
            ],
            source="FRED",
        )

    async def get_risk_free_rate(self, country: str = "IN"):
        return 0.0738 if country.upper() == "IN" else 0.0501


class MockDashboardService:
    """Mock dashboard service returning snapshot data."""
    async def get_snapshot(self, country: str = "IN", force_refresh: bool = False):
        return {
            "country": country,
            "indices": [
                MarketIndex(symbol="^NSEI", name="NIFTY 50", price=25000.0, change=120.0, change_percent=0.48).model_dump()
            ],
            "top_gainers": [
                StockMover(ticker="RELIANCE.NS", name="Reliance Industries", price=2950.0, change_percent=1.2).model_dump()
            ],
            "top_losers": [],
            "market_sentiment": "Bullish momentum in benchmark indices.",
            "prompt_suggestions": [
                {"header": "Reliance Q3", "prompt": "Analyze Reliance Q3 earnings"}
            ],
            "updated_at": datetime.now(timezone.utc).isoformat()
        }


class MockRedditService:
    """Mock reddit service returning structured sentiment."""
    async def analyze_sentiment(self, topic: str, country: str = "IN"):
        return CommunitySentimentResult(
            topic=topic,
            overall_sentiment="Bullish",
            sentiment_score=0.65,
            summary="Strong retail investor sentiment backed by subscriber growth.",
            bullish_arguments=["Strong growth in retail subscribers", "Consistent capital investments"],
            bearish_arguments=["Valuation multiples look stretched"],
            top_discussions=[]
        )


@pytest.fixture
def mock_dependencies():
    """Overrides dependencies with fast, deterministic mock adapters."""
    app.dependency_overrides[get_market_client] = lambda: MockMarketClient()
    app.dependency_overrides[get_macro_client] = lambda: MockMacroClient()
    app.dependency_overrides[get_dashboard_service] = lambda: MockDashboardService()
    app.dependency_overrides[get_reddit_rag_service] = lambda: MockRedditService()
    yield
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_root_gateway_json_response():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/", headers={"Accept": "application/json"})
        assert res.status_code == 200
        data = res.json()
        assert data["service"] == "MarketMind Intelligence API"
        assert data["version"] == "2.0.0"
        assert data["status"] == "online"
        assert data["memory_optimized"] is True


@pytest.mark.asyncio
async def test_health_and_rate_limit_inspection_and_update():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Health check
        res = await client.get("/api/v2/health")
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "ok"
        assert data["version"] == "2.0.0"
        assert data["database"] == "healthy"
        assert "macro_provider" in data
        assert "rate_limiting" in data

        # 2. Rate limit inspection
        rl_res = await client.get("/api/v2/health/rate-limit")
        assert rl_res.status_code == 200
        rl_data = rl_res.json()
        assert "enabled" in rl_data
        assert "limit_per_minute" in rl_data

        # 3. Dynamic runtime reconfiguration
        conf_res = await client.post(
            "/api/v2/health/rate-limit",
            json={"limit_per_minute": 50, "reset_history": True}
        )
        assert conf_res.status_code == 200
        assert conf_res.json()["limit_per_minute"] == 50


@pytest.mark.asyncio
async def test_chat_sessions_endpoints():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # List sessions
        res = await client.get("/api/v2/chat/sessions", headers={"X-Client-ID": "test_endpoint_client"})
        assert res.status_code == 200
        assert isinstance(res.json(), list)

        # Non-existent session
        bad_get = await client.get("/api/v2/chat/sessions/non_existent_12345", headers={"X-Client-ID": "test_endpoint_client"})
        assert bad_get.status_code == 404

        bad_del = await client.delete("/api/v2/chat/sessions/non_existent_12345", headers={"X-Client-ID": "test_endpoint_client"})
        assert bad_del.status_code == 404


@pytest.mark.asyncio
async def test_stocks_endpoints(mock_dependencies):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Profile (quote + fundamentals)
        res = await client.get("/api/v2/stocks/RELIANCE.NS")
        assert res.status_code == 200
        data = res.json()
        assert data["ticker"] == "RELIANCE.NS"
        assert data["quote"]["current_price"] == 2950.0
        assert data["fundamentals"]["pe_ratio"] == 26.4

        # 2. Quote only
        quote_res = await client.get("/api/v2/stocks/RELIANCE.NS/quote")
        assert quote_res.status_code == 200
        assert quote_res.json()["current_price"] == 2950.0

        # 3. Fundamentals only
        fund_res = await client.get("/api/v2/stocks/RELIANCE.NS/fundamentals")
        assert fund_res.status_code == 200
        assert fund_res.json()["sector"] == "Energy"

        # 4. Lazy deep fundamentals endpoint (IN & US parity + FRED risk-free rate)
        deep_in = await client.get("/api/v2/stocks/RELIANCE.NS/deep")
        assert deep_in.status_code == 200
        deep_in_data = deep_in.json()
        assert deep_in_data["ticker"] == "RELIANCE.NS"
        assert deep_in_data["valuation"]["piotroski_score"] == 7
        assert deep_in_data["valuation"]["dcf_assumptions"]["risk_free_rate_pct"] == 7.38

        deep_us = await client.get("/api/v2/stocks/AAPL/deep")
        assert deep_us.status_code == 200
        assert deep_us.json()["valuation"]["dcf_assumptions"]["risk_free_rate_pct"] == 5.01

        # 5. Unknown stock 404
        bad_stock = await client.get("/api/v2/stocks/UNKNOWN_CO_XYZ/quote")
        assert bad_stock.status_code == 404
        bad_deep = await client.get("/api/v2/stocks/UNKNOWN_CO_XYZ/deep")
        assert bad_deep.status_code == 404


@pytest.mark.asyncio
async def test_dashboard_endpoint(mock_dependencies):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/api/v2/dashboard?country=IN")
        assert res.status_code == 200
        data = res.json()
        assert data["country"] == "IN"
        assert len(data["indices"]) == 1
        assert data["indices"][0]["name"] == "NIFTY 50"

        # Symmetric FRED macro pulse endpoint (IN and US)
        macro_in = await client.get("/api/v2/dashboard/macro?country=IN")
        assert macro_in.status_code == 200
        assert macro_in.json()["country"] == "IN"
        assert macro_in.json()["indicators"][0]["series_id"] == "INDIRLTLT01STM"

        macro_us = await client.get("/api/v2/dashboard/macro?country=US")
        assert macro_us.status_code == 200
        assert macro_us.json()["country"] == "US"
        assert macro_us.json()["indicators"][0]["series_id"] == "DGS10"


@pytest.mark.asyncio
async def test_reddit_sentiment_endpoint(mock_dependencies):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Validation failure: missing or too short topic
        bad_res = await client.post("/api/v2/rag/reddit", json={"topic": " "})
        assert bad_res.status_code == 422

        # 2. Valid topic
        good_res = await client.post("/api/v2/rag/reddit", json={"topic": "Reliance", "country": "IN"})
        assert good_res.status_code == 200
        data = good_res.json()
        assert data["topic"] == "Reliance"
        assert data["overall_sentiment"] == "Bullish"
        assert len(data["bullish_arguments"]) >= 1
