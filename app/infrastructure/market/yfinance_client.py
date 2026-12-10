"""
Yahoo Finance Financial Market Data Adapter.
Provides zero-cost stock quotes, indices, batched gainers/losers, fundamentals,
and structured financial summaries via yfinance's native curl_cffi TLS session.
"""

import asyncio
import math
import time
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple
import pandas as pd
import yfinance as yf

from app.core.cache import get_ttl_cache
from app.core.config import get_settings
from app.core.logging import logger
from app.domain.interfaces.market import MarketDataClient
from app.domain.schemas.market import (
    AnalystConsensus,
    BalanceSheetRow,
    CashFlowRow,
    EarningsSchedule,
    FinancialPeriodRow,
    MarketIndex,
    OwnershipBreakdown,
    StockDeepFundamentals,
    StockFinancialSummary,
    StockFundamentals,
    StockMover,
    StockQuote,
)
from app.domain.valuation import ValuationEngine


def _safe_float(val: Any) -> Optional[float]:
    """Converts a numeric value to a finite float, returning None on NaN/Inf/error."""
    if val is None:
        return None
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any) -> Optional[int]:
    """Converts a numeric value to an int if finite, returning None on NaN/Inf/error."""
    num = _safe_float(val)
    if num is None:
        return None
    try:
        return int(num)
    except (TypeError, ValueError, OverflowError):
        return None


class YFinanceMarketClient(MarketDataClient):
    """Yahoo Finance client executing network calls non-blockingly via asyncio.to_thread."""

    # Common ticker dictionary for rapid Indian & US lookup
    COMMON_TICKERS: Dict[str, str] = {
        "reliance": "RELIANCE.NS",
        "reliance industries": "RELIANCE.NS",
        "tata motors": "TMPV.NS",
        "tatamotors": "TMPV.NS",
        "tcs": "TCS.NS",
        "infosys": "INFY.NS",
        "haptik": "INFY.NS",
        "hdfc bank": "HDFCBANK.NS",
        "hdfc": "HDFCBANK.NS",
        "icici bank": "ICICIBANK.NS",
        "sbi": "SBIN.NS",
        "state bank of india": "SBIN.NS",
        "bharti airtel": "BHARTIARTL.NS",
        "itc": "ITC.NS",
        "wipro": "WIPRO.NS",
        "bajaj finance": "BAJFINANCE.NS",
        "maruti": "MARUTI.NS",
        "maruti suzuki": "MARUTI.NS",
        "larsen & toubro": "LT.NS",
        "kotak": "KOTAKBANK.NS",
        "kotak bank": "KOTAKBANK.NS",
        "axis bank": "AXISBANK.NS",
        "sun pharma": "SUNPHARMA.NS",
        "titan": "TITAN.NS",
        "apple": "AAPL",
        "microsoft": "MSFT",
        "google": "GOOGL",
        "alphabet": "GOOGL",
        "amazon": "AMZN",
        "tesla": "TSLA",
        "nvidia": "NVDA",
        "meta": "META",
        "amd": "AMD",
        "advanced micro devices": "AMD",
        "broadcom": "AVGO",
        "qualcomm": "QCOM",
        "tsmc": "TSM",
        "netflix": "NFLX",
        "jpmorgan": "JPM",
    }

    # Friendly human-readable company names for benchmark stocks
    TICKER_NAMES: Dict[str, str] = {
        # Indian Benchmark & Nifty 50 Stocks
        "RELIANCE.NS": "Reliance Industries",
        "TCS.NS": "Tata Consultancy Services",
        "HDFCBANK.NS": "HDFC Bank",
        "INFY.NS": "Infosys",
        "ICICIBANK.NS": "ICICI Bank",
        "ITC.NS": "ITC Limited",
        "SBIN.NS": "State Bank of India",
        "BHARTIARTL.NS": "Bharti Airtel",
        "LT.NS": "Larsen & Toubro",
        "TMPV.NS": "Tata Motors",
        "TMCV.NS": "Tata Motors CV",
        "WIPRO.NS": "Wipro",
        "KOTAKBANK.NS": "Kotak Mahindra Bank",
        "HINDUNILVR.NS": "Hindustan Unilever",
        "AXISBANK.NS": "Axis Bank",
        "BAJFINANCE.NS": "Bajaj Finance",
        "MARUTI.NS": "Maruti Suzuki",
        "SUNPHARMA.NS": "Sun Pharma",
        "TITAN.NS": "Titan Company",
        "ASIANPAINT.NS": "Asian Paints",
        "NTPC.NS": "NTPC Limited",
        "ONGC.NS": "ONGC",
        "HCLTECH.NS": "HCL Technologies",
        "ULTRACEMCO.NS": "UltraTech Cement",
        "POWERGRID.NS": "Power Grid Corp",
        "M&M.NS": "Mahindra & Mahindra",
        "ADANIENT.NS": "Adani Enterprises",
        "ADANIPORTS.NS": "Adani Ports",
        "JSWSTEEL.NS": "JSW Steel",
        "TATASTEEL.NS": "Tata Steel",
        "COALINDIA.NS": "Coal India",
        "BAJAJFINSV.NS": "Bajaj Finserv",
        "NESTLEIND.NS": "Nestle India",
        "TECHM.NS": "Tech Mahindra",
        "INDUSINDBK.NS": "IndusInd Bank",
        "HINDALCO.NS": "Hindalco Industries",
        "GRASIM.NS": "Grasim Industries",
        "DRREDDY.NS": "Dr. Reddy's Labs",
        "CIPLA.NS": "Cipla",
        "DIVISLAB.NS": "Divi's Laboratories",
        "APOLLOHOSP.NS": "Apollo Hospitals",
        "EICHERMOT.NS": "Eicher Motors",
        "HEROMOTOCO.NS": "Hero MotoCorp",
        "BPCL.NS": "Bharat Petroleum",
        "TATACONSUM.NS": "Tata Consumer Products",
        "SBILIFE.NS": "SBI Life Insurance",
        "HDFCLIFE.NS": "HDFC Life Insurance",
        "TRENT.NS": "Trent Limited",
        "BEL.NS": "Bharat Electronics",
        # US Benchmark & S&P 500 Stocks
        "NVDA": "Nvidia",
        "AAPL": "Apple",
        "MSFT": "Microsoft",
        "GOOGL": "Alphabet (Google)",
        "AMZN": "Amazon",
        "META": "Meta Platforms",
        "TSLA": "Tesla",
        "BRK-B": "Berkshire Hathaway",
        "JPM": "JPMorgan Chase",
        "LLY": "Eli Lilly",
        "AVGO": "Broadcom",
        "COST": "Costco",
        "WMT": "Walmart",
        "NFLX": "Netflix",
        "AMD": "AMD",
        "QCOM": "Qualcomm",
        "V": "Visa",
        "MA": "Mastercard",
        "UNH": "UnitedHealth Group",
        "XOM": "Exxon Mobil",
        "HD": "Home Depot",
        "PG": "Procter & Gamble",
        "JNJ": "Johnson & Johnson",
        "ABBV": "AbbVie",
        "ORCL": "Oracle",
        "CRM": "Salesforce",
        "BAC": "Bank of America",
        "CVX": "Chevron",
        "MRK": "Merck",
        "KO": "Coca-Cola",
        "PEP": "PepsiCo",
        "TMO": "Thermo Fisher Scientific",
        "ACN": "Accenture",
        "MCD": "McDonald's",
        "ADBE": "Adobe",
        "TSM": "TSMC",
    }

    # Major indices mapping
    INDICES_MAP = {
        "IN": [
            ("^NSEI", "NIFTY 50"),
            ("^BSESN", "BSE SENSEX"),
            ("^NSEBANK", "NIFTY BANK"),
            ("^CNXIT", "NIFTY IT"),
        ],
        "US": [
            ("^GSPC", "S&P 500"),
            ("^DJI", "Dow Jones"),
            ("^IXIC", "NASDAQ Composite"),
            ("^RUT", "Russell 2000"),
        ],
    }

    # Expanded diversified benchmark universes (Nifty 50 / S&P 500 constituents)
    BENCHMARK_TICKERS = {
        "IN": [
            "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "INFY.NS", "ICICIBANK.NS",
            "ITC.NS", "SBIN.NS", "BHARTIARTL.NS", "LT.NS", "HINDUNILVR.NS",
            "AXISBANK.NS", "SUNPHARMA.NS", "BAJFINANCE.NS", "MARUTI.NS", "NTPC.NS",
            "TITAN.NS", "TMPV.NS", "KOTAKBANK.NS", "ASIANPAINT.NS", "ONGC.NS",
            "HCLTECH.NS", "WIPRO.NS", "ULTRACEMCO.NS", "POWERGRID.NS", "M&M.NS",
            "ADANIENT.NS", "ADANIPORTS.NS", "JSWSTEEL.NS", "TATASTEEL.NS", "COALINDIA.NS",
            "BAJAJFINSV.NS", "NESTLEIND.NS", "TECHM.NS", "INDUSINDBK.NS", "HINDALCO.NS",
            "GRASIM.NS", "DRREDDY.NS", "CIPLA.NS", "DIVISLAB.NS", "APOLLOHOSP.NS",
            "EICHERMOT.NS", "HEROMOTOCO.NS", "BPCL.NS", "TATACONSUM.NS", "SBILIFE.NS",
            "HDFCLIFE.NS", "TRENT.NS", "BEL.NS",
        ],
        "US": [
            "NVDA", "AAPL", "MSFT", "GOOGL", "AMZN",
            "META", "TSLA", "BRK-B", "JPM", "LLY",
            "AVGO", "COST", "WMT", "NFLX", "AMD",
            "QCOM", "V", "MA", "UNH", "XOM",
            "HD", "PG", "JNJ", "ABBV", "ORCL",
            "CRM", "BAC", "CVX", "MRK", "KO",
            "PEP", "TMO", "ACN", "MCD", "ADBE",
        ],
    }

    # Canonical remapping for demerged, renamed, or legacy exchange tickers
    TICKER_ALIASES: Dict[str, str] = {
        "TATAMOTORS.NS": "TMPV.NS",
        "TATAMOTORS.BO": "TMPV.NS",
        "TATAMOTORS": "TMPV.NS",
        "HDFC.NS": "HDFCBANK.NS",
        "HDFC.BO": "HDFCBANK.NS",
        "ZOMATO.NS": "ETERNAL.NS",
        "ZOMATO.BO": "ETERNAL.NS",
        "FB": "META",
        "SQ": "XYZ",
    }

    # Demerged entity expansion for multi-ticker query analysis
    DEMERGER_TICKERS: Dict[str, List[str]] = {
        "tata motors": ["TMPV.NS", "TMCV.NS"],
        "tatamotors": ["TMPV.NS", "TMCV.NS"],
    }

    @classmethod
    def _normalize_ticker(cls, ticker: str) -> str:
        """Maps known legacy/demerged tickers to their current active Yahoo Finance symbol."""
        upper = ticker.strip().upper()
        return cls.TICKER_ALIASES.get(upper, upper)

    @classmethod
    def _get_company_name(cls, ticker: str, info_name: Optional[str] = None) -> str:
        """Determines friendly company name using mapping, scraped info, or formatted ticker."""
        if info_name and info_name.strip() and info_name.strip().upper() != ticker.upper():
            return info_name.strip()
        if ticker in cls.TICKER_NAMES:
            return cls.TICKER_NAMES[ticker]
        return ticker.upper().replace(".NS", "").replace(".BO", "").replace("^", "")

    async def resolve_ticker(self, company_name: str) -> Optional[str]:
        """Resolves a company name or query into an exchange ticker symbol."""
        upper = company_name.strip().upper()
        if upper in self.TICKER_ALIASES:
            return self.TICKER_ALIASES[upper]

        cleaned = company_name.strip().lower()
        if cleaned in self.COMMON_TICKERS:
            return self.COMMON_TICKERS[cleaned]

        # If it looks like an explicit ticker already (e.g. AAPL, INFY.NS)
        if company_name.isupper() and (len(company_name) <= 6 or "." in company_name):
            return company_name

        # Attempt search via yfinance Search API in background thread
        def _search():
            try:
                search = yf.Search(company_name, max_results=1)
                quotes = search.quotes
                if quotes and len(quotes) > 0:
                    return quotes[0].get("symbol")
            except Exception:
                pass
            return None

        try:
            symbol = await asyncio.wait_for(asyncio.to_thread(_search), timeout=1.5)
        except asyncio.TimeoutError:
            symbol = None
        return symbol or f"{company_name.upper().replace(' ', '')}.NS"

    async def get_quote(self, ticker: str) -> Optional[StockQuote]:
        """
        Fetches latest quote information for a given ticker with TTL caching and a hard timeout.
        Uses yfinance's native curl_cffi session and prioritizes fast_info.
        """
        settings = get_settings()
        cache = get_ttl_cache("stock_quotes", max_entries=256, redis_url=settings.REDIS_URL)
        ticker = self._normalize_ticker(ticker)
        cache_key = ticker

        if settings.QUOTE_CACHE_TTL_SECONDS > 0:
            cached = await cache.get(cache_key)
            if cached is not None:
                return StockQuote(**cached)

        def _fetch_quote() -> Optional[StockQuote]:
            try:
                t = yf.Ticker(ticker)
                price: Optional[float] = None
                prev: Optional[float] = None
                day_high: Optional[float] = None
                day_low: Optional[float] = None
                year_high: Optional[float] = None
                year_low: Optional[float] = None
                market_cap: Optional[int] = None
                volume: Optional[int] = None
                currency = "INR" if (ticker.endswith(".NS") or ticker.endswith(".BO")) else "USD"

                # 1. Primary: Use fast_info (ultra-fast, unthrottled, zero crumb requirement)
                try:
                    fi = t.fast_info
                    price = _safe_float(getattr(fi, "last_price", None) or getattr(fi, "lastPrice", None))
                    prev = _safe_float(getattr(fi, "previous_close", None) or getattr(fi, "previousClose", None))
                    day_high = _safe_float(getattr(fi, "day_high", None) or getattr(fi, "dayHigh", None))
                    day_low = _safe_float(getattr(fi, "day_low", None) or getattr(fi, "dayLow", None))
                    year_high = _safe_float(getattr(fi, "year_high", None) or getattr(fi, "yearHigh", None))
                    year_low = _safe_float(getattr(fi, "year_low", None) or getattr(fi, "yearLow", None))
                    market_cap = _safe_int(getattr(fi, "market_cap", None) or getattr(fi, "marketCap", None))
                    volume = _safe_int(getattr(fi, "last_volume", None) or getattr(fi, "lastVolume", None))
                    curr = getattr(fi, "currency", None)
                    if curr:
                        currency = str(curr)
                except Exception as e:
                    logger.debug(f"fast_info failed for {ticker}: {e}")

                # 2. Secondary fallback: 5-day history (handles weekend/holiday gaps cleanly)
                if price is None or price <= 0.0:
                    try:
                        hist = t.history(period="5d")
                        if hist is not None and not hist.empty and "Close" in hist.columns:
                            closes = hist["Close"].dropna()
                            if len(closes) > 0:
                                price = _safe_float(closes.iloc[-1])
                                if len(closes) > 1:
                                    prev = _safe_float(closes.iloc[-2])
                                elif "Open" in hist.columns and not hist["Open"].dropna().empty:
                                    prev = _safe_float(hist["Open"].dropna().iloc[-1])
                                else:
                                    prev = price
                                if day_high is None and "High" in hist.columns and not hist["High"].dropna().empty:
                                    day_high = _safe_float(hist["High"].dropna().iloc[-1])
                                if day_low is None and "Low" in hist.columns and not hist["Low"].dropna().empty:
                                    day_low = _safe_float(hist["Low"].dropna().iloc[-1])
                                if volume is None and "Volume" in hist.columns and not hist["Volume"].dropna().empty:
                                    volume = _safe_int(hist["Volume"].dropna().iloc[-1])
                    except Exception as e:
                        logger.debug(f"history fallback failed for {ticker}: {e}")

                # 3. Tertiary fallback: ticker.info (only if price is still missing)
                company_name = self._get_company_name(ticker)
                pe_ratio: Optional[float] = None
                if price is None or price <= 0.0:
                    try:
                        info = t.info or {}
                        price = _safe_float(
                            info.get("currentPrice")
                            or info.get("regularMarketPrice")
                            or info.get("previousClose")
                        )
                        prev = _safe_float(info.get("regularMarketPreviousClose")) or price
                        company_name = self._get_company_name(ticker, info.get("shortName") or info.get("longName"))
                        pe_ratio = _safe_float(info.get("trailingPE"))
                        if info.get("currency"):
                            currency = str(info.get("currency"))
                    except Exception as e:
                        logger.debug(f"t.info fallback failed for {ticker}: {e}")

                if price is None or price <= 0.0:
                    logger.warning(f"No valid price found for ticker {ticker}")
                    return None

                eff_prev = prev if (prev is not None and prev > 0.0) else price
                change = price - eff_prev
                change_pct = (change / eff_prev * 100.0) if eff_prev > 0.0 else 0.0

                return StockQuote(
                    ticker=ticker,
                    company_name=company_name,
                    current_price=round(price, 2),
                    currency=currency,
                    change=round(change, 2),
                    change_percent=round(change_pct, 2),
                    market_cap=market_cap,
                    pe_ratio=round(pe_ratio, 2) if pe_ratio is not None else None,
                    day_high=round(day_high, 2) if day_high is not None else None,
                    day_low=round(day_low, 2) if day_low is not None else None,
                    year_high=round(year_high, 2) if year_high is not None else None,
                    year_low=round(year_low, 2) if year_low is not None else None,
                    volume=volume,
                )
            except Exception as e:
                logger.error(f"Error fetching quote for {ticker}: {e}")
                return None

        try:
            quote = await asyncio.wait_for(
                asyncio.to_thread(_fetch_quote),
                timeout=settings.QUOTE_TIMEOUT_SECONDS,
            )
            if quote is not None and settings.QUOTE_CACHE_TTL_SECONDS > 0:
                await cache.set(cache_key, quote.model_dump(), settings.QUOTE_CACHE_TTL_SECONDS)
            return quote
        except asyncio.TimeoutError:
            logger.warning(f"Quote fetch timed out after {settings.QUOTE_TIMEOUT_SECONDS}s for {ticker}")
            return None

    async def get_quotes_batch(self, tickers: List[str]) -> List[StockQuote]:
        """Fetches quotes for multiple tickers concurrently with bounded concurrency."""
        semaphore = asyncio.Semaphore(5)

        async def _fetch_with_sem(t: str) -> Optional[StockQuote]:
            async with semaphore:
                return await self.get_quote(t)

        tasks = [_fetch_with_sem(t) for t in tickers]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        return [r for r in results if isinstance(r, StockQuote) and r.current_price > 0]

    async def get_market_indices(self, country: str = "IN") -> List[MarketIndex]:
        """Fetches live performance of key market indices, omitting failed/zero-price indices."""
        indices = self.INDICES_MAP.get(country.upper(), self.INDICES_MAP["IN"])

        def _fetch_indices() -> List[MarketIndex]:
            result: List[MarketIndex] = []
            for symbol, name in indices:
                price: Optional[float] = None
                prev: Optional[float] = None
                try:
                    t = yf.Ticker(symbol)
                    try:
                        fi = t.fast_info
                        price = _safe_float(getattr(fi, "last_price", None) or getattr(fi, "lastPrice", None))
                        prev = _safe_float(getattr(fi, "previous_close", None) or getattr(fi, "previousClose", None))
                    except Exception:
                        pass

                    if price is None or price <= 0.0:
                        try:
                            hist = t.history(period="5d")
                            if hist is not None and not hist.empty and "Close" in hist.columns:
                                closes = hist["Close"].dropna()
                                if len(closes) > 0:
                                    price = _safe_float(closes.iloc[-1])
                                    prev = _safe_float(closes.iloc[-2]) if len(closes) > 1 else price
                        except Exception:
                            pass
                except Exception as e:
                    logger.warning(f"Error fetching ticker for index {symbol}: {e}")

                if price is None or price <= 0.0:
                    logger.warning(f"Omitting market index {symbol} ({name}): no valid positive price from Yahoo Finance.")
                    continue

                eff_prev = prev if (prev is not None and prev > 0.0) else price
                change = price - eff_prev
                change_pct = (change / eff_prev * 100.0) if eff_prev > 0.0 else 0.0

                result.append(
                    MarketIndex(
                        symbol=symbol,
                        name=name,
                        price=round(price, 2),
                        change=round(change, 2),
                        change_percent=round(change_pct, 2),
                    )
                )
            return result

        return await asyncio.to_thread(_fetch_indices)

    @staticmethod
    def _extract_close_series(df: pd.DataFrame, ticker: str, num_tickers: int) -> Optional[pd.Series]:
        """Safely extracts a ticker's Close price series across MultiIndex or single-ticker DataFrames."""
        if df is None or df.empty:
            return None

        if isinstance(df.columns, pd.MultiIndex):
            if (ticker, "Close") in df.columns:
                return df[(ticker, "Close")]
            if ("Close", ticker) in df.columns:
                return df[("Close", ticker)]
            if ticker in df.columns.get_level_values(0):
                sub = df[ticker]
                if isinstance(sub, pd.DataFrame) and "Close" in sub.columns:
                    return sub["Close"]
            return None

        if num_tickers == 1 and "Close" in df.columns:
            return df["Close"]
        return None

    async def fetch_top_movers_with_status(
        self, country: str = "IN"
    ) -> Tuple[Dict[str, List[StockMover]], bool]:
        """
        Fetches standout gainers and losers via a single batched yf.download() call.
        Returns ({"gainers": [...], "losers": [...]}, movers_ok) where movers_ok=False
        indicates the batch download failed or yielded zero valid 2-bar quotes, whereas
        movers_ok=True with empty gainers or losers represents a valid unidirectional/flat day.
        """
        settings = get_settings()
        country_code = country.upper()
        benchmark_tickers = self.BENCHMARK_TICKERS.get(country_code, self.BENCHMARK_TICKERS["IN"])
        timeout = max(12.0, float(settings.QUOTE_TIMEOUT_SECONDS) * 4.0)

        def _download_batch() -> Optional[pd.DataFrame]:
            return yf.download(
                tickers=benchmark_tickers,
                period="5d",
                group_by="ticker",
                threads=True,
                progress=False,
            )

        try:
            df = await asyncio.wait_for(asyncio.to_thread(_download_batch), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning(f"Batched top movers download timed out after {timeout:.1f}s for {country_code}.")
            return ({"gainers": [], "losers": []}, False)
        except Exception as e:
            logger.warning(f"Batched top movers download failed for {country_code}: {e}")
            return ({"gainers": [], "losers": []}, False)

        if df is None or df.empty:
            logger.warning(f"Batched top movers download returned empty DataFrame for {country_code}.")
            return ({"gainers": [], "losers": []}, False)

        gainers_candidates: List[StockMover] = []
        losers_candidates: List[StockMover] = []
        valid_count = 0
        num_tickers = len(benchmark_tickers)

        for ticker in benchmark_tickers:
            series = self._extract_close_series(df, ticker, num_tickers)
            if series is None:
                continue
            closes = series.dropna()
            if len(closes) < 2:
                continue

            latest_close = _safe_float(closes.iloc[-1])
            prev_close = _safe_float(closes.iloc[-2])
            if latest_close is None or prev_close is None or latest_close <= 0.0 or prev_close <= 0.0:
                continue

            valid_count += 1
            change_pct = round(((latest_close - prev_close) / prev_close) * 100.0, 2)
            name = self._get_company_name(ticker)
            price = round(latest_close, 2)

            if change_pct > 0:
                gainers_candidates.append(
                    StockMover(
                        ticker=ticker,
                        name=name,
                        price=price,
                        change_percent=change_pct,
                        summary=f"Up {change_pct}% today",
                    )
                )
            elif change_pct < 0:
                losers_candidates.append(
                    StockMover(
                        ticker=ticker,
                        name=name,
                        price=price,
                        change_percent=change_pct,
                        summary=f"Down {abs(change_pct)}% today",
                    )
                )

        if valid_count == 0:
            logger.warning(f"Batched top movers yielded 0 valid 2-bar ticker closes for {country_code}.")
            return ({"gainers": [], "losers": []}, False)

        gainers = sorted(gainers_candidates, key=lambda m: m.change_percent, reverse=True)[:4]
        losers = sorted(losers_candidates, key=lambda m: m.change_percent)[:4]
        return ({"gainers": gainers, "losers": losers}, True)

    async def get_top_movers(self, country: str = "IN") -> Dict[str, List[StockMover]]:
        """Returns standout gainers and losers from expanded benchmark lists."""
        movers, _ = await self.fetch_top_movers_with_status(country)
        return movers

    async def get_fundamentals(self, ticker: str) -> Optional[StockFundamentals]:
        """Fetches detailed financial statements and valuation ratios."""
        def _fetch():
            try:
                t = yf.Ticker(ticker)
                info = {}
                try:
                    info = t.info or {}
                except Exception as e:
                    logger.warning(f"Could not fetch full info for {ticker}: {e}")

                company_name = self._get_company_name(ticker, info.get("shortName") or info.get("longName"))
                market_cap = info.get("marketCap")
                if market_cap is None:
                    try:
                        market_cap = getattr(t.fast_info, "market_cap", None)
                    except Exception:
                        pass

                return StockFundamentals(
                    ticker=ticker,
                    company_name=company_name,
                    sector=info.get("sector"),
                    industry=info.get("industry"),
                    market_cap=_safe_int(market_cap),
                    pe_ratio=_safe_float(info.get("trailingPE")),
                    pb_ratio=_safe_float(info.get("priceToBook")),
                    dividend_yield=_safe_float(info.get("dividendYield")),
                    eps=_safe_float(info.get("trailingEps")),
                    roe=_safe_float(info.get("returnOnEquity")),
                    debt_to_equity=_safe_float(info.get("debtToEquity")),
                    revenue=_safe_int(info.get("totalRevenue")),
                    net_income=_safe_int(info.get("netIncomeToCommon")),
                    free_cash_flow=_safe_int(info.get("freeCashflow")),
                    financials={
                        "gross_margins": _safe_float(info.get("grossMargins")),
                        "operating_margins": _safe_float(info.get("operatingMargins")),
                        "profit_margins": _safe_float(info.get("profitMargins")),
                        "target_mean_price": _safe_float(info.get("targetMeanPrice")),
                        "recommendation_key": info.get("recommendationKey"),
                    },
                )
            except Exception as e:
                logger.error(f"Error fetching fundamentals for {ticker}: {e}")
                return None

        return await asyncio.to_thread(_fetch)

    @staticmethod
    def _normalize_datetime_index(idx: pd.Index) -> pd.Index:
        """Converts timezone-aware DatetimeIndex to UTC-naive so date comparisons never raise TypeError."""
        if isinstance(idx, pd.DatetimeIndex) and idx.tz is not None:
            return idx.tz_convert("UTC").tz_localize(None)
        return idx

    @staticmethod
    def _first_row_value(stmt: pd.DataFrame, col: Any, row_names: Tuple[str, ...]) -> Optional[float]:
        """Returns the first finite float found across candidate row names for a statement column."""
        for name in row_names:
            if name in stmt.index:
                val = _safe_float(stmt.loc[name, col])
                if val is not None:
                    return val
        return None

    @staticmethod
    def _format_period_col(col: Any) -> str:
        return col.strftime("%Y-%m-%d") if hasattr(col, "strftime") else str(col)[:10]

    @classmethod
    def _extract_income_rows(cls, stmt: Any, max_cols: int = 4) -> List[FinancialPeriodRow]:
        """Extracts Revenue, Operating Income, Net Income, and valuation inputs from a yfinance income statement."""
        if stmt is None or not isinstance(stmt, pd.DataFrame) or stmt.empty:
            return []

        cols = list(stmt.columns)
        try:
            cols = sorted(cols, reverse=True)
        except Exception:
            pass
        cols = cols[:max_cols]

        rows: List[FinancialPeriodRow] = []
        for col in cols:
            revenue = cls._first_row_value(stmt, col, ("Total Revenue", "Operating Revenue"))
            operating_income = cls._first_row_value(
                stmt, col, ("Operating Income", "Total Operating Income As Reported", "EBIT")
            )
            net_income = cls._first_row_value(
                stmt,
                col,
                (
                    "Net Income",
                    "Net Income Common Stockholders",
                    "Net Income From Continuing Operation Net Minority Interest",
                ),
            )
            gross_profit = cls._first_row_value(stmt, col, ("Gross Profit",))
            if gross_profit is None and revenue is not None:
                cost_rev = cls._first_row_value(stmt, col, ("Cost Of Revenue", "Reconciled Cost Of Revenue"))
                if cost_rev is not None:
                    gross_profit = revenue - cost_rev
            ebitda = cls._first_row_value(stmt, col, ("EBITDA", "Normalized EBITDA"))
            ebit = cls._first_row_value(stmt, col, ("EBIT",))
            interest_expense = cls._first_row_value(
                stmt, col, ("Interest Expense", "Interest Expense Non Operating")
            )
            tax_provision = cls._first_row_value(stmt, col, ("Tax Provision",))

            if revenue is None and operating_income is None and net_income is None:
                continue

            rows.append(
                FinancialPeriodRow(
                    period=cls._format_period_col(col),
                    revenue=revenue,
                    operating_income=operating_income,
                    net_income=net_income,
                    gross_profit=gross_profit,
                    ebitda=ebitda,
                    ebit=ebit,
                    interest_expense=interest_expense,
                    tax_provision=tax_provision,
                )
            )
        return rows

    @classmethod
    def _extract_balance_sheet_rows(cls, stmt: Any, max_cols: int = 4) -> List[BalanceSheetRow]:
        """Extracts standardized annual balance sheet rows across both IN and US yfinance schemas."""
        if stmt is None or not isinstance(stmt, pd.DataFrame) or stmt.empty:
            return []

        cols = list(stmt.columns)
        try:
            cols = sorted(cols, reverse=True)
        except Exception:
            pass
        cols = cols[:max_cols]

        rows: List[BalanceSheetRow] = []
        for col in cols:
            total_assets = cls._first_row_value(stmt, col, ("Total Assets",))
            total_liabilities = cls._first_row_value(
                stmt,
                col,
                ("Total Liabilities Net Minority Interest", "Total Liabilities"),
            )
            equity = cls._first_row_value(
                stmt,
                col,
                ("Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest"),
            )
            cash = cls._first_row_value(
                stmt,
                col,
                (
                    "Cash Cash Equivalents And Short Term Investments",
                    "Cash And Cash Equivalents",
                    "Cash Financial",
                    "End Cash Position",
                ),
            )
            total_debt = cls._first_row_value(
                stmt,
                col,
                ("Total Debt", "Long Term Debt And Capital Lease Obligation", "Long Term Debt"),
            )
            net_debt = cls._first_row_value(stmt, col, ("Net Debt",))
            current_assets = cls._first_row_value(stmt, col, ("Current Assets", "Total Current Assets"))
            current_liabilities = cls._first_row_value(
                stmt, col, ("Current Liabilities", "Total Current Liabilities")
            )
            invested_capital = cls._first_row_value(stmt, col, ("Invested Capital",))
            ordinary_shares = cls._first_row_value(
                stmt, col, ("Ordinary Shares Number", "Share Issued")
            )

            if total_assets is None and equity is None and total_debt is None and cash is None:
                continue

            rows.append(
                BalanceSheetRow(
                    period=cls._format_period_col(col),
                    total_assets=total_assets,
                    total_liabilities=total_liabilities,
                    stockholders_equity=equity,
                    cash_and_equivalents=cash,
                    total_debt=total_debt,
                    net_debt=net_debt,
                    current_assets=current_assets,
                    current_liabilities=current_liabilities,
                    invested_capital=invested_capital,
                    ordinary_shares=ordinary_shares,
                )
            )
        return rows

    @classmethod
    def _extract_cash_flow_rows(cls, stmt: Any, max_cols: int = 4) -> List[CashFlowRow]:
        """Extracts standardized annual cash flow rows across both IN and US yfinance schemas."""
        if stmt is None or not isinstance(stmt, pd.DataFrame) or stmt.empty:
            return []

        cols = list(stmt.columns)
        try:
            cols = sorted(cols, reverse=True)
        except Exception:
            pass
        cols = cols[:max_cols]

        rows: List[CashFlowRow] = []
        for col in cols:
            ocf = cls._first_row_value(
                stmt,
                col,
                ("Operating Cash Flow", "Cash Flow From Continuing Operating Activities"),
            )
            capex = cls._first_row_value(
                stmt, col, ("Capital Expenditure", "Capital Expenditure Reported")
            )
            fcf = cls._first_row_value(stmt, col, ("Free Cash Flow",))
            if fcf is None and ocf is not None and capex is not None:
                fcf = ocf - abs(capex)
            dividends = cls._first_row_value(
                stmt, col, ("Cash Dividends Paid", "Common Stock Dividend Paid")
            )
            repurchases = cls._first_row_value(
                stmt, col, ("Repurchase Of Capital Stock", "Common Stock Payments")
            )
            sbc = cls._first_row_value(stmt, col, ("Stock Based Compensation",))
            dna = cls._first_row_value(
                stmt,
                col,
                ("Depreciation And Amortization", "Depreciation Amortization Depletion", "Depreciation"),
            )

            if ocf is None and fcf is None and capex is None:
                continue

            rows.append(
                CashFlowRow(
                    period=cls._format_period_col(col),
                    operating_cash_flow=ocf,
                    capital_expenditure=capex,
                    free_cash_flow=fcf,
                    dividends_paid=dividends,
                    share_repurchases=repurchases,
                    stock_based_compensation=sbc,
                    depreciation_amortization=dna,
                )
            )
        return rows

    @staticmethod
    def _extract_analyst_consensus(
        rec_summary: Any,
        price_targets: Any,
        info: Dict[str, Any],
        current_price: Optional[float],
    ) -> Optional[AnalystConsensus]:
        """Extracts Buy/Hold/Sell distribution and price target range from yfinance."""
        strong_buy = buy = hold = sell = strong_sell = 0
        has_ratings = False

        if isinstance(rec_summary, pd.DataFrame) and not rec_summary.empty:
            row = None
            if "period" in rec_summary.columns:
                zero_m = rec_summary[rec_summary["period"] == "0m"]
                row = zero_m.iloc[0] if not zero_m.empty else rec_summary.iloc[0]
            else:
                row = rec_summary.iloc[0]

            if row is not None:
                strong_buy = _safe_int(row.get("strongBuy")) or 0
                buy = _safe_int(row.get("buy")) or 0
                hold = _safe_int(row.get("hold")) or 0
                sell = _safe_int(row.get("sell")) or 0
                strong_sell = _safe_int(row.get("strongSell")) or 0
                has_ratings = (strong_buy + buy + hold + sell + strong_sell) > 0

        targets = price_targets if isinstance(price_targets, dict) else {}
        t_low = _safe_float(targets.get("low") or info.get("targetLowPrice"))
        t_mean = _safe_float(targets.get("mean") or info.get("targetMeanPrice"))
        t_median = _safe_float(targets.get("median") or info.get("targetMedianPrice"))
        t_high = _safe_float(targets.get("high") or info.get("targetHighPrice"))
        eff_price = _safe_float(targets.get("current")) or current_price
        rec_key = info.get("recommendationKey")

        if not has_ratings and t_mean is None and t_median is None and not rec_key:
            return None

        upside_pct: Optional[float] = None
        if t_mean is not None and eff_price is not None and eff_price > 0:
            upside_pct = round(((t_mean - eff_price) / eff_price) * 100.0, 2)

        return AnalystConsensus(
            strong_buy=strong_buy,
            buy=buy,
            hold=hold,
            sell=sell,
            strong_sell=strong_sell,
            total_analysts=strong_buy + buy + hold + sell + strong_sell,
            target_low=round(t_low, 2) if t_low is not None else None,
            target_mean=round(t_mean, 2) if t_mean is not None else None,
            target_median=round(t_median, 2) if t_median is not None else None,
            target_high=round(t_high, 2) if t_high is not None else None,
            current_price=round(eff_price, 2) if eff_price is not None else None,
            implied_upside_pct=upside_pct,
            recommendation_key=str(rec_key) if rec_key else None,
        )

    @staticmethod
    def _extract_ownership(major_holders: Any) -> Optional[OwnershipBreakdown]:
        """Extracts Insider/Promoter % and Institutional ownership % from yfinance major_holders."""
        if not isinstance(major_holders, pd.DataFrame) or major_holders.empty:
            return None

        val_col = "Value" if "Value" in major_holders.columns else major_holders.columns[0]

        def _get_pct(key: str) -> Optional[float]:
            if key not in major_holders.index:
                return None
            raw = _safe_float(major_holders.loc[key, val_col])
            if raw is None:
                return None
            # yfinance returns fractions (e.g., 0.51863 -> 51.86%)
            pct = raw * 100.0 if raw <= 1.0 else raw
            return round(pct, 2)

        insiders = _get_pct("insidersPercentHeld")
        institutions = _get_pct("institutionsPercentHeld")
        inst_float = _get_pct("institutionsFloatPercentHeld")
        inst_count = (
            _safe_int(major_holders.loc["institutionsCount", val_col])
            if "institutionsCount" in major_holders.index
            else None
        )

        if insiders is None and institutions is None and inst_count is None:
            return None

        return OwnershipBreakdown(
            insiders_percent=insiders,
            institutions_percent=institutions,
            institutions_float_percent=inst_float,
            institutions_count=inst_count,
        )

    @staticmethod
    def _extract_earnings_schedule(calendar: Any) -> Optional[EarningsSchedule]:
        """Extracts upcoming earnings date, ex-dividend date, and EPS/revenue consensus estimates."""
        if not isinstance(calendar, dict) or not calendar:
            return None

        def _fmt_date(raw: Any) -> Optional[str]:
            if raw is None:
                return None
            if isinstance(raw, (list, tuple)):
                raw = raw[0] if raw else None
            if raw is None:
                return None
            if hasattr(raw, "strftime"):
                return raw.strftime("%Y-%m-%d")
            s = str(raw).strip()
            return s[:10] if s else None

        next_earnings = _fmt_date(calendar.get("Earnings Date"))
        ex_div = _fmt_date(calendar.get("Ex-Dividend Date"))
        eps_low = _safe_float(calendar.get("Earnings Low"))
        eps_avg = _safe_float(calendar.get("Earnings Average"))
        eps_high = _safe_float(calendar.get("Earnings High"))
        rev_low = _safe_float(calendar.get("Revenue Low"))
        rev_avg = _safe_float(calendar.get("Revenue Average"))
        rev_high = _safe_float(calendar.get("Revenue High"))

        if not any(v is not None for v in (next_earnings, ex_div, eps_avg, rev_avg)):
            return None

        return EarningsSchedule(
            next_earnings_date=next_earnings,
            ex_dividend_date=ex_div,
            eps_estimate_low=round(eps_low, 2) if eps_low is not None else None,
            eps_estimate_avg=round(eps_avg, 2) if eps_avg is not None else None,
            eps_estimate_high=round(eps_high, 2) if eps_high is not None else None,
            revenue_estimate_low=rev_low,
            revenue_estimate_avg=rev_avg,
            revenue_estimate_high=rev_high,
        )

    async def get_deep_fundamentals(
        self, ticker: str, risk_free_rate: Optional[float] = None
    ) -> Optional[StockDeepFundamentals]:
        """
        Fetches 4-year 3-statement financials, analyst consensus, ownership breakdown,
        upcoming earnings schedule, and computed ValuationEngine metrics (ROIC, EV/EBITDA,
        Piotroski F-Score, 2-stage DCF) with symmetric IN & US parity.
        """
        if not ticker or not ticker.strip():
            return None

        settings = get_settings()
        clean_ticker = self._normalize_ticker(ticker)
        rf_key = f"{round(risk_free_rate, 4):.4f}" if risk_free_rate is not None else "default"
        cache_key = f"{clean_ticker}:{rf_key}"
        cache = get_ttl_cache("deep_fundamentals", max_entries=128, redis_url=settings.REDIS_URL)

        if settings.DEEP_FUNDAMENTALS_CACHE_TTL_SECONDS > 0:
            cached = await cache.get(cache_key)
            if cached is not None:
                try:
                    return StockDeepFundamentals(**cached)
                except Exception:
                    pass

        def _fetch_deep() -> Optional[StockDeepFundamentals]:
            t = yf.Ticker(clean_ticker)
            currency = "INR" if (clean_ticker.upper().endswith(".NS") or clean_ticker.upper().endswith(".BO")) else "USD"
            info: Dict[str, Any] = {}
            current_price: Optional[float] = None
            fast_market_cap: Optional[int] = None

            try:
                fi = t.fast_info
                current_price = _safe_float(getattr(fi, "last_price", None) or getattr(fi, "lastPrice", None))
                fast_market_cap = _safe_int(getattr(fi, "market_cap", None) or getattr(fi, "marketCap", None))
                curr = getattr(fi, "currency", None)
                if curr:
                    currency = str(curr)
            except Exception as exc:
                logger.debug(f"[DeepFundamentals] fast_info failed for {clean_ticker}: {exc}")

            try:
                info = t.info or {}
            except Exception as exc:
                logger.debug(f"[DeepFundamentals] info failed for {clean_ticker}: {exc}")

            if info.get("currency"):
                currency = str(info["currency"])
            if current_price is None or current_price <= 0:
                current_price = _safe_float(
                    info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose")
                )

            company_name = self._get_company_name(
                clean_ticker, info.get("shortName") or info.get("longName")
            )
            market_cap = _safe_int(info.get("marketCap")) or fast_market_cap
            beta = _safe_float(info.get("beta"))
            sector = info.get("sector")
            industry = info.get("industry")

            annual_income: List[FinancialPeriodRow] = []
            annual_bs: List[BalanceSheetRow] = []
            annual_cf: List[CashFlowRow] = []
            consensus: Optional[AnalystConsensus] = None
            ownership: Optional[OwnershipBreakdown] = None
            earnings: Optional[EarningsSchedule] = None

            try:
                annual_income = self._extract_income_rows(t.income_stmt, max_cols=4)
            except Exception as exc:
                logger.debug(f"[DeepFundamentals] income_stmt failed for {clean_ticker}: {exc}")

            try:
                annual_bs = self._extract_balance_sheet_rows(t.balance_sheet, max_cols=4)
            except Exception as exc:
                logger.debug(f"[DeepFundamentals] balance_sheet failed for {clean_ticker}: {exc}")

            try:
                annual_cf = self._extract_cash_flow_rows(t.cashflow, max_cols=4)
            except Exception as exc:
                logger.debug(f"[DeepFundamentals] cashflow failed for {clean_ticker}: {exc}")

            try:
                rec_df = t.recommendations_summary
            except Exception:
                rec_df = None
            try:
                targets = t.analyst_price_targets
            except Exception:
                targets = None
            try:
                consensus = self._extract_analyst_consensus(rec_df, targets, info, current_price)
            except Exception as exc:
                logger.debug(f"[DeepFundamentals] consensus failed for {clean_ticker}: {exc}")

            try:
                ownership = self._extract_ownership(t.major_holders)
            except Exception as exc:
                logger.debug(f"[DeepFundamentals] major_holders failed for {clean_ticker}: {exc}")

            try:
                earnings = self._extract_earnings_schedule(t.calendar)
            except Exception as exc:
                logger.debug(f"[DeepFundamentals] calendar failed for {clean_ticker}: {exc}")

            if not any((annual_income, annual_bs, annual_cf, consensus, ownership, earnings)):
                return None

            valuation = ValuationEngine.compute(
                ticker=clean_ticker,
                current_price=current_price,
                market_cap=float(market_cap) if market_cap is not None else None,
                beta=beta,
                sector=sector,
                industry=industry,
                annual_income=annual_income,
                annual_balance_sheet=annual_bs,
                annual_cash_flow=annual_cf,
                risk_free_rate=risk_free_rate,
            )

            return StockDeepFundamentals(
                ticker=clean_ticker,
                company_name=company_name,
                currency=currency,
                current_price=round(current_price, 2) if current_price is not None else None,
                sector=sector,
                industry=industry,
                annual_income=annual_income,
                annual_balance_sheet=annual_bs,
                annual_cash_flow=annual_cf,
                analyst_consensus=consensus,
                ownership=ownership,
                earnings_schedule=earnings,
                valuation=valuation,
            )

        try:
            deep = await asyncio.wait_for(asyncio.to_thread(_fetch_deep), timeout=12.0)
            if deep is not None and settings.DEEP_FUNDAMENTALS_CACHE_TTL_SECONDS > 0:
                await cache.set(
                    cache_key,
                    deep.model_dump(mode="json"),
                    settings.DEEP_FUNDAMENTALS_CACHE_TTL_SECONDS,
                )
            return deep
        except asyncio.TimeoutError:
            logger.warning(f"[DeepFundamentals] Timed out fetching deep fundamentals for {clean_ticker}.")
            return None
        except Exception as exc:
            logger.error(f"[DeepFundamentals] Unexpected error for {clean_ticker}: {exc}")
            return None

    async def get_financial_summary(self, ticker: str) -> Optional[StockFinancialSummary]:
        """
        Fetches cached structured financial summary in two resilient phases:
        - Phase 1: fast_info + 2Y price history (multi-horizon returns & 2Y drawdown)
        - Phase 2: info fundamentals + annual (3-4 FY) & quarterly (up to 4Q) income statements
        Preserves partial Phase 1 data if Phase 2 fails or exceeds timeout budget.
        """
        if not ticker or not ticker.strip():
            return None

        settings = get_settings()
        clean_ticker = self._normalize_ticker(ticker)
        cache_key = clean_ticker
        cache = get_ttl_cache("financial_summaries", max_entries=128, redis_url=settings.REDIS_URL)

        if settings.FINANCIAL_SUMMARY_CACHE_TTL_SECONDS > 0:
            cached = await cache.get(cache_key)
            if cached is not None:
                return StockFinancialSummary(**cached)

        start_ts = time.monotonic()
        total_budget = float(settings.FINANCIAL_SUMMARY_TIMEOUT_SECONDS)
        phase1_timeout = min(4.0, total_budget)

        # Shared state populated across Phase 1 and Phase 2
        currency = "INR" if (clean_ticker.upper().endswith(".NS") or clean_ticker.upper().endswith(".BO")) else "USD"
        company_name = self._get_company_name(clean_ticker)
        current_price: Optional[float] = None
        prev_close: Optional[float] = None
        change: Optional[float] = None
        change_percent: Optional[float] = None
        day_low: Optional[float] = None
        day_high: Optional[float] = None
        year_low: Optional[float] = None
        year_high: Optional[float] = None
        fast_market_cap: Optional[int] = None
        returns_pct: Dict[str, Optional[float]] = {}
        high_2y: Optional[float] = None
        high_2y_date: Optional[str] = None
        fundamentals: Dict[str, Any] = {}
        annual_financials: List[FinancialPeriodRow] = []
        quarterly_financials: List[FinancialPeriodRow] = []
        annual_balance_sheet: List[BalanceSheetRow] = []
        annual_cash_flow: List[CashFlowRow] = []
        analyst_consensus: Optional[AnalystConsensus] = None
        ownership: Optional[OwnershipBreakdown] = None
        earnings_schedule: Optional[EarningsSchedule] = None
        valuation = None

        ticker_obj = yf.Ticker(clean_ticker)

        def _fetch_phase1() -> Dict[str, Any]:
            p1: Dict[str, Any] = {
                "currency": currency,
                "current_price": None,
                "prev_close": None,
                "day_low": None,
                "day_high": None,
                "year_low": None,
                "year_high": None,
                "market_cap": None,
                "returns_pct": {},
                "high_2y": None,
                "high_2y_date": None,
            }
            try:
                fi = ticker_obj.fast_info
                p1["current_price"] = _safe_float(getattr(fi, "last_price", None) or getattr(fi, "lastPrice", None))
                p1["prev_close"] = _safe_float(getattr(fi, "previous_close", None) or getattr(fi, "previousClose", None))
                p1["day_high"] = _safe_float(getattr(fi, "day_high", None) or getattr(fi, "dayHigh", None))
                p1["day_low"] = _safe_float(getattr(fi, "day_low", None) or getattr(fi, "dayLow", None))
                p1["year_high"] = _safe_float(getattr(fi, "year_high", None) or getattr(fi, "yearHigh", None))
                p1["year_low"] = _safe_float(getattr(fi, "year_low", None) or getattr(fi, "yearLow", None))
                p1["market_cap"] = _safe_int(getattr(fi, "market_cap", None) or getattr(fi, "marketCap", None))
                curr = getattr(fi, "currency", None)
                if curr:
                    p1["currency"] = str(curr)
            except Exception as e:
                logger.debug(f"Financial summary fast_info failed for {clean_ticker}: {e}")

            try:
                hist = ticker_obj.history(period="2y")
                if hist is not None and not hist.empty and "Close" in hist.columns:
                    hist = hist.copy()
                    hist.index = self._normalize_datetime_index(hist.index)
                    hist = hist.sort_index()

                    closes = hist["Close"].dropna()
                    closes.index = self._normalize_datetime_index(closes.index)
                    closes = closes[closes > 0]

                    if len(closes) > 0:
                        latest_close = _safe_float(closes.iloc[-1])
                        if p1["current_price"] is None or p1["current_price"] <= 0.0:
                            p1["current_price"] = latest_close
                        if p1["prev_close"] is None or p1["prev_close"] <= 0.0:
                            p1["prev_close"] = _safe_float(closes.iloc[-2]) if len(closes) > 1 else latest_close

                        if latest_close is not None and latest_close > 0.0:
                            latest_dt = closes.index[-1]
                            earliest_dt = closes.index[0]

                            ret_map: Dict[str, Optional[float]] = {}
                            for label, days in (("1M", 30), ("3M", 90), ("6M", 180)):
                                target_dt = latest_dt - timedelta(days=days)
                                if earliest_dt <= target_dt + timedelta(days=7):
                                    prior = closes[closes.index <= target_dt]
                                    base = _safe_float(prior.iloc[-1]) if not prior.empty else _safe_float(closes.iloc[0])
                                    ret_map[label] = (
                                        round(((latest_close - base) / base) * 100.0, 2)
                                        if base and base > 0.0
                                        else None
                                    )
                                else:
                                    ret_map[label] = None

                            # YTD return
                            prior_year = closes[closes.index.year < latest_dt.year]
                            if not prior_year.empty:
                                base_ytd = _safe_float(prior_year.iloc[-1])
                                ret_map["YTD"] = (
                                    round(((latest_close - base_ytd) / base_ytd) * 100.0, 2)
                                    if base_ytd and base_ytd > 0.0
                                    else None
                                )
                            elif earliest_dt.year == latest_dt.year and earliest_dt.month == 1 and earliest_dt.day <= 7:
                                base_ytd = _safe_float(closes.iloc[0])
                                ret_map["YTD"] = (
                                    round(((latest_close - base_ytd) / base_ytd) * 100.0, 2)
                                    if base_ytd and base_ytd > 0.0
                                    else None
                                )
                            else:
                                ret_map["YTD"] = None

                            # 1Y and 2Y returns
                            for label, days in (("1Y", 365), ("2Y", 730)):
                                target_dt = latest_dt - timedelta(days=days)
                                if earliest_dt <= target_dt + timedelta(days=7):
                                    prior = closes[closes.index <= target_dt]
                                    base = _safe_float(prior.iloc[-1]) if not prior.empty else _safe_float(closes.iloc[0])
                                    ret_map[label] = (
                                        round(((latest_close - base) / base) * 100.0, 2)
                                        if base and base > 0.0
                                        else None
                                    )
                                else:
                                    ret_map[label] = None

                            # 2Y high and drawdown from 2Y high
                            high_series = hist["High"].dropna() if "High" in hist.columns else pd.Series(dtype=float)
                            if not high_series.empty:
                                high_series.index = self._normalize_datetime_index(high_series.index)
                                high_series = high_series[high_series > 0]

                            if not high_series.empty:
                                max_high = _safe_float(high_series.max())
                                max_idx = high_series.idxmax()
                            else:
                                max_high = _safe_float(closes.max())
                                max_idx = closes.idxmax()

                            if max_high is not None and max_high > 0.0:
                                p1["high_2y"] = round(max_high, 2)
                                p1["high_2y_date"] = (
                                    max_idx.strftime("%Y-%m-%d") if hasattr(max_idx, "strftime") else str(max_idx)[:10]
                                )
                                ret_map["drawdown_from_2y_high"] = round(
                                    ((latest_close - max_high) / max_high) * 100.0, 2
                                )
                            else:
                                ret_map["drawdown_from_2y_high"] = None

                            p1["returns_pct"] = ret_map
            except Exception as e:
                logger.debug(f"Financial summary 2y history failed for {clean_ticker}: {e}")

            return p1

        try:
            p1 = await asyncio.wait_for(asyncio.to_thread(_fetch_phase1), timeout=phase1_timeout)
            currency = p1["currency"]
            current_price = p1["current_price"]
            prev_close = p1["prev_close"]
            day_low = p1["day_low"]
            day_high = p1["day_high"]
            year_low = p1["year_low"]
            year_high = p1["year_high"]
            fast_market_cap = p1["market_cap"]
            returns_pct = p1["returns_pct"]
            high_2y = p1["high_2y"]
            high_2y_date = p1["high_2y_date"]
        except asyncio.TimeoutError:
            logger.warning(f"Financial summary Phase 1 timed out after {phase1_timeout:.1f}s for {clean_ticker}")
        except Exception as e:
            logger.warning(f"Financial summary Phase 1 failed for {clean_ticker}: {e}")

        elapsed = time.monotonic() - start_ts
        phase2_timeout = max(2.0, total_budget - elapsed)

        def _fetch_phase2() -> Dict[str, Any]:
            p2: Dict[str, Any] = {
                "info": {},
                "annual_financials": [],
                "quarterly_financials": [],
                "annual_balance_sheet": [],
                "annual_cash_flow": [],
                "rec_summary": None,
                "price_targets": None,
                "major_holders": None,
                "calendar": None,
            }
            try:
                p2["info"] = ticker_obj.info or {}
            except Exception as e:
                logger.debug(f"Financial summary info failed for {clean_ticker}: {e}")

            try:
                p2["annual_financials"] = self._extract_income_rows(ticker_obj.income_stmt, max_cols=4)
            except Exception as e:
                logger.debug(f"Financial summary annual income_stmt failed for {clean_ticker}: {e}")

            try:
                p2["quarterly_financials"] = self._extract_income_rows(
                    ticker_obj.quarterly_income_stmt, max_cols=4
                )
            except Exception as e:
                logger.debug(f"Financial summary quarterly_income_stmt failed for {clean_ticker}: {e}")

            try:
                p2["annual_balance_sheet"] = self._extract_balance_sheet_rows(
                    ticker_obj.balance_sheet, max_cols=3
                )
            except Exception as e:
                logger.debug(f"Financial summary balance_sheet failed for {clean_ticker}: {e}")

            try:
                p2["annual_cash_flow"] = self._extract_cash_flow_rows(
                    ticker_obj.cashflow, max_cols=3
                )
            except Exception as e:
                logger.debug(f"Financial summary cashflow failed for {clean_ticker}: {e}")

            try:
                p2["rec_summary"] = ticker_obj.recommendations_summary
            except Exception:
                pass
            try:
                p2["price_targets"] = ticker_obj.analyst_price_targets
            except Exception:
                pass
            try:
                p2["major_holders"] = ticker_obj.major_holders
            except Exception:
                pass
            try:
                p2["calendar"] = ticker_obj.calendar
            except Exception:
                pass

            return p2

        try:
            p2 = await asyncio.wait_for(asyncio.to_thread(_fetch_phase2), timeout=phase2_timeout)
            info = p2.get("info") or {}
            if info:
                company_name = self._get_company_name(
                    clean_ticker, info.get("shortName") or info.get("longName")
                )
                if info.get("currency"):
                    currency = str(info.get("currency"))
                if current_price is None or current_price <= 0.0:
                    current_price = _safe_float(
                        info.get("currentPrice")
                        or info.get("regularMarketPrice")
                        or info.get("previousClose")
                    )
                    if prev_close is None or prev_close <= 0.0:
                        prev_close = _safe_float(info.get("regularMarketPreviousClose")) or current_price

                raw_fundamentals = {
                    "sector": info.get("sector"),
                    "industry": info.get("industry"),
                    "market_cap": _safe_int(info.get("marketCap")) or fast_market_cap,
                    "pe_ratio": _safe_float(info.get("trailingPE")),
                    "forward_pe": _safe_float(info.get("forwardPE")),
                    "pb_ratio": _safe_float(info.get("priceToBook")),
                    "eps": _safe_float(info.get("trailingEps")),
                    "roe": _safe_float(info.get("returnOnEquity")),
                    "debt_to_equity": _safe_float(info.get("debtToEquity")),
                    "gross_margins": _safe_float(info.get("grossMargins")),
                    "operating_margins": _safe_float(info.get("operatingMargins")),
                    "profit_margins": _safe_float(info.get("profitMargins")),
                    "free_cash_flow": _safe_int(info.get("freeCashflow")),
                    "target_mean_price": _safe_float(info.get("targetMeanPrice")),
                    "recommendation_key": info.get("recommendationKey"),
                }
                fundamentals = {k: v for k, v in raw_fundamentals.items() if v is not None}

            annual_financials = p2.get("annual_financials") or []
            quarterly_financials = p2.get("quarterly_financials") or []
            annual_balance_sheet = p2.get("annual_balance_sheet") or []
            annual_cash_flow = p2.get("annual_cash_flow") or []
            analyst_consensus = self._extract_analyst_consensus(
                p2.get("rec_summary"), p2.get("price_targets"), info, current_price
            )
            ownership = self._extract_ownership(p2.get("major_holders"))
            earnings_schedule = self._extract_earnings_schedule(p2.get("calendar"))

            if annual_financials or annual_balance_sheet or annual_cash_flow:
                valuation = ValuationEngine.compute(
                    ticker=clean_ticker,
                    current_price=current_price,
                    market_cap=float(fundamentals.get("market_cap")) if fundamentals.get("market_cap") is not None else (
                        float(fast_market_cap) if fast_market_cap is not None else None
                    ),
                    beta=_safe_float(info.get("beta")),
                    sector=info.get("sector"),
                    industry=info.get("industry"),
                    annual_income=annual_financials,
                    annual_balance_sheet=annual_balance_sheet,
                    annual_cash_flow=annual_cash_flow,
                )
        except asyncio.TimeoutError:
            logger.warning(
                f"Financial summary Phase 2 timed out after {phase2_timeout:.1f}s for {clean_ticker}; "
                f"preserving partial Phase 1 data."
            )
        except Exception as e:
            logger.warning(f"Financial summary Phase 2 failed for {clean_ticker} ({e}); preserving partial Phase 1 data.")

        if not fundamentals and fast_market_cap is not None:
            fundamentals = {"market_cap": fast_market_cap}

        if current_price is not None and current_price > 0.0:
            current_price = round(current_price, 2)
            eff_prev = prev_close if (prev_close is not None and prev_close > 0.0) else current_price
            change = round(current_price - eff_prev, 2)
            change_percent = round(((current_price - eff_prev) / eff_prev) * 100.0, 2) if eff_prev > 0.0 else 0.0
        else:
            current_price = None

        has_price = current_price is not None and current_price > 0.0
        has_history = any(v is not None for v in returns_pct.values())
        has_statements = bool(annual_financials or quarterly_financials)
        has_fundamentals = bool(fundamentals)

        if not (has_price or has_history or has_statements or has_fundamentals):
            logger.warning(f"Financial summary yielded no usable data for {clean_ticker}")
            return None

        summary = StockFinancialSummary(
            ticker=clean_ticker,
            company_name=company_name,
            currency=currency,
            current_price=current_price,
            change=change,
            change_percent=change_percent,
            day_low=round(day_low, 2) if day_low is not None else None,
            day_high=round(day_high, 2) if day_high is not None else None,
            year_low=round(year_low, 2) if year_low is not None else None,
            year_high=round(year_high, 2) if year_high is not None else None,
            returns_pct=returns_pct,
            high_2y=high_2y,
            high_2y_date=high_2y_date,
            fundamentals=fundamentals,
            annual_financials=annual_financials,
            quarterly_financials=quarterly_financials,
            annual_balance_sheet=annual_balance_sheet,
            annual_cash_flow=annual_cash_flow,
            analyst_consensus=analyst_consensus,
            ownership=ownership,
            earnings_schedule=earnings_schedule,
            valuation=valuation,
        )

        if settings.FINANCIAL_SUMMARY_CACHE_TTL_SECONDS > 0:
            await cache.set(cache_key, summary.model_dump(), settings.FINANCIAL_SUMMARY_CACHE_TTL_SECONDS)

        return summary
