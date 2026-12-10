"""
High-Performance Streaming Web RAG Service.
Coordinates query analysis, multi-angle search, parallel scraping,
BM25 passage reranking with domain diversification, and Gemini streaming synthesis.
"""

import asyncio
import hashlib
import inspect
import re
import time
from typing import Any, AsyncIterator, List, Optional, Dict, Tuple
from app.core.cache import get_ttl_cache
from app.core.chunking import chunk_text_structural
from app.core.config import get_settings
from app.core.logging import logger
from app.domain.interfaces.llm import LLMClient
from app.domain.interfaces.macro import MacroDataClient
from app.domain.interfaces.market import MarketDataClient
from app.domain.interfaces.scraper import WebScraper
from app.domain.interfaces.search import SearchEngine
from app.domain.schemas.market import MacroSnapshot, StockFinancialSummary, StockQuote
from app.domain.schemas.rag import (
    QueryAnalysisResult,
    RAGQueryRequest,
    RAGResult,
    RAGStageTimings,
    SourceCitation,
    ScrapedDocument,
    PassageChunk,
    SSEMessage,
)
from app.infrastructure.llm.gemini import GeminiLLMClient
from app.infrastructure.macro.fred_client import FREDMacroClient
from app.infrastructure.market.yfinance_client import YFinanceMarketClient
from app.infrastructure.scrapers.web_scraper import TrafilaturaWebScraper
from app.infrastructure.search.factory import SearchEngineFactory
from app.infrastructure.vector_store.lance_store import LanceVectorStore
from app.services.query_analyzer import QueryAnalyzer
from app.services.reranker import BM25Reranker, HybridReranker, FreshnessReranker


_UNSET = object()


class WebRAGService:
    """End-to-end financial Web RAG service adhering to Clean Architecture with LanceDB semantic caching."""

    def __init__(
        self,
        llm_client: Optional[LLMClient] = None,
        search_engine: Optional[SearchEngine] = None,
        scraper: Optional[WebScraper] = None,
        market_client: Optional[MarketDataClient] = None,
        macro_client: Optional[MacroDataClient] = None,
        vector_store: Optional[LanceVectorStore] = _UNSET,  # type: ignore[assignment]
        use_hybrid_reranker: bool = False,
        query_analyzer_llm_client: Optional[LLMClient] = None,
    ):
        settings = get_settings()
        self.llm = llm_client or GeminiLLMClient()
        self.search_engine = search_engine or SearchEngineFactory.get_search_engine()
        self.scraper = scraper or TrafilaturaWebScraper(timeout_seconds=settings.SCRAPER_TIMEOUT_SECONDS)
        self.market = market_client or YFinanceMarketClient()
        self.macro = macro_client if macro_client is not None else FREDMacroClient()
        self.vector_store = LanceVectorStore(llm_client=self.llm) if vector_store is _UNSET else vector_store

        if query_analyzer_llm_client is not None:
            qa_llm: Optional[LLMClient] = query_analyzer_llm_client
        elif llm_client is not None and not isinstance(llm_client, GeminiLLMClient):
            # Preserve injected mock/stub LLM clients in unit tests
            qa_llm = self.llm
        else:
            qa_llm = None

        self.query_analyzer = QueryAnalyzer(llm_client=qa_llm, market_client=self.market)

        if use_hybrid_reranker:
            self.reranker = HybridReranker(llm_client=self.llm)
        else:
            self.reranker = FreshnessReranker()

    _CONTEXT_HEADER_RE = re.compile(r"^\[(?:Entity:|Source:)[^\n]*\]\n?")
    _CITATION_BRACKET_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
    _MARKET_DATA_CITE_RE = re.compile(r"\[\s*market\s+data\s*\]", re.IGNORECASE)
    _ABSTENTION_PHRASES = (
        "lack of data",
        "insufficient information",
        "insufficient data",
        "not enough information",
        "do not have enough data",
        "don't have enough data",
        "no data available",
        "unable to provide a comprehensive",
        "cannot determine from the provided",
    )

    @staticmethod
    def _chunk_text(text: str, chunk_size: Optional[int] = None, overlap: Optional[int] = None) -> List[str]:
        """Splits document text into structure- and table-aware word chunks based on settings."""
        settings = get_settings()
        c_size = chunk_size if chunk_size is not None else settings.RAG_CHUNK_SIZE
        o_lap = overlap if overlap is not None else settings.RAG_CHUNK_OVERLAP
        return chunk_text_structural(
            text,
            chunk_size=c_size,
            overlap=o_lap,
            unit="words",
        )

    @staticmethod
    def _format_contextual_header(
        citation: SourceCitation,
        entity_label: Optional[str] = None,
        published_date: Optional[str] = None,
    ) -> str:
        """Formats a deterministic zero-LLM-cost contextual header for a web passage chunk."""
        domain = citation.domain or BM25Reranker.extract_domain(citation.url)
        pub = " ".join((published_date or citation.publication_date or "Unknown").split()) or "Unknown"
        title = " ".join((citation.title or "Web Source").split())[:120] or "Web Source"
        clean_entity = " ".join(entity_label.split()) if entity_label else ""
        if clean_entity:
            return f"[Entity: {clean_entity} | Source: {domain} | Published: {pub} | Title: {title}]"
        return f"[Source: {domain} | Published: {pub} | Title: {title}]"

    @classmethod
    def _strip_contextual_header(cls, text: str) -> str:
        """Removes a leading contextual header line injected by _format_contextual_header."""
        if not text:
            return ""
        return cls._CONTEXT_HEADER_RE.sub("", text, count=1)

    def _extract_passages(
        self,
        documents: List[ScrapedDocument],
        citations_map: Dict[str, SourceCitation],
        entity_label: Optional[str] = None,
        include_context_header: bool = False,
    ) -> List[PassageChunk]:
        """Converts scraped documents into indexed passage chunks linked to source citations."""
        settings = get_settings()
        passages: List[PassageChunk] = []
        for doc in documents:
            if not doc.success or not doc.content:
                continue

            citation = citations_map.get(doc.url)
            if not citation:
                citation = next((c for u, c in citations_map.items() if u in doc.url or doc.url in u), None)

            if not citation:
                citation = SourceCitation(
                    id=len(citations_map) + 1,
                    title=doc.title or "Web Source",
                    url=doc.url,
                    publication_date=doc.published_date,
                    domain=BM25Reranker.extract_domain(doc.url)
                )
            elif not citation.publication_date and doc.published_date:
                citation.publication_date = doc.published_date

            header = (
                self._format_contextual_header(
                    citation,
                    entity_label=entity_label,
                    published_date=doc.published_date or citation.publication_date,
                )
                if include_context_header
                else None
            )

            chunks = self._chunk_text(doc.content, chunk_size=settings.RAG_CHUNK_SIZE, overlap=settings.RAG_CHUNK_OVERLAP)
            for idx, text_chunk in enumerate(chunks[:8]):  # Cap at top 8 chunks per document
                chunk_text = f"{header}\n{text_chunk}" if header else text_chunk
                passages.append(
                    PassageChunk(
                        text=chunk_text,
                        source=citation,
                        score=0.0,
                        chunk_index=idx
                    )
                )
        logger.info(f"[WebRAGService] Extracted {len(passages)} candidate passage chunks from {len(documents)} scraped document(s).")
        return passages

    @staticmethod
    def _ms_since(start_perf: float) -> float:
        return round((time.perf_counter() - start_perf) * 1000.0, 2)

    @staticmethod
    def _resolve_search_slots(
        query_intent: str,
        search_timelimit: str,
        search_queries: List[str],
    ) -> List[Tuple[str, str, str]]:
        """Routes sub-queries ([0]=recency, [1]=analytical, [2]=factual) to news/web search slots and horizons."""
        queries = search_queries or [""]
        n = len(queries)
        q0 = queries[0 % n]
        q1 = queries[1 % n]
        q2 = queries[2 % n]

        if query_intent == "breaking_news":
            return [
                ("news", q0, "d" if search_timelimit == "d" else "w"),
                ("news", q1, "w"),
                ("web", q2, "w"),
            ]
        if query_intent in ("financial_trend", "fundamentals", "comparison"):
            web_tl = "all" if search_timelimit == "all" else "y"
            return [
                ("news", q0, "m"),
                ("web", q1, web_tl),
                ("web", q2, web_tl),
            ]
        if query_intent == "macro":
            web_tl = "y" if search_timelimit in ("y", "all") else "m"
            return [
                ("news", q0, "m"),
                ("web", q1, web_tl),
                ("web", q2, web_tl),
            ]

        # general_finance and fallback
        web_tl = "all" if search_timelimit == "all" else ("y" if search_timelimit == "y" else "m")
        news_tl = "m" if search_timelimit in ("y", "all") else search_timelimit
        return [
            ("news", q0, news_tl),
            ("web", q1, web_tl),
            ("web", q2, web_tl),
        ]

    @staticmethod
    def _format_large_number(val: Optional[float], currency: str = "INR") -> str:
        """Formats large financial figures into compact readable units."""
        if val is None:
            return "N/A"
        curr = (currency or "INR").upper()
        if curr == "INR":
            if abs(val) >= 1e7:
                return f"INR {val / 1e7:,.2f} Cr"
            if abs(val) >= 1e5:
                return f"INR {val / 1e5:,.2f} L"
            return f"INR {val:,.2f}"
        if abs(val) >= 1e12:
            return f"{curr} {val / 1e12:,.2f}T"
        if abs(val) >= 1e9:
            return f"{curr} {val / 1e9:,.2f}B"
        if abs(val) >= 1e6:
            return f"{curr} {val / 1e6:,.2f}M"
        return f"{curr} {val:,.2f}"

    @classmethod
    def _format_market_data_block(
        cls,
        summary: Optional[StockFinancialSummary],
        quote: Optional[StockQuote],
    ) -> Optional[str]:
        """Formats structured StockFinancialSummary or fallback StockQuote into a [Market Data] context block."""
        if summary is not None:
            curr = summary.currency or "INR"
            lines = [f"[Market Data] Structured Market & Financial Summary for {summary.company_name} ({summary.ticker}):"]

            if summary.current_price is not None:
                chg_str = ""
                if summary.change is not None and summary.change_percent is not None:
                    chg_str = f" ({summary.change:+.2f} / {summary.change_percent:+.2f}%)"
                lines.append(f"- Live Price: {curr} {summary.current_price:.2f}{chg_str}")

            if summary.day_low is not None or summary.day_high is not None or summary.year_low is not None or summary.year_high is not None:
                lines.append(
                    f"- Day Range: {summary.day_low if summary.day_low is not None else 'N/A'} - "
                    f"{summary.day_high if summary.day_high is not None else 'N/A'} | "
                    f"52-Week Range: {summary.year_low if summary.year_low is not None else 'N/A'} - "
                    f"{summary.year_high if summary.year_high is not None else 'N/A'}"
                )

            ret = summary.returns_pct or {}
            drawdown = ret.get("drawdown_from_2y_high")
            if summary.high_2y is not None or drawdown is not None:
                high_part = (
                    f"{curr} {summary.high_2y:.2f}" + (f" (on {summary.high_2y_date})" if summary.high_2y_date else "")
                    if summary.high_2y is not None
                    else "N/A"
                )
                dd_part = f"{drawdown:+.2f}%" if drawdown is not None else "N/A"
                lines.append(f"- 2-Year High: {high_part} | Drawdown from 2Y High: {dd_part}")

            horizon_parts = []
            for label in ("1M", "3M", "6M", "YTD", "1Y", "2Y"):
                val = ret.get(label)
                if val is not None:
                    horizon_parts.append(f"{label}: {val:+.2f}%")
            if horizon_parts:
                lines.append(f"- Multi-Horizon Price Returns: {' | '.join(horizon_parts)}")

            f = summary.fundamentals or {}
            if f:
                fund_items = []
                if f.get("sector") or f.get("industry"):
                    fund_items.append(f"Sector: {f.get('sector') or 'N/A'} ({f.get('industry') or 'N/A'})")
                if f.get("market_cap") is not None:
                    fund_items.append(f"Market Cap: {cls._format_large_number(f.get('market_cap'), curr)}")
                if f.get("pe_ratio") is not None:
                    fund_items.append(f"P/E: {f['pe_ratio']:.2f}")
                if f.get("forward_pe") is not None:
                    fund_items.append(f"Forward P/E: {f['forward_pe']:.2f}")
                if f.get("pb_ratio") is not None:
                    fund_items.append(f"P/B: {f['pb_ratio']:.2f}")
                if f.get("eps") is not None:
                    fund_items.append(f"EPS: {f['eps']:.2f}")
                if f.get("roe") is not None:
                    fund_items.append(f"ROE: {f['roe'] * 100.0:.2f}%")
                if f.get("debt_to_equity") is not None:
                    fund_items.append(f"Debt/Equity: {f['debt_to_equity']:.2f}")
                if f.get("gross_margins") is not None:
                    fund_items.append(f"Gross Margin: {f['gross_margins'] * 100.0:.2f}%")
                if f.get("operating_margins") is not None:
                    fund_items.append(f"Operating Margin: {f['operating_margins'] * 100.0:.2f}%")
                if f.get("profit_margins") is not None:
                    fund_items.append(f"Profit Margin: {f['profit_margins'] * 100.0:.2f}%")
                if f.get("free_cash_flow") is not None:
                    fund_items.append(f"Free Cash Flow: {cls._format_large_number(f.get('free_cash_flow'), curr)}")
                if f.get("target_mean_price") is not None:
                    fund_items.append(f"Analyst Target Mean: {curr} {f['target_mean_price']:.2f}")
                if f.get("recommendation_key"):
                    fund_items.append(f"Consensus: {f['recommendation_key']}")
                if fund_items:
                    lines.append(f"- Key Fundamentals: {' | '.join(fund_items)}")

            if summary.annual_financials:
                lines.append("")
                lines.append(f"#### Annual Income Statement ({curr}, recent fiscal years)")
                lines.append("| Fiscal Period | Revenue | Operating Income | Net Income |")
                lines.append("| --- | --- | --- | --- |")
                for row in summary.annual_financials[:4]:
                    lines.append(
                        f"| {row.period} | {cls._format_large_number(row.revenue, curr)} | "
                        f"{cls._format_large_number(row.operating_income, curr)} | "
                        f"{cls._format_large_number(row.net_income, curr)} |"
                    )

            if summary.quarterly_financials:
                lines.append("")
                lines.append(f"#### Quarterly Income Statement ({curr}, recent quarters)")
                lines.append("| Quarter End | Revenue | Operating Income | Net Income |")
                lines.append("| --- | --- | --- | --- |")
                for row in summary.quarterly_financials[:4]:
                    lines.append(
                        f"| {row.period} | {cls._format_large_number(row.revenue, curr)} | "
                        f"{cls._format_large_number(row.operating_income, curr)} | "
                        f"{cls._format_large_number(row.net_income, curr)} |"
                    )

            if summary.annual_balance_sheet:
                lines.append("")
                lines.append(f"#### Annual Balance Sheet ({curr}, recent fiscal years)")
                lines.append("| Fiscal Period | Total Assets | Cash & Equiv | Total Debt | Net Debt | Equity |")
                lines.append("| --- | --- | --- | --- | --- | --- |")
                for row in summary.annual_balance_sheet[:3]:
                    lines.append(
                        f"| {row.period} | {cls._format_large_number(row.total_assets, curr)} | "
                        f"{cls._format_large_number(row.cash_and_equivalents, curr)} | "
                        f"{cls._format_large_number(row.total_debt, curr)} | "
                        f"{cls._format_large_number(row.net_debt, curr)} | "
                        f"{cls._format_large_number(row.stockholders_equity, curr)} |"
                    )

            if summary.annual_cash_flow:
                lines.append("")
                lines.append(f"#### Annual Cash Flow ({curr}, recent fiscal years)")
                lines.append("| Fiscal Period | Operating CF | CapEx | Free Cash Flow | Dividends |")
                lines.append("| --- | --- | --- | --- | --- |")
                for row in summary.annual_cash_flow[:3]:
                    lines.append(
                        f"| {row.period} | {cls._format_large_number(row.operating_cash_flow, curr)} | "
                        f"{cls._format_large_number(row.capital_expenditure, curr)} | "
                        f"{cls._format_large_number(row.free_cash_flow, curr)} | "
                        f"{cls._format_large_number(row.dividends_paid, curr)} |"
                    )

            if summary.valuation:
                v = summary.valuation
                v_bits = []
                if v.roic is not None:
                    v_bits.append(f"ROIC: {v.roic * 100:.2f}%")
                if v.ev_to_ebitda is not None:
                    v_bits.append(f"EV/EBITDA: {v.ev_to_ebitda:.2f}x")
                if v.fcf_yield is not None:
                    v_bits.append(f"FCF Yield: {v.fcf_yield * 100:.2f}%")
                if v.net_debt_to_ebitda is not None:
                    v_bits.append(f"Net Debt/EBITDA: {v.net_debt_to_ebitda:.2f}x")
                if v.piotroski_score is not None and v.piotroski_max_score > 0:
                    v_bits.append(f"Piotroski F-Score: {v.piotroski_score}/{v.piotroski_max_score}")
                if v.dcf_applicable and v.dcf_intrinsic_value is not None:
                    up = f" ({v.dcf_upside_pct:+.1f}%)" if v.dcf_upside_pct is not None else ""
                    v_bits.append(f"DCF Fair Value: {curr} {v.dcf_intrinsic_value:.2f}{up}")
                if v_bits:
                    lines.append(f"- Quantitative Valuation: {' | '.join(v_bits)}")

            if summary.analyst_consensus:
                ac = summary.analyst_consensus
                ac_bits = []
                if ac.total_analysts > 0:
                    ac_bits.append(f"SB:{ac.strong_buy}/B:{ac.buy}/H:{ac.hold}/S:{ac.sell}/SS:{ac.strong_sell}")
                if ac.target_mean is not None:
                    up = f" ({ac.implied_upside_pct:+.1f}%)" if ac.implied_upside_pct is not None else ""
                    ac_bits.append(f"Mean Target: {curr} {ac.target_mean:.2f}{up}")
                if ac_bits:
                    lines.append(f"- Analyst Consensus: {' | '.join(ac_bits)}")

            if summary.ownership:
                ow = summary.ownership
                ow_bits = []
                if ow.insiders_percent is not None:
                    ow_bits.append(f"Insiders/Promoters: {ow.insiders_percent:.2f}%")
                if ow.institutions_percent is not None:
                    ow_bits.append(f"Institutions: {ow.institutions_percent:.2f}%")
                if ow_bits:
                    lines.append(f"- Ownership: {' | '.join(ow_bits)}")

            if summary.earnings_schedule and summary.earnings_schedule.next_earnings_date:
                es = summary.earnings_schedule
                eps_part = f" | Est. EPS: {curr} {es.eps_estimate_avg:.2f}" if es.eps_estimate_avg is not None else ""
                lines.append(f"- Next Earnings Date: {es.next_earnings_date}{eps_part}")

            return "\n".join(lines)

        if quote is not None:
            return (
                f"[Market Data] Real-Time Market Quote for {quote.company_name} ({quote.ticker}):\n"
                f"- Price: {quote.currency} {quote.current_price:.2f} ({quote.change:+.2f} / {quote.change_percent:+.2f}%)\n"
                f"- Day Range: {quote.day_low} - {quote.day_high} | 52-Week Range: {quote.year_low} - {quote.year_high}\n"
                f"- P/E Ratio: {quote.pe_ratio or 'N/A'} | Market Cap: {quote.market_cap or 'N/A'}\n"
            )

        return None

    def _build_passages_with_fallback(
        self,
        citations_to_scrape: List[SourceCitation],
        scraped_docs: List[ScrapedDocument],
        entity_label: Optional[str] = None,
        include_context_header: bool = False,
    ) -> List[PassageChunk]:
        """
        Builds passage chunks per citation, matching redirected URLs cleanly and falling back
        to Title + Snippet whenever a scrape fails or extracts < 100 chars.
        """
        settings = get_settings()
        passages: List[PassageChunk] = []

        matched_docs: Dict[int, ScrapedDocument] = {}
        used_doc_indices = set()

        def _norm(u: Optional[str]) -> str:
            return (u or "").strip().rstrip("/")

        # Pass 1: exact / normalized URL match (including optional final_url attribute)
        for cit_idx, cit in enumerate(citations_to_scrape):
            cit_norm = _norm(cit.url)
            if not cit_norm:
                continue
            for doc_idx, doc in enumerate(scraped_docs):
                if doc_idx in used_doc_indices:
                    continue
                doc_norm = _norm(doc.url)
                final_norm = _norm(getattr(doc, "final_url", None))
                if doc_norm == cit_norm or (final_norm and final_norm == cit_norm):
                    matched_docs[cit_idx] = doc
                    used_doc_indices.add(doc_idx)
                    break

        # Pass 2: positional pairing for redirected URLs when lengths align
        if len(scraped_docs) == len(citations_to_scrape):
            for idx, doc in enumerate(scraped_docs):
                if idx not in matched_docs and idx not in used_doc_indices:
                    matched_docs[idx] = doc
                    used_doc_indices.add(idx)

        # Pass 3: substring URL match fallback
        for cit_idx, cit in enumerate(citations_to_scrape):
            if cit_idx in matched_docs or not cit.url:
                continue
            for doc_idx, doc in enumerate(scraped_docs):
                if doc_idx in used_doc_indices or not doc.url:
                    continue
                if cit.url in doc.url or doc.url in cit.url:
                    matched_docs[cit_idx] = doc
                    used_doc_indices.add(doc_idx)
                    break

        for cit_idx, cit in enumerate(citations_to_scrape):
            doc = matched_docs.get(cit_idx)
            if doc and not cit.publication_date and doc.published_date:
                cit.publication_date = doc.published_date

            header = (
                self._format_contextual_header(
                    cit,
                    entity_label=entity_label,
                    published_date=(doc.published_date if doc else None) or cit.publication_date,
                )
                if include_context_header
                else None
            )

            body = (doc.content or "").strip() if doc else ""
            if doc and doc.success and len(body) >= 100:
                chunks = self._chunk_text(
                    body,
                    chunk_size=settings.RAG_CHUNK_SIZE,
                    overlap=settings.RAG_CHUNK_OVERLAP,
                )
                for idx, text_chunk in enumerate(chunks[:8]):
                    chunk_text = f"{header}\n{text_chunk}" if header else text_chunk
                    passages.append(
                        PassageChunk(
                            text=chunk_text,
                            source=cit,
                            score=0.0,
                            chunk_index=idx,
                        )
                    )
            else:
                snippet = (cit.snippet or "").strip()
                if snippet:
                    raw_text = f"Title: {cit.title}\n{snippet}"
                    chunk_text = f"{header}\n{raw_text}" if header else raw_text
                    passages.append(
                        PassageChunk(
                            text=chunk_text,
                            source=cit,
                            score=0.0,
                            chunk_index=0,
                        )
                    )
                elif doc and doc.success and body:
                    chunk_text = f"{header}\n{body}" if header else body
                    passages.append(
                        PassageChunk(
                            text=chunk_text,
                            source=cit,
                            score=0.0,
                            chunk_index=0,
                        )
                    )

        logger.info(
            f"[WebRAGService] Built {len(passages)} candidate passage chunk(s) across "
            f"{len(citations_to_scrape)} citation(s) (with per-citation snippet fallback)."
        )
        return passages

    @staticmethod
    def _format_chat_history(chat_history: Optional[List[Dict[str, str]]]) -> str:
        """Condenses the last 4 messages (2 turns), capped at 400 chars per message."""
        if not chat_history:
            return ""
        lines: List[str] = []
        for msg in chat_history[-4:]:
            if not isinstance(msg, dict):
                continue
            role = (msg.get("role") or "user").strip().capitalize()
            content = (msg.get("content") or "").strip()
            if not content:
                continue
            if len(content) > 400:
                content = content[:400].rstrip() + "..."
            lines.append(f"- {role}: {content}")
        if not lines:
            return ""
        return "Recent Conversation Context:\n" + "\n".join(lines)

    @staticmethod
    def _build_market_data_item(
        summary: Optional[StockFinancialSummary],
        quote: Optional[StockQuote],
    ) -> Optional[Dict[str, Any]]:
        """Builds a structured SSE market_data quote dict from StockFinancialSummary or StockQuote."""
        if summary is not None:
            fundamentals = summary.fundamentals or {}
            return {
                "ticker": summary.ticker,
                "company_name": summary.company_name,
                "currency": summary.currency,
                "current_price": summary.current_price,
                "change": summary.change,
                "change_percent": summary.change_percent,
                "day_low": summary.day_low,
                "day_high": summary.day_high,
                "year_low": summary.year_low,
                "year_high": summary.year_high,
                "market_cap": fundamentals.get("market_cap"),
                "pe_ratio": fundamentals.get("pe_ratio"),
                "returns_pct": dict(summary.returns_pct or {}),
            }
        if quote is not None:
            return {
                "ticker": quote.ticker,
                "company_name": quote.company_name,
                "currency": quote.currency,
                "current_price": quote.current_price,
                "change": quote.change,
                "change_percent": quote.change_percent,
                "day_low": quote.day_low,
                "day_high": quote.day_high,
                "year_low": quote.year_low,
                "year_high": quote.year_high,
                "market_cap": quote.market_cap,
                "pe_ratio": quote.pe_ratio,
                "returns_pct": {},
            }
        return None

    @staticmethod
    def _build_entity_terms_for_ticker(ticker: str) -> List[str]:
        """Collects lowercase entity match terms for a resolved ticker via YFinance maps."""
        terms = set()
        clean_t = (ticker or "").strip()
        if not clean_t:
            return []
        upper_t = clean_t.upper()
        base = upper_t.split(".")[0].lower()
        if base:
            terms.add(base)

        t_name = YFinanceMarketClient.TICKER_NAMES.get(upper_t) or YFinanceMarketClient.TICKER_NAMES.get(clean_t)
        if t_name:
            terms.add(t_name.lower())

        for alias_name, mapped_ticker in YFinanceMarketClient.COMMON_TICKERS.items():
            if mapped_ticker.upper() == upper_t:
                terms.add(alias_name.lower())

        for demerger_name, mapped_list in YFinanceMarketClient.DEMERGER_TICKERS.items():
            if any(m.upper() == upper_t for m in mapped_list):
                terms.add(demerger_name.lower())

        for legacy_sym, canon_sym in YFinanceMarketClient.TICKER_ALIASES.items():
            if canon_sym.upper() == upper_t:
                terms.add(legacy_sym.split(".")[0].lower())

        return sorted((t for t in terms if t), key=len, reverse=True)

    @staticmethod
    def _corpus_contains_term(corpus_lower: str, term: str) -> bool:
        if not term:
            return False
        if re.match(r"^\w.*\w$", term) or (len(term) == 1 and term.isalnum()):
            return bool(re.search(rf"\b{re.escape(term)}\b", corpus_lower))
        return term in corpus_lower

    @classmethod
    def _evaluate_retrieval_quality(
        cls,
        query: str,
        analysis: QueryAnalysisResult,
        passages: List[PassageChunk],
        tickers: List[str],
    ) -> Tuple[bool, str]:
        """Deterministic CRAG gate checking passage count, source diversity, top score, and entity coverage."""
        if not passages:
            return False, "no_passages"

        settings = get_settings()
        unique_sources = len({
            ((p.source.url or "").strip().rstrip("/") or (p.source.title or "").strip().lower())
            for p in passages
            if p.source
        })
        if unique_sources < settings.CRAG_MIN_UNIQUE_SOURCES:
            return False, f"low_unique_sources:{unique_sources}<{settings.CRAG_MIN_UNIQUE_SOURCES}"

        top_score = float(passages[0].score or 0.0)
        if top_score < settings.CRAG_SCORE_FLOOR:
            return False, f"low_top_score:{top_score:.3f}<{settings.CRAG_SCORE_FLOOR}"

        corpus_lower = " ".join(
            f"{cls._strip_contextual_header(p.text)} {p.source.title if p.source else ''}"
            for p in passages
        ).lower()

        target_tickers = [t for t in tickers[:3] if t]
        query_intent = getattr(analysis, "query_intent", None) or "general_finance"
        if target_tickers:
            if len(target_tickers) > 1 or query_intent == "comparison":
                for t in target_tickers:
                    terms = cls._build_entity_terms_for_ticker(t)
                    if terms and not any(cls._corpus_contains_term(corpus_lower, term) for term in terms):
                        return False, f"missing_entity:{t}"
            else:
                terms = cls._build_entity_terms_for_ticker(target_tickers[0])
                if analysis.company_name:
                    terms.append(analysis.company_name.strip().lower())
                if terms and not any(cls._corpus_contains_term(corpus_lower, term) for term in terms):
                    return False, f"missing_entity:{target_tickers[0]}"
        elif analysis.company_name:
            comp_term = analysis.company_name.strip().lower()
            if comp_term and not cls._corpus_contains_term(corpus_lower, comp_term):
                return False, f"missing_company:{analysis.company_name}"

        return True, "ok"

    @staticmethod
    def _finalize_citations_and_passages(
        selected_passages: List[PassageChunk],
    ) -> Tuple[List[SourceCitation], List[PassageChunk]]:
        """Deduplicates sources by normalized URL (or title fallback) and re-indexes citations 1..K."""
        final_sources: List[SourceCitation] = []
        final_passages: List[PassageChunk] = []
        source_by_key: Dict[str, SourceCitation] = {}

        for p in selected_passages:
            src = p.source
            if src is None:
                final_passages.append(p)
                continue
            norm_url = (src.url or "").strip().rstrip("/")
            key = norm_url if norm_url else f"title:{(src.title or '').strip().lower()}"
            reindexed_src = source_by_key.get(key)
            if reindexed_src is None:
                new_id = len(final_sources) + 1
                reindexed_src = src.model_copy(update={"id": new_id})
                source_by_key[key] = reindexed_src
                final_sources.append(reindexed_src)
            final_passages.append(p.model_copy(update={"source": reindexed_src}))

        return final_sources, final_passages

    @classmethod
    def _validate_generation(
        cls,
        answer: str,
        final_sources: List[SourceCitation],
        has_market_data: bool,
    ) -> Tuple[List[int], bool, bool]:
        """
        Zero-latency post-generation validator checking:
        1. Out-of-range [N] citation indices vs emitted final_sources IDs.
        2. Whether [Market Data] was cited when market_blocks were injected.
        3. Deterministic lack-of-data / insufficient-information abstention phrases.
        """
        valid_ids = {s.id for s in final_sources}
        cited_nums = set()
        for match in cls._CITATION_BRACKET_RE.finditer(answer or ""):
            for part in match.group(1).split(","):
                part_s = part.strip()
                if part_s.isdigit():
                    cited_nums.add(int(part_s))
        out_of_range = sorted(n for n in cited_nums if n not in valid_ids)

        market_data_grounded = bool(
            has_market_data and cls._MARKET_DATA_CITE_RE.search(answer or "")
        )

        ans_lower = (answer or "").lower()
        abstention_detected = any(phrase in ans_lower for phrase in cls._ABSTENTION_PHRASES)

        return out_of_range, market_data_grounded, abstention_detected

    async def stream(
        self,
        request: RAGQueryRequest,
        chat_history: Optional[List[Dict[str, str]]] = None,
        debug: bool = False,
        retrieval_only: bool = False
    ) -> AsyncIterator[SSEMessage]:
        """
        Executes the Web RAG pipeline and yields standardized SSE messages.
        """
        settings = get_settings()
        start_time = time.time()
        pipeline_perf = time.perf_counter()
        timings = RAGStageTimings(retrieval_only=retrieval_only)
        selected_passages: List[PassageChunk] = []
        logger.info(f"[WebRAGService] Incoming RAG query: '{request.query}' (country={request.country}, session_id={request.session_id})")

        # Step 1: Query Analysis & Financial Guardrail
        yield SSEMessage(event="status", data={"step": "analyzing_query", "message": "Analyzing financial query..."})
        
        t_qa = time.perf_counter()
        analysis = await self.query_analyzer.analyze(
            query=request.query,
            country=request.country,
            chat_history=chat_history
        )
        timings.query_analysis_ms = self._ms_since(t_qa)

        if not analysis.is_financial:
            logger.info(f"[WebRAGService] Guardrail triggered: '{request.query}' rejected as non-financial.")
            timings.retrieval_total_ms = self._ms_since(pipeline_perf)
            timings.total_ms = timings.retrieval_total_ms
            yield SSEMessage(
                event="token",
                data={"token": f"I specialize in financial markets, equities, and economic intelligence. {analysis.financial_reason}\n\nPlease ask a question related to stocks, financial statements, or market trends."}
            )
            complete_payload: Dict[str, object] = {
                "tokens_used": 0,
                "duration_seconds": round(time.time() - start_time, 2)
            }
            if debug or retrieval_only:
                complete_payload["stage_timings"] = timings.model_dump()
            yield SSEMessage(event="complete", data=complete_payload)
            return

        # Step 2: Resolve Multi-Ticker List & Dispatch Concurrent Market Data + Filings Vault Tasks
        effective_query = (getattr(analysis, "reformulated_query", None) or "").strip() or request.query
        query_intent = getattr(analysis, "query_intent", None) or "general_finance"
        search_timelimit = getattr(analysis, "search_timelimit", None) or "m"

        raw_tickers = getattr(analysis, "detected_tickers", None) or (
            [analysis.detected_ticker] if getattr(analysis, "detected_ticker", None) else []
        )
        tickers: List[str] = []
        seen_t = set()
        for t in raw_tickers:
            clean_t = (t or "").strip()
            if clean_t and clean_t not in seen_t:
                seen_t.add(clean_t)
                tickers.append(clean_t)
            if len(tickers) >= 3:
                break
        primary_ticker: Optional[str] = tickers[0] if tickers else None
        company_clean = (analysis.company_name or "").strip()
        if company_clean and tickers:
            entity_label: Optional[str] = f"{company_clean} ({', '.join(tickers)})"
        elif tickers:
            entity_label = ", ".join(tickers)
        elif company_clean:
            entity_label = company_clean
        else:
            entity_label = None

        use_financial_summary = bool(
            tickers
            and (
                query_intent in ("financial_trend", "fundamentals", "comparison")
                or analysis.requires_market_data
            )
        )

        async def _timed_market_data(ticker: str, fetch_summary: bool):
            t0 = time.perf_counter()
            summary: Optional[StockFinancialSummary] = None
            quote: Optional[StockQuote] = None
            if fetch_summary:
                try:
                    summary = await self.market.get_financial_summary(ticker)
                except Exception as e:
                    logger.warning(f"[WebRAGService] Financial summary fetch error for {ticker}: {e}")
                if summary is None:
                    quote = await self.market.get_quote(ticker)
            else:
                quote = await self.market.get_quote(ticker)
            return summary, quote, self._ms_since(t0)

        async def _fetch_all_market_data():
            return await asyncio.gather(
                *[_timed_market_data(t, use_financial_summary) for t in tickers],
                return_exceptions=True,
            )

        market_task = None
        if tickers:
            logger.info(
                f"[WebRAGService] Ticker(s) {tickers} detected "
                f"(intent={query_intent}, use_financial_summary={use_financial_summary}). Dispatching concurrent market data fetch."
            )
            market_task = asyncio.create_task(_fetch_all_market_data())

        async def _fetch_vault_passages() -> List[Dict[str, Any]]:
            if not tickers or not self.vector_store or not hasattr(self.vector_store, "query_filings"):
                return []
            try:
                results_nested = await asyncio.gather(
                    *[
                        self.vector_store.query_filings(
                            query=effective_query,
                            ticker=t,
                            top_k=3,
                        )
                        for t in tickers
                    ],
                    return_exceptions=True,
                )
                merged: List[Dict[str, Any]] = []
                seen_vault = set()
                for res in results_nested:
                    if isinstance(res, list):
                        for item in res:
                            if not isinstance(item, dict) or not item.get("text"):
                                continue
                            dedup_key = (
                                item.get("doc_id", ""),
                                item.get("page_number"),
                                (item.get("text") or "")[:60],
                            )
                            if dedup_key not in seen_vault:
                                seen_vault.add(dedup_key)
                                merged.append(item)
                merged.sort(key=lambda x: float(x.get("score") or 0.0), reverse=True)
                return merged[:4]
            except Exception as e:
                logger.warning(f"[WebRAGService] Parallel filings vault query error (non-fatal): {e}")
                return []

        vault_task = None
        if tickers and self.vector_store and hasattr(self.vector_store, "query_filings"):
            vault_task = asyncio.create_task(_fetch_vault_passages())

        macro_keywords = (
            "inflation", "cpi", "gdp", "interest rate", "repo rate", "fed", "rbi",
            "treasury", "bond yield", "yield curve", "usd/inr", "rupee", "macro", "rate cut", "rate hike",
        )
        should_fetch_macro = (
            self.macro is not None
            and (
                query_intent == "macro"
                or any(kw in effective_query.lower() for kw in macro_keywords)
            )
        )

        async def _fetch_macro_snapshot() -> Optional[MacroSnapshot]:
            if self.macro is None:
                return None
            try:
                return await self.macro.get_macro_snapshot(request.country)
            except Exception as exc:
                logger.warning(f"[WebRAGService] Non-fatal FRED macro fetch error: {exc}")
                return None

        macro_task = asyncio.create_task(_fetch_macro_snapshot()) if should_fetch_macro else None

        # Step 2.5: Check LanceDB Semantic News Cache
        cached_passages: List[PassageChunk] = []
        is_cache_hit = False

        if settings.SEMANTIC_CACHE_ENABLED and self.vector_store:
            t_cache = time.perf_counter()
            try:
                min_time = time.time() - (settings.SEMANTIC_CACHE_TTL_HOURS * 3600)
                max_dist = max(0.0, 1.0 - settings.SEMANTIC_CACHE_SIMILARITY_THRESHOLD)
                cache_sig = inspect.signature(self.vector_store.query_news_cache)
                cache_kwargs: Dict[str, Any] = {
                    "query": effective_query,
                    "min_timestamp": min_time,
                    "ticker": primary_ticker,
                    "top_k": 5,
                    "max_distance": max_dist,
                }
                if "query_intent" in cache_sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in cache_sig.parameters.values()
                ):
                    cache_kwargs["query_intent"] = query_intent
                cache_results = await self.vector_store.query_news_cache(**cache_kwargs)
                if cache_results and len(cache_results) >= 2:
                    logger.info(f"[WebRAGService] Semantic Cache HIT! Found {len(cache_results)} matching passage(s).")
                    yield SSEMessage(
                        event="status",
                        data={"step": "cache_hit", "message": f"Retrieved {len(cache_results)} verified passage(s) from semantic news cache..."}
                    )
                    for idx, cr in enumerate(cache_results, start=1):
                        url = cr.get("url") or f"https://cached.news/{idx}"
                        cit = SourceCitation(
                            id=idx,
                            title=cr.get("title") or "Cached Financial News",
                            url=url,
                            domain=cr.get("domain") or BM25Reranker.extract_domain(url),
                            snippet=cr.get("text", "")[:200]
                        )
                        cached_passages.append(
                            PassageChunk(
                                text=cr.get("text", ""),
                                source=cit,
                                score=cr.get("score", 0.9),
                                chunk_index=idx
                            )
                        )

                    selected_passages = cached_passages
                    is_cache_hit = True
                    timings.cache_hit = True
                    timings.passages_selected = len(selected_passages)
            except Exception as e:
                logger.warning(f"[WebRAGService] News cache check error: {e}")
            finally:
                timings.cache_lookup_ms = self._ms_since(t_cache)

        if not is_cache_hit:
            # Step 3: Multi-Query Search with Intent-Routed Horizon Expansion
            yield SSEMessage(event="status", data={"step": "searching", "message": "Searching financial news and web..."})
            search_queries = analysis.sub_queries or [effective_query]
            total_candidates = settings.MAX_SEARCH_CANDIDATES
            per_query_limit = max(3, total_candidates // len(search_queries) + 1)
            slot_specs = self._resolve_search_slots(query_intent, search_timelimit, search_queries)
            slot_horizons = ",".join(f"{kind}:{tl}" for kind, _, tl in slot_specs)
            logger.info(
                f"[WebRAGService] Dispatching intent-routed search across {len(slot_specs)} slots "
                f"(intent={query_intent}, horizons={slot_horizons}, per_query_limit={per_query_limit})..."
            )

            t_search = time.perf_counter()
            search_cache = get_ttl_cache("search_results", max_entries=256, redis_url=settings.REDIS_URL)
            search_cache_key = hashlib.sha256(
                f"{request.country}|{query_intent}|{slot_horizons}|{per_query_limit}|{'||'.join(search_queries)}".encode()
            ).hexdigest()[:24]
            cached_citations = (
                await search_cache.get(search_cache_key)
                if settings.SEARCH_CACHE_TTL_SECONDS > 0
                else None
            )

            all_citations: List[SourceCitation] = []
            if cached_citations is not None:
                all_citations = [SourceCitation(**c) for c in cached_citations]
                timings.search_cache_hit = True
            else:
                search_tasks = [
                    (
                        self.search_engine.search_news(q_slot, max_results=per_query_limit, country=request.country, timelimit=slot_tl)
                        if kind == "news"
                        else self.search_engine.search(q_slot, max_results=per_query_limit, country=request.country, timelimit=slot_tl)
                    )
                    for kind, q_slot, slot_tl in slot_specs
                ]
                search_results_nested = await asyncio.gather(*search_tasks, return_exceptions=True)

                seen_gather_urls = set()
                for res in search_results_nested:
                    if isinstance(res, list):
                        for item in res:
                            if item.url not in seen_gather_urls:
                                seen_gather_urls.add(item.url)
                                all_citations.append(item)

                if all_citations and settings.SEARCH_CACHE_TTL_SECONDS > 0:
                    await search_cache.set(
                        search_cache_key,
                        [c.model_dump() for c in all_citations],
                        settings.SEARCH_CACHE_TTL_SECONDS,
                    )
            # Initialize seen_urls unconditionally (including on search_results TTL cache hits)
            seen_urls = {c.url for c in all_citations if c.url}
            timings.search_ms = self._ms_since(t_search)
            timings.candidates_found = len(all_citations)

            logger.info(f"[WebRAGService] Found {len(all_citations)} unique search candidates.")

            # Step 3.5: Pre-filter candidates by relevance, freshness & domain priors before scraping
            t_prefilter = time.perf_counter()
            max_to_scrape = settings.MAX_SCRAPED_SOURCES
            if hasattr(self.reranker, "pre_filter_citations"):
                citations_to_scrape = self.reranker.pre_filter_citations(
                    query=effective_query,
                    citations=all_citations,
                    top_k=max_to_scrape,
                    query_intent=query_intent,
                )
            else:
                citations_to_scrape = all_citations[:max_to_scrape]
            timings.pre_filter_ms = self._ms_since(t_prefilter)

            # Re-index citations temporarily before scraping
            for idx, cit in enumerate(citations_to_scrape, start=1):
                cit.id = idx

            timings.urls_scraped = len(citations_to_scrape)
            logger.info(
                f"[WebRAGService] Pre-filtered {len(all_citations)} candidates down to "
                f"{len(citations_to_scrape)} scrape targets (MAX_SCRAPED_SOURCES={max_to_scrape})."
            )

            # Step 4: Concurrently Scrape Top URLs
            yield SSEMessage(event="status", data={"step": "reading_sources", "message": "Scraping and analyzing source articles..."})
            urls_to_scrape = [c.url for c in citations_to_scrape]
            logger.info(f"[WebRAGService] Scraping {len(urls_to_scrape)} URLs...")
            t_scrape = time.perf_counter()
            scraped_docs = await self.scraper.scrape_many(urls_to_scrape)
            timings.scrape_ms = self._ms_since(t_scrape)
            timings.scrape_success_count = sum(1 for d in scraped_docs if d.success and d.content)

            # Step 5: Passage Extraction with Per-Citation Snippet Fallback & Intent-Aware Freshness Reranking
            t_chunk = time.perf_counter()
            passages = self._build_passages_with_fallback(
                citations_to_scrape,
                scraped_docs,
                entity_label=entity_label,
                include_context_header=True,
            )
            timings.chunk_extract_ms = self._ms_since(t_chunk)
            timings.passages_extracted = len(passages)

            # Rerank and diversify passages
            logger.info(f"[WebRAGService] Reranking {len(passages)} passages with freshness decay (intent={query_intent})...")
            t_rerank = time.perf_counter()
            if isinstance(self.reranker, HybridReranker):
                selected_passages = await self.reranker.rerank(
                    query=effective_query,
                    passages=passages,
                    top_k=5,
                    max_per_domain=2,
                    query_intent=query_intent,
                )
            else:
                selected_passages = self.reranker.rerank(
                    query=effective_query,
                    passages=passages,
                    top_k=5,
                    max_per_domain=2,
                    query_intent=query_intent,
                )
            timings.rerank_ms = self._ms_since(t_rerank)
            timings.passages_selected = len(selected_passages)

            # Step 5.5: Lightweight CRAG Quality Gate (max 1 corrective search retry, skipped in retrieval_only)
            if not retrieval_only:
                crag_ok, crag_reason = self._evaluate_retrieval_quality(
                    query=effective_query,
                    analysis=analysis,
                    passages=selected_passages,
                    tickers=tickers,
                )
                if not crag_ok:
                    t_crag = time.perf_counter()
                    timings.crag_triggered = True
                    try:
                        broaden_map = {"d": "w", "w": "m", "m": "y", "y": "all", "all": "all"}
                        broadened_tl = broaden_map.get(search_timelimit, "y")
                        if len(tickers) > 1 or query_intent == "comparison" or not analysis.company_name:
                            corrective_q = f"{effective_query} financial performance revenue profit comparison"
                        else:
                            corrective_q = f"{analysis.company_name} financial performance revenue profit share price trend"

                        logger.info(
                            f"[WebRAGService] CRAG quality gate triggered (reason={crag_reason}). "
                            f"Running corrective search (timelimit={broadened_tl}, query='{corrective_q[:80]}')."
                        )
                        extra_citations = await self.search_engine.search(
                            corrective_q,
                            max_results=max(3, settings.MAX_SEARCH_CANDIDATES // 2),
                            country=request.country,
                            timelimit=broadened_tl,
                        )
                        seen_norm = {u.strip().rstrip("/") for u in seen_urls if u}
                        new_citations: List[SourceCitation] = []
                        for cit in extra_citations or []:
                            norm_u = (cit.url or "").strip().rstrip("/")
                            if cit.url and cit.url not in seen_urls and norm_u not in seen_norm:
                                seen_urls.add(cit.url)
                                seen_norm.add(norm_u)
                                new_citations.append(cit)

                        if new_citations:
                            if hasattr(self.reranker, "pre_filter_citations"):
                                new_to_scrape = self.reranker.pre_filter_citations(
                                    query=effective_query,
                                    citations=new_citations,
                                    top_k=min(len(new_citations), settings.MAX_SCRAPED_SOURCES),
                                    query_intent=query_intent,
                                )
                            else:
                                new_to_scrape = new_citations[: settings.MAX_SCRAPED_SOURCES]

                            new_docs = await self.scraper.scrape_many([c.url for c in new_to_scrape])
                            new_passages = self._build_passages_with_fallback(
                                new_to_scrape,
                                new_docs,
                                entity_label=entity_label,
                                include_context_header=True,
                            )
                            merged_passages = list(passages) + new_passages

                            if isinstance(self.reranker, HybridReranker):
                                selected_passages = await self.reranker.rerank(
                                    query=effective_query,
                                    passages=merged_passages,
                                    top_k=5,
                                    max_per_domain=2,
                                    query_intent=query_intent,
                                )
                            else:
                                selected_passages = self.reranker.rerank(
                                    query=effective_query,
                                    passages=merged_passages,
                                    top_k=5,
                                    max_per_domain=2,
                                    query_intent=query_intent,
                                )
                            timings.passages_selected = len(selected_passages)
                    except Exception as e:
                        logger.warning(f"[WebRAGService] Corrective CRAG search error (non-fatal): {e}")
                    finally:
                        timings.crag_ms = self._ms_since(t_crag)

            # Background Caching into LanceDB (gated by minimum unique domains)
            if settings.SEMANTIC_CACHE_ENABLED and self.vector_store and selected_passages:
                unique_domains = {
                    BM25Reranker.extract_domain(p.source.url)
                    for p in selected_passages
                    if p.source and p.source.url
                }
                if len(unique_domains) >= settings.SEMANTIC_CACHE_MIN_DOMAINS:
                    try:
                        passages_to_cache = [
                            {
                                "text": p.text,
                                "url": p.source.url,
                                "title": p.source.title,
                                "domain": p.source.domain or BM25Reranker.extract_domain(p.source.url),
                                "snippet": p.source.snippet or "",
                            }
                            for p in selected_passages
                        ]
                        add_sig = inspect.signature(self.vector_store.add_news_passages)
                        add_kwargs: Dict[str, Any] = {
                            "passages": passages_to_cache,
                            "ticker": primary_ticker,
                        }
                        if "query_intent" in add_sig.parameters or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in add_sig.parameters.values()
                        ):
                            add_kwargs["query_intent"] = query_intent
                        asyncio.create_task(self.vector_store.add_news_passages(**add_kwargs))
                    except Exception as e:
                        logger.warning(f"[WebRAGService] Background caching dispatch failed: {e}")
                else:
                    logger.info(
                        f"[WebRAGService] Skipping semantic cache write: {len(unique_domains)} unique domain(s) "
                        f"< SEMANTIC_CACHE_MIN_DOMAINS={settings.SEMANTIC_CACHE_MIN_DOMAINS}."
                    )

        # Await concurrent market data and filings vault tasks
        market_blocks: List[str] = []
        market_data_items: List[Dict[str, Any]] = []
        if market_task:
            try:
                market_results = await market_task
                quote_durations: List[float] = []
                for ticker_sym, item in zip(tickers, market_results):
                    if isinstance(item, Exception):
                        logger.warning(f"[WebRAGService] Market data task failed for {ticker_sym}: {item}")
                        continue
                    summary, quote, item_ms = item
                    quote_durations.append(item_ms)
                    block = self._format_market_data_block(summary, quote)
                    if block:
                        market_blocks.append(block)
                    quote_item = self._build_market_data_item(summary, quote)
                    if quote_item:
                        market_data_items.append(quote_item)
                    if summary:
                        logger.info(
                            f"[WebRAGService] Financial summary retrieved for {summary.ticker}: "
                            f"price={summary.current_price}, annual_rows={len(summary.annual_financials)}, "
                            f"quarterly_rows={len(summary.quarterly_financials)}"
                        )
                    elif quote:
                        logger.info(
                            f"[WebRAGService] Live quote retrieved for {quote.ticker}: "
                            f"{quote.currency} {quote.current_price:.2f}"
                        )
                if quote_durations:
                    timings.quote_ms = max(quote_durations)
            except Exception as e:
                logger.warning(f"[WebRAGService] Failed to retrieve market data for {tickers}: {e}")

        vault_passages: List[Dict[str, Any]] = []
        if vault_task:
            try:
                vault_passages = await vault_task
                timings.vault_passages_count = len(vault_passages)
            except Exception as e:
                logger.warning(f"[WebRAGService] Filings vault task await failed: {e}")

        macro_block: Optional[str] = None
        if macro_task:
            try:
                macro_snap = await macro_task
                macro_block = FREDMacroClient.format_macro_context(macro_snap)
            except Exception as e:
                logger.warning(f"[WebRAGService] Macro snapshot task await failed: {e}")

        # Step 6: Contiguous 1..K Citation Finalization & Post-Rerank SSE Emissions
        final_sources, selected_passages = self._finalize_citations_and_passages(selected_passages)
        timings.passages_selected = len(selected_passages)
        timings.retrieval_total_ms = self._ms_since(pipeline_perf)

        yield SSEMessage(
            event="sources",
            data={"sources": [c.model_dump() for c in final_sources]},
        )

        if market_data_items:
            yield SSEMessage(
                event="market_data",
                data={"quotes": market_data_items},
            )

        if retrieval_only:
            elapsed = round(time.time() - start_time, 2)
            timings.total_ms = timings.retrieval_total_ms
            if debug:
                logger.info(f"[WebRAGService][Debug] Retrieval-only timings: {timings.model_dump()}")
            complete_payload: Dict[str, object] = {
                "tokens_used": 0,
                "duration_seconds": elapsed,
                "stage_timings": timings.model_dump(),
                "selected_passages": [p.model_dump() for p in selected_passages],
            }
            yield SSEMessage(event="complete", data=complete_payload)
            return

        # Step 7: Construct Grounded Financial Prompt
        context_parts: List[str] = list(market_blocks)
        if macro_block:
            context_parts.append(macro_block)

        for vp in vault_passages:
            v_title = vp.get("title") or "Corporate Filing"
            v_ticker = vp.get("ticker") or primary_ticker or ""
            v_fy = vp.get("fiscal_year") or "N/A"
            v_page = vp.get("page_number") or 1
            v_text = (vp.get("text") or "").strip()
            context_parts.append(
                f"[Filing Vault: {v_title} | Ticker: {v_ticker} | FY: {v_fy} | Page: {v_page}]\n{v_text}"
            )

        for p in selected_passages:
            pub_date = p.source.publication_date if p.source and p.source.publication_date else "Unknown Date"
            context_parts.append(
                f"[Source {p.source.id}]: {p.source.title} ({p.source.url})\n"
                f"Published: {pub_date}\n"
                f"{p.text}"
            )

        full_context = "\n\n---\n\n".join(context_parts)
        logger.debug(f"[WebRAGService] Final constructed prompt context length: {len(full_context):,} characters.")

        system_instruction = (
            "You are MarketMind AI, a senior institutional financial analyst and market intelligence assistant. "
            "Your role is to synthesize financial news, equity movements, structured market financials, corporate filings, and macroeconomic reports "
            "into clear, rigorous, objective insights.\n\n"
            "STRICT CITATION & GROUNDING RULES:\n"
            "1. Every factual claim, number, date, or assertion MUST be supported by a citation tag: cite [Market Data] "
            "directly for structured prices, multi-horizon returns, fundamentals, statements, valuation, and analyst/ownership figures, "
            "cite [Macro Data] for official FRED macroeconomic indicators (policy rates, 10Y bond yields, CPI, GDP, FX/curve), "
            "cite [Filing Vault] when referencing uploaded corporate filings or annual/quarterly report excerpts, and cite "
            "web source indices such as [1], [2], or [1, 3] alongside [Market Data], [Macro Data], and [Filing Vault] when combining quantitative data "
            "with news/qualitative drivers.\n"
            "2. Lead directly with concrete quantitative trends, multi-year financial trajectory, and key drivers present in "
            "[Market Data], [Filing Vault], and retrieved sources—do NOT open with defensive disclaimers about missing data.\n"
            "3. When conflicting facts, financial metrics, or guidance arise across sources, prioritize the more recently published information.\n"
            "4. Never hallucinate numbers, prices, or percentages not provided in the context.\n"
            "5. If real-time market data is provided, highlight the current price, day change, and relevant return horizons prominently.\n"
            "6. Organize your response with clear Markdown headings, bullet points for key takeaways, and a concise summary conclusion.\n"
            "7. Maintain an objective, institutional tone."
        )

        history_block = self._format_chat_history(chat_history)
        history_section = f"{history_block}\n\n" if history_block else ""

        user_prompt = f"""{history_section}Question: {effective_query}

Context Information:
{full_context or "No detailed article text could be extracted. Use source snippets if available."}

Provide a comprehensive, well-structured financial analysis addressing the question, citing [Market Data] for structured market/financial metrics, [Filing Vault] for corporate filings, and [X] for web sources.
"""

        # Step 8: Stream Synthesis Tokens
        yield SSEMessage(event="status", data={"step": "generating", "message": "Synthesizing market response..."})
        logger.info(
            f"[WebRAGService] Initiating Gemini stream "
            f"(model={settings.GEMINI_MODEL}, thinking_level={settings.GEMINI_THINKING_LEVEL})..."
        )

        token_count = 0
        answer_chunks: List[str] = []
        t_llm = time.perf_counter()
        try:
            async for token in self.llm.generate_stream(
                prompt=user_prompt,
                system_prompt=system_instruction,
                temperature=settings.LLM_TEMPERATURE
            ):
                if token_count == 0:
                    timings.llm_ttft_ms = self._ms_since(t_llm)
                token_count += 1
                answer_chunks.append(token)
                yield SSEMessage(event="token", data={"token": token})
            timings.llm_total_ms = self._ms_since(t_llm)
        except Exception as e:
            timings.llm_total_ms = self._ms_since(t_llm)
            timings.total_ms = self._ms_since(pipeline_perf)
            timings.llm_error = str(e)
            logger.error(f"[WebRAGService] Error streaming from Gemini: {e}")
            err_payload: Dict[str, object] = {"message": f"Generation error: {str(e)}"}
            if debug:
                err_payload["stage_timings"] = timings.model_dump()
                err_payload["selected_passages"] = [p.model_dump() for p in selected_passages]
            yield SSEMessage(event="error", data=err_payload)
            return

        if token_count > 0 and not retrieval_only:
            full_answer = "".join(answer_chunks)
            out_of_range, mkt_grounded, abstained = self._validate_generation(
                answer=full_answer,
                final_sources=final_sources,
                has_market_data=bool(market_blocks),
            )
            timings.out_of_range_citations = out_of_range
            timings.market_data_grounded = mkt_grounded
            timings.abstention_detected = abstained
            if out_of_range or abstained:
                logger.warning(
                    f"[WebRAGService] Post-generation validation alert "
                    f"(out_of_range_citations={out_of_range}, abstention_detected={abstained}, "
                    f"market_data_grounded={mkt_grounded})."
                )

        elapsed = round(time.time() - start_time, 2)
        timings.total_ms = self._ms_since(pipeline_perf)
        if debug:
            logger.info(f"[WebRAGService][Debug] Stage timings: {timings.model_dump()}")
        logger.info(f"[WebRAGService] Generation finished: {token_count} tokens streamed in {elapsed}s.")
        complete_payload = {"tokens_used": token_count, "duration_seconds": elapsed}
        if debug:
            complete_payload["stage_timings"] = timings.model_dump()
            complete_payload["selected_passages"] = [p.model_dump() for p in selected_passages]
            if market_blocks:
                complete_payload["market_context"] = "\n\n".join(market_blocks)
        yield SSEMessage(
            event="complete",
            data=complete_payload
        )

    async def execute(
        self,
        request: RAGQueryRequest,
        chat_history: Optional[List[Dict[str, str]]] = None,
        debug: bool = False,
        retrieval_only: bool = False
    ) -> RAGResult:
        """Non-streaming execution returning a consolidated RAGResult."""
        full_text = []
        sources = []
        tokens = 0
        duration = 0.0
        stage_timings: Optional[RAGStageTimings] = None
        selected_passages: Optional[List[PassageChunk]] = None
        market_context: Optional[str] = None

        async for sse in self.stream(
            request,
            chat_history,
            debug=debug,
            retrieval_only=retrieval_only,
        ):
            if sse.event == "token":
                full_text.append(sse.data.get("token", ""))
            elif sse.event == "sources":
                raw_sources = sse.data.get("sources", [])
                sources = [SourceCitation(**s) for s in raw_sources]
            elif sse.event == "complete":
                tokens = sse.data.get("tokens_used", 0)
                duration = sse.data.get("duration_seconds", 0.0)
                if "stage_timings" in sse.data:
                    stage_timings = RAGStageTimings(**sse.data["stage_timings"])
                if "selected_passages" in sse.data:
                    selected_passages = [PassageChunk(**p) for p in sse.data["selected_passages"]]
                if "market_context" in sse.data:
                    market_context = sse.data["market_context"]
            elif sse.event == "error":
                if "stage_timings" in sse.data:
                    stage_timings = RAGStageTimings(**sse.data["stage_timings"])
                    duration = round(stage_timings.total_ms / 1000.0, 2)
                if "selected_passages" in sse.data:
                    selected_passages = [PassageChunk(**p) for p in sse.data["selected_passages"]]

        return RAGResult(
            query=request.query,
            answer="".join(full_text),
            sources=sources,
            tokens_used=tokens,
            duration_seconds=duration,
            stage_timings=stage_timings,
            selected_passages=selected_passages,
            market_context=market_context,
        )
