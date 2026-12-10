"""
Market Overview Dashboard Endpoint with Stale-While-Revalidate (SWR) Caching.
"""

from typing import Dict, Any, Optional
from fastapi import APIRouter, Depends, Query

from app.api.deps import get_dashboard_service, get_macro_client
from app.domain.interfaces.macro import MacroDataClient
from app.services.dashboard import MarketDashboardService

router = APIRouter(prefix="/dashboard", tags=["Market Dashboard"])


@router.get(
    "",
    summary="Get Real-Time Market Indices, Trending Movers, FRED Macro Pulse & Macro AI Brief"
)
async def get_market_dashboard(
    country: str = Query(default="IN", description="Country market context (e.g. 'IN', 'US')"),
    force_refresh: bool = Query(default=False, description="Bypass cache and force fresh data generation"),
    dashboard_service: MarketDashboardService = Depends(get_dashboard_service)
) -> Dict[str, Any]:
    """
    Returns live benchmark indices (Nifty, Sensex, S&P 500, Nasdaq), standout gainers and losers,
    symmetric FRED macroeconomic indicators, and an AI-synthesized macroeconomic commentary.
    Backed by on-demand Stale-While-Revalidate (SWR) caching with configurable TTL and zero background daemons.
    """
    return await dashboard_service.get_snapshot(country=country, force_refresh=force_refresh)


@router.get(
    "/macro",
    summary="Get Symmetric FRED Macroeconomic Pulse for India (IN) or US (US)"
)
async def get_macro_pulse(
    country: str = Query(default="IN", description="Country market context ('IN' or 'US')"),
    force_refresh: bool = Query(default=False, description="Bypass cache and fetch latest FRED observations"),
    macro_client: MacroDataClient = Depends(get_macro_client),
) -> Dict[str, Any]:
    """
    Returns the 5-indicator symmetric FRED macroeconomic pulse (Short-Term Rate, 10Y Bond Yield,
    CPI YoY, Real GDP YoY, and USD/INR or 10Y-2Y Curve Spread).
    """
    country_code = country.strip().upper()
    snapshot: Optional[Any] = None
    if macro_client is not None:
        snapshot = await macro_client.get_macro_snapshot(country=country_code, force_refresh=force_refresh)

    if snapshot is None:
        return {
            "enabled": bool(macro_client and macro_client.is_configured),
            "country": country_code,
            "source": "FRED",
            "indicators": [],
            "updated_at": None,
        }

    return {
        "enabled": True,
        **snapshot.model_dump(mode="json"),
    }
