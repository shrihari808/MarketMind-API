"""
Pydantic Schemas for Financial Market Data, Macroeconomic Pulse, Deep Fundamentals, and Dashboards.
"""

from typing import List, Optional, Dict, Any
from datetime import datetime, timezone
from pydantic import BaseModel, Field


class StockQuote(BaseModel):
    """Real-time or delayed stock quote."""
    ticker: str
    company_name: str
    current_price: float
    currency: str = "INR"
    change: float = 0.0
    change_percent: float = 0.0
    market_cap: Optional[int] = None
    pe_ratio: Optional[float] = None
    day_high: Optional[float] = None
    day_low: Optional[float] = None
    year_high: Optional[float] = None
    year_low: Optional[float] = None
    volume: Optional[int] = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class MarketIndex(BaseModel):
    """Broad market index performance (e.g. Nifty 50, S&P 500)."""
    symbol: str
    name: str
    price: float
    change: float
    change_percent: float


class StockMover(BaseModel):
    """Top gainer or loser stock entry."""
    ticker: str
    name: str
    price: float
    change_percent: float
    summary: Optional[str] = None


class PromptSuggestion(BaseModel):
    """Dynamic prompt suggestion based on current market dynamics."""
    header: str = Field(description="Short 2-4 word punchy title for display button")
    prompt: str = Field(description="Full research question/prompt for AI analysis")


class MacroIndicator(BaseModel):
    """Single standardized macroeconomic indicator sourced from FRED (symmetric IN/US)."""
    key: str  # policy_rate | bond_yield_10y | cpi_yoy | gdp_growth_yoy | fx_or_curve
    series_id: str
    label: str
    value: float
    previous_value: Optional[float] = None
    delta: Optional[float] = None
    unit: str = "%"  # "%" | "INR" | "bps"
    observation_date: str
    frequency: str = "Monthly"
    description: Optional[str] = None


class MacroSnapshot(BaseModel):
    """Country-level macroeconomic snapshot (IN or US)."""
    country: str = "IN"
    indicators: List[MacroIndicator] = Field(default_factory=list)
    source: str = "FRED"
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class MarketDashboardSnapshot(BaseModel):
    """Aggregated market dashboard snapshot."""
    country: str = "IN"
    indices: List[MarketIndex] = []
    top_gainers: List[StockMover] = []
    top_losers: List[StockMover] = []
    macro_indicators: List[MacroIndicator] = Field(default_factory=list)
    market_sentiment: Optional[str] = None
    prompt_suggestions: List[PromptSuggestion] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class StockFundamentals(BaseModel):
    """Comprehensive fundamental metrics for equity research."""
    ticker: str
    company_name: str
    sector: Optional[str] = None
    industry: Optional[str] = None
    market_cap: Optional[int] = None
    pe_ratio: Optional[float] = None
    pb_ratio: Optional[float] = None
    dividend_yield: Optional[float] = None
    eps: Optional[float] = None
    roe: Optional[float] = None
    debt_to_equity: Optional[float] = None
    revenue: Optional[int] = None
    net_income: Optional[int] = None
    free_cash_flow: Optional[int] = None
    financials: Dict[str, Any] = Field(default_factory=dict)


class FinancialPeriodRow(BaseModel):
    """Compact financial statement row for a fiscal year or quarter."""
    period: str
    revenue: Optional[float] = None
    operating_income: Optional[float] = None
    net_income: Optional[float] = None
    gross_profit: Optional[float] = None
    ebitda: Optional[float] = None
    ebit: Optional[float] = None
    interest_expense: Optional[float] = None
    tax_provision: Optional[float] = None


class BalanceSheetRow(BaseModel):
    """Standardized annual balance sheet row (symmetric IN/US via yfinance)."""
    period: str
    total_assets: Optional[float] = None
    total_liabilities: Optional[float] = None
    stockholders_equity: Optional[float] = None
    cash_and_equivalents: Optional[float] = None
    total_debt: Optional[float] = None
    net_debt: Optional[float] = None
    current_assets: Optional[float] = None
    current_liabilities: Optional[float] = None
    invested_capital: Optional[float] = None
    ordinary_shares: Optional[float] = None


class CashFlowRow(BaseModel):
    """Standardized annual cash flow row (symmetric IN/US via yfinance)."""
    period: str
    operating_cash_flow: Optional[float] = None
    capital_expenditure: Optional[float] = None
    free_cash_flow: Optional[float] = None
    dividends_paid: Optional[float] = None
    share_repurchases: Optional[float] = None
    stock_based_compensation: Optional[float] = None
    depreciation_amortization: Optional[float] = None


class AnalystConsensus(BaseModel):
    """Wall Street / Dalal Street analyst recommendation distribution and price targets."""
    strong_buy: int = 0
    buy: int = 0
    hold: int = 0
    sell: int = 0
    strong_sell: int = 0
    total_analysts: int = 0
    target_low: Optional[float] = None
    target_mean: Optional[float] = None
    target_median: Optional[float] = None
    target_high: Optional[float] = None
    current_price: Optional[float] = None
    implied_upside_pct: Optional[float] = None
    recommendation_key: Optional[str] = None


class OwnershipBreakdown(BaseModel):
    """Insider/Promoter and Institutional ownership distribution."""
    insiders_percent: Optional[float] = None       # e.g. 51.86 (%)
    institutions_percent: Optional[float] = None   # e.g. 28.50 (%)
    institutions_float_percent: Optional[float] = None
    institutions_count: Optional[int] = None


class EarningsSchedule(BaseModel):
    """Upcoming earnings date, ex-dividend date, and consensus EPS/revenue estimates."""
    next_earnings_date: Optional[str] = None
    ex_dividend_date: Optional[str] = None
    eps_estimate_low: Optional[float] = None
    eps_estimate_avg: Optional[float] = None
    eps_estimate_high: Optional[float] = None
    revenue_estimate_low: Optional[float] = None
    revenue_estimate_avg: Optional[float] = None
    revenue_estimate_high: Optional[float] = None


class PiotroskiCriterion(BaseModel):
    """Single accounting health criterion inside the Piotroski F-Score."""
    name: str
    category: str  # "Profitability" | "Leverage" | "Efficiency"
    passed: Optional[bool] = None
    detail: str


class ComputedValuationMetrics(BaseModel):
    """Deterministic quantitative ratios, Piotroski F-Score, and 2-stage DCF output."""
    roic: Optional[float] = None                  # decimal, e.g. 0.185 = 18.5%
    ev_to_ebitda: Optional[float] = None
    fcf_yield: Optional[float] = None             # decimal
    net_debt_to_ebitda: Optional[float] = None
    interest_coverage: Optional[float] = None
    current_ratio: Optional[float] = None
    revenue_cagr_3y: Optional[float] = None       # decimal
    fcf_cagr_3y: Optional[float] = None           # decimal
    piotroski_score: Optional[int] = None
    piotroski_max_score: int = 0
    piotroski_criteria: List[PiotroskiCriterion] = Field(default_factory=list)
    dcf_applicable: bool = False
    dcf_intrinsic_value: Optional[float] = None
    dcf_upside_pct: Optional[float] = None
    dcf_assumptions: Dict[str, Any] = Field(default_factory=dict)
    sector_note: Optional[str] = None


class StockDeepFundamentals(BaseModel):
    """Deep fundamental bundle for lazy inspection and institutional equity research (IN + US)."""
    ticker: str
    company_name: str
    currency: str = "INR"
    current_price: Optional[float] = None
    sector: Optional[str] = None
    industry: Optional[str] = None
    annual_income: List[FinancialPeriodRow] = Field(default_factory=list)
    annual_balance_sheet: List[BalanceSheetRow] = Field(default_factory=list)
    annual_cash_flow: List[CashFlowRow] = Field(default_factory=list)
    analyst_consensus: Optional[AnalystConsensus] = None
    ownership: Optional[OwnershipBreakdown] = None
    earnings_schedule: Optional[EarningsSchedule] = None
    valuation: Optional[ComputedValuationMetrics] = None
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class StockFinancialSummary(BaseModel):
    """Structured live quote, multi-horizon price returns, fundamentals, and statement tables."""
    ticker: str
    company_name: str
    currency: str = "INR"
    current_price: Optional[float] = None
    change: Optional[float] = None
    change_percent: Optional[float] = None
    day_low: Optional[float] = None
    day_high: Optional[float] = None
    year_low: Optional[float] = None
    year_high: Optional[float] = None
    returns_pct: Dict[str, Optional[float]] = Field(default_factory=dict)
    high_2y: Optional[float] = None
    high_2y_date: Optional[str] = None
    fundamentals: Dict[str, Any] = Field(default_factory=dict)
    annual_financials: List[FinancialPeriodRow] = Field(default_factory=list)
    quarterly_financials: List[FinancialPeriodRow] = Field(default_factory=list)
    annual_balance_sheet: List[BalanceSheetRow] = Field(default_factory=list)
    annual_cash_flow: List[CashFlowRow] = Field(default_factory=list)
    analyst_consensus: Optional[AnalystConsensus] = None
    ownership: Optional[OwnershipBreakdown] = None
    earnings_schedule: Optional[EarningsSchedule] = None
    valuation: Optional[ComputedValuationMetrics] = None
