"""
Unit tests for YFinanceMarketClient.
Verifies quote fetching, native curl_cffi session usage, batched movers without fake baselines,
market indices omission on failure, and two-phase structured financial summaries.
"""

import asyncio
import inspect
import time
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

import app.infrastructure.market.yfinance_client as yf_mod
from app.core.cache import get_ttl_cache
from app.domain.schemas.market import (
    FinancialPeriodRow,
    MarketIndex,
    StockFinancialSummary,
    StockMover,
    StockQuote,
)
from app.infrastructure.market.yfinance_client import YFinanceMarketClient


@pytest.fixture
def market_client():
    return YFinanceMarketClient()


@pytest.mark.asyncio
async def test_resolve_ticker_common(market_client):
    ticker = await market_client.resolve_ticker("reliance")
    assert ticker == "RELIANCE.NS"

    ticker_apple = await market_client.resolve_ticker("apple")
    assert ticker_apple == "AAPL"

    # Legacy/demerged ticker aliases must remap to active exchange symbols
    assert await market_client.resolve_ticker("TATAMOTORS.NS") == "TMPV.NS"
    assert await market_client.resolve_ticker("TATAMOTORS") == "TMPV.NS"
    assert await market_client.resolve_ticker("Tata Motors") == "TMPV.NS"


@pytest.mark.asyncio
async def test_get_quote_live_or_fallback(market_client):
    quote = await market_client.get_quote("RELIANCE.NS")
    if quote is not None:
        assert isinstance(quote, StockQuote)
        assert quote.ticker == "RELIANCE.NS"
        assert quote.current_price > 0
        assert quote.currency == "INR"


@pytest.mark.asyncio
async def test_get_market_indices(market_client):
    indices = await market_client.get_market_indices("IN")
    assert len(indices) == 4
    for idx in indices:
        assert isinstance(idx, MarketIndex)
        assert idx.price > 0
        assert idx.name in ["NIFTY 50", "BSE SENSEX", "NIFTY BANK", "NIFTY IT"]


@pytest.mark.asyncio
async def test_get_top_movers(market_client):
    movers = await market_client.get_top_movers("IN")
    assert "gainers" in movers
    assert "losers" in movers
    assert len(movers["gainers"]) > 0
    assert len(movers["losers"]) > 0
    for g in movers["gainers"]:
        assert isinstance(g, StockMover)
        assert g.price > 0


# ---------------------------------------------------------------------------
# Wave 1 Acceptance Tests: Native TLS, Expanded Universe, Batched Movers,
# No Fake Baselines, and Two-Phase Structured Financial Summary
# ---------------------------------------------------------------------------


def test_no_requests_session_override_or_fake_baselines():
    assert not hasattr(yf_mod, "requests")
    assert not hasattr(yf_mod, "MOVER_BASELINES")
    assert not hasattr(yf_mod, "INDEX_BASELINES")
    assert not hasattr(YFinanceMarketClient, "_session")
    assert not hasattr(YFinanceMarketClient, "_get_session")
    assert not hasattr(YFinanceMarketClient, "MOVER_BASELINES")
    assert not hasattr(YFinanceMarketClient, "INDEX_BASELINES")

    src = inspect.getsource(yf_mod)
    assert "session=" not in src


def test_expanded_benchmark_universe_and_tmpv_mapping():
    in_tickers = YFinanceMarketClient.BENCHMARK_TICKERS["IN"]
    us_tickers = YFinanceMarketClient.BENCHMARK_TICKERS["US"]

    assert "TMPV.NS" in in_tickers
    assert "TATAMOTORS.NS" not in in_tickers
    assert len(in_tickers) >= 45
    assert len(us_tickers) >= 35
    assert YFinanceMarketClient.COMMON_TICKERS["tata motors"] == "TMPV.NS"
    assert YFinanceMarketClient.COMMON_TICKERS["tatamotors"] == "TMPV.NS"


@pytest.mark.asyncio
async def test_fetch_top_movers_with_status_ticker_price_multiindex(market_client):
    in_tickers = YFinanceMarketClient.BENCHMARK_TICKERS["IN"]
    dates = pd.date_range("2026-12-01", periods=5, freq="D")

    # Build (Ticker, Price) MultiIndex DataFrame with known gainers & losers
    cols = pd.MultiIndex.from_product([in_tickers, ["Open", "Close"]])
    data = {}
    for i, t in enumerate(in_tickers):
        if i == 0:
            closes = [100.0, 100.0, 100.0, 100.0, 110.0]  # +10%
        elif i == 1:
            closes = [100.0, 100.0, 100.0, 100.0, 105.0]  # +5%
        elif i == 2:
            closes = [100.0, 100.0, 100.0, 100.0, 90.0]   # -10%
        elif i == 3:
            closes = [100.0, 100.0, 100.0, 100.0, 95.0]   # -5%
        else:
            closes = [100.0, 100.0, 100.0, 100.0, 100.0]  # 0%
        data[(t, "Open")] = closes
        data[(t, "Close")] = closes
    df = pd.DataFrame(data, index=dates, columns=cols)

    download_calls = []

    def fake_download(**kwargs):
        download_calls.append(kwargs)
        return df

    with patch.object(yf_mod.yf, "download", side_effect=fake_download):
        movers, movers_ok = await market_client.fetch_top_movers_with_status("IN")

    assert movers_ok is True
    assert len(download_calls) == 1
    call_kwargs = download_calls[0]
    assert call_kwargs["tickers"] == in_tickers
    assert call_kwargs["period"] == "5d"
    assert call_kwargs["group_by"] == "ticker"
    assert call_kwargs["threads"] is True
    assert call_kwargs["progress"] is False
    assert "session" not in call_kwargs

    assert [g.ticker for g in movers["gainers"]] == [in_tickers[0], in_tickers[1]]
    assert movers["gainers"][0].change_percent == 10.0
    assert [l.ticker for l in movers["losers"]] == [in_tickers[2], in_tickers[3]]
    assert movers["losers"][0].change_percent == -10.0


@pytest.mark.asyncio
async def test_fetch_top_movers_price_ticker_multiindex_and_unidirectional(market_client):
    us_tickers = YFinanceMarketClient.BENCHMARK_TICKERS["US"]
    dates = pd.date_range("2026-12-01", periods=3, freq="D")

    # ("Close", Ticker) MultiIndex and ALL gainers (unidirectional rally day)
    cols = pd.MultiIndex.from_product([["Close"], us_tickers])
    data = {}
    for i, t in enumerate(us_tickers):
        data[("Close", t)] = [100.0, 100.0, 101.0 + i * 0.5]
    df = pd.DataFrame(data, index=dates, columns=cols)

    with patch.object(yf_mod.yf, "download", return_value=df):
        movers, movers_ok = await market_client.fetch_top_movers_with_status("US")
        delegated = await market_client.get_top_movers("US")

    assert movers_ok is True
    assert len(movers["gainers"]) == 4
    assert movers["losers"] == []
    assert movers["gainers"][0].ticker == us_tickers[-1]
    assert delegated == movers


@pytest.mark.asyncio
async def test_fetch_top_movers_unidirectional_all_losers(market_client):
    in_tickers = YFinanceMarketClient.BENCHMARK_TICKERS["IN"]
    dates = pd.date_range("2026-12-01", periods=3, freq="D")
    cols = pd.MultiIndex.from_product([in_tickers, ["Close"]])
    data = {(t, "Close"): [100.0, 100.0, 98.0 - i * 0.1] for i, t in enumerate(in_tickers)}
    df = pd.DataFrame(data, index=dates, columns=cols)

    with patch.object(yf_mod.yf, "download", return_value=df):
        movers, movers_ok = await market_client.fetch_top_movers_with_status("IN")

    assert movers_ok is True
    assert movers["gainers"] == []
    assert len(movers["losers"]) == 4


@pytest.mark.asyncio
async def test_fetch_top_movers_download_failure_and_timeout(market_client):
    with patch.object(yf_mod.yf, "download", side_effect=RuntimeError("429 Too Many Requests")):
        movers, movers_ok = await market_client.fetch_top_movers_with_status("IN")
    assert movers_ok is False
    assert movers == {"gainers": [], "losers": []}

    with patch.object(yf_mod.yf, "download", return_value=pd.DataFrame()):
        movers_empty, ok_empty = await market_client.fetch_top_movers_with_status("IN")
    assert ok_empty is False
    assert movers_empty == {"gainers": [], "losers": []}

    async def fake_wait_for(coro, timeout=None):
        coro.close()
        raise asyncio.TimeoutError()

    with patch("app.infrastructure.market.yfinance_client.asyncio.wait_for", side_effect=fake_wait_for):
        movers_to, ok_to = await market_client.fetch_top_movers_with_status("US")
    assert ok_to is False
    assert movers_to == {"gainers": [], "losers": []}


@pytest.mark.asyncio
async def test_get_quote_and_indices_use_5d_and_omit_zero_price_without_baselines(market_client):
    await get_ttl_cache("stock_quotes").clear()
    history_periods = []
    ticker_calls = []

    class FakeTicker:
        def __init__(self, symbol, **kwargs):
            ticker_calls.append((symbol, kwargs))
            self.symbol = symbol
            self.fast_info = SimpleNamespace(last_price=None, previous_close=None)
            self.info = {}

        def history(self, period="5d"):
            history_periods.append((self.symbol, period))
            if self.symbol in ("ZERO.NS", "^BSESN", "^NSEBANK", "^CNXIT"):
                return pd.DataFrame({"Close": [0.0, float("nan")]})
            dates = pd.date_range("2026-12-01", periods=3, freq="D")
            return pd.DataFrame(
                {
                    "Open": [98.0, 99.0, 101.0],
                    "High": [101.0, 102.0, 106.0],
                    "Low": [97.0, 98.0, 100.0],
                    "Close": [100.0, 102.0, 105.0],
                    "Volume": [1000, 1100, 1200],
                },
                index=dates,
            )

    with patch.object(yf_mod.yf, "Ticker", side_effect=lambda sym, **kw: FakeTicker(sym, **kw)):
        quote = await market_client.get_quote("TEST5D.NS")
        zero_quote = await market_client.get_quote("ZERO.NS")
        indices = await market_client.get_market_indices("IN")

    assert all(kw == {} for _, kw in ticker_calls)
    assert ("TEST5D.NS", "5d") in history_periods
    assert quote is not None
    assert quote.current_price == 105.0
    assert quote.change == 3.0
    assert zero_quote is None

    # Only ^NSEI had a positive price; failed/zero indices omitted (no fake baselines)
    assert len(indices) == 1
    assert indices[0].symbol == "^NSEI"
    assert indices[0].price == 105.0

    # If all fail, return []
    class AllFailTicker:
        fast_info = SimpleNamespace(last_price=0.0, previous_close=0.0)
        info = {}

        def history(self, period="5d"):
            return pd.DataFrame()

    with patch.object(yf_mod.yf, "Ticker", return_value=AllFailTicker()):
        empty_indices = await market_client.get_market_indices("US")
    assert empty_indices == []


@pytest.mark.asyncio
async def test_get_financial_summary_returns_tables_tz_safe_and_cached(market_client):
    await get_ttl_cache("financial_summaries").clear()

    # Build 2.1 years of tz-aware daily history in Asia/Kolkata
    dates = pd.date_range("2024-11-01", "2026-12-05", freq="D", tz="Asia/Kolkata")
    closes = [100.0 + (i * 0.1) for i in range(len(dates))]
    # Inject a clear 2Y high above latest close so drawdown is negative
    peak_idx = len(dates) - 45
    highs = list(closes)
    highs[peak_idx] = 250.0
    hist_df = pd.DataFrame({"Close": closes, "High": highs}, index=dates)

    annual_cols = pd.to_datetime(["2026-03-31", "2025-03-31", "2024-03-31", "2023-03-31"])
    annual_stmt = pd.DataFrame(
        {
            annual_cols[0]: [4000.0, 800.0, 500.0],
            annual_cols[1]: [3500.0, 700.0, 420.0],
            annual_cols[2]: [3000.0, 600.0, 350.0],
            annual_cols[3]: [2500.0, 450.0, 250.0],
        },
        index=["Total Revenue", "Operating Income", "Net Income"],
    )

    q_cols = pd.to_datetime(["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31", "2025-09-30"])
    q_stmt = pd.DataFrame(
        {
            q_cols[0]: [1100.0, 220.0, 140.0],
            q_cols[1]: [1050.0, 210.0, 130.0],
            q_cols[2]: [1000.0, 200.0, 120.0],
            q_cols[3]: [950.0, 190.0, 110.0],
            q_cols[4]: [900.0, 180.0, 100.0],
        },
        index=["Operating Revenue", "EBIT", "Net Income Common Stockholders"],
    )

    ticker_instantiations = 0

    class RichTicker:
        def __init__(self, symbol, **kwargs):
            nonlocal ticker_instantiations
            ticker_instantiations += 1
            assert kwargs == {}
            self.fast_info = SimpleNamespace(
                last_price=closes[-1],
                previous_close=closes[-2],
                day_low=closes[-1] - 2.0,
                day_high=closes[-1] + 2.0,
                year_low=120.0,
                year_high=250.0,
                market_cap=1_500_000_000_000,
                currency="INR",
            )
            self.info = {
                "shortName": "Tata Motors Passenger Vehicles",
                "currency": "INR",
                "sector": "Consumer Cyclical",
                "industry": "Auto Manufacturers",
                "marketCap": 1_500_000_000_000,
                "trailingPE": 14.5,
                "forwardPE": 12.1,
                "priceToBook": 2.8,
                "trailingEps": 45.0,
                "returnOnEquity": 0.21,
                "debtToEquity": 65.0,
                "grossMargins": 0.32,
                "operatingMargins": 0.14,
                "profitMargins": 0.09,
                "freeCashflow": 90_000_000_000,
                "targetMeanPrice": 850.0,
                "recommendationKey": "buy",
            }
            self.income_stmt = annual_stmt
            self.quarterly_income_stmt = q_stmt

        def history(self, period="2y"):
            assert period == "2y"
            return hist_df

    with patch.object(yf_mod.yf, "Ticker", side_effect=lambda sym, **kw: RichTicker(sym, **kw)):
        summary = await market_client.get_financial_summary("TMPV.NS")
        cached_summary = await market_client.get_financial_summary("tmpv.ns")

    assert ticker_instantiations == 1  # Second call hit TTL cache
    assert isinstance(summary, StockFinancialSummary)
    assert cached_summary == summary
    assert summary.company_name == "Tata Motors Passenger Vehicles"
    assert summary.currency == "INR"
    assert summary.high_2y == 250.0
    assert summary.high_2y_date == dates[peak_idx].tz_convert("UTC").tz_localize(None).strftime("%Y-%m-%d")

    for k in ("1M", "3M", "6M", "YTD", "1Y", "2Y", "drawdown_from_2y_high"):
        assert k in summary.returns_pct
        assert summary.returns_pct[k] is not None
    assert summary.returns_pct["drawdown_from_2y_high"] < 0

    assert summary.fundamentals["pe_ratio"] == 14.5
    assert summary.fundamentals["sector"] == "Consumer Cyclical"
    assert len(summary.annual_financials) == 4
    assert summary.annual_financials[0] == FinancialPeriodRow(
        period="2026-03-31", revenue=4000.0, operating_income=800.0, net_income=500.0
    )
    assert len(summary.quarterly_financials) == 4
    assert summary.quarterly_financials[0].period == "2026-09-30"
    assert summary.quarterly_financials[0].revenue == 1100.0
    assert summary.quarterly_financials[0].operating_income == 220.0
    assert summary.quarterly_financials[0].net_income == 140.0


@pytest.mark.asyncio
async def test_get_financial_summary_new_listing_returns_none_for_uncovered_horizons(market_client):
    await get_ttl_cache("financial_summaries").clear()

    # Only 45 days of history (covers 1M, does NOT cover 3M/6M/YTD/1Y/2Y)
    dates = pd.date_range("2026-10-20", "2026-12-04", freq="D", tz="UTC")
    closes = [100.0 + i for i in range(len(dates))]
    hist_df = pd.DataFrame({"Close": closes, "High": closes}, index=dates)

    class NewlyListedTicker:
        fast_info = SimpleNamespace(last_price=closes[-1], previous_close=closes[-2], currency="INR")
        info = {}
        income_stmt = pd.DataFrame()
        quarterly_income_stmt = pd.DataFrame()

        def history(self, period="2y"):
            return hist_df

    with patch.object(yf_mod.yf, "Ticker", return_value=NewlyListedTicker()):
        summary = await market_client.get_financial_summary("NEWIPO.NS")

    assert summary is not None
    assert summary.returns_pct["1M"] is not None
    assert summary.returns_pct["3M"] is None
    assert summary.returns_pct["6M"] is None
    assert summary.returns_pct["YTD"] is None
    assert summary.returns_pct["1Y"] is None
    assert summary.returns_pct["2Y"] is None


@pytest.mark.asyncio
async def test_get_financial_summary_phase2_failure_and_timeout_preserves_phase1(market_client):
    await get_ttl_cache("financial_summaries").clear()

    dates = pd.date_range("2025-10-01", "2026-12-04", freq="D")
    closes = [200.0 + i * 0.2 for i in range(len(dates))]
    hist_df = pd.DataFrame({"Close": closes, "High": closes}, index=dates)

    class Phase2FailTicker:
        fast_info = SimpleNamespace(
            last_price=closes[-1],
            previous_close=closes[-2],
            market_cap=50_000_000_000,
            currency="USD",
        )

        def history(self, period="2y"):
            return hist_df

        @property
        def info(self):
            raise RuntimeError("Yahoo info 429")

        @property
        def income_stmt(self):
            raise RuntimeError("income_stmt failed")

        @property
        def quarterly_income_stmt(self):
            raise RuntimeError("quarterly_income_stmt failed")

    with patch.object(yf_mod.yf, "Ticker", return_value=Phase2FailTicker()):
        summary_err = await market_client.get_financial_summary("P2FAIL")

    assert summary_err is not None
    assert summary_err.current_price == round(closes[-1], 2)
    assert summary_err.returns_pct["1M"] is not None
    assert summary_err.returns_pct["1Y"] is not None
    assert summary_err.annual_financials == []
    assert summary_err.fundamentals == {"market_cap": 50_000_000_000}

    # Test Phase 2 hard timeout path while Phase 1 completes immediately
    await get_ttl_cache("financial_summaries").clear()

    class Phase2HangTicker:
        fast_info = SimpleNamespace(last_price=closes[-1], previous_close=closes[-2], currency="USD")

        def history(self, period="2y"):
            return hist_df

        @property
        def info(self):
            time.sleep(0.5)
            return {}

        @property
        def income_stmt(self):
            return pd.DataFrame()

        @property
        def quarterly_income_stmt(self):
            return pd.DataFrame()

    real_wait_for = asyncio.wait_for
    call_idx = 0

    async def fake_wait_for(coro, timeout=None):
        nonlocal call_idx
        call_idx += 1
        if call_idx == 2:
            # Close coroutine to avoid unawaited-coroutine warning and simulate Phase 2 timeout
            coro.close()
            raise asyncio.TimeoutError()
        return await real_wait_for(coro, timeout=timeout)

    with patch.object(yf_mod.yf, "Ticker", return_value=Phase2HangTicker()):
        with patch("app.infrastructure.market.yfinance_client.asyncio.wait_for", side_effect=fake_wait_for):
            summary_to = await market_client.get_financial_summary("P2HANG")

    assert summary_to is not None
    assert summary_to.current_price == round(closes[-1], 2)
    assert summary_to.returns_pct["1M"] is not None
    assert summary_to.annual_financials == []


@pytest.mark.asyncio
async def test_get_deep_fundamentals_symmetric_in_and_us(market_client):
    await get_ttl_cache("deep_fundamentals").clear()

    cols = [pd.Timestamp("2025-03-31"), pd.Timestamp("2024-03-31")]
    inc_df = pd.DataFrame(
        {
            cols[0]: [1500.0, 750.0, 360.0, 420.0, 360.0, 20.0, 80.0, 260.0],
            cols[1]: [1250.0, 580.0, 280.0, 330.0, 280.0, 22.0, 60.0, 200.0],
        },
        index=[
            "Total Revenue",
            "Gross Profit",
            "Operating Income",
            "EBITDA",
            "EBIT",
            "Interest Expense",
            "Tax Provision",
            "Net Income",
        ],
    )
    bs_df = pd.DataFrame(
        {
            cols[0]: [2000.0, 700.0, 1300.0, 400.0, 250.0, -150.0, 900.0, 400.0, 1150.0, 100.0],
            cols[1]: [1950.0, 750.0, 1200.0, 300.0, 320.0, 20.0, 760.0, 420.0, 1220.0, 102.0],
        },
        index=[
            "Total Assets",
            "Total Liabilities Net Minority Interest",
            "Stockholders Equity",
            "Cash And Cash Equivalents",
            "Total Debt",
            "Net Debt",
            "Current Assets",
            "Current Liabilities",
            "Invested Capital",
            "Ordinary Shares Number",
        ],
    )
    cf_df = pd.DataFrame(
        {
            cols[0]: [340.0, -60.0, 280.0, -50.0],
            cols[1]: [270.0, -55.0, 215.0, -45.0],
        },
        index=[
            "Operating Cash Flow",
            "Capital Expenditure",
            "Free Cash Flow",
            "Cash Dividends Paid",
        ],
    )
    rec_df = pd.DataFrame(
        [{"period": "0m", "strongBuy": 7, "buy": 17, "hold": 3, "sell": 0, "strongSell": 0}]
    )
    holders_df = pd.DataFrame(
        {"Value": [0.5186, 0.2850, 0.5921, 379.0]},
        index=["insidersPercentHeld", "institutionsPercentHeld", "institutionsFloatPercentHeld", "institutionsCount"],
    )

    class DeepFakeTicker:
        fast_info = SimpleNamespace(last_price=35.0, market_cap=3500, currency="INR")
        info = {"shortName": "Sample Corp", "sector": "Technology", "industry": "IT Services", "beta": 0.9, "recommendationKey": "buy"}
        income_stmt = inc_df
        balance_sheet = bs_df
        cashflow = cf_df
        recommendations_summary = rec_df
        analyst_price_targets = {"current": 35.0, "low": 30.0, "mean": 42.0, "median": 41.5, "high": 50.0}
        major_holders = holders_df
        calendar = {
            "Earnings Date": [pd.Timestamp("2027-01-15").date()],
            "Ex-Dividend Date": pd.Timestamp("2026-06-05").date(),
            "Earnings Low": 2.4,
            "Earnings Average": 2.6,
            "Earnings High": 2.8,
            "Revenue Average": 400.0,
        }

    with patch.object(yf_mod.yf, "Ticker", return_value=DeepFakeTicker()):
        deep = await market_client.get_deep_fundamentals("TCS.NS", risk_free_rate=0.0738)

    assert deep is not None
    assert deep.ticker == "TCS.NS"
    assert len(deep.annual_income) == 2
    assert len(deep.annual_balance_sheet) == 2
    assert len(deep.annual_cash_flow) == 2
    assert deep.analyst_consensus is not None
    assert deep.analyst_consensus.total_analysts == 27
    assert deep.analyst_consensus.implied_upside_pct == 20.0
    assert deep.ownership is not None
    assert deep.ownership.insiders_percent == pytest.approx(51.86, abs=0.01)
    assert deep.ownership.institutions_count == 379
    assert deep.earnings_schedule is not None
    assert deep.earnings_schedule.next_earnings_date == "2027-01-15"
    assert deep.valuation is not None
    assert deep.valuation.piotroski_score == 9
    assert deep.valuation.dcf_applicable is True
    assert deep.valuation.dcf_assumptions["risk_free_rate_pct"] == 7.38


