"""
LanceDB Embedded Vector Store Adapter.
Provides zero-cost, memory-efficient vector storage and nearest-neighbor search
using LanceDB (embedded Apache Arrow columnar format).
Supports semantic news caching and historical document filing archives.
"""

import os
import re
import time
import inspect
import hashlib
import asyncio
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any, Optional

import lancedb
from lancedb.index import FTS
from lancedb.rerankers import RRFReranker
from app.core.chunking import chunk_text_structural
from app.core.config import get_settings
from app.core.logging import logger
from app.domain.interfaces.vector_store import VectorStore
from app.domain.interfaces.llm import LLMClient
from app.domain.schemas.rag import ScrapedDocument, SourceCitation
from app.infrastructure.llm.gemini import GeminiLLMClient
from app.infrastructure.market.yfinance_client import YFinanceMarketClient


class LanceVectorStore(VectorStore):
    """
    Embedded vector store running in-process with minimal RAM footprint (<30 MB).
    Stores vectors in local memory or persistent directory using Apache Arrow.
    Provides semantic news caching and historical filings vault search.
    """

    NEWS_CACHE_TABLE = "market_news_cache"
    FILINGS_VAULT_TABLE = "filings_vault"
    VAULT_REGISTRY_TABLE = "vault_registry"

    def __init__(self, llm_client: Optional[LLMClient] = None, db_uri: Optional[str] = None):
        settings = get_settings()
        self.db_uri = db_uri or settings.LANCEDB_URI
        os.makedirs(self.db_uri, exist_ok=True)
        self.db = lancedb.connect(self.db_uri)
        self.llm_client = llm_client or GeminiLLMClient()
        logger.info(f"[LanceVectorStore] Initialized at: {self.db_uri}")

    def _get_table_names(self) -> List[str]:
        """Safely retrieves list of table names across LanceDB versions."""
        try:
            res = self.db.list_tables()
            if hasattr(res, "tables"):
                return res.tables
            if isinstance(res, list):
                return res
            return list(res)
        except Exception:
            try:
                return self.db.table_names()
            except Exception:
                return []

    @staticmethod
    def _sanitize(value: Optional[str]) -> str:
        """Sanitizes user input to prevent SQL injection in LanceDB where clauses."""
        if value is None:
            return ""
        return re.sub(r"['\"\\]", "", str(value)).strip()

    @classmethod
    def _expand_ticker_aliases(cls, ticker: Optional[str]) -> List[str]:
        """Expands a ticker to include its canonical symbol and all legacy/demerged aliases."""
        if not ticker or not ticker.strip():
            return []
        clean_t = cls._sanitize(ticker).upper()
        if not clean_t:
            return []
        aliases_map = YFinanceMarketClient.TICKER_ALIASES
        canonical = aliases_map.get(clean_t, clean_t)
        candidates = [clean_t, canonical]
        for alias_key, alias_val in aliases_map.items():
            if alias_val == canonical:
                candidates.append(alias_key)
        seen = set()
        expanded: List[str] = []
        for sym in candidates:
            if sym and sym not in seen:
                seen.add(sym)
                expanded.append(sym)
        return expanded

    @staticmethod
    def _deduplicate_by_id(records: List[Dict[str, Any]], id_field: str = "id") -> List[Dict[str, Any]]:
        """Deduplicates records by primary key before merge_insert."""
        deduped: Dict[Any, Dict[str, Any]] = {}
        for rec in records:
            key = rec.get(id_field)
            if key is not None:
                deduped[key] = rec
        return list(deduped.values())

    @staticmethod
    def _is_valid_vector(vec: Any) -> bool:
        """Returns True if vec is a non-empty sequence of numeric values."""
        return isinstance(vec, (list, tuple)) and len(vec) > 0

    @staticmethod
    def _is_vector_schema_compatible(tbl: Any, expected_dim: int) -> bool:
        """Checks whether a LanceDB table has a fixed-size 'vector' column matching expected_dim."""
        if expected_dim <= 0:
            return False
        try:
            schema = tbl.schema
            if "vector" not in schema.names:
                return False
            vec_field = schema.field("vector")
            vec_type = vec_field.type
            list_size = getattr(vec_type, "list_size", None)
            if list_size is None or int(list_size) != expected_dim:
                return False
            return True
        except Exception:
            return False

    @staticmethod
    def _optimize_table(tbl: Any, older_than_hours: int = 1) -> None:
        """Runs non-fatal LanceDB compaction and version cleanup."""
        try:
            tbl.optimize(cleanup_older_than=timedelta(hours=older_than_hours))
        except Exception as e:
            logger.debug(f"[LanceVectorStore] Non-fatal table optimize skipped: {e}")

    @staticmethod
    def _has_fts_index(tbl: Any, column: str = "text") -> bool:
        """Checks whether an FTS index already exists on the target column."""
        try:
            for idx in tbl.list_indices():
                idx_type = str(getattr(idx, "index_type", "")).upper()
                cols = list(getattr(idx, "columns", []) or [])
                if idx_type == "FTS" and column in cols:
                    return True
        except Exception:
            pass
        return False

    def _ensure_filings_fts_index(self, tbl: Any) -> None:
        """Creates or replaces the native LanceDB FTS index on the 'text' column."""
        try:
            tbl.create_index(
                "text",
                config=FTS(language="English", stem=True, remove_stop_words=True),
                replace=True,
            )
        except Exception as e:
            logger.debug(f"[LanceVectorStore] create_index(FTS) fallback ({e}); trying create_fts_index.")
            try:
                tbl.create_fts_index("text", replace=True)
            except Exception as e2:
                logger.warning(f"[LanceVectorStore] Could not create FTS index on filings_vault: {e2}")

    async def _get_embeddings_compat(
        self,
        texts: List[str],
        task_type: Optional[str] = None,
        title: Optional[str] = None,
    ) -> List[List[float]]:
        """Calls llm_client.get_embeddings passing task_type/title only if accepted by its signature."""
        sig = inspect.signature(self.llm_client.get_embeddings)
        params = sig.parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: Dict[str, Any] = {}
        if task_type and ("task_type" in params or has_var_kw):
            kwargs["task_type"] = task_type
        if title and ("title" in params or has_var_kw):
            kwargs["title"] = title
        return await self.llm_client.get_embeddings(texts, **kwargs)

    def _chunk_text(self, text: str, chunk_size: int = 800, overlap: int = 150) -> List[str]:
        """Structure- and table-aware character text chunker with overlap."""
        return chunk_text_structural(
            text,
            chunk_size=chunk_size,
            overlap=overlap,
            unit="chars",
        )

    # --- Standard VectorStore Interface Methods ---

    async def add_documents(
        self,
        documents: List[ScrapedDocument],
        collection_name: str
    ) -> int:
        """Chunks, embeds, and upserts documents in LanceDB table."""
        if not documents:
            return 0

        raw_chunks: List[Dict[str, Any]] = []
        texts_to_embed: List[str] = []

        for doc in documents:
            if not doc.content:
                continue
            chunks = self._chunk_text(doc.content)
            for idx, chunk in enumerate(chunks):
                chunk_id = hashlib.md5(f"{doc.url}_{idx}_{chunk[:30]}".encode()).hexdigest()
                raw_chunks.append({
                    "id": chunk_id,
                    "text": str(chunk),
                    "url": str(doc.url or ""),
                    "title": str(doc.title or "Untitled"),
                })
                texts_to_embed.append(chunk)

        if not texts_to_embed:
            return 0

        vectors = await self._get_embeddings_compat(texts_to_embed, task_type="RETRIEVAL_DOCUMENT")
        if not vectors or len(vectors) != len(texts_to_embed):
            vectors = [[0.0] * 768 for _ in texts_to_embed]

        for item, vec in zip(raw_chunks, vectors):
            item["vector"] = vec

        records = self._deduplicate_by_id(raw_chunks, "id")

        def _sync_write():
            table_names = self._get_table_names()
            if collection_name in table_names:
                table = self.db.open_table(collection_name)
                table.merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(records)
            else:
                table = self.db.create_table(collection_name, data=records)
            return len(records)

        count = await asyncio.to_thread(_sync_write)
        logger.info(f"[LanceVectorStore] Added/upserted {count} chunks to collection '{collection_name}'")
        return count

    async def query_similar(
        self,
        query: str,
        collection_name: str,
        top_k: int = 5
    ) -> List[Dict[str, Any]]:
        """Queries nearest neighbors using query embedding vector."""
        def _sync_query(query_vec: List[float]):
            table_names = self._get_table_names()
            if collection_name not in table_names:
                logger.warning(f"[LanceVectorStore] Table '{collection_name}' does not exist.")
                return []

            table = self.db.open_table(collection_name)
            results = table.search(query_vec).metric("cosine").limit(top_k).to_list()
            return results

        query_vectors = await self._get_embeddings_compat([query], task_type="RETRIEVAL_QUERY")
        query_vec = query_vectors[0] if query_vectors else [0.0] * 768

        return await asyncio.to_thread(_sync_query, query_vec)

    async def delete_collection(self, collection_name: str) -> bool:
        """Drops a collection table from LanceDB."""
        def _sync_drop():
            table_names = self._get_table_names()
            if collection_name in table_names:
                self.db.drop_table(collection_name)
                return True
            return False

        return await asyncio.to_thread(_sync_drop)

    # --- Feature 1: Semantic News Cache Methods ---

    async def add_news_passages(
        self,
        passages: List[Dict[str, Any]],
        ticker: Optional[str] = None,
        query_intent: Optional[str] = None,
        ttl_hours: Optional[float] = None,
    ) -> int:
        """
        Embeds and upserts verified news passage chunks into the semantic news cache,
        pruning expired entries and compacting table versions.
        Each passage dict contains: text, url, title, domain, snippet.
        """
        if not passages:
            return 0

        valid_passages = [p for p in passages if p.get("text")]
        if not valid_passages:
            return 0

        settings = get_settings()
        clean_ticker = self._sanitize(ticker).upper() if ticker else ""
        clean_intent = self._sanitize(query_intent).lower() if query_intent else ""
        current_time = time.time()
        iso_now = datetime.now(timezone.utc).isoformat()
        eff_ttl_hours = ttl_hours if ttl_hours is not None else settings.SEMANTIC_CACHE_TTL_HOURS

        texts_to_embed = [str(p["text"]) for p in valid_passages]

        try:
            vectors = await self._get_embeddings_compat(texts_to_embed, task_type="RETRIEVAL_DOCUMENT")
        except Exception as e:
            logger.warning(f"[LanceVectorStore] Failed to generate embeddings for news cache: {e}")
            return 0

        if len(vectors) != len(texts_to_embed):
            return 0

        # Validate non-empty uniform embedding vectors before writing
        valid_pairs = [(p, list(vec)) for p, vec in zip(valid_passages, vectors) if self._is_valid_vector(vec)]
        if not valid_pairs:
            logger.warning("[LanceVectorStore] Skipping news cache write: no valid non-empty embedding vectors.")
            return 0
        expected_dim = len(valid_pairs[0][1])
        valid_pairs = [(p, vec) for p, vec in valid_pairs if len(vec) == expected_dim]
        if not valid_pairs:
            return 0

        raw_records: List[Dict[str, Any]] = []
        for p, vec in valid_pairs:
            text = str(p.get("text") or "")
            url = str(p.get("url") or "")
            title = str(p.get("title") or "Market News")
            domain = str(p.get("domain") or "")
            chunk_hash = hashlib.sha256(f"{url}_{text[:80]}".encode()).hexdigest()[:16]
            raw_records.append({
                "id": chunk_hash,
                "text": text,
                "url": url,
                "title": title,
                "domain": domain,
                "ticker": clean_ticker,
                "query_intent": clean_intent,
                "timestamp": current_time,
                "created_at": iso_now,
                "vector": vec,
            })

        records = self._deduplicate_by_id(raw_records, "id")

        def _sync_write_cache():
            tables = self._get_table_names()
            if self.NEWS_CACHE_TABLE in tables:
                tbl = self.db.open_table(self.NEWS_CACHE_TABLE)
                if not self._is_vector_schema_compatible(tbl, expected_dim):
                    logger.warning(
                        f"[LanceVectorStore] Legacy/incompatible '{self.NEWS_CACHE_TABLE}' vector schema detected "
                        f"(expected fixed dim={expected_dim}). Recreating ephemeral cache table."
                    )
                    self.db.drop_table(self.NEWS_CACHE_TABLE)
                    tbl = self.db.create_table(self.NEWS_CACHE_TABLE, data=records)
                else:
                    if "query_intent" not in tbl.schema.names:
                        tbl.add_columns({"query_intent": "cast('' as string)"})
                    try:
                        tbl.merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(records)
                    except Exception as e:
                        err_msg = str(e).lower()
                        if "vector" in err_msg or "schema" in err_msg or "variable length" in err_msg:
                            logger.warning(
                                f"[LanceVectorStore] Recovering '{self.NEWS_CACHE_TABLE}' after schema/vector "
                                f"merge_insert error ({e}); recreating ephemeral cache table."
                            )
                            self.db.drop_table(self.NEWS_CACHE_TABLE)
                            tbl = self.db.create_table(self.NEWS_CACHE_TABLE, data=records)
                        else:
                            raise
            else:
                tbl = self.db.create_table(self.NEWS_CACHE_TABLE, data=records)

            if eff_ttl_hours is not None and eff_ttl_hours > 0:
                cutoff = current_time - (float(eff_ttl_hours) * 3600.0)
                try:
                    tbl.delete(f"timestamp < {cutoff}")
                except Exception as e:
                    logger.debug(f"[LanceVectorStore] Expired news prune skipped: {e}")

            self._optimize_table(tbl, older_than_hours=1)
            return len(records)

        inserted = await asyncio.to_thread(_sync_write_cache)
        logger.info(
            f"[LanceVectorStore] Cached {inserted} news passage(s) "
            f"(ticker='{clean_ticker}', intent='{clean_intent}')."
        )
        return inserted

    async def prune_expired_news(self, max_age_hours: Optional[float] = None) -> int:
        """Deletes expired news cache rows older than max_age_hours and optimizes storage."""
        settings = get_settings()
        eff_hours = float(max_age_hours) if max_age_hours is not None else float(settings.SEMANTIC_CACHE_TTL_HOURS)
        cutoff = time.time() - (eff_hours * 3600.0)

        def _sync_prune() -> int:
            tables = self._get_table_names()
            if self.NEWS_CACHE_TABLE not in tables:
                return 0
            tbl = self.db.open_table(self.NEWS_CACHE_TABLE)
            try:
                expired_count = int(tbl.count_rows(filter=f"timestamp < {cutoff}"))
            except Exception:
                rows = tbl.to_arrow().to_pylist()
                expired_count = sum(1 for r in rows if float(r.get("timestamp") or 0.0) < cutoff)
            if expired_count > 0:
                tbl.delete(f"timestamp < {cutoff}")
            self._optimize_table(tbl, older_than_hours=1)
            return expired_count

        pruned = await asyncio.to_thread(_sync_prune)
        logger.info(f"[LanceVectorStore] Pruned {pruned} expired news cache row(s) (max_age_hours={eff_hours}).")
        return pruned

    async def query_news_cache(
        self,
        query: str,
        min_timestamp: float,
        ticker: Optional[str] = None,
        top_k: int = 5,
        max_distance: float = 0.10,
        query_intent: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Queries semantic news cache for fresh, highly similar passages scoped by ticker aliases and intent.
        max_distance = 0.10 corresponds to cosine similarity >= 0.90.
        """
        def _sync_query(query_vec: List[float]):
            tables = self._get_table_names()
            if self.NEWS_CACHE_TABLE not in tables:
                return []

            tbl = self.db.open_table(self.NEWS_CACHE_TABLE)
            if not self._is_valid_vector(query_vec) or not self._is_vector_schema_compatible(tbl, len(query_vec)):
                logger.warning(
                    f"[LanceVectorStore] Skipping semantic cache lookup: '{self.NEWS_CACHE_TABLE}' "
                    f"has missing or incompatible vector schema (expected dim={len(query_vec) if self._is_valid_vector(query_vec) else 0})."
                )
                return []
            expanded_tickers = self._expand_ticker_aliases(ticker)
            clean_intent = self._sanitize(query_intent).lower() if query_intent else ""

            # Filter by freshness, ticker aliases, and query_intent
            where_sql = f"timestamp >= {min_timestamp}"
            if expanded_tickers:
                in_list = ", ".join(f"'{t}'" for t in expanded_tickers)
                where_sql += f" AND (ticker IN ({in_list}) OR ticker = '')"
            if clean_intent and "query_intent" in tbl.schema.names:
                where_sql += f" AND (query_intent = '{clean_intent}' OR query_intent = '')"

            try:
                results = tbl.search(query_vec).metric("cosine").where(where_sql).limit(top_k * 2).to_list()
            except Exception as e:
                logger.warning(f"[LanceVectorStore] Query news cache failed ({e}). Falling back to unconstrained search.")
                results = tbl.search(query_vec).metric("cosine").limit(top_k).to_list()

            # Filter by similarity threshold
            filtered = []
            seen_texts = set()
            for r in results:
                dist = r.get("_distance", 1.0)
                if dist <= max_distance:
                    snippet_key = r.get("text", "")[:60]
                    if snippet_key not in seen_texts:
                        seen_texts.add(snippet_key)
                        r["score"] = round(max(0.0, 1.0 - dist), 4)
                        filtered.append(r)
                if len(filtered) >= top_k:
                    break
            return filtered

        try:
            vectors = await self._get_embeddings_compat([query], task_type="RETRIEVAL_QUERY")
            if not vectors:
                return []
            return await asyncio.to_thread(_sync_query, vectors[0])
        except Exception as e:
            logger.warning(f"[LanceVectorStore] News cache lookup exception: {e}")
            return []

    # --- Feature 2: Historical Document Vault Methods ---

    async def add_filing_chunks(
        self,
        chunks: List[Dict[str, Any]],
        metadata: Dict[str, Any]
    ) -> int:
        """
        Embeds and upserts multi-page filing/document chunks into the filings vault
        and builds/refreshes the native LanceDB FTS index for hybrid retrieval.
        Also records the document registration in vault_registry.
        """
        if not chunks:
            return 0

        valid_chunks = [c for c in chunks if c.get("text")]
        if not valid_chunks:
            return 0

        doc_id = str(metadata["doc_id"])
        ticker = self._sanitize(metadata.get("ticker") or "").upper()
        title = str(metadata.get("title") or "Corporate Filing")
        doc_type = self._sanitize(metadata.get("doc_type") or "general") or "general"
        fiscal_year = int(metadata.get("fiscal_year") or 0)
        quarter = self._sanitize(metadata.get("quarter") or "").upper()
        file_name = str(metadata.get("file_name") or "")
        iso_now = datetime.now(timezone.utc).isoformat()

        texts_to_embed = [str(c["text"]) for c in valid_chunks]
        vectors = await self._get_embeddings_compat(
            texts_to_embed,
            task_type="RETRIEVAL_DOCUMENT",
            title=title,
        )
        if len(vectors) != len(texts_to_embed):
            raise ValueError("Embedding count mismatch while indexing document vault.")

        raw_records: List[Dict[str, Any]] = []
        for idx, (chunk, vec) in enumerate(zip(valid_chunks, vectors)):
            raw_records.append({
                "id": f"{doc_id}_{idx}",
                "doc_id": doc_id,
                "ticker": ticker,
                "title": title,
                "doc_type": doc_type,
                "fiscal_year": fiscal_year,
                "quarter": quarter,
                "page_number": int(chunk.get("page_number") or 1),
                "file_name": file_name,
                "text": str(chunk.get("text") or ""),
                "vector": vec,
                "created_at": iso_now,
            })

        records = self._deduplicate_by_id(raw_records, "id")

        registry_record = [{
            "doc_id": doc_id,
            "ticker": ticker,
            "title": title,
            "doc_type": doc_type,
            "fiscal_year": fiscal_year,
            "quarter": quarter,
            "file_name": file_name,
            "total_chunks": len(records),
            "created_at": iso_now,
        }]

        def _sync_write_vault():
            tables = self._get_table_names()
            # 1. Upsert chunk vectors & refresh FTS index
            if self.FILINGS_VAULT_TABLE in tables:
                vault_tbl = self.db.open_table(self.FILINGS_VAULT_TABLE)
                vault_tbl.merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(records)
            else:
                vault_tbl = self.db.create_table(self.FILINGS_VAULT_TABLE, data=records)

            self._ensure_filings_fts_index(vault_tbl)
            self._optimize_table(vault_tbl, older_than_hours=1)

            # 2. Upsert document registry metadata
            if self.VAULT_REGISTRY_TABLE in tables:
                reg_tbl = self.db.open_table(self.VAULT_REGISTRY_TABLE)
                reg_tbl.merge_insert("doc_id").when_matched_update_all().when_not_matched_insert_all().execute(registry_record)
            else:
                self.db.create_table(self.VAULT_REGISTRY_TABLE, data=registry_record)

            return len(records)

        inserted = await asyncio.to_thread(_sync_write_vault)
        logger.info(f"[LanceVectorStore] Indexed {inserted} chunks for document '{title}' (doc_id={doc_id}).")
        return inserted

    async def query_filings(
        self,
        query: str,
        ticker: Optional[str] = None,
        doc_type: Optional[str] = None,
        fiscal_year: Optional[int] = None,
        top_k: int = 6
    ) -> List[Dict[str, Any]]:
        """
        Executes native LanceDB Hybrid Search (dense cosine + FTS BM25 via RRFReranker)
        over the historical filings vault with ticker alias expansion and metadata filters.
        """
        def _sync_query_vault(query_vec: List[float]):
            tables = self._get_table_names()
            if self.FILINGS_VAULT_TABLE not in tables:
                logger.info("[LanceVectorStore] Filings vault table is empty.")
                return []

            tbl = self.db.open_table(self.FILINGS_VAULT_TABLE)
            if not self._has_fts_index(tbl, "text"):
                self._ensure_filings_fts_index(tbl)

            conds = []
            expanded_tickers = self._expand_ticker_aliases(ticker)
            if expanded_tickers:
                in_list = ", ".join(f"'{t}'" for t in expanded_tickers)
                conds.append(f"ticker IN ({in_list})")
            if doc_type and doc_type.strip():
                clean_dt = self._sanitize(doc_type)
                conds.append(f"doc_type = '{clean_dt}'")
            if fiscal_year and fiscal_year > 0:
                conds.append(f"fiscal_year = {fiscal_year}")

            where_sql = " AND ".join(conds) if conds else None
            logger.debug(f"[LanceVectorStore] Vault query where clause: {where_sql}")

            results: List[Dict[str, Any]] = []
            used_hybrid = False
            if query and query.strip():
                try:
                    hybrid_builder = (
                        tbl.search(query_type="hybrid", vector_column_name="vector", fts_columns="text")
                        .vector(query_vec)
                        .text(query)
                    )
                    if where_sql:
                        hybrid_builder = hybrid_builder.where(where_sql)
                    results = hybrid_builder.rerank(RRFReranker()).limit(top_k).to_list()
                    used_hybrid = True
                except Exception as e:
                    logger.warning(f"[LanceVectorStore] Hybrid vault search failed ({e}). Falling back to vector search.")

            if not used_hybrid:
                try:
                    search_builder = tbl.search(query_vec).metric("cosine")
                    if where_sql:
                        search_builder = search_builder.where(where_sql)
                    results = search_builder.limit(top_k).to_list()
                except Exception as e:
                    logger.warning(f"[LanceVectorStore] Filtered vault search failed ({e}). Falling back to unfiltered search.")
                    results = tbl.search(query_vec).metric("cosine").limit(top_k).to_list()

            for r in results:
                if "_relevance_score" in r and r["_relevance_score"] is not None:
                    r["score"] = round(min(1.0, max(0.0, float(r["_relevance_score"]) * 30.5)), 4)
                else:
                    dist = r.get("_distance", 1.0)
                    r["score"] = round(max(0.0, 1.0 - dist), 4)

            return results

        vectors = await self._get_embeddings_compat([query], task_type="RETRIEVAL_QUERY")
        if not vectors:
            return []

        return await asyncio.to_thread(_sync_query_vault, vectors[0])

    async def list_vault_documents(self, ticker: Optional[str] = None) -> List[Dict[str, Any]]:
        """Lists all registered filings/documents in the vault."""
        def _sync_list():
            tables = self._get_table_names()
            if self.VAULT_REGISTRY_TABLE not in tables:
                return []

            reg_tbl = self.db.open_table(self.VAULT_REGISTRY_TABLE)
            clean_t = self._sanitize(ticker).upper() if ticker else None

            docs = reg_tbl.to_arrow().to_pylist()
            if clean_t:
                return [d for d in docs if (d.get("ticker") or "").upper() == clean_t]
            return docs

        return await asyncio.to_thread(_sync_list)

    async def delete_vault_document(self, doc_id: str) -> bool:
        """Deletes a document and all its indexed vector chunks from the vault."""
        clean_id = self._sanitize(doc_id)

        def _sync_delete():
            tables = self._get_table_names()
            if self.FILINGS_VAULT_TABLE in tables:
                vault_tbl = self.db.open_table(self.FILINGS_VAULT_TABLE)
                vault_tbl.delete(f"doc_id = '{clean_id}'")

            if self.VAULT_REGISTRY_TABLE in tables:
                reg_tbl = self.db.open_table(self.VAULT_REGISTRY_TABLE)
                reg_tbl.delete(f"doc_id = '{clean_id}'")
            return True

        return await asyncio.to_thread(_sync_delete)

    async def delete_vault_ticker(self, ticker: str) -> bool:
        """Deletes all filings and vector chunks for a specific company ticker."""
        clean_t = self._sanitize(ticker).upper()

        def _sync_delete_ticker():
            tables = self._get_table_names()
            if self.FILINGS_VAULT_TABLE in tables:
                vault_tbl = self.db.open_table(self.FILINGS_VAULT_TABLE)
                vault_tbl.delete(f"ticker = '{clean_t}'")

            if self.VAULT_REGISTRY_TABLE in tables:
                reg_tbl = self.db.open_table(self.VAULT_REGISTRY_TABLE)
                reg_tbl.delete(f"ticker = '{clean_t}'")
            return True

        return await asyncio.to_thread(_sync_delete_ticker)
