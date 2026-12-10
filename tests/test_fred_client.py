"""
Unit tests for FREDMacroClient.
Verifies symmetric IN/US 5-indicator fetching, missing sentinel ('.') skipping,
graceful zero-key degradation, risk-free rate extraction, DB stale fallback on 429,
and [Macro Data] formatting.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.core.cache import get_ttl_cache
from app.domain.schemas.market import MacroIndicator, MacroSnapshot
from app.infrastructure.macro.fred_client import FREDMacroClient


def _make_mock_transport(series_payloads: dict, status_code: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        if status_code != 200:
            return httpx.Response(status_code=status_code, json={"error_message": "rate limited"})
        sid = request.url.params.get("series_id", "")
        obs = series_payloads.get(sid, [])
        return httpx.Response(status_code=200, json={"observations": obs})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_fred_unconfigured_degrades_gracefully():
    client = FREDMacroClient(api_key="")
    assert client.is_configured is False
    assert await client.get_macro_snapshot("IN") is None
    assert await client.get_macro_snapshot("US") is None
    # Risk-free rate falls back to country baseline
    assert await client.get_risk_free_rate("IN") == pytest.approx(0.07, abs=1e-4)
    assert await client.get_risk_free_rate("US") == pytest.approx(0.0425, abs=1e-4)


@pytest.mark.asyncio
async def test_fred_symmetric_in_and_us_parsing_skips_missing_dots():
    await get_ttl_cache("fred_macro").clear()
    payloads = {
        # IN series
        "IRSTCI01INM156N": [{"date": "2026-10-01", "value": "5.69"}, {"date": "2026-09-01", "value": "5.50"}],
        "INDIRLTLT01STM": [{"date": "2026-10-01", "value": "."}, {"date": "2026-09-01", "value": "7.38"}, {"date": "2026-08-01", "value": "7.06"}],
        "CPALTT01INM659N": [{"date": "2025-03-01", "value": "2.95"}, {"date": "2025-02-01", "value": "2.59"}],
        "NGDPRNSAXDCINQ": [{"date": "2026-04-01", "value": "7.82"}, {"date": "2026-01-01", "value": "8.56"}],
        "DEXINUS": [{"date": "2026-12-04", "value": "."}, {"date": "2026-12-03", "value": "92.97"}, {"date": "2026-12-02", "value": "92.87"}],
        # US series
        "FEDFUNDS": [{"date": "2026-11-01", "value": "3.88"}, {"date": "2026-10-01", "value": "3.88"}],
        "DGS10": [{"date": "2026-12-08", "value": "5.01"}, {"date": "2026-12-07", "value": "4.95"}],
        "CPIAUCSL": [{"date": "2026-09-01", "value": "3.72"}, {"date": "2026-08-01", "value": "3.35"}],
        "GDPC1": [{"date": "2026-07-01", "value": "2.29"}, {"date": "2026-04-01", "value": "2.19"}],
        "T10Y2Y": [{"date": "2026-12-09", "value": "0.14"}, {"date": "2026-12-08", "value": "0.18"}],
    }

    async with httpx.AsyncClient(transport=_make_mock_transport(payloads)) as mock_http:
        client = FREDMacroClient(api_key="test-key-123", http_client=mock_http)
        with (
            patch.object(client, "_load_db_cache", new=AsyncMock(return_value=None)),
            patch.object(client, "_save_db_cache", new=AsyncMock(return_value=None)),
        ):
            in_snap = await client.get_macro_snapshot("IN", force_refresh=True)
            us_snap = await client.get_macro_snapshot("US", force_refresh=True)

            assert in_snap is not None and us_snap is not None
            assert len(in_snap.indicators) == 5
            assert len(us_snap.indicators) == 5
            assert [i.key for i in in_snap.indicators] == [i.key for i in us_snap.indicators]

            # Verify '.' sentinel was skipped for IN 10Y yield and DEXINUS
            in_by_key = {i.key: i for i in in_snap.indicators}
            assert in_by_key["bond_yield_10y"].value == 7.38
            assert in_by_key["bond_yield_10y"].delta == pytest.approx(0.32, abs=1e-2)
            assert in_by_key["fx_or_curve"].value == 92.97
            assert in_by_key["fx_or_curve"].unit == "INR"

            # Verify live risk-free rates come from cached snapshot
            assert await client.get_risk_free_rate("IN") == pytest.approx(0.0738, abs=1e-4)
            assert await client.get_risk_free_rate("US") == pytest.approx(0.0501, abs=1e-4)

            # Verify prompt formatter
            formatted = FREDMacroClient.format_macro_context(in_snap)
            assert formatted is not None
            assert "[Macro Data]" in formatted
            assert "INDIRLTLT01STM" in formatted
            assert "7.38%" in formatted


@pytest.mark.asyncio
async def test_fred_serves_stale_db_cache_on_429():
    await get_ttl_cache("fred_macro").clear()
    stale_snapshot = MacroSnapshot(
        country="US",
        indicators=[
            MacroIndicator(
                key="bond_yield_10y",
                series_id="DGS10",
                label="10Y Treasury Yield",
                value=4.50,
                previous_value=4.45,
                delta=0.05,
                unit="%",
                observation_date="2026-11-01",
                frequency="Daily",
            )
        ],
        source="FRED",
        updated_at=datetime.now(timezone.utc),
    )

    async with httpx.AsyncClient(transport=_make_mock_transport({}, status_code=429)) as mock_http:
        client = FREDMacroClient(api_key="test-key-123", http_client=mock_http)
        with patch.object(
            client,
            "_load_db_cache",
            new=AsyncMock(return_value=(stale_snapshot, 99999.0)),
        ):
            snap = await client.get_macro_snapshot("US")
            assert snap is not None
            assert snap.indicators[0].value == 4.50
