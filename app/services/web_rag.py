"""
High-Performance Streaming Web RAG Service.
Coordinates query analysis, multi-angle search, parallel scraping,
BM25 passage reranking with domain diversification, and Gemini streaming synthesis.
"""

import asyncio
import hashlib
import time
from typing import AsyncIterator, List, Optional, Dict
from app.core.cache import get_ttl_cache
from app.core.config import get_settings
from app.core.logging import logger
from app.domain.interfaces.llm import LLMClient
from app.domain.interfaces.market import MarketDataClient
from app.domain.interfaces.scraper import WebScraper
from app.domain.interfaces.search import SearchEngine
from app.domain.schemas.market import StockQuote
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

        # Step 2: Fetch Live Stock Quote concurrently in background
        async def _timed_quote(ticker: str):
            t0 = time.perf_counter()
            quote = await self.market.get_quote(ticker)
            return quote, self._ms_since(t0)

        quote_task = None
        if analysis.detected_ticker:
            logger.info(f"[WebRAGService] Ticker '{analysis.detected_ticker}' detected. Dispatching live quote fetch.")
            quote_task = asyncio.create_task(_timed_quote(analysis.detected_ticker))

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
            # Step 3: Multi-Query Search with Candidate Expansion
            yield SSEMessage(event="status", data={"step": "searching", "message": "Searching financial news and web..."})
            search_queries = analysis.sub_queries or [request.query]
            total_candidates = settings.MAX_SEARCH_CANDIDATES
            per_query_limit = max(3, total_candidates // len(search_queries) + 1)
            timelimit = settings.SEARCH_TIMELIMIT
            logger.info(
                f"[WebRAGService] Dispatching search across {len(search_queries)} sub-queries "
                f"(per_query_limit={per_query_limit}, timelimit={timelimit})..."
            )

            t_search = time.perf_counter()
            search_cache = get_ttl_cache("search_results", max_entries=256, redis_url=settings.REDIS_URL)
            search_cache_key = hashlib.sha256(
                f"{request.country}|{timelimit}|{per_query_limit}|{'||'.join(search_queries)}".encode()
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
                    self.search_engine.search_news(q, max_results=per_query_limit, country=request.country, timelimit=timelimit)
                    for q in search_queries[:2]
                ] + [
                    self.search_engine.search(search_queries[-1], max_results=per_query_limit, country=request.country, timelimit=timelimit)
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
                    top_k=max_to_scrape
                )
            else:
                citations_to_scrape = all_citations[:max_to_scrape]
            timings.pre_filter_ms = self._ms_since(t_prefilter)

            # Re-index citations for clean [1], [2] referencing
            for idx, cit in enumerate(citations_to_scrape, start=1):
                cit.id = idx

            citations_map = {c.url: c for c in citations_to_scrape}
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

            # Step 5.5: Propagate any discovered metadata dates back to citations
            for doc in scraped_docs:
                if doc.published_date and doc.url in citations_map:
                    if not citations_map[doc.url].publication_date:
                        citations_map[doc.url].publication_date = doc.published_date

            # Step 6: Passage Extraction and Freshness Reranking
            t_chunk = time.perf_counter()
            passages = self._extract_passages(scraped_docs, citations_map)
            
            # If scraper failed to extract full text, build fallback passages from search snippets
            if not passages and citations_to_scrape:
                logger.info("[WebRAGService] No article bodies extracted. Falling back to search snippets for passage pool.")
                for c in citations_to_scrape:
                    if c.snippet:
                        passages.append(
                            PassageChunk(
                                text=f"Title: {c.title}\n{c.snippet}",
                                source=c,
                                score=1.0,
                                chunk_index=0
                            )
                        )
            timings.chunk_extract_ms = self._ms_since(t_chunk)
            timings.passages_extracted = len(passages)

            # Rerank and diversify passages
            logger.info(f"[WebRAGService] Reranking {len(passages)} passages with freshness decay...")
            t_rerank = time.perf_counter()
            if isinstance(self.reranker, HybridReranker):
                selected_passages = await self.reranker.rerank(
                    query=request.query,
                    passages=passages,
                    top_k=5,
                    max_per_domain=2
                )
            else:
                selected_passages = self.reranker.rerank(
                    query=request.query,
                    passages=passages,
                    top_k=5,
                    max_per_domain=2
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

        # Await real-time quote if initiated
        live_quote: Optional[StockQuote] = None
        if quote_task:
            try:
                live_quote, actual_quote_ms = await quote_task
                timings.quote_ms = actual_quote_ms
                if live_quote:
                    logger.info(f"[WebRAGService] Live quote retrieved for {live_quote.ticker}: {live_quote.currency} {live_quote.current_price:.2f}")
            except Exception as e:
                logger.warning(f"[WebRAGService] Failed to retrieve live quote for {analysis.detected_ticker}: {e}")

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
        if live_quote:
            quote_text = (
                f"### Real-Time Market Quote for {live_quote.company_name} ({live_quote.ticker}):\n"
                f"- Price: {live_quote.currency} {live_quote.current_price:.2f} ({live_quote.change:+.2f} / {live_quote.change_percent:+.2f}%)\n"
                f"- Day Range: {live_quote.day_low} - {live_quote.day_high} | 52-Week Range: {live_quote.year_low} - {live_quote.year_high}\n"
                f"- P/E Ratio: {live_quote.pe_ratio or 'N/A'} | Market Cap: {live_quote.market_cap or 'N/A'}\n"
            )
            context_parts.append(quote_text)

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
            "Your role is to synthesize financial news, equity movements, and macroeconomic reports into clear, rigorous, "
            "objective insights.\n\n"
            "STRICT CITATION RULES:\n"
            "1. Every factual claim, number, date, or assertion MUST be supported by a citation tag corresponding "
            "to the source, e.g. [1], [2], or [1, 3].\n"
            "2. When conflicting facts, financial metrics, or guidance arise across sources, prioritize the more recently published information.\n"
            "3. Never hallucinate numbers, prices, or percentages not provided in the context.\n"
            "4. If real-time market data is provided, highlight the current price and day change prominently.\n"
            "5. Organize your response with clear Markdown headings, bullet points for key takeaways, and a concise summary conclusion.\n"
            "6. Maintain an objective, institutional tone."
        )

        user_prompt = f"""Question: {request.query}

Context Information:
{full_context or "No detailed article text could be extracted. Use source snippets if available."}

Provide a comprehensive, well-structured financial analysis addressing the question with strict [X] source citations.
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
