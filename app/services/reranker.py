"""
Lightweight Passage Reranker Module.
Provides pure-Python BM25Okapi scoring with domain diversification, plus an optional
hybrid semantic booster using Gemini embeddings without loading local neural models.
"""

import asyncio
import inspect
import math
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import List, Optional, Dict
from urllib.parse import urlparse
from app.core.config import get_settings
from app.core.logging import logger
from app.domain.interfaces.llm import LLMClient
from app.domain.schemas.rag import PassageChunk, SourceCitation


class BM25Reranker:
    """
    Zero-dependency, pure-Python BM25Okapi passage reranker.
    Operates in <100 KB RAM and sub-millisecond execution time.
    """

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b

    @staticmethod
    def tokenize(text: str) -> List[str]:
        """Simple whitespace and alphanumeric tokenizer."""
        cleaned = re.sub(r"[^\w\s\.\-%]", " ", text.lower())
        tokens = [t.strip() for t in cleaned.split() if len(t.strip()) > 1]
        return tokens

    @staticmethod
    def extract_domain(url: str) -> str:
        """Extracts clean base domain from URL."""
        if not url:
            return "unknown"
        try:
            parsed = urlparse(url)
            domain = parsed.netloc.lower()
            if domain.startswith("www."):
                domain = domain[4:]
            return domain or "unknown"
        except Exception:
            return "unknown"

    def rerank(
        self,
        query: str,
        passages: List[PassageChunk],
        top_k: int = 5,
        max_per_domain: int = 2,
        query_intent: Optional[str] = None
    ) -> List[PassageChunk]:
        """
        Scores passages using BM25Okapi and applies domain diversification.

        Args:
            query: The search or question query string.
            passages: Candidate passage chunks to rank.
            top_k: Maximum number of passages to return.
            max_per_domain: Maximum number of passages allowed from the same source domain.

        Returns:
            List[PassageChunk]: Top reranked and diversified passages sorted by score.
        """
        if not passages:
            return []

        logger.info(f"[BM25Reranker] Reranking {len(passages)} passages for query='{query[:60]}...' (top_k={top_k}, max_per_domain={max_per_domain})")
        query_tokens = self.tokenize(query)
        if not query_tokens:
            logger.debug("[BM25Reranker] No alphanumeric query tokens found. Returning unranked slice.")
            return passages[:top_k]

        num_docs = len(passages)
        doc_tokens_list = [self.tokenize(p.text) for p in passages]
        doc_lengths = [len(tokens) for tokens in doc_tokens_list]
        avg_doc_len = sum(doc_lengths) / num_docs if num_docs > 0 else 1.0

        # Calculate document frequency for each query term
        doc_freqs: Dict[str, int] = {}
        for q in set(query_tokens):
            df = sum(1 for tokens in doc_tokens_list if q in tokens)
            doc_freqs[q] = df

        # Compute BM25 scores
        scored_passages: List[PassageChunk] = []
        for i, (passage, doc_tokens, doc_len) in enumerate(zip(passages, doc_tokens_list, doc_lengths)):
            score = 0.0
            term_counts: Dict[str, int] = {}
            for token in doc_tokens:
                term_counts[token] = term_counts.get(token, 0) + 1

            for q in query_tokens:
                if q not in term_counts:
                    continue
                tf = term_counts[q]
                df = doc_freqs.get(q, 0)

                # Standard Okapi IDF with smoothing
                idf = math.log((num_docs - df + 0.5) / (df + 0.5) + 1.0)
                if idf < 0:
                    idf = 0.01

                # Term saturation & length normalization
                numerator = tf * (self.k1 + 1.0)
                denominator = tf + self.k1 * (1.0 - self.b + self.b * (doc_len / avg_doc_len))
                score += idf * (numerator / denominator)

            # Assign score to cloned or updated passage
            scored = passage.model_copy(update={"score": round(score, 4)})
            scored_passages.append(scored)

        # Sort descending by BM25 score
        scored_passages.sort(key=lambda x: x.score, reverse=True)

        # Apply domain diversification filter
        diversified: List[PassageChunk] = []
        domain_counts: Dict[str, int] = {}

        for p in scored_passages:
            domain = self.extract_domain(p.source.url if p.source else "")
            count = domain_counts.get(domain, 0)
            if count < max_per_domain:
                diversified.append(p)
                domain_counts[domain] = count + 1
            if len(diversified) >= top_k:
                break

        top_score = diversified[0].score if diversified else 0.0
        logger.info(
            f"[BM25Reranker] Selected top {len(diversified)} passages across {len(domain_counts)} domains. "
            f"Top score={top_score}, domains={list(domain_counts.keys())}"
        )
        return diversified


class FreshnessReranker(BM25Reranker):
    """
    Freshness-aware BM25 passage reranker using rational time-decay scoring.
    Blends keyword relevance with article age without brittle keyword flags.
    """

    TIME_SENSITIVE_TERMS = {
        "latest", "today", "breaking", "news", "recent", "currently", "now",
        "q1", "q2", "q3", "q4", "quarterly", "earnings", "results", "guidance",
        "fed", "fomc", "rbi", "mpc", "rate cut", "rate hike", "rally", "crash",
        "surge", "drop", "update", "2026", "this week", "this month",
    }

    AUTHORITATIVE_FINANCIAL_DOMAINS = {
        "screener.in",
        "moneycontrol.com",
        "livemint.com",
        "economictimes.indiatimes.com",
        "reuters.com",
        "cnbc.com",
        "trendlyne.com",
        "bseindia.com",
        "nseindia.com",
        "sec.gov",
    }

    PROMO_DOMAINS = {
        "carwale.com",
        "cardekho.com",
        "zigwheels.com",
        "autocarindia.com",
    }
    _PROMO_STEMS = ("carwale", "cardekho", "zigwheels", "autocarindia")

    def __init__(
        self,
        k1: float = 1.5,
        b: float = 0.75,
        half_life_days: Optional[float] = None,
        relevance_floor: Optional[float] = None
    ):
        super().__init__(k1=k1, b=b)
        settings = get_settings()
        self._explicit_floor = relevance_floor is not None
        self.half_life_days = half_life_days if half_life_days is not None else settings.RAG_HALF_LIFE_DAYS
        self.relevance_floor = relevance_floor if relevance_floor is not None else settings.RAG_RELEVANCE_FLOOR

    @classmethod
    def is_time_sensitive_query(cls, query: str) -> bool:
        q_lower = query.lower()
        return any(term in q_lower for term in cls.TIME_SENSITIVE_TERMS)

    def _effective_floor(self, query: str, query_intent: Optional[str] = None) -> float:
        if self._explicit_floor:
            return self.relevance_floor
        if query_intent == "breaking_news":
            return self.relevance_floor
        if query_intent in ("financial_trend", "fundamentals", "comparison"):
            return max(self.relevance_floor, 0.94)
        if query_intent == "macro":
            return max(self.relevance_floor, 0.90)
        if self.is_time_sensitive_query(query):
            return self.relevance_floor
        # Preserve evergreen/undated fundamental documents with a gentle recency tie-breaker
        return max(self.relevance_floor, 0.92)

    @staticmethod
    def parse_date(date_str: Optional[str]) -> Optional[datetime]:
        """Parses ISO, RFC, relative ('X days ago'), or standard date strings with timezone awareness."""
        if not date_str:
            return None
        clean = str(date_str).strip()

        # Relative formats: "3 days ago", "5 hours ago", "1 week ago", "2 months ago"
        rel_match = re.match(r"(\d+)\s+(minute|hour|day|week|month)s?\s+ago", clean, re.IGNORECASE)
        if rel_match:
            val = int(rel_match.group(1))
            unit = rel_match.group(2).lower()
            now = datetime.now(timezone.utc)
            if unit == "minute":
                delta = timedelta(minutes=val)
            elif unit == "hour":
                delta = timedelta(hours=val)
            elif unit == "day":
                delta = timedelta(days=val)
            elif unit == "week":
                delta = timedelta(weeks=val)
            elif unit == "month":
                delta = timedelta(days=val * 30)
            else:
                delta = timedelta(0)
            return now - delta

        # ISO 8601
        try:
            return datetime.fromisoformat(clean.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            pass

        # RFC 2822
        try:
            return parsedate_to_datetime(clean)
        except Exception:
            pass

        # Standard date formats
        for fmt in ("%Y-%m-%d", "%b %d, %Y", "%d %b %Y", "%B %d, %Y", "%Y/%m/%d"):
            try:
                date_part = clean[:10] if fmt in ("%Y-%m-%d", "%Y/%m/%d") else clean
                return datetime.strptime(date_part, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        return None

    def calculate_freshness(self, date_str: Optional[str]) -> float:
        """
        Calculates rational decay multiplier in [0.0, 1.0].
        Formula: 1 / (1 + age_days / half_life_days)
        Unknown/missing dates receive a neutral baseline prior (0.35).
        """
        dt = self.parse_date(date_str)
        if not dt:
            return 0.35

        now = datetime.now(timezone.utc)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        age_days = max(0.0, (now - dt).total_seconds() / 86400.0)
        return 1.0 / (1.0 + (age_days / self.half_life_days))

    @classmethod
    def _domain_quality_multiplier(cls, domain: str, query_intent: Optional[str]) -> float:
        """Applies bounded domain priors boosting authoritative financial portals and down-ranking promo sites."""
        clean_domain = (domain or "").strip().lower()
        if clean_domain.startswith("www."):
            clean_domain = clean_domain[4:]

        is_auth = any(
            clean_domain == auth or clean_domain.endswith(f".{auth}")
            for auth in cls.AUTHORITATIVE_FINANCIAL_DOMAINS
        )
        is_promo = any(
            clean_domain == promo or clean_domain.endswith(f".{promo}")
            for promo in cls.PROMO_DOMAINS
        ) or any(stem in clean_domain for stem in cls._PROMO_STEMS)

        if query_intent in ("financial_trend", "fundamentals", "comparison", "macro", "general_finance") or query_intent is None:
            if is_auth:
                return 1.25
            if is_promo:
                return 0.70
            return 1.0

        if query_intent == "breaking_news":
            if is_auth:
                return 1.10
            if is_promo:
                return 0.75
            return 1.0

        return 1.0

    def pre_filter_citations(
        self,
        query: str,
        citations: List[SourceCitation],
        top_k: int = 12,
        query_intent: Optional[str] = None
    ) -> List[SourceCitation]:
        """
        Pre-filters search citations down to top_k URLs to scrape
        using Snippet BM25 relevance blended with bounded intent-aware freshness boost
        and financial domain quality priors.
        """
        if len(citations) <= top_k:
            return citations

        snippet_passages = [
            PassageChunk(
                text=f"{c.title} {c.snippet or ''}",
                source=c,
                score=0.0,
                chunk_index=idx,
            )
            for idx, c in enumerate(citations)
        ]
        bm25_scored = super().rerank(
            query=query,
            passages=snippet_passages,
            top_k=len(snippet_passages),
            max_per_domain=999,
        )
        max_bm25 = max([p.score for p in bm25_scored] or [1.0]) or 1.0
        floor = self._effective_floor(query, query_intent=query_intent)

        scored = []
        for p in bm25_scored:
            norm_bm25 = p.score / max_bm25
            freshness = self.calculate_freshness(p.source.publication_date)
            domain = p.source.domain or self.extract_domain(p.source.url)
            domain_mult = self._domain_quality_multiplier(domain, query_intent)
            combined = norm_bm25 * (floor + (1.0 - floor) * freshness) * domain_mult
            scored.append((combined, p.source))

        scored.sort(key=lambda x: x[0], reverse=True)
        filtered = [c for _, c in scored[:top_k]]
        logger.info(
            f"[FreshnessReranker] Pre-filtered {len(citations)} citations down to {len(filtered)} scrape targets (floor={floor:.2f})."
        )
        return filtered

    def rerank(
        self,
        query: str,
        passages: List[PassageChunk],
        top_k: int = 5,
        max_per_domain: int = 2,
        query_intent: Optional[str] = None
    ) -> List[PassageChunk]:
        """
        Reranks passage chunks by combining BM25 relevance with bounded intent-aware recency boost.
        Score = BM25_rel * (floor + (1 - floor) * Freshness)
        """
        if not passages:
            return []

        # 1. Compute BM25 scores without domain cap
        bm25_scored = super().rerank(
            query=query,
            passages=passages,
            top_k=len(passages),
            max_per_domain=999
        )

        max_bm25 = max([p.score for p in bm25_scored] or [1.0])
        if max_bm25 <= 0:
            max_bm25 = 1.0

        floor = self._effective_floor(query, query_intent=query_intent)

        # 2. Bounded Intent-Aware Freshness Boost
        freshness_scored: List[PassageChunk] = []
        for p in bm25_scored:
            norm_bm25 = p.score / max_bm25
            pub_date = p.source.publication_date if p.source else None
            freshness = self.calculate_freshness(pub_date)

            final_score = norm_bm25 * (floor + (1.0 - floor) * freshness)
            scored = p.model_copy(update={"score": round(final_score, 4)})
            freshness_scored.append(scored)

        freshness_scored.sort(key=lambda x: x.score, reverse=True)

        # 3. Domain Diversification
        diversified: List[PassageChunk] = []
        domain_counts: Dict[str, int] = {}
        for p in freshness_scored:
            domain = self.extract_domain(p.source.url if p.source else "")
            count = domain_counts.get(domain, 0)
            if count < max_per_domain:
                diversified.append(p)
                domain_counts[domain] = count + 1
            if len(diversified) >= top_k:
                break

        top_score = diversified[0].score if diversified else 0.0
        logger.info(
            f"[FreshnessReranker] Selected top {len(diversified)} passages across {len(domain_counts)} domains "
            f"(top score={top_score}, domains={list(domain_counts.keys())})"
        )
        return diversified


class HybridReranker:
    """
    Hybrid reranker combining lexical BM25 with dense Gemini API embeddings.
    Zero local neural model weights or PyTorch memory allocated on server.
    """

    def __init__(self, llm_client: Optional[LLMClient] = None, alpha: float = 0.4):
        """
        Args:
            llm_client: LLMClient instance supporting get_embeddings.
            alpha: Weight for BM25 lexical score (1 - alpha is semantic weight).
        """
        self.bm25 = FreshnessReranker()
        self.llm_client = llm_client
        self.alpha = alpha

    @staticmethod
    def _cosine_similarity(vec1: List[float], vec2: List[float]) -> float:
        if not vec1 or not vec2 or len(vec1) != len(vec2):
            return 0.0
        dot = sum(a * b for a, b in zip(vec1, vec2))
        norm1 = math.sqrt(sum(a * a for a in vec1))
        norm2 = math.sqrt(sum(b * b for b in vec2))
        if norm1 <= 0 or norm2 <= 0:
            return 0.0
        return dot / (norm1 * norm2)

    async def rerank(
        self,
        query: str,
        passages: List[PassageChunk],
        top_k: int = 5,
        max_per_domain: int = 2,
        query_intent: Optional[str] = None
    ) -> List[PassageChunk]:
        """
        Performs hybrid reranking using BM25, Gemini embeddings, and rational freshness decay.
        Falls back seamlessly to BM25 if embedding API is unavailable.
        """
        if not passages:
            return []

        logger.info(f"[HybridReranker] Starting hybrid rerank for {len(passages)} passages (alpha={self.alpha}, top_k={top_k})")

        # Step 1: Pre-filter candidate pool with BM25 if pool is large
        candidate_pool = self.bm25.rerank(
            query=query,
            passages=passages,
            top_k=min(len(passages), top_k * 3),
            max_per_domain=max_per_domain * 2,
            query_intent=query_intent
        )

        # If no LLMClient configured, return pure BM25 results
        if not self.llm_client:
            logger.debug("[HybridReranker] No LLM client provided. Returning pure BM25 candidate pool.")
            return candidate_pool[:top_k]

        try:
            # Step 2: Fetch embeddings via API (asymmetric task_type when supported)
            passage_texts = [p.text[:500] for p in candidate_pool]
            logger.debug(f"[HybridReranker] Requesting embeddings for query + {len(candidate_pool)} candidate passages...")

            sig = inspect.signature(self.llm_client.get_embeddings)
            supports_task_type = (
                "task_type" in sig.parameters
                or any(param.kind == inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values())
            )

            if supports_task_type:
                q_embs, p_embs = await asyncio.gather(
                    self.llm_client.get_embeddings([query], task_type="RETRIEVAL_QUERY"),
                    self.llm_client.get_embeddings(passage_texts, task_type="RETRIEVAL_DOCUMENT"),
                )
                if not q_embs or not p_embs or len(p_embs) < len(passage_texts):
                    logger.warning("[HybridReranker] Asymmetric embeddings incomplete. Falling back to BM25 ranking.")
                    return candidate_pool[:top_k]
                query_emb = q_embs[0]
                passage_embs = p_embs
            else:
                texts_to_embed = [query] + passage_texts
                embeddings = await self.llm_client.get_embeddings(texts_to_embed)

                if not embeddings or len(embeddings) < len(texts_to_embed):
                    logger.warning("[HybridReranker] Embeddings incomplete. Falling back to BM25 ranking.")
                    return candidate_pool[:top_k]

                query_emb = embeddings[0]
                passage_embs = embeddings[1:]

            # Normalize BM25 scores between 0 and 1
            max_bm25 = max([p.score for p in candidate_pool] or [1.0])
            if max_bm25 <= 0:
                max_bm25 = 1.0

            hybrid_scored: List[PassageChunk] = []
            floor = self.bm25._effective_floor(query, query_intent=query_intent)
            for passage, p_emb in zip(candidate_pool, passage_embs):
                sim = self._cosine_similarity(query_emb, p_emb)
                norm_bm25 = passage.score / max_bm25
                hybrid_rel = (self.alpha * norm_bm25) + ((1.0 - self.alpha) * sim)

                pub_date = passage.source.publication_date if passage.source else None
                freshness = self.bm25.calculate_freshness(pub_date)
                final_score = hybrid_rel * (floor + (1.0 - floor) * freshness)

                scored = passage.model_copy(update={"score": round(final_score, 4)})
                hybrid_scored.append(scored)

            hybrid_scored.sort(key=lambda x: x.score, reverse=True)

            # Apply domain diversification
            diversified: List[PassageChunk] = []
            domain_counts: Dict[str, int] = {}
            for p in hybrid_scored:
                domain = self.bm25.extract_domain(p.source.url if p.source else "")
                count = domain_counts.get(domain, 0)
                if count < max_per_domain:
                    diversified.append(p)
                    domain_counts[domain] = count + 1
                if len(diversified) >= top_k:
                    break

            logger.info(f"[HybridReranker] Hybrid ranking complete: returned {len(diversified)} passages across {len(domain_counts)} domains.")
            return diversified

        except Exception as e:
            logger.warning(f"[HybridReranker] Hybrid reranking encountered error ({e}). Using BM25 fallback.")
            return candidate_pool[:top_k]
