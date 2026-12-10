"""
Macroeconomic Data Client Interface.
Defines the abstract contract for fetching symmetric country-level macroeconomic
indicators (e.g. policy rate, 10Y bond yield, CPI YoY, Real GDP YoY, FX/curve).
"""

from abc import ABC, abstractmethod
from typing import Optional

from app.domain.schemas.market import MacroSnapshot


class MacroDataClient(ABC):
    """Abstract Base Class for macroeconomic data providers."""

    @property
    def is_configured(self) -> bool:
        """Returns True when the provider has required credentials configured."""
        return False

    @abstractmethod
    async def get_macro_snapshot(
        self, country: str = "IN", force_refresh: bool = False
    ) -> Optional[MacroSnapshot]:
        """Fetches the latest macroeconomic snapshot for a country ('IN' or 'US')."""
        pass

    @abstractmethod
    async def get_risk_free_rate(self, country: str = "IN") -> Optional[float]:
        """
        Returns the latest 10-year sovereign bond yield as a decimal (e.g. 0.0685 for 6.85%),
        or None if unavailable.
        """
        pass

    async def aclose(self) -> None:
        """Releases underlying network resources if any."""
        return None
