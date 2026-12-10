"""
Market Dashboard Service with Stale-While-Revalidate (SWR) Caching.
Replaces resource-heavy 24/7 background daemons with on-demand SWR caching in the database.
Supports runtime configuration for active/inactive toggle, hourly TTL, per-country
anti-stampede locking, and last-known-good DB fallback on live fetch failure.
"""

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from weakref import WeakKeyDictionary
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import DashboardCacheRecord, async_session_factory, utcnow_naive
from app.core.logging import logger
from app.domain.interfaces.llm import LLMClient
from app.domain.interfaces.macro import MacroDataClient
from app.domain.interfaces.market import MarketDataClient
from app.domain.schemas.market import MacroIndicator, MarketDashboardSnapshot, PromptSuggestion
from app.infrastructure.llm.gemini import GeminiLLMClient
from app.infrastructure.macro.fred_client import FREDMacroClient
from app.infrastructure.market.yfinance_client import YFinanceMarketClient


class DashboardSynthesis(BaseModel):
    """Structured response schema for LLM dashboard commentary and prompt suggestions."""
    market_sentiment: str = Field(
        description="A concise 2-paragraph market brief for the country based on today's performance, highlighting dominant sectors, overall sentiment, and key drivers."
    )
    prompt_suggestions: List[PromptSuggestion] = Field(
        description="Exactly 4 timely, highly relevant research prompt suggestions based on today's market performance, indices, and top movers."
    )


class MarketDashboardService:
    """Service providing on-demand market snapshots with Stale-While-Revalidate (SWR)."""

    _refresh_locks: WeakKeyDictionary = WeakKeyDictionary()

    def __init__(
        self,
        market_client: Optional[MarketDataClient] = None,
        llm_client: Optional[LLMClient] = None,
        macro_client: Optional[MacroDataClient] = None,
    ):
        self.market = market_client or YFinanceMarketClient()
        self.llm = llm_client or GeminiLLMClient()
        self.macro = macro_client if macro_client is not None else FREDMacroClient()
        self.settings = get_settings()

    @classmethod
    def _get_country_lock(cls, country_code: str) -> asyncio.Lock:
        """Returns a per-(event_loop, country_code) lock to prevent refresh stampedes."""
        loop = asyncio.get_running_loop()
        locks_by_country = cls._refresh_locks.get(loop)
        if locks_by_country is None:
            locks_by_country = {}
            cls._refresh_locks[loop] = locks_by_country
        key = country_code.upper()
        lock = locks_by_country.get(key)
        if lock is None:
            lock = asyncio.Lock()
            locks_by_country[key] = lock
        return lock

    @property
    def is_enabled(self) -> bool:
        """Returns whether the dashboard service is active in settings."""
        return self.settings.DASHBOARD_ENABLED

    @property
    def ttl_seconds(self) -> float:
        """Returns the cache TTL in seconds based on DASHBOARD_CACHE_TTL_HOURS."""
        return max(60.0, float(self.settings.DASHBOARD_CACHE_TTL_HOURS) * 3600.0)

    def _generate_fallback_prompts(
        self,
        country: str,
        indices: list,
        gainers: list,
        losers: list
    ) -> List[PromptSuggestion]:
        """Generates dynamic fallback prompt suggestions based on movers and indices."""
        country_code = country.upper()
        suggestions: List[PromptSuggestion] = []

        # 1. Top Gainer prompt
        if gainers:
            g = gainers[0]
            g_name = getattr(g, "name", None) or (g.get("name") if isinstance(g, dict) else "") or "Top Gainer"
            g_ticker = getattr(g, "ticker", None) or (g.get("ticker") if isinstance(g, dict) else "") or ""
            short_name = g_name.split()[0] if g_name else g_ticker
            header = f"{short_name} Rally"
            display_stock = f"{g_name} ({g_ticker})" if g_ticker else g_name
            prompt = f"What is driving the recent rally in {display_stock} and what is the near-term valuation outlook?"
            suggestions.append(PromptSuggestion(header=header, prompt=prompt))

        # 2. Top Loser prompt
        if losers:
            l = losers[0]
            l_name = getattr(l, "name", None) or (l.get("name") if isinstance(l, dict) else "") or "Top Loser"
            l_ticker = getattr(l, "ticker", None) or (l.get("ticker") if isinstance(l, dict) else "") or ""
            short_name = l_name.split()[0] if l_name else l_ticker
            header = f"{short_name} Drop"
            display_stock = f"{l_name} ({l_ticker})" if l_ticker else l_name
            prompt = f"Analyze the key factors behind the decline in {display_stock} and assess the primary downside risks."
            suggestions.append(PromptSuggestion(header=header, prompt=prompt))

        # 3. Leading Index prompt
        if indices:
            idx = indices[0]
            idx_name = getattr(idx, "name", None) or (idx.get("name") if isinstance(idx, dict) else "") or "Market Index"
            header = f"{idx_name} Trend"
            prompt = f"What macroeconomic catalysts and sector rotation trends are impacting {idx_name} today?"
            suggestions.append(PromptSuggestion(header=header, prompt=prompt))

        # 4. Standard high-relevance defaults based on country
        if country_code == "IN":
            defaults = [
                PromptSuggestion(header="Tata Motors EV", prompt="What is Tata Motors valuation outlook and domestic EV market share?"),
                PromptSuggestion(header="Reliance Capex", prompt="Analyze Reliance Industries capex, retail expansion, and net debt levels."),
                PromptSuggestion(header="HDFC Bank Margins", prompt="What is the latest NIM margin trend and credit growth outlook for HDFC Bank?"),
                PromptSuggestion(header="Nifty IT Sector", prompt="Analyze the valuation multiples and earnings growth outlook for Indian IT majors.")
            ]
        else:
            defaults = [
                PromptSuggestion(header="Nvidia Blackwell", prompt="What is the demand outlook for Nvidia Blackwell AI chips and data center capex?"),
                PromptSuggestion(header="Apple Services", prompt="Analyze Apple Services revenue growth, margins, and ecosystem moat."),
                PromptSuggestion(header="S&P 500 Fed Cuts", prompt="How will Federal Reserve interest rate policy impact the S&P 500 tech sector?"),
                PromptSuggestion(header="Cloud Capex ROI", prompt="Evaluate cloud capex trends and AI infrastructure returns for Microsoft, Google, and Amazon.")
            ]

        # Combine mover-based suggestions with defaults to ensure exactly 4 unique prompts
        for item in defaults:
            if len(suggestions) >= 4:
                break
            if not any(s.header.lower() == item.header.lower() for s in suggestions):
                suggestions.append(item)

        return suggestions[:4]

    async def _fetch_movers_with_status(self, country_code: str) -> Tuple[Dict[str, list], bool]:
        """Fetches movers using fetch_top_movers_with_status when supported by the market client."""
        if hasattr(self.market, "fetch_top_movers_with_status"):
            return await self.market.fetch_top_movers_with_status(country_code)
        movers = await self.market.get_top_movers(country_code)
        return movers, True

    async def _generate_fresh_snapshot(self, country: str = "IN") -> Tuple[MarketDashboardSnapshot, bool]:
        """
        Fetches live market data and synthesizes a daily market commentary along with prompt suggestions.
        Returns (snapshot, movers_ok). Skips LLM synthesis when no valid positive indices exist.
        """
        country_code = country.upper()
        logger.info(f"Generating fresh market dashboard snapshot for country: {country_code}...")

        # Concurrently fetch indices, top movers, and FRED macro pulse
        async def _safe_macro() -> List[MacroIndicator]:
            if self.macro is None:
                return []
            try:
                snap = await self.macro.get_macro_snapshot(country_code)
                return list(snap.indicators) if snap and snap.indicators else []
            except Exception as exc:
                logger.warning(f"[MarketDashboardService] Non-fatal FRED macro fetch error for {country_code}: {exc}")
                return []

        indices_task = self.market.get_market_indices(country_code)
        movers_task = self._fetch_movers_with_status(country_code)
        macro_task = _safe_macro()

        indices, (movers, movers_ok), macro_indicators = await asyncio.gather(
            indices_task, movers_task, macro_task
        )
        has_valid_indices = any(idx.price > 0 for idx in indices)

        if not has_valid_indices:
            logger.warning(
                f"[MarketDashboardService] No valid positive indices returned for {country_code}; "
                f"skipping LLM synthesis and returning empty snapshot."
            )
            return MarketDashboardSnapshot(country=country_code, macro_indicators=macro_indicators), False

        gainers = movers.get("gainers", [])
        losers = movers.get("losers", [])

        # Build context for Gemini macro market brief and suggestions
        indices_summary = ", ".join([f"{idx.name}: {idx.price} ({idx.change_percent:+.2f}%)" for idx in indices])
        gainers_summary = ", ".join([f"{g.name}: {g.change_percent:+.2f}%" for g in gainers]) or "None"
        losers_summary = ", ".join([f"{l.name}: {l.change_percent:+.2f}%" for l in losers]) or "None"
        macro_summary = ", ".join(
            [
                f"{m.label}: {m.value:.2f}{'%' if m.unit == '%' else ' ' + m.unit} (as of {m.observation_date})"
                for m in macro_indicators
            ]
        )
        macro_line = f"- Macroeconomic Backdrop (FRED): {macro_summary}\n" if macro_summary else ""

        prompt = (
            f"You are a senior market analyst and institutional research director.\n"
            f"Synthesize today's market performance for {country_code}:\n"
            f"- Major Indices: {indices_summary}\n"
            f"- Top Gainers: {gainers_summary}\n"
            f"- Top Losers: {losers_summary}\n"
            f"{macro_line}\n"
            f"Requirements:\n"
            f"1. market_sentiment: A concise 2-paragraph market brief highlighting dominant sectors, overall sentiment, key drivers, and relevant macro/rate context.\n"
            f"2. prompt_suggestions: Exactly 4 dynamic, timely prompt suggestions for an investor exploring today's market action.\n"
            f"   Each suggestion must have:\n"
            f"   - 'header': A punchy 2-4 word label (e.g. 'Nifty IT Rally', 'Tata Motors Capex', 'Tech Sector Rebound')\n"
            f"   - 'prompt': A comprehensive, insightful prompt question to ask our AI financial assistant."
        )

        logger.info(
            f"[MarketDashboardService] Fetched {len(indices)} indices, {len(gainers)} gainers, "
            f"{len(losers)} losers (movers_ok={movers_ok}) for country: {country_code}."
        )

        sentiment_commentary = ""
        prompt_suggestions: List[PromptSuggestion] = []

        try:
            logger.info("[MarketDashboardService] Generating macro market brief and structured prompt suggestions via Gemini...")
            synthesis = await self.llm.generate_structured(
                prompt=prompt,
                response_schema=DashboardSynthesis,
                system_prompt="You are MarketMind, an institutional financial market intelligence assistant."
            )
            sentiment_commentary = synthesis.market_sentiment
            prompt_suggestions = [
                p for p in (synthesis.prompt_suggestions or [])
                if p.header and p.header.strip() and p.prompt and p.prompt.strip()
            ]
        except Exception as e:
            logger.warning(f"[MarketDashboardService] Structured LLM synthesis failed for dashboard ({e}). Using rule-based fallback.")

        if not sentiment_commentary:
            sentiment_commentary = (
                f"Markets closed with mixed performance across sectors. "
                f"Major indices recorded: {indices_summary}."
            )

        # Ensure exactly 4 suggestions are returned using fallbacks if needed
        if len(prompt_suggestions) < 4:
            fallbacks = self._generate_fallback_prompts(country_code, indices, gainers, losers)
            for fb in fallbacks:
                if len(prompt_suggestions) >= 4:
                    break
                if not any(p.header.lower() == fb.header.lower() for p in prompt_suggestions):
                    prompt_suggestions.append(fb)
            prompt_suggestions = prompt_suggestions[:4]

        snapshot = MarketDashboardSnapshot(
            country=country_code,
            indices=indices,
            top_gainers=gainers,
            top_losers=losers,
            macro_indicators=macro_indicators,
            market_sentiment=sentiment_commentary,
            prompt_suggestions=prompt_suggestions,
            updated_at=datetime.now(timezone.utc)
        )
        return snapshot, bool(movers_ok)

    async def _load_cached_record(self, country_code: str) -> Optional[DashboardCacheRecord]:
        """Queries the database for the cached dashboard record for a country."""
        try:
            async with async_session_factory() as session:
                query = select(DashboardCacheRecord).where(DashboardCacheRecord.country == country_code.upper())
                result = await session.execute(query)
                return result.scalar_one_or_none()
        except Exception as e:
            logger.warning(f"Failed to read dashboard cache from database ({e}).")
            return None

    def _parse_cached_record(
        self, cached_record: Optional[DashboardCacheRecord], country_code: str
    ) -> Optional[Tuple[Dict[str, Any], float, bool]]:
        """Parses a DB record into (cached_data, age_seconds, has_valid_indices)."""
        if not cached_record or not cached_record.data_json:
            return None
        try:
            cached_data = json.loads(cached_record.data_json)
        except Exception as e:
            logger.warning(f"Failed to parse cached dashboard JSON for {country_code}: {e}")
            return None

        updated_at = cached_record.updated_at
        if updated_at.tzinfo is not None:
            updated_at = updated_at.astimezone(timezone.utc).replace(tzinfo=None)
        record_age_seconds = max(0.0, (utcnow_naive() - updated_at).total_seconds())

        cached_indices = cached_data.get("indices", [])
        has_valid_indices = any(
            isinstance(idx, dict) and idx.get("price", 0) > 0 for idx in cached_indices
        )

        if has_valid_indices and (
            not cached_data.get("prompt_suggestions") or len(cached_data.get("prompt_suggestions", [])) < 4
        ):
            cached_data["prompt_suggestions"] = [
                p.model_dump() for p in self._generate_fallback_prompts(
                    country_code,
                    cached_data.get("indices", []),
                    cached_data.get("top_gainers", []),
                    cached_data.get("top_losers", [])
                )
            ]

        return cached_data, record_age_seconds, has_valid_indices

    async def _save_to_cache(
        self,
        country: str,
        snapshot: MarketDashboardSnapshot,
        movers_ok: bool = True
    ) -> None:
        """Persists or updates the snapshot in the database only when valid and cache-worthy."""
        country_code = country.upper()

        valid_indices = [idx for idx in snapshot.indices if idx.price > 0]
        if not valid_indices or not movers_ok:
            logger.warning(
                f"Refusing to save incomplete dashboard snapshot to cache for {country_code} "
                f"(valid_indices={len(valid_indices)}, movers_ok={movers_ok})"
            )
            return

        data_str = snapshot.model_dump_json()

        try:
            async with async_session_factory() as session:
                query = select(DashboardCacheRecord).where(DashboardCacheRecord.country == country_code)
                result = await session.execute(query)
                record = result.scalar_one_or_none()

                if record:
                    record.data_json = data_str
                    record.updated_at = utcnow_naive()
                else:
                    record = DashboardCacheRecord(
                        country=country_code,
                        data_json=data_str,
                        updated_at=utcnow_naive()
                    )
                    session.add(record)

                await session.commit()
                logger.info(f"Dashboard snapshot for {country_code} cached in database.")
        except Exception as e:
            logger.error(f"Error persisting dashboard cache to database: {e}")

    async def _revalidate_with_status(
        self,
        country: str = "IN",
        force_refresh: bool = False
    ) -> Tuple[MarketDashboardSnapshot, bool]:
        """
        Acquires per-country lock, checks DB cache freshness if not force_refresh (anti-stampede),
        generates a fresh snapshot, and persists to DB only if cache-worthy.
        Returns (snapshot, is_cache_worthy).
        """
        country_code = country.upper()
        lock = self._get_country_lock(country_code)

        async with lock:
            if not force_refresh:
                cached_record = await self._load_cached_record(country_code)
                parsed = self._parse_cached_record(cached_record, country_code)
                if parsed is not None:
                    cached_data, record_age_seconds, has_valid_indices = parsed
                    if has_valid_indices and record_age_seconds < self.ttl_seconds:
                        logger.debug(
                            f"Dashboard double-checked cache HIT for {country_code} inside lock "
                            f"(age: {record_age_seconds:.0f}s < TTL: {self.ttl_seconds:.0f}s)"
                        )
                        return MarketDashboardSnapshot(**cached_data), True

            snapshot, movers_ok = await self._generate_fresh_snapshot(country_code)
            has_valid_indices = any(idx.price > 0 for idx in snapshot.indices)
            is_valid = has_valid_indices and movers_ok
            if is_valid:
                await self._save_to_cache(country_code, snapshot, movers_ok=movers_ok)
            else:
                logger.warning(
                    f"Skipping DB cache write for {country_code}: "
                    f"has_valid_indices={has_valid_indices}, movers_ok={movers_ok}"
                )
            return snapshot, is_valid

    async def revalidate_cache(
        self,
        country: str = "IN",
        force_refresh: bool = False
    ) -> MarketDashboardSnapshot:
        """Generates a fresh snapshot under per-country lock and saves it to database if valid."""
        snapshot, _ = await self._revalidate_with_status(country=country, force_refresh=force_refresh)
        return snapshot

    async def _safe_background_revalidate(self, country_code: str) -> None:
        """Runs background revalidation while catching and logging any unexpected exceptions."""
        try:
            await self._revalidate_with_status(country=country_code, force_refresh=False)
        except Exception as e:
            logger.warning(f"Background dashboard revalidation failed for {country_code}: {e}")

    async def get_snapshot(
        self,
        country: str = "IN",
        force_refresh: bool = False
    ) -> Dict[str, Any]:
        """
        Retrieves the dashboard snapshot using Stale-While-Revalidate (SWR).
        Returns instantly from cache if fresh, triggers async revalidation if stale,
        and serves last-known-good DB cache with stale=True on live fetch failure.
        """
        if not self.is_enabled:
            logger.info("Market dashboard service is disabled via DASHBOARD_ENABLED=False.")
            return {
                "enabled": False,
                "message": "Market dashboard service is currently inactive / disabled in configuration.",
                "data": None
            }

        country_code = country.upper()

        if force_refresh:
            snapshot: Optional[MarketDashboardSnapshot] = None
            try:
                snapshot, is_valid = await self._revalidate_with_status(country_code, force_refresh=True)
                if is_valid:
                    return {"enabled": True, "stale": False, "is_cached": False, "data": snapshot.model_dump()}
                logger.warning(
                    f"Force refresh for {country_code} produced incomplete/invalid snapshot; "
                    f"checking last-known-good DB cache."
                )
            except Exception as e:
                logger.warning(
                    f"Force refresh failed for {country_code} ({e}); checking last-known-good DB cache."
                )

            cached_record = await self._load_cached_record(country_code)
            parsed = self._parse_cached_record(cached_record, country_code)
            if parsed is not None:
                cached_data, _, has_valid_indices = parsed
                if has_valid_indices:
                    return {"enabled": True, "stale": True, "is_cached": True, "data": cached_data}

            fallback_data = (
                snapshot.model_dump()
                if snapshot is not None
                else MarketDashboardSnapshot(country=country_code).model_dump()
            )
            return {"enabled": True, "stale": True, "is_cached": False, "data": fallback_data}

        # Step 1: Query database cache
        cached_record = await self._load_cached_record(country_code)
        parsed = self._parse_cached_record(cached_record, country_code)

        # Step 2: Evaluate Cache Freshness
        if parsed is not None:
            cached_data, record_age_seconds, has_valid_indices = parsed
            if has_valid_indices:
                if record_age_seconds < self.ttl_seconds:
                    logger.debug(
                        f"Dashboard cache HIT (fresh, age: {record_age_seconds:.0f}s / TTL: {self.ttl_seconds:.0f}s)"
                    )
                    return {"enabled": True, "stale": False, "is_cached": True, "data": cached_data}

                logger.info(
                    f"Dashboard cache STALE (age: {record_age_seconds:.0f}s > TTL: {self.ttl_seconds:.0f}s). "
                    f"Serving stale data and revalidating in background."
                )
                lock = self._get_country_lock(country_code)
                if not lock.locked():
                    asyncio.create_task(self._safe_background_revalidate(country_code))
                return {"enabled": True, "stale": True, "is_cached": True, "data": cached_data}

            logger.warning(
                f"Dashboard cache for {country_code} contained zeroed index quotes. Forcing fresh regeneration..."
            )
        else:
            logger.info(f"Dashboard cache MISS for {country_code}. Generating synchronously...")

        # Step 3: Cache Miss or Invalid DB Snapshot
        snapshot_miss: Optional[MarketDashboardSnapshot] = None
        try:
            snapshot_miss, is_valid = await self._revalidate_with_status(country_code, force_refresh=False)
            if is_valid:
                return {"enabled": True, "stale": False, "is_cached": False, "data": snapshot_miss.model_dump()}
            logger.warning(
                f"Live dashboard generation for {country_code} returned incomplete data; serving with stale=True."
            )
        except Exception as e:
            logger.error(f"Dashboard generation failed for {country_code}: {e}")

        fallback_data = (
            snapshot_miss.model_dump()
            if snapshot_miss is not None
            else MarketDashboardSnapshot(country=country_code).model_dump()
        )
        return {"enabled": True, "stale": True, "is_cached": False, "data": fallback_data}
