"""
Financial Query Analyzer Service.
Validates financial intent, decomposes queries into targeted sub-queries,
detects stock tickers, resolves exchange symbols, and reformulates follow-up questions.
"""

import re
from datetime import datetime, timezone
from typing import List, Optional, Dict
from app.core.config import get_settings
from app.core.logging import logger
from app.domain.interfaces.llm import LLMClient
from app.domain.interfaces.market import MarketDataClient
from app.domain.schemas.rag import QueryAnalysisResult, QueryIntent, SearchTimelimit
from app.infrastructure.llm.gemini import GeminiLLMClient
from app.infrastructure.market.yfinance_client import YFinanceMarketClient


class QueryAnalyzer:
    """Async query analyzer for financial intelligence workflows."""

    # Comprehensive financial keyword dictionary for rapid heuristic fallback (162 terms)
    FINANCIAL_KEYWORDS = {
        # ------------------ PREVIOUS SET (81 TERMS) ------------------
        # Base Equities & Indices
        "stock", "share", "equity", "market", "nifty", "sensex", "nasdaq", "s&p",
        "dividend", "earnings", "q1", "q2", "q3", "q4", "revenue", "profit", "ebitda",
        "pe ratio", "p/e", "eps", "ipo", "invest", "portfolio", "yield", "bond",
        "price", "valuation", "target", "guidance", "balance sheet", "debt", "cash flow",

        # Valuation & Fundamental Metrics
        "market cap", "free cash flow", "fcf", "roe", "roce", "operating margin",
        "book value", "net income", "capex", "topline", "bottom line",

        # Corporate Actions & Capital Structure
        "buyback", "bonus share", "stock split", "rights issue", "merger",
        "acquisition", "delisting", "promoter holding", "insider trading",

        # Trading, Markets & Derivatives
        "volume", "liquidity", "volatility", "vix", "short selling", "short squeeze",
        "options", "futures", "call option", "put option", "derivatives",
        "52-week high", "52-week low", "breakout", "stop loss",

        # Macro & Sentiment
        "inflation", "interest rate", "fed", "rbi", "bull", "bear", "rally", "crash",
        "gdp", "recession", "monetary policy", "fii", "dii", "treasury",

        # ------------------ NEW ADDITIONS (81 TERMS) ------------------
        # Asset Classes, Funds & Fixed Income
        "etf", "mutual fund", "index fund", "commodities", "crude oil", "gold", "forex",
        "reit", "sovereign bond", "corporate bond", "commercial paper",
        "certificate of deposit", "debenture", "preferred stock", "penny stock",
        "hedge fund", "private equity", "venture capital",

        # Ratios, Profitability & Accounting
        "ebit", "gross margin", "net margin", "operating cash flow", "working capital",
        "current ratio", "debt to equity", "peg ratio", "price to book", "enterprise value",
        "ev/ebitda", "depreciation", "amortization", "impairment", "write-down",
        "retained earnings", "cagr", "alpha", "beta", "sharpe ratio",

        # Technical Analysis & Order Execution
        "order book", "bid-ask spread", "ask price", "bid price", "limit order",
        "market order", "support", "resistance", "moving average", "rsi", "macd",
        "candlestick", "open interest", "slippage", "margin call", "leverage",
        "arbitrage", "overbought", "oversold", "gap up", "gap down",

        # Filings, Governance & Capital Raising
        "annual report", "10-k", "10-q", "proxy statement", "esop", "fpo",
        "offer for sale", "ofs", "qip", "credit rating", "default risk",

        # Macroeconomics, Central Banking & Regulation
        "fiscal deficit", "rate hike", "rate cut", "quantitative easing",
        "stagflation", "cpi", "wpi", "sec", "sebi", "yield curve", "hawkish",

        # Sector, Tech Equity & Comparative Financial Intelligence
        "semiconductor", "gpu", "data center", "ai chip", "fintech", "cloud",
        "banking", "central bank", "opec", "crude", "bullion", "tariff", "macro",
        "market share", "competitor", "competition", "subsidiaries", "corporate history",
        "compare", "versus", "vs", "outlook", "earnings forecast", "revenue forecast", "consensus", "shipments"
    }

    NON_FINANCIAL_SIGNALS = {
        "recipe", "bake", "calories", "cooking", "ingredient",
        "gaming", "fps", "rtx", "playstation", "xbox",
        "tire pressure", "oil change", "windshield", "headlight",
        "fifa", "world cup", "cricket score", "lyrics", "movie review",
        "python", "javascript", "binary search", "leetcode", "tutorial",
        "capital city", "weather forecast", "workout", "diet plan",
    }

    def __init__(
        self,
        llm_client: Optional[LLMClient] = None,
        market_client: Optional[MarketDataClient] = None
    ):
        settings = get_settings()
        self.llm = llm_client or GeminiLLMClient(
            model_name=settings.GEMINI_QUERY_ANALYZER_MODEL,
            thinking_level="minimal",
            timeout_ms=20_000,
        )
        self.market = market_client or YFinanceMarketClient()

    def _is_followup_question(self, query: str, chat_history: Optional[List[Dict[str, str]]]) -> bool:
        """Determines if the query relies on preceding conversation context."""
        if not chat_history:
            return False

        followup_patterns = [
            r"\b(it|this|that|they|them|its|their|the company|the stock)\b",
            r"\b(what about|how about|tell me more|and what|why did this happen)\b",
            r"\b(compared to|versus|vs\.?|difference)\b",
            r"^\b(why|how|when|where|who)\b",
        ]
        query_lower = query.lower().strip()
        for pat in followup_patterns:
            if re.search(pat, query_lower):
                logger.debug(f"[QueryAnalyzer] Follow-up pattern matched: '{pat}' in query.")
                return True

        if len(query_lower.split()) <= 3:
            logger.debug("[QueryAnalyzer] Query is <=3 words in active conversation; treating as follow-up.")
            return True

        return False

    async def _heuristic_fallback(
        self,
        query: str,
        country: str,
        chat_history: Optional[List[Dict[str, str]]] = None
    ) -> QueryAnalysisResult:
        """Robust non-LLM heuristic fallback analyzer."""
        logger.info(f"[QueryAnalyzer] Running heuristic fallback analysis for: '{query}'")
        query_lower = query.lower().strip()

        # Check for financial relevance against expanded dictionary
        matched_keywords = [
            k for k in self.FINANCIAL_KEYWORDS
            if re.search(rf"\b{re.escape(k)}\b", query_lower)
        ]
        if matched_keywords:
            logger.debug(f"[QueryAnalyzer] Matched financial keywords: {matched_keywords[:5]}")
        has_fin_keyword = bool(matched_keywords)

        # Check explicit non-financial / adversarial signals
        has_non_fin_signal = any(
            re.search(rf"\b{re.escape(sig)}\b", query_lower)
            for sig in self.NON_FINANCIAL_SIGNALS
        )

        # Check ticker dictionary with word boundaries
        detected_ticker = None
        company_name = None
        common_tickers = getattr(self.market, "COMMON_TICKERS", {})
        for name, ticker in common_tickers.items():
            if re.search(rf"\b{re.escape(name)}\b", query_lower):
                detected_ticker = ticker
                company_name = name.title()
                logger.debug(f"[QueryAnalyzer] Matched known company: '{name}' -> ticker: '{ticker}'")
                break

        if has_non_fin_signal and not has_fin_keyword:
            is_financial = False
            detected_ticker = None
            company_name = None
        else:
            is_financial = has_fin_keyword or bool(detected_ticker)

        # Check if numerical data is requested
        numerical_triggers = {"price", "pe", "ratio", "valuation", "target", "high", "low", "market cap", "revenue", "eps"}
        requires_market_data = bool(detected_ticker) and any(t in query_lower for t in numerical_triggers)

        # Classify deterministic query_intent and search_timelimit
        breaking_triggers = (
            "breaking", "today", "yesterday", "this week", "just announced",
            "latest news", "rally today", "drop today", "surge", "crash",
        )
        comparison_triggers = ("vs", "versus", "compare", "comparison")
        trend_triggers = (
            "trend", "trajectory", "performance", "historical", "multi-year",
            "5 year", "5-year", "2 year", "2-year", "1 year", "1-year",
            "over the years", "growth",
        )
        fundamentals_triggers = (
            "valuation", "pe", "p/e", "balance sheet", "debt", "roe", "roce",
            "margin", "margins", "cash flow", "fcf", "revenue", "profit",
            "ebitda", "fundamentals", "earnings", "dividend", "annual report",
            "10-k", "10-q",
        )
        macro_triggers = (
            "fed", "rbi", "inflation", "gdp", "interest rate", "rate cut",
            "rate hike", "cpi", "monetary policy", "yield curve", "recession",
            "tariff", "macro",
        )

        def _matches_any(triggers: tuple[str, ...]) -> bool:
            for trig in triggers:
                if trig == "vs":
                    if re.search(r"\bvs\.?(?:\s|$)", query_lower):
                        return True
                elif re.search(rf"\b{re.escape(trig)}\b", query_lower):
                    return True
            return False

        query_intent: QueryIntent
        search_timelimit: SearchTimelimit
        if _matches_any(breaking_triggers):
            query_intent = "breaking_news"
            search_timelimit = "d" if re.search(r"\b(today|breaking)\b", query_lower) else "w"
        elif _matches_any(comparison_triggers):
            query_intent = "comparison"
            search_timelimit = "y"
        elif _matches_any(trend_triggers):
            query_intent = "financial_trend"
            search_timelimit = "y"
        elif _matches_any(fundamentals_triggers):
            query_intent = "fundamentals"
            search_timelimit = "y"
        elif _matches_any(macro_triggers):
            query_intent = "macro"
            search_timelimit = "m"
        else:
            query_intent = "general_finance"
            search_timelimit = "m"

        # Intent-aligned sub-queries ([0]=recency, [1]=analytical, [2]=factual)
        clean_name = company_name or query
        if query_intent == "financial_trend":
            sub_queries = [
                f"{clean_name} latest news developments",
                f"{clean_name} multi-year revenue profit financial trajectory",
                f"{clean_name} historical stock performance quarterly earnings",
            ]
        elif query_intent == "fundamentals":
            sub_queries = [
                f"{clean_name} latest quarterly earnings news",
                f"{clean_name} valuation margins debt cash flow analysis",
                f"{clean_name} annual financial statements balance sheet fundamentals",
            ]
        elif query_intent == "comparison":
            sub_queries = [
                f"{clean_name} latest market news comparison",
                f"{query} financial performance valuation comparison",
                f"{query} revenue growth margins market share",
            ]
        else:
            sub_queries = [
                f"{clean_name} latest news developments",
                f"{clean_name} financial performance analysis",
                f"{clean_name} stock overview fundamentals",
            ]

        logger.info(
            f"[QueryAnalyzer] Heuristic fallback complete: is_financial={is_financial}, "
            f"detected_ticker={detected_ticker}, requires_market_data={requires_market_data}, "
            f"query_intent={query_intent}, search_timelimit={search_timelimit}"
        )

        return QueryAnalysisResult(
            is_financial=is_financial,
            financial_reason="Heuristic evaluation based on financial vocabulary and ticker matching." if is_financial else "Query does not appear related to financial markets or stocks.",
            detected_ticker=detected_ticker,
            company_name=company_name,
            requires_market_data=requires_market_data,
            query_intent=query_intent,
            search_timelimit=search_timelimit,
            sub_queries=sub_queries,
            target_date=None,
            reformulated_query=query
        )

    async def analyze(
        self,
        query: str,
        country: str = "IN",
        chat_history: Optional[List[Dict[str, str]]] = None
    ) -> QueryAnalysisResult:
        """
        Analyzes user query, validates financial intent, resolves tickers,
        and generates multi-angle sub-queries.
        """
        logger.info(
            f"[QueryAnalyzer] Starting query analysis for: '{query}' "
            f"(country={country}, history_turns={len(chat_history) if chat_history else 0})"
        )
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        history_context = ""
        if chat_history:
            recent_turns = chat_history[-4:]
            history_context = "\n".join([f"{m.get('role', 'user')}: {m.get('content', '')}" for m in recent_turns])

        system_prompt = (
            "You are an expert financial market query analyzer and intent router. "
            "Your job is to analyze user queries for financial intelligence systems, "
            "ensure queries are relevant to business/stocks/economy, classify query intent "
            "and temporal search horizon, identify companies/tickers, "
            "and generate 3 distinct sub-queries aligned with the classified intent."
        )

        prompt = f"""Analyze this query:
User Query: "{query}"
Today's Date: {today_str}
Target Market: {country} (IN for India, US for USA)
Recent Conversation History (if any):
{history_context or "None"}

Tasks:
1. is_financial: true if the query asks about stocks, companies, business, economy, crypto, or investing; false otherwise.
2. financial_reason: short explanation of classification.
3. company_name: Name of the company mentioned, if any (e.g. "Tata Motors", "Nvidia", "State Bank of India").
4. requires_market_data: true if user is asking for real-time stock price, P/E ratio, market cap, live quotes, or financial performance/trends.
5. query_intent: Classify the query into exactly one of:
   - "breaking_news": sudden price moves today/this week, breaking announcements, just-released news/events.
   - "financial_trend": multi-year or multi-quarter revenue/profit trajectory, stock price performance over 1Y/2Y/5Y, growth trends.
   - "fundamentals": valuation (P/E, P/B, EV/EBITDA), balance sheet, debt, ROE/ROCE, margins, cash flow, dividends, annual reports/filings.
   - "comparison": comparing two or more companies, peers, or sectors ("vs", "compare").
   - "macro": central banks (Fed, RBI), inflation, CPI, GDP, interest rates, tariffs, yield curve, macro policy.
   - "general_finance": general business/company overview or market questions not fitting the above.
6. search_timelimit: Choose the optimal search freshness horizon ("d" | "w" | "m" | "y" | "all"):
   - "d" for breaking news happening today; "w" for news from this week.
   - "m" for macro or general_finance queries.
   - "y" (or "all" for multi-year deep history) for financial_trend, fundamentals, or comparison.
7. sub_queries: Generate exactly 3 targeted sub-queries in this exact slot order:
   - [0] Recency query: latest breaking news/recent developments or most recent quarter updates.
   - [1] Analytical query: for financial_trend/fundamentals/comparison, target multi-year financial trajectory, quarterly earnings growth, or valuation comparison; otherwise expert opinions, market impact, analyst ratings.
   - [2] Factual query: for financial_trend/fundamentals/comparison, target core business fundamentals, revenue/margin history, balance sheet, or stock performance; otherwise core business details, fundamentals, balance sheet.
8. reformulated_query: If query was a follow-up (e.g. "what about its debt?"), reformulate into a standalone query. If already standalone, keep original.
"""

        try:
            result = await self.llm.generate_structured(
                prompt=prompt,
                response_schema=QueryAnalysisResult,
                system_prompt=system_prompt
            )

            logger.info(
                f"[QueryAnalyzer] Structured analysis result: is_financial={result.is_financial}, "
                f"company='{result.company_name}', detected_ticker='{result.detected_ticker}', "
                f"requires_market_data={result.requires_market_data}, "
                f"query_intent={result.query_intent}, search_timelimit={result.search_timelimit}"
            )

            # Resolve ticker symbol via MarketDataClient if company is detected
            if result.company_name or result.detected_ticker:
                common_tickers = getattr(self.market, "COMMON_TICKERS", {})
                company_key = (result.company_name or "").strip().lower()
                if company_key and company_key in common_tickers:
                    resolved_ticker = common_tickers[company_key]
                    logger.info(
                        f"[QueryAnalyzer] Resolved ticker via canonical map: "
                        f"'{result.company_name}' -> '{resolved_ticker}'"
                    )
                    result.detected_ticker = resolved_ticker
                else:
                    search_term = result.detected_ticker or result.company_name
                    resolved_ticker = await self.market.resolve_ticker(search_term)
                    if resolved_ticker:
                        logger.info(f"[QueryAnalyzer] Resolved ticker symbol: '{search_term}' -> '{resolved_ticker}'")
                        result.detected_ticker = resolved_ticker

            # If user query is clearly not financial, provide clear reason
            if not result.is_financial:
                result.financial_reason = (
                    result.financial_reason or
                    "Query does not appear related to financial markets, stocks, or economics."
                )
                logger.info(f"[QueryAnalyzer] Query classified as NON-FINANCIAL. Reason: {result.financial_reason}")

            logger.debug(f"[QueryAnalyzer] Sub-queries generated: {result.sub_queries}")
            return result

        except Exception as e:
            logger.warning(f"[QueryAnalyzer] LLM query analysis failed ({e}). Falling back to heuristic analyzer.")
            fallback = await self._heuristic_fallback(query, country, chat_history)
            if fallback.is_financial and fallback.company_name and not fallback.detected_ticker:
                resolved = await self.market.resolve_ticker(fallback.company_name)
                if resolved:
                    logger.info(f"[QueryAnalyzer] Resolved ticker from fallback: '{fallback.company_name}' -> '{resolved}'")
                    fallback.detected_ticker = resolved
            return fallback
