"""
LLM Client Interface.
Defines contracts for streaming, structured output generation, and multimodal analysis.
"""

from abc import ABC, abstractmethod
from typing import AsyncIterator, Optional, Type, TypeVar, List
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class PDFCacheExpiredError(Exception):
    """Raised when a referenced Gemini server-side CachedContent is expired or missing."""


class LLMClient(ABC):
    """Abstract Base Class for Large Language Model operations."""

    @abstractmethod
    async def generate_stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None
    ) -> AsyncIterator[str]:
        """Streams generated tokens asynchronously."""
        pass

    @abstractmethod
    async def generate_text(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None
    ) -> str:
        """Generates a complete textual response."""
        pass

    @abstractmethod
    async def generate_structured(
        self,
        prompt: str,
        response_schema: Type[T],
        system_prompt: Optional[str] = None
    ) -> T:
        """Generates a strictly validated response adhering to a Pydantic schema."""
        pass

    @abstractmethod
    async def generate_multimodal_stream(
        self,
        prompt: str,
        file_bytes: bytes,
        mime_type: str = "application/pdf",
        system_prompt: Optional[str] = None
    ) -> AsyncIterator[str]:
        """Streams analysis directly from a multimodal file (e.g., PDF or image)."""
        pass

    @abstractmethod
    async def get_embeddings(
        self,
        texts: List[str],
        batch_size: Optional[int] = None,
        task_type: Optional[str] = None,
        title: Optional[str] = None,
    ) -> List[List[float]]:
        """Generates semantic embedding vectors for a list of texts with optional batching and task type."""
        pass

    async def get_or_create_pdf_cache(
        self,
        file_bytes: bytes,
        mime_type: str = "application/pdf",
        system_prompt: Optional[str] = None,
        ttl_seconds: Optional[int] = None,
        display_name: Optional[str] = None,
    ) -> Optional[str]:
        """Creates or reuses a server-side context cache handle, returning None if unsupported/skipped."""
        return None

    async def generate_cached_multimodal_stream(
        self,
        prompt: str,
        cache_id: str,
    ) -> AsyncIterator[str]:
        """Streams generation using a server-side context cache handle."""
        raise PDFCacheExpiredError("Server-side PDF context caching is not supported by this LLM client.")
        yield ""  # pragma: no cover
