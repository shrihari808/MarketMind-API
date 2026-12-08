"""
Search Engine Factory.
Provides developer-configurable search provider resolution (DuckDuckGo, Serper, Brave)
with transparent FallbackSearchEngine resilience.
Adheres to the Open/Closed and Dependency Inversion principles.
"""

from typing import List, Optional
from app.core.config import get_settings
from app.core.logging import logger
from app.domain.interfaces.search import SearchEngine
from app.domain.schemas.rag import SourceCitation
from app.infrastructure.search.duckduckgo import DuckDuckGoSearcher
from app.infrastructure.search.serper import SerperSearcher
from app.infrastructure.search.brave import BraveSearcher


def _is_configured_key(val: Optional[str]) -> bool:
    """Returns True iff API key is non-empty and not an .env.example placeholder."""
    if not val:
        return False
    cleaned = val.strip()
    return bool(cleaned) and not cleaned.lower().startswith("your_")


class FallbackSearchEngine(SearchEngine):
    """
    Resilient SearchEngine wrapper keeping a free primary (e.g. DuckDuckGo) and
    transparently falling back to secondary providers (Serper / Brave) when the
    primary errors, times out, or returns fewer than `min_results` citations.
    """

    def __init__(
        self,
        primary: SearchEngine,
        fallbacks: Optional[List[SearchEngine]] = None,
        min_results: int = 3,
    ):
        self.primary = primary
        self.fallbacks = list(fallbacks or [])
        self.min_results = max(1, min_results)

    @staticmethod
    def _normalize_url(url: Optional[str]) -> str:
        return (url or "").strip().rstrip("/")

    @classmethod
    def _merge_and_reindex(
        cls,
        existing: List[SourceCitation],
        incoming: List[SourceCitation],
        limit: int,
    ) -> List[SourceCitation]:
        merged: List[SourceCitation] = []
        seen_urls = set()

        for cit in existing:
            norm = cls._normalize_url(cit.url)
            if norm and norm in seen_urls:
                continue
            if norm:
                seen_urls.add(norm)
            merged.append(cit)

        for cit in incoming:
            if len(merged) >= limit:
                break
            norm = cls._normalize_url(cit.url)
            if norm and norm in seen_urls:
                continue
            if norm:
                seen_urls.add(norm)
            merged.append(cit)

        return [
            cit.model_copy(update={"id": idx})
            for idx, cit in enumerate(merged[:limit], start=1)
        ]

    async def _execute_with_fallback(
        self,
        method_name: str,
        query: str,
        max_results: int = 5,
        country: str = "IN",
        timelimit: Optional[str] = None,
    ) -> List[SourceCitation]:
        try:
            primary_fn = getattr(self.primary, method_name)
            primary_results = await primary_fn(
                query,
                max_results=max_results,
                country=country,
                timelimit=timelimit,
            )
            merged = self._merge_and_reindex([], primary_results or [], max_results)
        except Exception as exc:
            logger.warning(f"[FallbackSearchEngine] Primary {method_name} failed ({exc}); trying fallbacks.")
            merged = []

        if len(merged) >= self.min_results or not self.fallbacks:
            return merged

        target_cap = max(max_results, self.min_results) if max_results > 0 else self.min_results
        for fb in self.fallbacks:
            if len(merged) >= self.min_results or len(merged) >= max_results:
                break
            try:
                fb_fn = getattr(fb, method_name)
                fb_results = await fb_fn(
                    query,
                    max_results=max_results,
                    country=country,
                    timelimit=timelimit,
                )
                if fb_results:
                    merged = self._merge_and_reindex(merged, fb_results, target_cap)
            except Exception as exc:
                logger.warning(
                    f"[FallbackSearchEngine] Fallback {fb.__class__.__name__}.{method_name} failed: {exc}"
                )

        return merged[:max_results] if max_results > 0 else merged

    async def search(
        self,
        query: str,
        max_results: int = 5,
        country: str = "IN",
        timelimit: Optional[str] = None,
    ) -> List[SourceCitation]:
        return await self._execute_with_fallback(
            "search",
            query=query,
            max_results=max_results,
            country=country,
            timelimit=timelimit,
        )

    async def search_news(
        self,
        query: str,
        max_results: int = 5,
        country: str = "IN",
        timelimit: Optional[str] = None,
    ) -> List[SourceCitation]:
        return await self._execute_with_fallback(
            "search_news",
            query=query,
            max_results=max_results,
            country=country,
            timelimit=timelimit,
        )


class SearchEngineFactory:
    """Factory for resolving and instantiating configured SearchEngine instances."""

    _PROVIDERS = {
        "duckduckgo": DuckDuckGoSearcher,
        "serper": SerperSearcher,
        "brave": BraveSearcher,
    }

    @classmethod
    def create(
        cls,
        provider: Optional[str] = None,
        api_key: Optional[str] = None,
        enable_fallback: Optional[bool] = None,
    ) -> SearchEngine:
        """Instantiates and returns the configured search engine."""
        return cls.get_search_engine(
            provider=provider,
            api_key=api_key,
            enable_fallback=enable_fallback,
        )

    @classmethod
    def get_search_engine(
        cls,
        provider: Optional[str] = None,
        api_key: Optional[str] = None,
        enable_fallback: Optional[bool] = None,
    ) -> SearchEngine:
        """
        Resolves and instantiates the search engine.

        Args:
            provider: 'duckduckgo', 'serper', or 'brave'. If None, reads from Settings.SEARCH_PROVIDER.
            api_key: Optional API key override. If None, reads from Settings.
            enable_fallback: Wrap DuckDuckGo in FallbackSearchEngine when True (defaults to True when provider is None).

        Returns:
            SearchEngine: An active search engine instance.
        """
        settings = get_settings()
        selected_provider = (provider or settings.SEARCH_PROVIDER).strip().lower()

        if selected_provider not in cls._PROVIDERS:
            supported = list(cls._PROVIDERS.keys())
            raise ValueError(
                f"Unknown search provider '{selected_provider}'. Supported providers: {supported}"
            )

        logger.info(f"Instantiating search engine provider: '{selected_provider}'")

        if selected_provider == "duckduckgo":
            primary = DuckDuckGoSearcher()
            use_fallback = (provider is None) if enable_fallback is None else bool(enable_fallback)
            if use_fallback:
                fallbacks: List[SearchEngine] = []
                if _is_configured_key(settings.SERPER_API_KEY):
                    fallbacks.append(SerperSearcher(api_key=settings.SERPER_API_KEY))
                if _is_configured_key(settings.BRAVE_API_KEY):
                    fallbacks.append(BraveSearcher(api_key=settings.BRAVE_API_KEY))
                if fallbacks:
                    logger.info(
                        f"Wrapping DuckDuckGoSearcher with FallbackSearchEngine "
                        f"({[fb.__class__.__name__ for fb in fallbacks]})"
                    )
                    return FallbackSearchEngine(primary=primary, fallbacks=fallbacks, min_results=3)
            return primary
        elif selected_provider == "serper":
            return SerperSearcher(api_key=api_key or settings.SERPER_API_KEY)
        elif selected_provider == "brave":
            return BraveSearcher(api_key=api_key or settings.BRAVE_API_KEY)

        # Fallback to DuckDuckGo if unexpected
        return DuckDuckGoSearcher()
