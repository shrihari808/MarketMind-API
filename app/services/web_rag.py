"""
High-Performance Streaming Web RAG Service.
Coordinates query analysis, multi-angle search, parallel scraping,
BM25 passage reranking with domain diversification, and Gemini streaming synthesis.
"""

import asyncio
import hashlib
import time
from typing import AsyncIterator, List, Optional, Dict, Tuple
from app.core.cache import get_ttl_cache
from app.core.config import get_settings
from app.core.logging import logger
from app.domain.interfaces.llm import LLMClient
from app.domain.interfaces.market import MarketDataClient
from app.domain.interfaces.scraper import WebScraper
from app.domain.interfaces.search import SearchEngine
from app.domain.schemas.market import StockFinancialSummary, StockQuote
from app.domain.schemas.rag import (
    RAGQueryRequest,
    RAGResult,
    RAGStageTimings,
    SourceCitation,
    ScrapedDocument,
    PassageChunk,
    SSEMessage,
)
from app.infrastructure.llm.gemini import GeminiLLMClient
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
        vector_store: Optional[LanceVectorStore] = _UNSET,  # type: ignore[assignment]
        use_hybrid_reranker: bool = False,
        query_analyzer_llm_client: Optional[LLMClient] = None,
    ):
        settings = get_settings()
        self.llm = llm_client or GeminiLLMClient()
        self.search_engine = search_engine or SearchEngineFactory.get_search_engine()
        self.scraper = scraper or TrafilaturaWebScraper(timeout_seconds=settings.SCRAPER_TIMEOUT_SECONDS)
        self.market = market_client or YFinanceMarketClient()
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

    @staticmethod
    def _chunk_text(text: str, chunk_size: Optional[int] = None, overlap: Optional[int] = None) -> List[str]:
        """Splits document text into overlapping word chunks based on settings."""
        settings = get_settings()
        c_size = chunk_size or settings.RAG_CHUNK_SIZE
        o_lap = overlap or settings.RAG_CHUNK_OVERLAP

        words = text.split()
        if len(words) <= c_size:
            return [text]

        chunks = []
        start = 0
        while start < len(words):
            end = min(start + c_size, len(words))
            chunk = " ".join(words[start:end])
            chunks.append(chunk)
            if end >= len(words):
                break
            start += c_size - o_lap
        return chunks

    def _extract_passages(
        self,
        documents: List[ScrapedDocument],
        citations_map: Dict[str, SourceCitation]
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

            chunks = self._chunk_text(doc.content, chunk_size=settings.RAG_CHUNK_SIZE, overlap=settings.RAG_CHUNK_OVERLAP)
            for idx, text_chunk in enumerate(chunks[:8]):  # Cap at top 8 chunks per document
                passages.append(
                    PassageChunk(
                        text=text_chunk,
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

            body = (doc.content or "").strip() if doc else ""
            if doc and doc.success and len(body) >= 100:
                chunks = self._chunk_text(
                    body,
                    chunk_size=settings.RAG_CHUNK_SIZE,
                    overlap=settings.RAG_CHUNK_OVERLAP,
                )
                for idx, text_chunk in enumerate(chunks[:8]):
                    passages.append(
                        PassageChunk(
                            text=text_chunk,
                            source=cit,
                            score=0.0,
                            chunk_index=idx,
                        )
                    )
            else:
                snippet = (cit.snippet or "").strip()
                if snippet:
                    passages.append(
                        PassageChunk(
                            text=f"Title: {cit.title}\n{snippet}",
                            source=cit,
                            score=0.0,
                            chunk_index=0,
                        )
                    )
                elif doc and doc.success and body:
                    passages.append(
                        PassageChunk(
                            text=body,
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

        # Step 2: Fetch Structured Financial Summary or Live Stock Quote concurrently in background
        query_intent = getattr(analysis, "query_intent", None) or "general_finance"
        search_timelimit = getattr(analysis, "search_timelimit", None) or "m"
        use_financial_summary = bool(
            analysis.detected_ticker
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

        market_task = None
        if analysis.detected_ticker:
            logger.info(
                f"[WebRAGService] Ticker '{analysis.detected_ticker}' detected "
                f"(intent={query_intent}, use_financial_summary={use_financial_summary}). Dispatching market data fetch."
            )
            market_task = asyncio.create_task(_timed_market_data(analysis.detected_ticker, use_financial_summary))

        # Step 2.5: Check LanceDB Semantic News Cache
        cached_passages: List[PassageChunk] = []
        is_cache_hit = False

        if settings.SEMANTIC_CACHE_ENABLED and self.vector_store:
            t_cache = time.perf_counter()
            try:
                min_time = time.time() - (settings.SEMANTIC_CACHE_TTL_HOURS * 3600)
                max_dist = 1.0 - settings.SEMANTIC_CACHE_SIMILARITY_THRESHOLD
                cache_results = await self.vector_store.query_news_cache(
                    query=request.query,
                    min_timestamp=min_time,
                    ticker=analysis.detected_ticker,
                    top_k=5,
                    max_distance=max_dist
                )
                if cache_results and len(cache_results) >= 2:
                    logger.info(f"[WebRAGService] Semantic Cache HIT! Found {len(cache_results)} matching passage(s).")
                    yield SSEMessage(
                        event="status",
                        data={"step": "cache_hit", "message": f"Retrieved {len(cache_results)} verified passage(s) from semantic news cache..."}
                    )
                    top_citations = []
                    for idx, cr in enumerate(cache_results, start=1):
                        url = cr.get("url") or f"https://cached.news/{idx}"
                        cit = SourceCitation(
                            id=idx,
                            title=cr.get("title") or "Cached Financial News",
                            url=url,
                            domain=cr.get("domain") or BM25Reranker.extract_domain(url),
                            snippet=cr.get("text", "")[:200]
                        )
                        top_citations.append(cit)
                        cached_passages.append(
                            PassageChunk(
                                text=cr.get("text", ""),
                                source=cit,
                                score=cr.get("score", 0.9),
                                chunk_index=idx
                            )
                        )

                    yield SSEMessage(
                        event="sources",
                        data={"sources": [c.model_dump() for c in top_citations]}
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
            search_queries = analysis.sub_queries or [request.query]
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

                seen_urls = set()
                for res in search_results_nested:
                    if isinstance(res, list):
                        for item in res:
                            if item.url not in seen_urls:
                                seen_urls.add(item.url)
                                all_citations.append(item)

                if all_citations and settings.SEARCH_CACHE_TTL_SECONDS > 0:
                    await search_cache.set(
                        search_cache_key,
                        [c.model_dump() for c in all_citations],
                        settings.SEARCH_CACHE_TTL_SECONDS,
                    )
            timings.search_ms = self._ms_since(t_search)
            timings.candidates_found = len(all_citations)

            logger.info(f"[WebRAGService] Found {len(all_citations)} unique search candidates.")

            # Step 3.5: Pre-filter candidates by relevance & freshness before scraping
            t_prefilter = time.perf_counter()
            max_to_scrape = settings.MAX_SCRAPED_SOURCES
            if hasattr(self.reranker, "pre_filter_citations"):
                citations_to_scrape = self.reranker.pre_filter_citations(
                    query=request.query,
                    citations=all_citations,
                    top_k=max_to_scrape,
                    query_intent=query_intent,
                )
            else:
                citations_to_scrape = all_citations[:max_to_scrape]
            timings.pre_filter_ms = self._ms_since(t_prefilter)

            # Re-index citations for clean [1], [2] referencing
            for idx, cit in enumerate(citations_to_scrape, start=1):
                cit.id = idx

            timings.urls_scraped = len(citations_to_scrape)
            logger.info(
                f"[WebRAGService] Pre-filtered {len(all_citations)} candidates down to "
                f"{len(citations_to_scrape)} scrape targets (MAX_SCRAPED_SOURCES={max_to_scrape})."
            )

            # Step 4: Emit Citations to Client Early
            yield SSEMessage(
                event="sources",
                data={"sources": [c.model_dump() for c in citations_to_scrape]}
            )

            # Step 5: Concurrently Scrape Top URLs
            yield SSEMessage(event="status", data={"step": "reading_sources", "message": "Scraping and analyzing source articles..."})
            urls_to_scrape = [c.url for c in citations_to_scrape]
            logger.info(f"[WebRAGService] Scraping {len(urls_to_scrape)} URLs...")
            t_scrape = time.perf_counter()
            scraped_docs = await self.scraper.scrape_many(urls_to_scrape)
            timings.scrape_ms = self._ms_since(t_scrape)
            timings.scrape_success_count = sum(1 for d in scraped_docs if d.success and d.content)

            # Step 6: Passage Extraction with Per-Citation Snippet Fallback & Intent-Aware Freshness Reranking
            t_chunk = time.perf_counter()
            passages = self._build_passages_with_fallback(citations_to_scrape, scraped_docs)
            timings.chunk_extract_ms = self._ms_since(t_chunk)
            timings.passages_extracted = len(passages)

            # Rerank and diversify passages
            logger.info(f"[WebRAGService] Reranking {len(passages)} passages with freshness decay (intent={query_intent})...")
            t_rerank = time.perf_counter()
            if isinstance(self.reranker, HybridReranker):
                selected_passages = await self.reranker.rerank(
                    query=request.query,
                    passages=passages,
                    top_k=5,
                    max_per_domain=2,
                    query_intent=query_intent,
                )
            else:
                selected_passages = self.reranker.rerank(
                    query=request.query,
                    passages=passages,
                    top_k=5,
                    max_per_domain=2,
                    query_intent=query_intent,
                )
            timings.rerank_ms = self._ms_since(t_rerank)
            timings.passages_selected = len(selected_passages)

            # Background Caching into LanceDB
            if settings.SEMANTIC_CACHE_ENABLED and self.vector_store and selected_passages:
                try:
                    passages_to_cache = [
                        {
                            "text": p.text,
                            "url": p.source.url,
                            "title": p.source.title,
                            "domain": p.source.domain or "",
                            "snippet": p.source.snippet or "",
                        }
                        for p in selected_passages
                    ]
                    asyncio.create_task(
                        self.vector_store.add_news_passages(
                            passages=passages_to_cache,
                            ticker=analysis.detected_ticker
                        )
                    )
                except Exception as e:
                    logger.warning(f"[WebRAGService] Background caching dispatch failed: {e}")

        # Await structured financial summary or real-time quote if initiated
        financial_summary: Optional[StockFinancialSummary] = None
        live_quote: Optional[StockQuote] = None
        if market_task:
            try:
                financial_summary, live_quote, actual_quote_ms = await market_task
                timings.quote_ms = actual_quote_ms
                if financial_summary:
                    logger.info(
                        f"[WebRAGService] Financial summary retrieved for {financial_summary.ticker}: "
                        f"price={financial_summary.current_price}, annual_rows={len(financial_summary.annual_financials)}, "
                        f"quarterly_rows={len(financial_summary.quarterly_financials)}"
                    )
                elif live_quote:
                    logger.info(
                        f"[WebRAGService] Live quote retrieved for {live_quote.ticker}: "
                        f"{live_quote.currency} {live_quote.current_price:.2f}"
                    )
            except Exception as e:
                logger.warning(f"[WebRAGService] Failed to retrieve market data for {analysis.detected_ticker}: {e}")

        timings.retrieval_total_ms = self._ms_since(pipeline_perf)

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
        context_parts = []
        market_data_block = self._format_market_data_block(financial_summary, live_quote)
        if market_data_block:
            context_parts.append(market_data_block)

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
            "Your role is to synthesize financial news, equity movements, structured market financials, and macroeconomic reports "
            "into clear, rigorous, objective insights.\n\n"
            "STRICT CITATION & GROUNDING RULES:\n"
            "1. Every factual claim, number, date, or assertion MUST be supported by a citation tag: cite [Market Data] "
            "directly for structured prices, multi-horizon returns, fundamentals, and income statement figures, and cite "
            "web source indices such as [1], [2], or [1, 3] alongside [Market Data] when combining quantitative market data "
            "with news/qualitative drivers.\n"
            "2. Lead directly with concrete quantitative trends, multi-year financial trajectory, and key drivers present in "
            "[Market Data] and retrieved sources—do NOT open with defensive disclaimers about missing data.\n"
            "3. When conflicting facts, financial metrics, or guidance arise across sources, prioritize the more recently published information.\n"
            "4. Never hallucinate numbers, prices, or percentages not provided in the context.\n"
            "5. If real-time market data is provided, highlight the current price, day change, and relevant return horizons prominently.\n"
            "6. Organize your response with clear Markdown headings, bullet points for key takeaways, and a concise summary conclusion.\n"
            "7. Maintain an objective, institutional tone."
        )

        user_prompt = f"""Question: {request.query}

Context Information:
{full_context or "No detailed article text could be extracted. Use source snippets if available."}

Provide a comprehensive, well-structured financial analysis addressing the question, citing [Market Data] for structured market/financial metrics and [X] for web sources.
"""

        # Step 8: Stream Synthesis Tokens
        yield SSEMessage(event="status", data={"step": "generating", "message": "Synthesizing market response..."})
        logger.info(
            f"[WebRAGService] Initiating Gemini stream "
            f"(model={settings.GEMINI_MODEL}, thinking_level={settings.GEMINI_THINKING_LEVEL})..."
        )

        token_count = 0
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

        elapsed = round(time.time() - start_time, 2)
        timings.total_ms = self._ms_since(pipeline_perf)
        if debug:
            logger.info(f"[WebRAGService][Debug] Stage timings: {timings.model_dump()}")
        logger.info(f"[WebRAGService] Generation finished: {token_count} tokens streamed in {elapsed}s.")
        complete_payload = {"tokens_used": token_count, "duration_seconds": elapsed}
        if debug:
            complete_payload["stage_timings"] = timings.model_dump()
            complete_payload["selected_passages"] = [p.model_dump() for p in selected_passages]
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
        )
