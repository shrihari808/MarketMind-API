"""
Google Gemini AI Engine Adapter.
Implements the LLMClient protocol using the official modern Google GenAI SDK (google-genai)
with native async streaming, Pydantic structured output, multimodal document analysis,
and batched text embeddings.
"""

import asyncio
import hashlib
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple, Type, TypeVar
from pydantic import BaseModel
from google import genai
from google.genai import types

from app.core.config import get_settings
from app.core.logging import logger
from app.domain.interfaces.llm import LLMClient, PDFCacheExpiredError

T = TypeVar("T", bound=BaseModel)

_GEMINI_VERSION_RE = re.compile(r"gemini-(\d+)(?:\.(\d+))?", re.IGNORECASE)


class GeminiLLMClient(LLMClient):
    """Concrete Google Gemini AI adapter using official modern google-genai SDK."""

    def __init__(
        self,
        model_name: Optional[str] = None,
        thinking_level: Optional[str] = None,
        timeout_ms: Optional[int] = None,
    ):
        settings = get_settings()
        self.api_key = settings.GEMINI_API_KEY
        self.model_name = model_name or settings.GEMINI_MODEL
        self.thinking_level = thinking_level if thinking_level is not None else settings.GEMINI_THINKING_LEVEL
        self.timeout_ms = timeout_ms if timeout_ms is not None else settings.GEMINI_TIMEOUT_MS
        self.embedding_model_name = settings.GEMINI_EMBEDDING_MODEL
        self._client: Optional[genai.Client] = None
        # In-memory deduplication registry:
        # (sha256(file_bytes), model_name, sha256(system_prompt or "")) -> (cache_name, monotonic_expires_at)
        self._pdf_cache_registry: Dict[Tuple[str, str, str], Tuple[str, float]] = {}

        if self.api_key:
            self._client = genai.Client(
                api_key=self.api_key,
                http_options=types.HttpOptions(timeout=self.timeout_ms),
            )
            resolved_thinking = self._resolve_thinking_level(self.model_name, self.thinking_level)
            logger.info(
                f"Gemini client initialized with model={self.model_name}, "
                f"thinking_level={resolved_thinking}, timeout_ms={self.timeout_ms}"
            )
        else:
            logger.warning("GEMINI_API_KEY not configured. Set it in .env to enable Gemini features.")

    @staticmethod
    def _parse_gemini_version(model_name: str) -> Optional[Tuple[int, int]]:
        """Extracts (major, minor) version tuple from a Gemini model identifier."""
        match = _GEMINI_VERSION_RE.search(model_name or "")
        if not match:
            return None
        major = int(match.group(1))
        minor = int(match.group(2)) if match.group(2) is not None else 0
        return (major, minor)

    @classmethod
    def _supports_sampling_params(cls, model_name: str) -> bool:
        """
        Gemini 3.5+ and Gemini 4.x models deprecate/ignore temperature, top_p, and top_k
        (and future releases return 400). Only pass temperature to older Gemini models.
        """
        version = cls._parse_gemini_version(model_name)
        if version is None:
            return False
        major, minor = version
        if major >= 4:
            return False
        if major == 3 and minor >= 5:
            return False
        return True

    @classmethod
    def _resolve_thinking_level(cls, model_name: str, requested_level: Optional[str]) -> Optional[str]:
        """
        Resolves and clamps thinking_level safely for the target Gemini model family:
        - Gemini 2.x: omitted (unsupported)
        - Gemini 4.x (e.g. gemini-4-hydrogen): low|medium|high|xhigh (clamps minimal -> low)
        - Gemini 3.8: low|medium|high (clamps minimal -> low, xhigh -> high)
        - Gemini 3.x (e.g. gemini-3.5-flash-lite): minimal|low|medium|high (clamps xhigh -> high)
        """
        if not requested_level or not requested_level.strip():
            return None

        level = requested_level.strip().lower()
        version = cls._parse_gemini_version(model_name)

        if version is not None and version[0] < 3:
            return None

        if version is not None and version[0] >= 4:
            if level == "minimal":
                logger.warning(
                    f"[GeminiLLMClient] thinking_level='minimal' is unsupported on '{model_name}'. "
                    f"Clamping to 'low'."
                )
                return "low"
            if level in {"low", "medium", "high", "xhigh"}:
                return level
            logger.warning(
                f"[GeminiLLMClient] Unrecognized thinking_level='{requested_level}' for '{model_name}'. "
                f"Falling back to 'medium'."
            )
            return "medium"

        # Gemini 3.x models
        if level == "xhigh":
            logger.warning(
                f"[GeminiLLMClient] thinking_level='xhigh' is unsupported on '{model_name}'. "
                f"Clamping to 'high'."
            )
            return "high"
        if level == "minimal" and version == (3, 8):
            logger.warning(
                f"[GeminiLLMClient] thinking_level='minimal' is unsupported on '{model_name}'. "
                f"Clamping to 'low'."
            )
            return "low"
        if level in {"minimal", "low", "medium", "high"}:
            return level

        logger.warning(
            f"[GeminiLLMClient] Unrecognized thinking_level='{requested_level}' for '{model_name}'. "
            f"Falling back to 'medium'."
        )
        return "medium"

    def _build_generation_config(
        self,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        response_mime_type: Optional[str] = None,
        response_schema: Optional[Type[BaseModel]] = None,
        cached_content: Optional[str] = None,
    ) -> types.GenerateContentConfig:
        """Builds a model-compatible GenerateContentConfig for Gemini 2.x/3.x/4.x."""
        config_kwargs: Dict[str, Any] = {}

        if cached_content:
            # Gemini API forbids setting system_instruction when cached_content is referenced
            config_kwargs["cached_content"] = cached_content
        elif system_prompt:
            config_kwargs["system_instruction"] = system_prompt
        if self._supports_sampling_params(self.model_name) and temperature is not None:
            config_kwargs["temperature"] = temperature
        if response_mime_type:
            config_kwargs["response_mime_type"] = response_mime_type
        if response_schema is not None:
            config_kwargs["response_schema"] = response_schema

        resolved_thinking = self._resolve_thinking_level(self.model_name, self.thinking_level)
        if resolved_thinking:
            config_kwargs["thinking_config"] = types.ThinkingConfig(
                thinking_level=resolved_thinking
            )

        return types.GenerateContentConfig(**config_kwargs)

    def clear_pdf_cache_registry(self) -> None:
        """Clears the in-memory PDF context cache deduplication registry."""
        self._pdf_cache_registry.clear()

    def _evict_cache_id(self, cache_id: str) -> None:
        """Removes any registry entries matching an expired or missing cache_id."""
        stale_keys = [k for k, (name, _) in self._pdf_cache_registry.items() if name == cache_id]
        for k in stale_keys:
            self._pdf_cache_registry.pop(k, None)

    async def aclose(self) -> None:
        """Closes underlying SDK async/sync HTTP clients and clears cached handles."""
        client = self._client
        self._client = None
        self.clear_pdf_cache_registry()
        if client is None:
            return
        try:
            aio_client = getattr(client, "aio", None)
            if aio_client is not None and hasattr(aio_client, "aclose"):
                await aio_client.aclose()
        except Exception as e:
            logger.debug(f"[GeminiLLMClient] Non-fatal aio.aclose error: {e}")
        try:
            if hasattr(client, "close"):
                client.close()
        except Exception as e:
            logger.debug(f"[GeminiLLMClient] Non-fatal client.close error: {e}")

    def _get_client(self) -> genai.Client:
        if self._client:
            return self._client
        settings = get_settings()
        if settings.GEMINI_API_KEY:
            self.api_key = settings.GEMINI_API_KEY
            self._client = genai.Client(
                api_key=self.api_key,
                http_options=types.HttpOptions(timeout=self.timeout_ms),
            )
            return self._client
        raise ValueError("GEMINI_API_KEY is required but not configured.")

    async def generate_stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None
    ) -> AsyncIterator[str]:
        """Streams generated tokens asynchronously using client.aio."""
        client = self._get_client()
        settings = get_settings()
        temp = temperature if temperature is not None else settings.LLM_TEMPERATURE
        config = self._build_generation_config(
            system_prompt=system_prompt,
            temperature=temp,
        )
        logger.debug(
            f"[GeminiLLMClient] Initiating stream with model={self.model_name}, "
            f"thinking={self._resolve_thinking_level(self.model_name, self.thinking_level)}, "
            f"prompt_len={len(prompt)}"
        )

        stream = await client.aio.models.generate_content_stream(
            model=self.model_name,
            contents=prompt,
            config=config,
        )

        token_count = 0
        async for chunk in stream:
            if chunk.text:
                token_count += 1
                yield chunk.text
                await asyncio.sleep(0)

        logger.debug(f"[GeminiLLMClient] Stream completed. Yielded {token_count} chunks.")

    async def generate_text(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None
    ) -> str:
        """Generates a complete textual response."""
        client = self._get_client()
        settings = get_settings()
        temp = temperature if temperature is not None else settings.LLM_TEMPERATURE
        config = self._build_generation_config(
            system_prompt=system_prompt,
            temperature=temp,
        )
        logger.debug(
            f"[GeminiLLMClient] Generating text with model={self.model_name}, "
            f"thinking={self._resolve_thinking_level(self.model_name, self.thinking_level)}, "
            f"prompt_len={len(prompt)}"
        )

        response = await client.aio.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config=config,
        )

        text_out = response.text or ""
        logger.debug(f"[GeminiLLMClient] Generated {len(text_out)} chars of text response.")
        return text_out

    async def generate_structured(
        self,
        prompt: str,
        response_schema: Type[T],
        system_prompt: Optional[str] = None
    ) -> T:
        """Generates a structured output adhering strictly to the provided Pydantic model."""
        client = self._get_client()
        logger.debug(
            f"[GeminiLLMClient] Generating structured output for schema={response_schema.__name__}, "
            f"model={self.model_name}, thinking={self._resolve_thinking_level(self.model_name, self.thinking_level)}"
        )

        config = self._build_generation_config(
            system_prompt=system_prompt,
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=response_schema,
        )

        response = await client.aio.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config=config,
        )

        # Use native parsed model if available, otherwise validate json string
        if response.parsed and isinstance(response.parsed, response_schema):
            return response.parsed
        return response_schema.model_validate_json(response.text)

    async def generate_multimodal_stream(
        self,
        prompt: str,
        file_bytes: bytes,
        mime_type: str = "application/pdf",
        system_prompt: Optional[str] = None
    ) -> AsyncIterator[str]:
        """
        Streams analysis directly from a multimodal file (e.g. PDF) exploiting Gemini's
        native 1M+ token context window.
        """
        client = self._get_client()
        logger.info(
            f"[GeminiLLMClient] Starting multimodal stream for {len(file_bytes):,} bytes ({mime_type}) "
            f"with model={self.model_name}, thinking={self._resolve_thinking_level(self.model_name, self.thinking_level)}"
        )

        part = types.Part.from_bytes(data=file_bytes, mime_type=mime_type)

        config = self._build_generation_config(
            system_prompt=system_prompt,
        )

        stream = await client.aio.models.generate_content_stream(
            model=self.model_name,
            contents=[part, prompt],
            config=config,
        )

        chunk_count = 0
        async for chunk in stream:
            if chunk.text:
                chunk_count += 1
                yield chunk.text
                await asyncio.sleep(0)

        logger.info(f"[GeminiLLMClient] Multimodal stream completed ({chunk_count} chunks generated).")

    async def get_or_create_pdf_cache(
        self,
        file_bytes: bytes,
        mime_type: str = "application/pdf",
        system_prompt: Optional[str] = None,
        ttl_seconds: Optional[int] = None,
        display_name: Optional[str] = None,
    ) -> Optional[str]:
        """
        Creates or reuses a Gemini server-side CachedContent handle for a PDF payload.
        Returns None cleanly when disabled, below minimum size threshold, or on any creation error.
        """
        settings = get_settings()
        if not settings.PDF_CONTEXT_CACHE_ENABLED or not file_bytes:
            return None
        if len(file_bytes) < settings.PDF_CONTEXT_CACHE_MIN_BYTES:
            logger.debug(
                f"[GeminiLLMClient] Skipping PDF context cache: {len(file_bytes):,} bytes "
                f"< min {settings.PDF_CONTEXT_CACHE_MIN_BYTES:,} bytes."
            )
            return None

        file_hash = hashlib.sha256(file_bytes).hexdigest()
        sys_hash = hashlib.sha256((system_prompt or "").encode("utf-8")).hexdigest()
        reg_key = (file_hash, self.model_name, sys_hash)

        existing = self._pdf_cache_registry.get(reg_key)
        if existing is not None:
            cached_name, expires_at = existing
            if expires_at > time.monotonic() + 30.0:
                logger.debug(f"[GeminiLLMClient] Reusing server-side PDF context cache: {cached_name}")
                return cached_name
            self._pdf_cache_registry.pop(reg_key, None)

        try:
            client = self._get_client()
            pdf_part = types.Part.from_bytes(data=file_bytes, mime_type=mime_type)
            ttl = max(1, int(ttl_seconds if ttl_seconds is not None else settings.PDF_CONTEXT_CACHE_TTL_SECONDS))

            cache_cfg_kwargs: Dict[str, Any] = {
                "contents": [pdf_part],
                "ttl": f"{ttl}s",
            }
            if system_prompt:
                cache_cfg_kwargs["system_instruction"] = system_prompt
            if display_name and display_name.strip():
                cache_cfg_kwargs["display_name"] = display_name.strip()[:128]

            cached_content = await client.aio.caches.create(
                model=self.model_name,
                config=types.CreateCachedContentConfig(**cache_cfg_kwargs),
            )
            cache_name = getattr(cached_content, "name", None)
            if not cache_name:
                logger.warning("[GeminiLLMClient] caches.create returned empty cache name; falling back inline.")
                return None

            self._pdf_cache_registry[reg_key] = (cache_name, time.monotonic() + ttl)
            logger.info(
                f"[GeminiLLMClient] Created server-side PDF context cache '{cache_name}' "
                f"({len(file_bytes):,} bytes, ttl={ttl}s)."
            )
            return cache_name
        except Exception as exc:
            logger.warning(
                f"[GeminiLLMClient] Server-side PDF context cache creation failed ({exc}); "
                f"falling back to inline multimodal bytes."
            )
            return None

    @staticmethod
    def _is_cache_expired_exception(exc: Exception) -> bool:
        msg = str(exc).lower()
        code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
        if code == 404:
            return True
        if code == 403 and ("cache" in msg or "cachedcontent" in msg or "cached_content" in msg):
            return True
        if any(marker in msg for marker in ("404", "not_found", "not found", "expired")):
            return True
        if ("cachedcontent" in msg or "cached_content" in msg) and any(
            marker in msg for marker in ("invalid", "missing", "permission_denied", "403", "not exist")
        ):
            return True
        return False

    async def generate_cached_multimodal_stream(
        self,
        prompt: str,
        cache_id: str,
    ) -> AsyncIterator[str]:
        """
        Streams analysis using a Gemini server-side CachedContent handle.
        Raises PDFCacheExpiredError (and evicts cache_id) if the cache is missing or expired.
        """
        client = self._get_client()
        config = self._build_generation_config(cached_content=cache_id)
        logger.info(
            f"[GeminiLLMClient] Starting cached multimodal stream with cache_id={cache_id}, "
            f"model={self.model_name}, thinking={self._resolve_thinking_level(self.model_name, self.thinking_level)}"
        )

        try:
            stream = await client.aio.models.generate_content_stream(
                model=self.model_name,
                contents=prompt,
                config=config,
            )
            chunk_count = 0
            async for chunk in stream:
                if chunk.text:
                    chunk_count += 1
                    yield chunk.text
                    await asyncio.sleep(0)
            logger.info(f"[GeminiLLMClient] Cached multimodal stream completed ({chunk_count} chunks generated).")
        except Exception as exc:
            if self._is_cache_expired_exception(exc):
                self._evict_cache_id(cache_id)
                raise PDFCacheExpiredError(str(exc)) from exc
            raise

    async def get_embeddings(
        self,
        texts: List[str],
        batch_size: Optional[int] = None,
        task_type: Optional[str] = None,
        title: Optional[str] = None,
    ) -> List[List[float]]:
        """
        Generates embeddings using Gemini embedding model with configurable batching and task type.
        """
        client = self._get_client()
        if not texts:
            return []

        settings = get_settings()
        effective_batch_size = max(1, batch_size or settings.EMBEDDING_BATCH_SIZE)
        total_texts = len(texts)
        total_batches = (total_texts + effective_batch_size - 1) // effective_batch_size
        logger.info(
            f"[GeminiLLMClient] Generating embeddings for {total_texts} texts "
            f"across {total_batches} batch(es) (batch_size={effective_batch_size})."
        )

        embed_cfg_kwargs: Dict[str, Any] = {"output_dimensionality": 768}
        if task_type and task_type.strip():
            embed_cfg_kwargs["task_type"] = task_type.strip()
        if title and title.strip() and embed_cfg_kwargs.get("task_type") == "RETRIEVAL_DOCUMENT":
            embed_cfg_kwargs["title"] = title.strip()[:256]
        embed_config = types.EmbedContentConfig(**embed_cfg_kwargs)

        all_embeddings: List[List[float]] = []

        for b_idx in range(0, total_texts, effective_batch_size):
            batch = texts[b_idx:b_idx + effective_batch_size]
            logger.debug(f"[GeminiLLMClient] Embedding batch {b_idx // effective_batch_size + 1}/{total_batches} ({len(batch)} texts)...")

            model_to_use = self.embedding_model_name
            if "text-embedding-004" in model_to_use:
                model_to_use = "gemini-embedding-001"

            try:
                response = await client.aio.models.embed_content(
                    model=model_to_use,
                    contents=batch,
                    config=embed_config
                )
            except Exception as e:
                if model_to_use != "gemini-embedding-001":
                    logger.warning(f"[GeminiLLMClient] Model '{model_to_use}' failed ({e}). Falling back to 'gemini-embedding-001'.")
                    response = await client.aio.models.embed_content(
                        model="gemini-embedding-001",
                        contents=batch,
                        config=embed_config
                    )
                else:
                    raise e

            if response and response.embeddings:
                for emb in response.embeddings:
                    if emb.values:
                        all_embeddings.append(list(emb.values))

        logger.info(f"[GeminiLLMClient] Successfully generated {len(all_embeddings)} embedding vector(s).")
        return all_embeddings
