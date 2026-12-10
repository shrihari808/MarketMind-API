"""
Federal Reserve Economic Data (FRED) Async Macroeconomic Client.
Provides symmetric 5-indicator macroeconomic snapshots for both India (IN) and US (US)
using httpx with dual-layer caching (AsyncTTLCache + persistent SQLAlchemy MacroCacheRecord)
and graceful zero-key degradation.
"""

import asyncio
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import select

from app.core.cache import get_ttl_cache
from app.core.config import get_settings
from app.core.database import MacroCacheRecord, async_session_factory, utcnow_naive
from app.core.logging import logger
from app.domain.interfaces.macro import MacroDataClient
from app.domain.schemas.market import MacroIndicator, MacroSnapshot


@dataclass(frozen=True)
class _FREDSeriesSpec:
    """Metadata describing a FRED series mapped into the symmetric IN/US macro catalog."""
    key: str
    series_id: str
    label: str
    units: str        # FRED API 'units' param: 'lin' or 'pc1' (YoY % change)
    display_unit: str # '%' | 'INR'
    frequency: str
    description: str


class FREDMacroClient(MacroDataClient):
    """Async FRED REST API adapter with symmetric IN and US macroeconomic coverage."""

    BASE_URL = "https://api.stlouisfed.org/fred/series/observations"

    # Verified symmetric 5-indicator catalog for IN and US
    COUNTRY_SERIES: Dict[str, Tuple[_FREDSeriesSpec, ...]] = {
        "IN": (
            _FREDSeriesSpec(
                key="policy_rate",
                series_id="IRSTCI01INM156N",
                label="Short-Term Interbank Rate",
                units="lin",
                display_unit="%",
                frequency="Monthly",
                description="India immediate (<24h) call money / interbank rate (OECD)",
            ),
            _FREDSeriesSpec(
                key="bond_yield_10y",
                series_id="INDIRLTLT01STM",
                label="10Y G-Sec Yield",
                units="lin",
                display_unit="%",
                frequency="Monthly",
                description="India 10-Year Benchmark Government Bond Yield (OECD)",
            ),
            _FREDSeriesSpec(
                key="cpi_yoy",
                series_id="CPALTT01INM659N",
                label="CPI Inflation (YoY)",
                units="lin",
                display_unit="%",
                frequency="Monthly",
                description="India Consumer Price Index YoY growth rate (OECD)",
            ),
            _FREDSeriesSpec(
                key="gdp_growth_yoy",
                series_id="NGDPRNSAXDCINQ",
                label="Real GDP Growth (YoY)",
                units="pc1",
                display_unit="%",
                frequency="Quarterly",
                description="India Real Gross Domestic Product YoY % change (IMF)",
            ),
            _FREDSeriesSpec(
                key="fx_or_curve",
                series_id="DEXINUS",
                label="USD / INR Spot",
                units="lin",
                display_unit="INR",
                frequency="Daily",
                description="Indian Rupees per 1 U.S. Dollar noon spot rate (Federal Reserve)",
            ),
        ),
        "US": (
            _FREDSeriesSpec(
                key="policy_rate",
                series_id="FEDFUNDS",
                label="Fed Funds Rate",
                units="lin",
                display_unit="%",
                frequency="Monthly",
                description="Federal Funds Effective Rate (Board of Governors)",
            ),
            _FREDSeriesSpec(
                key="bond_yield_10y",
                series_id="DGS10",
                label="10Y Treasury Yield",
                units="lin",
                display_unit="%",
                frequency="Daily",
                description="10-Year US Treasury Constant Maturity Yield",
            ),
            _FREDSeriesSpec(
                key="cpi_yoy",
                series_id="CPIAUCSL",
                label="CPI Inflation (YoY)",
                units="pc1",
                display_unit="%",
                frequency="Monthly",
                description="US All-Urban Consumer Price Index YoY % change (BLS)",
            ),
            _FREDSeriesSpec(
                key="gdp_growth_yoy",
                series_id="GDPC1",
                label="Real GDP Growth (YoY)",
                units="pc1",
                display_unit="%",
                frequency="Quarterly",
                description="US Real Gross Domestic Product YoY % change (BEA)",
            ),
            _FREDSeriesSpec(
                key="fx_or_curve",
                series_id="T10Y2Y",
                label="10Y–2Y Yield Spread",
                units="lin",
                display_unit="%",
                frequency="Daily",
                description="10-Year minus 2-Year Treasury Yield Curve Spread",
            ),
        ),
    }

    # Fallback risk-free rates (decimal) when FRED is unconfigured or unreachable
    FALLBACK_RISK_FREE_RATES: Dict[str, float] = {
        "IN": 0.070,
        "US": 0.0425,
    }

    def __init__(
        self,
        api_key: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        cache_ttl_hours: Optional[float] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ):
        settings = get_settings()
        raw_key = api_key if api_key is not None else settings.FRED_API_KEY
        self.api_key: Optional[str] = raw_key.strip() if raw_key and raw_key.strip() else None
        self.timeout_seconds: float = float(
            timeout_seconds if timeout_seconds is not None else settings.FRED_TIMEOUT_SECONDS
        )
        self.cache_ttl_seconds: int = max(
            60,
            int(float(cache_ttl_hours if cache_ttl_hours is not None else settings.FRED_CACHE_TTL_HOURS) * 3600),
        )
        self._external_client = http_client is not None
        self._client: Optional[httpx.AsyncClient] = http_client

    @property
    def is_configured(self) -> bool:
        """Returns True when a non-empty FRED API key is configured."""
        return bool(self.api_key)

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout_seconds),
                headers={"Accept": "application/json"},
            )
            self._external_client = False
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._external_client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    @staticmethod
    def _parse_float(raw: Any) -> Optional[float]:
        if raw is None:
            return None
        s = str(raw).strip()
        if not s or s == ".":
            return None
        try:
            val = float(s)
            return val if math.isfinite(val) else None
        except (TypeError, ValueError):
            return None

    async def _fetch_series(
        self, spec: _FREDSeriesSpec, sem: asyncio.Semaphore
    ) -> Optional[MacroIndicator]:
        if not self.api_key:
            return None

        params = {
            "series_id": spec.series_id,
            "api_key": self.api_key,
            "file_type": "json",
            "sort_order": "desc",
            "limit": "10",
            "units": spec.units,
        }
        client = self._get_client()
        try:
            async with sem:
                response = await client.get(self.BASE_URL, params=params)
            if response.status_code == 429:
                logger.warning(f"[FREDMacroClient] Rate-limited (429) fetching {spec.series_id}.")
                return None
            if response.status_code != 200:
                logger.warning(
                    f"[FREDMacroClient] HTTP {response.status_code} fetching {spec.series_id}."
                )
                return None

            payload = response.json()
            observations = payload.get("observations") or []
            valid: List[Tuple[str, float]] = []
            for obs in observations:
                val = self._parse_float(obs.get("value"))
                obs_date = str(obs.get("date") or "").strip()
                if val is not None and obs_date:
                    valid.append((obs_date, val))
                    if len(valid) >= 2:
                        break

            if not valid:
                logger.debug(f"[FREDMacroClient] No valid observations returned for {spec.series_id}.")
                return None

            latest_date, latest_val = valid[0]
            prev_val = valid[1][1] if len(valid) > 1 else None
            delta = round(latest_val - prev_val, 2) if prev_val is not None else None

            return MacroIndicator(
                key=spec.key,
                series_id=spec.series_id,
                label=spec.label,
                value=round(latest_val, 2),
                previous_value=round(prev_val, 2) if prev_val is not None else None,
                delta=delta,
                unit=spec.display_unit,
                observation_date=latest_date,
                frequency=spec.frequency,
                description=spec.description,
            )
        except asyncio.TimeoutError:
            logger.warning(f"[FREDMacroClient] Timed out fetching {spec.series_id}.")
            return None
        except Exception as exc:
            logger.warning(f"[FREDMacroClient] Error fetching {spec.series_id}: {exc}")
            return None

    async def _load_db_cache(self, country_code: str) -> Optional[Tuple[MacroSnapshot, float]]:
        try:
            async with async_session_factory() as session:
                query = select(MacroCacheRecord).where(MacroCacheRecord.country == country_code)
                result = await session.execute(query)
                record = result.scalar_one_or_none()
                if not record or not record.data_json:
                    return None
                data = json.loads(record.data_json)
                snapshot = MacroSnapshot(**data)
                updated_at = record.updated_at
                if updated_at.tzinfo is not None:
                    updated_at = updated_at.astimezone(timezone.utc).replace(tzinfo=None)
                age_seconds = max(0.0, (utcnow_naive() - updated_at).total_seconds())
                return snapshot, age_seconds
        except Exception as exc:
            logger.debug(f"[FREDMacroClient] DB cache read skipped for {country_code}: {exc}")
            return None

    async def _save_db_cache(self, country_code: str, snapshot: MacroSnapshot) -> None:
        if not snapshot.indicators:
            return
        try:
            data_str = snapshot.model_dump_json()
            async with async_session_factory() as session:
                query = select(MacroCacheRecord).where(MacroCacheRecord.country == country_code)
                result = await session.execute(query)
                record = result.scalar_one_or_none()
                if record:
                    record.data_json = data_str
                    record.updated_at = utcnow_naive()
                else:
                    session.add(
                        MacroCacheRecord(
                            country=country_code,
                            data_json=data_str,
                            updated_at=utcnow_naive(),
                        )
                    )
                await session.commit()
        except Exception as exc:
            logger.debug(f"[FREDMacroClient] DB cache write skipped for {country_code}: {exc}")

    async def get_macro_snapshot(
        self, country: str = "IN", force_refresh: bool = False
    ) -> Optional[MacroSnapshot]:
        """
        Fetches the symmetric 5-indicator FRED macro snapshot for 'IN' or 'US'.
        Uses in-memory TTL cache + persistent DB cache with stale fallback on upstream error.
        Returns None cleanly when FRED_API_KEY is unconfigured.
        """
        if not self.is_configured:
            return None

        country_code = (country or "IN").strip().upper()
        if country_code not in self.COUNTRY_SERIES:
            country_code = "IN"

        settings = get_settings()
        mem_cache = get_ttl_cache("fred_macro", max_entries=16, redis_url=settings.REDIS_URL)

        if not force_refresh:
            cached_mem = await mem_cache.get(country_code)
            if cached_mem is not None:
                try:
                    return MacroSnapshot(**cached_mem)
                except Exception:
                    pass

        db_cached: Optional[Tuple[MacroSnapshot, float]] = await self._load_db_cache(country_code)
        if not force_refresh and db_cached is not None:
            snapshot, age_seconds = db_cached
            if snapshot.indicators and age_seconds < self.cache_ttl_seconds:
                await mem_cache.set(country_code, snapshot.model_dump(mode="json"), self.cache_ttl_seconds)
                return snapshot

        specs = self.COUNTRY_SERIES[country_code]
        sem = asyncio.Semaphore(5)
        results = await asyncio.gather(
            *[self._fetch_series(spec, sem) for spec in specs],
            return_exceptions=True,
        )
        indicators: List[MacroIndicator] = [
            item for item in results if isinstance(item, MacroIndicator)
        ]

        if not indicators:
            # Serve last-known-good DB cache on transient upstream failure
            if db_cached is not None and db_cached[0].indicators:
                logger.warning(
                    f"[FREDMacroClient] Live fetch yielded 0 indicators for {country_code}; serving stale DB cache."
                )
                return db_cached[0]
            return None

        snapshot = MacroSnapshot(
            country=country_code,
            indicators=indicators,
            source="FRED",
            updated_at=datetime.now(timezone.utc),
        )
        await mem_cache.set(country_code, snapshot.model_dump(mode="json"), self.cache_ttl_seconds)
        await self._save_db_cache(country_code, snapshot)
        return snapshot

    async def get_risk_free_rate(self, country: str = "IN") -> Optional[float]:
        """
        Returns live 10Y sovereign bond yield as a decimal (e.g. 0.0738 for 7.38%),
        falling back to static country defaults if FRED is unavailable.
        """
        country_code = (country or "IN").strip().upper()
        if country_code not in self.COUNTRY_SERIES:
            country_code = "IN"

        snapshot = await self.get_macro_snapshot(country_code)
        if snapshot:
            for ind in snapshot.indicators:
                if ind.key == "bond_yield_10y" and ind.value > 0:
                    return round(ind.value / 100.0, 4)

        return self.FALLBACK_RISK_FREE_RATES.get(country_code, 0.05)

    @staticmethod
    def format_macro_context(snapshot: Optional[MacroSnapshot]) -> Optional[str]:
        """Formats a MacroSnapshot into a compact, citation-ready [Macro Data] prompt block."""
        if not snapshot or not snapshot.indicators:
            return None

        country_label = "India" if snapshot.country == "IN" else "United States"
        lines = [f"[Macro Data] Official Macroeconomic Backdrop for {country_label} ({snapshot.country}, Source: {snapshot.source}):"]
        for ind in snapshot.indicators:
            unit_suffix = "%" if ind.unit == "%" else f" {ind.unit}"
            delta_part = ""
            if ind.delta is not None:
                delta_unit = "pp" if ind.unit == "%" else f" {ind.unit}"
                delta_part = f" ({ind.delta:+.2f}{delta_unit} vs prior)"
            lines.append(
                f"- {ind.label} ({ind.series_id}): {ind.value:.2f}{unit_suffix}{delta_part} "
                f"[as of {ind.observation_date}, {ind.frequency}]"
            )
        return "\n".join(lines)
