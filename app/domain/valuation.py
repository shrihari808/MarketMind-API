"""
Deterministic Quantitative Valuation & Financial Health Engine (Domain Layer).
Computes institutional ratios (ROIC, EV/EBITDA, FCF Yield, Net Debt/EBITDA, Interest Coverage,
Current Ratio, 3Y CAGRs), Piotroski F-Score (0-9), and a transparent 2-stage DCF intrinsic value
anchored to live country-specific FRED 10Y bond yields — with identical logic for IN and US equities.
"""

import math
from typing import Any, Dict, List, Optional

from app.domain.schemas.market import (
    BalanceSheetRow,
    CashFlowRow,
    ComputedValuationMetrics,
    FinancialPeriodRow,
    PiotroskiCriterion,
)


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _is_positive(val: Optional[float]) -> bool:
    return val is not None and math.isfinite(val) and val > 0.0


def _compute_cagr(newest: Optional[float], oldest: Optional[float], periods: int) -> Optional[float]:
    """Computes annualized compound growth rate across `periods` intervals when both endpoints > 0."""
    if periods <= 0 or not _is_positive(newest) or not _is_positive(oldest):
        return None
    try:
        cagr = (float(newest) / float(oldest)) ** (1.0 / periods) - 1.0
        return round(cagr, 4) if math.isfinite(cagr) else None
    except (ValueError, ZeroDivisionError, OverflowError):
        return None


class ValuationEngine:
    """Stateless, auditable quantitative analysis engine for IN and US equities."""

    FINANCIAL_SECTOR_KEYWORDS = (
        "financial",
        "bank",
        "insurance",
        "capital markets",
        "credit services",
        "asset management",
        "nbfc",
        "mortgage",
    )

    FALLBACK_RF_BY_COUNTRY = {
        "IN": 0.070,
        "US": 0.0425,
    }
    ERP_BY_COUNTRY = {
        "IN": 0.065,
        "US": 0.055,
    }
    TERMINAL_GROWTH_BY_COUNTRY = {
        "IN": 0.045,
        "US": 0.025,
    }

    @classmethod
    def is_financial_sector(cls, sector: Optional[str], industry: Optional[str]) -> bool:
        haystack = f"{sector or ''} {industry or ''}".lower()
        return any(kw in haystack for kw in cls.FINANCIAL_SECTOR_KEYWORDS)

    @classmethod
    def _effective_net_debt(cls, bs: Optional[BalanceSheetRow]) -> Optional[float]:
        if bs is None:
            return None
        if bs.net_debt is not None and math.isfinite(bs.net_debt):
            return float(bs.net_debt)
        if bs.total_debt is not None and bs.cash_and_equivalents is not None:
            return float(bs.total_debt) - float(bs.cash_and_equivalents)
        if bs.total_debt is not None:
            return float(bs.total_debt)
        return None

    @classmethod
    def _compute_piotroski(
        cls,
        income: List[FinancialPeriodRow],
        balance: List[BalanceSheetRow],
        cashflow: List[CashFlowRow],
    ) -> tuple[Optional[int], int, List[PiotroskiCriterion]]:
        """
        Computes Piotroski F-Score (0-9) over the two most recent annual periods.
        Criteria lacking required inputs (common in banks/insurers) are recorded with passed=None
        and excluded from piotroski_max_score so the score stays transparent and honest.
        """
        criteria: List[PiotroskiCriterion] = []
        inc0 = income[0] if len(income) >= 1 else None
        inc1 = income[1] if len(income) >= 2 else None
        bs0 = balance[0] if len(balance) >= 1 else None
        bs1 = balance[1] if len(balance) >= 2 else None
        cf0 = cashflow[0] if len(cashflow) >= 1 else None

        # 1. ROA > 0
        roa0: Optional[float] = None
        if inc0 and bs0 and inc0.net_income is not None and _is_positive(bs0.total_assets):
            roa0 = inc0.net_income / bs0.total_assets
            criteria.append(
                PiotroskiCriterion(
                    name="Positive ROA",
                    category="Profitability",
                    passed=roa0 > 0,
                    detail=f"ROA {roa0 * 100:.2f}%",
                )
            )
        else:
            criteria.append(
                PiotroskiCriterion(name="Positive ROA", category="Profitability", passed=None, detail="Data unavailable")
            )

        # 2. Operating Cash Flow > 0
        if cf0 and cf0.operating_cash_flow is not None:
            criteria.append(
                PiotroskiCriterion(
                    name="Positive Operating Cash Flow",
                    category="Profitability",
                    passed=cf0.operating_cash_flow > 0,
                    detail="Operating cash flow positive" if cf0.operating_cash_flow > 0 else "Operating cash flow negative",
                )
            )
        else:
            criteria.append(
                PiotroskiCriterion(
                    name="Positive Operating Cash Flow", category="Profitability", passed=None, detail="Data unavailable"
                )
            )

        # 3. Change in ROA > 0
        roa1: Optional[float] = None
        if inc1 and bs1 and inc1.net_income is not None and _is_positive(bs1.total_assets):
            roa1 = inc1.net_income / bs1.total_assets
        if roa0 is not None and roa1 is not None:
            delta_roa = roa0 - roa1
            criteria.append(
                PiotroskiCriterion(
                    name="Improving ROA",
                    category="Profitability",
                    passed=delta_roa > 0,
                    detail=f"ROA {roa1 * 100:.2f}% -> {roa0 * 100:.2f}%",
                )
            )
        else:
            criteria.append(
                PiotroskiCriterion(name="Improving ROA", category="Profitability", passed=None, detail="Prior year unavailable")
            )

        # 4. Accruals quality: Operating Cash Flow > Net Income
        if cf0 and inc0 and cf0.operating_cash_flow is not None and inc0.net_income is not None:
            passed_accrual = cf0.operating_cash_flow > inc0.net_income
            criteria.append(
                PiotroskiCriterion(
                    name="Cash Flow Quality (OCF > Net Income)",
                    category="Profitability",
                    passed=passed_accrual,
                    detail="OCF exceeds Net Income" if passed_accrual else "OCF below Net Income",
                )
            )
        else:
            criteria.append(
                PiotroskiCriterion(
                    name="Cash Flow Quality (OCF > Net Income)", category="Profitability", passed=None, detail="Data unavailable"
                )
            )

        # 5. Decreasing Leverage (Total Debt / Total Assets)
        if (
            bs0
            and bs1
            and bs0.total_debt is not None
            and bs1.total_debt is not None
            and _is_positive(bs0.total_assets)
            and _is_positive(bs1.total_assets)
        ):
            lev0 = bs0.total_debt / bs0.total_assets
            lev1 = bs1.total_debt / bs1.total_assets
            criteria.append(
                PiotroskiCriterion(
                    name="Lower Leverage (Debt/Assets)",
                    category="Leverage",
                    passed=lev0 <= lev1,
                    detail=f"Debt/Assets {lev1 * 100:.1f}% -> {lev0 * 100:.1f}%",
                )
            )
        else:
            criteria.append(
                PiotroskiCriterion(name="Lower Leverage (Debt/Assets)", category="Leverage", passed=None, detail="Data unavailable")
            )

        # 6. Improving Liquidity (Current Ratio)
        if (
            bs0
            and bs1
            and _is_positive(bs0.current_assets)
            and _is_positive(bs0.current_liabilities)
            and _is_positive(bs1.current_assets)
            and _is_positive(bs1.current_liabilities)
        ):
            cr0 = bs0.current_assets / bs0.current_liabilities
            cr1 = bs1.current_assets / bs1.current_liabilities
            criteria.append(
                PiotroskiCriterion(
                    name="Higher Current Ratio",
                    category="Leverage",
                    passed=cr0 > cr1,
                    detail=f"Current Ratio {cr1:.2f}x -> {cr0:.2f}x",
                )
            )
        else:
            criteria.append(
                PiotroskiCriterion(
                    name="Higher Current Ratio",
                    category="Leverage",
                    passed=None,
                    detail="N/A (no current assets/liabilities)",
                )
            )

        # 7. No Share Dilution (Ordinary Shares <= Prior Year * 1.005 tolerance)
        if bs0 and bs1 and _is_positive(bs0.ordinary_shares) and _is_positive(bs1.ordinary_shares):
            no_dilution = bs0.ordinary_shares <= bs1.ordinary_shares * 1.005
            chg_pct = ((bs0.ordinary_shares - bs1.ordinary_shares) / bs1.ordinary_shares) * 100.0
            criteria.append(
                PiotroskiCriterion(
                    name="No Equity Dilution",
                    category="Leverage",
                    passed=no_dilution,
                    detail=f"Share count YoY {chg_pct:+.2f}%",
                )
            )
        else:
            criteria.append(
                PiotroskiCriterion(name="No Equity Dilution", category="Leverage", passed=None, detail="Share count unavailable")
            )

        # 8. Higher Gross Margin
        if (
            inc0
            and inc1
            and inc0.gross_profit is not None
            and inc1.gross_profit is not None
            and _is_positive(inc0.revenue)
            and _is_positive(inc1.revenue)
        ):
            gm0 = inc0.gross_profit / inc0.revenue
            gm1 = inc1.gross_profit / inc1.revenue
            criteria.append(
                PiotroskiCriterion(
                    name="Expanding Gross Margin",
                    category="Efficiency",
                    passed=gm0 > gm1,
                    detail=f"Gross Margin {gm1 * 100:.1f}% -> {gm0 * 100:.1f}%",
                )
            )
        else:
            criteria.append(
                PiotroskiCriterion(
                    name="Expanding Gross Margin", category="Efficiency", passed=None, detail="Gross profit unavailable"
                )
            )

        # 9. Higher Asset Turnover (Revenue / Total Assets)
        if (
            inc0
            and inc1
            and bs0
            and bs1
            and _is_positive(inc0.revenue)
            and _is_positive(inc1.revenue)
            and _is_positive(bs0.total_assets)
            and _is_positive(bs1.total_assets)
        ):
            at0 = inc0.revenue / bs0.total_assets
            at1 = inc1.revenue / bs1.total_assets
            criteria.append(
                PiotroskiCriterion(
                    name="Higher Asset Turnover",
                    category="Efficiency",
                    passed=at0 > at1,
                    detail=f"Asset Turnover {at1:.2f}x -> {at0:.2f}x",
                )
            )
        else:
            criteria.append(
                PiotroskiCriterion(name="Higher Asset Turnover", category="Efficiency", passed=None, detail="Data unavailable")
            )

        available = [c for c in criteria if c.passed is not None]
        max_score = len(available)
        score = sum(1 for c in available if c.passed is True) if max_score > 0 else None
        return score, max_score, criteria

    @classmethod
    def compute(
        cls,
        ticker: str,
        current_price: Optional[float],
        market_cap: Optional[float],
        beta: Optional[float],
        sector: Optional[str],
        industry: Optional[str],
        annual_income: List[FinancialPeriodRow],
        annual_balance_sheet: List[BalanceSheetRow],
        annual_cash_flow: List[CashFlowRow],
        risk_free_rate: Optional[float] = None,
    ) -> ComputedValuationMetrics:
        """
        Computes all derived ratios, Piotroski F-Score, and 2-stage DCF intrinsic value.
        Assumes statement lists are ordered newest fiscal period first.
        """
        is_india = ticker.upper().endswith(".NS") or ticker.upper().endswith(".BO")
        country_code = "IN" if is_india else "US"
        is_fin = cls.is_financial_sector(sector, industry)

        inc0 = annual_income[0] if annual_income else None
        bs0 = annual_balance_sheet[0] if annual_balance_sheet else None
        cf0 = annual_cash_flow[0] if annual_cash_flow else None

        net_debt = cls._effective_net_debt(bs0)

        # Effective tax rate for NOPAT & after-tax cost of debt
        tax_rate = 0.25
        if inc0 and inc0.tax_provision is not None and inc0.net_income is not None:
            pre_tax = inc0.net_income + inc0.tax_provision
            if pre_tax > 0:
                tax_rate = _clamp(inc0.tax_provision / pre_tax, 0.15, 0.35)

        # ROIC = NOPAT / Invested Capital
        roic: Optional[float] = None
        ebit = inc0.ebit if (inc0 and inc0.ebit is not None) else (inc0.operating_income if inc0 else None)
        invested_capital: Optional[float] = None
        if bs0:
            if _is_positive(bs0.invested_capital):
                invested_capital = bs0.invested_capital
            elif bs0.stockholders_equity is not None:
                ic_est = (
                    (bs0.total_debt or 0.0)
                    + bs0.stockholders_equity
                    - (bs0.cash_and_equivalents or 0.0)
                )
                if ic_est > 0:
                    invested_capital = ic_est
        if not is_fin and ebit is not None and _is_positive(invested_capital):
            nopat = ebit * (1.0 - tax_rate)
            roic = round(nopat / float(invested_capital), 4)

        # EV/EBITDA & Net Debt/EBITDA
        ev_to_ebitda: Optional[float] = None
        net_debt_to_ebitda: Optional[float] = None
        ebitda = inc0.ebitda if inc0 else None
        if not is_fin and _is_positive(ebitda):
            if _is_positive(market_cap):
                ev = float(market_cap) + (net_debt or 0.0)
                if ev > 0:
                    ev_to_ebitda = round(ev / float(ebitda), 2)
            if net_debt is not None:
                net_debt_to_ebitda = round(net_debt / float(ebitda), 2)

        # FCF Yield
        fcf_yield: Optional[float] = None
        latest_fcf = cf0.free_cash_flow if cf0 else None
        if latest_fcf is None and cf0 and cf0.operating_cash_flow is not None and cf0.capital_expenditure is not None:
            latest_fcf = cf0.operating_cash_flow - abs(cf0.capital_expenditure)
        if not is_fin and latest_fcf is not None and _is_positive(market_cap):
            fcf_yield = round(latest_fcf / float(market_cap), 4)

        # Interest Coverage
        interest_coverage: Optional[float] = None
        if not is_fin and ebit is not None and inc0 and inc0.interest_expense is not None and abs(inc0.interest_expense) > 0:
            interest_coverage = round(ebit / abs(inc0.interest_expense), 2)

        # Current Ratio
        current_ratio: Optional[float] = None
        if bs0 and _is_positive(bs0.current_assets) and _is_positive(bs0.current_liabilities):
            current_ratio = round(bs0.current_assets / bs0.current_liabilities, 2)

        # 3Y (or available multi-year) Revenue & FCF CAGRs
        rev_rows = [r.revenue for r in annual_income if r.revenue is not None]
        revenue_cagr_3y = _compute_cagr(rev_rows[0], rev_rows[-1], len(rev_rows) - 1) if len(rev_rows) >= 2 else None

        fcf_rows = [r.free_cash_flow for r in annual_cash_flow if r.free_cash_flow is not None]
        fcf_cagr_3y = _compute_cagr(fcf_rows[0], fcf_rows[-1], len(fcf_rows) - 1) if len(fcf_rows) >= 2 else None

        # Piotroski F-Score
        piotroski_score, piotroski_max, piotroski_criteria = cls._compute_piotroski(
            annual_income, annual_balance_sheet, annual_cash_flow
        )

        # 2-Stage Transparent FCF DCF Model
        dcf_applicable = False
        dcf_intrinsic_value: Optional[float] = None
        dcf_upside_pct: Optional[float] = None
        dcf_assumptions: Dict[str, Any] = {}
        sector_note: Optional[str] = None

        shares = bs0.ordinary_shares if (bs0 and _is_positive(bs0.ordinary_shares)) else None
        if shares is None and _is_positive(market_cap) and _is_positive(current_price):
            shares = float(market_cap) / float(current_price)

        if is_fin:
            sector_note = (
                "FCF-based DCF and EV/EBITDA are not applicable to banking/financial institutions; "
                "evaluate using P/B, ROE, asset quality, and net interest margins."
            )
        elif not _is_positive(latest_fcf):
            sector_note = "FCF-based DCF skipped because latest annual Free Cash Flow is negative or unavailable."
        elif not _is_positive(shares) or not _is_positive(current_price):
            sector_note = "FCF-based DCF skipped due to missing share count or current price."
        else:
            rf = (
                float(risk_free_rate)
                if (risk_free_rate is not None and 0.005 <= risk_free_rate <= 0.20)
                else cls.FALLBACK_RF_BY_COUNTRY[country_code]
            )
            erp = cls.ERP_BY_COUNTRY[country_code]
            eff_beta = _clamp(float(beta), 0.6, 1.8) if (beta is not None and math.isfinite(beta)) else 1.0
            cost_of_equity = rf + eff_beta * erp

            total_debt = bs0.total_debt if (bs0 and _is_positive(bs0.total_debt)) else 0.0
            pre_tax_cod = rf + 0.015
            if total_debt > 0 and inc0 and inc0.interest_expense is not None and abs(inc0.interest_expense) > 0:
                implied_cod = abs(inc0.interest_expense) / total_debt
                if 0.01 <= implied_cod <= 0.18:
                    pre_tax_cod = implied_cod
            after_tax_cod = pre_tax_cod * (1.0 - tax_rate)

            equity_val_mkt = float(market_cap) if _is_positive(market_cap) else (float(shares) * float(current_price))
            total_cap = equity_val_mkt + total_debt
            if total_cap > 0:
                wacc = (equity_val_mkt / total_cap) * cost_of_equity + (total_debt / total_cap) * after_tax_cod
            else:
                wacc = cost_of_equity
            wacc = _clamp(wacc, 0.075, 0.16)

            # Conservative damped growth rate anchored to historical FCF / Revenue CAGR
            raw_growth: Optional[float] = None
            if fcf_cagr_3y is not None and revenue_cagr_3y is not None:
                raw_growth = 0.5 * fcf_cagr_3y + 0.5 * revenue_cagr_3y
            elif fcf_cagr_3y is not None:
                raw_growth = fcf_cagr_3y
            elif revenue_cagr_3y is not None:
                raw_growth = revenue_cagr_3y

            default_g = 0.08 if is_india else 0.06
            proj_growth = _clamp((raw_growth * 0.75) if raw_growth is not None else default_g, 0.02, 0.16)
            terminal_growth = min(cls.TERMINAL_GROWTH_BY_COUNTRY[country_code], wacc - 0.025)

            # 5-year explicit FCF projection + Gordon Growth terminal value
            pv_fcf = 0.0
            projected_fcf = float(latest_fcf)
            for yr in range(1, 6):
                projected_fcf *= 1.0 + proj_growth
                pv_fcf += projected_fcf / ((1.0 + wacc) ** yr)

            terminal_value = (projected_fcf * (1.0 + terminal_growth)) / (wacc - terminal_growth)
            pv_terminal = terminal_value / ((1.0 + wacc) ** 5)
            enterprise_value = pv_fcf + pv_terminal
            equity_intrinsic = enterprise_value - (net_debt or 0.0)

            if equity_intrinsic > 0:
                dcf_applicable = True
                dcf_intrinsic_value = round(equity_intrinsic / float(shares), 2)
                dcf_upside_pct = round(
                    ((dcf_intrinsic_value - float(current_price)) / float(current_price)) * 100.0, 2
                )
                dcf_assumptions = {
                    "country": country_code,
                    "risk_free_rate_pct": round(rf * 100.0, 2),
                    "risk_free_source": "FRED 10Y" if risk_free_rate is not None else "Fallback Baseline",
                    "equity_risk_premium_pct": round(erp * 100.0, 2),
                    "beta_used": round(eff_beta, 2),
                    "wacc_pct": round(wacc * 100.0, 2),
                    "stage1_growth_pct": round(proj_growth * 100.0, 2),
                    "terminal_growth_pct": round(terminal_growth * 100.0, 2),
                    "projection_years": 5,
                    "base_fcf": round(float(latest_fcf), 2),
                    "net_debt": round(float(net_debt or 0.0), 2),
                    "shares_used": round(float(shares), 0),
                }
            else:
                sector_note = "DCF equity value negative after Net Debt adjustment; evaluate balance sheet leverage."

        return ComputedValuationMetrics(
            roic=roic,
            ev_to_ebitda=ev_to_ebitda,
            fcf_yield=fcf_yield,
            net_debt_to_ebitda=net_debt_to_ebitda,
            interest_coverage=interest_coverage,
            current_ratio=current_ratio,
            revenue_cagr_3y=revenue_cagr_3y,
            fcf_cagr_3y=fcf_cagr_3y,
            piotroski_score=piotroski_score,
            piotroski_max_score=piotroski_max,
            piotroski_criteria=piotroski_criteria,
            dcf_applicable=dcf_applicable,
            dcf_intrinsic_value=dcf_intrinsic_value,
            dcf_upside_pct=dcf_upside_pct,
            dcf_assumptions=dcf_assumptions,
            sector_note=sector_note,
        )
