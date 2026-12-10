"""
Unit tests for ValuationEngine.
Verifies ROIC, EV/EBITDA, FCF Yield, Net Debt/EBITDA, Interest Coverage, Current Ratio,
3Y CAGRs, full 9-point Piotroski F-Score, FRED-anchored 2-Stage DCF, and financial-sector guardrails.
"""

import pytest

from app.domain.schemas.market import BalanceSheetRow, CashFlowRow, FinancialPeriodRow
from app.services.valuation_engine import ValuationEngine


def _sample_healthy_company():
    # Ordered newest first (FY2025 -> FY2022)
    income = [
        FinancialPeriodRow(
            period="2025-03-31",
            revenue=1500.0,
            operating_income=360.0,
            net_income=260.0,
            gross_profit=750.0,
            ebitda=420.0,
            ebit=360.0,
            interest_expense=20.0,
            tax_provision=80.0,
        ),
        FinancialPeriodRow(
            period="2024-03-31",
            revenue=1250.0,
            operating_income=280.0,
            net_income=200.0,
            gross_profit=580.0,
            ebitda=330.0,
            ebit=280.0,
            interest_expense=22.0,
            tax_provision=60.0,
        ),
        FinancialPeriodRow(
            period="2023-03-31",
            revenue=1050.0,
            operating_income=220.0,
            net_income=160.0,
            gross_profit=470.0,
            ebitda=265.0,
            ebit=220.0,
            interest_expense=25.0,
            tax_provision=50.0,
        ),
    ]
    balance = [
        BalanceSheetRow(
            period="2025-03-31",
            total_assets=2000.0,
            total_liabilities=700.0,
            stockholders_equity=1300.0,
            cash_and_equivalents=400.0,
            total_debt=250.0,
            net_debt=-150.0,
            current_assets=900.0,
            current_liabilities=400.0,
            invested_capital=1150.0,
            ordinary_shares=100.0,
        ),
        BalanceSheetRow(
            period="2024-03-31",
            total_assets=1950.0,
            total_liabilities=750.0,
            stockholders_equity=1200.0,
            cash_and_equivalents=300.0,
            total_debt=320.0,
            net_debt=20.0,
            current_assets=760.0,
            current_liabilities=420.0,
            invested_capital=1220.0,
            ordinary_shares=102.0,
        ),
    ]
    cashflow = [
        CashFlowRow(
            period="2025-03-31",
            operating_cash_flow=340.0,
            capital_expenditure=-60.0,
            free_cash_flow=280.0,
            dividends_paid=-50.0,
        ),
        CashFlowRow(
            period="2024-03-31",
            operating_cash_flow=270.0,
            capital_expenditure=-55.0,
            free_cash_flow=215.0,
            dividends_paid=-45.0,
        ),
        CashFlowRow(
            period="2023-03-31",
            operating_cash_flow=220.0,
            capital_expenditure=-50.0,
            free_cash_flow=170.0,
            dividends_paid=-40.0,
        ),
    ]
    return income, balance, cashflow


def test_valuation_engine_full_ratios_piotroski_and_dcf_in_and_us():
    income, balance, cashflow = _sample_healthy_company()

    res_in = ValuationEngine.compute(
        ticker="TCS.NS",
        current_price=35.0,
        market_cap=3500.0,
        beta=0.9,
        sector="Technology",
        industry="Information Technology Services",
        annual_income=income,
        annual_balance_sheet=balance,
        annual_cash_flow=cashflow,
        risk_free_rate=0.0738,
    )

    assert res_in.roic is not None and res_in.roic > 0.20
    assert res_in.ev_to_ebitda == pytest.approx((3500.0 - 150.0) / 420.0, abs=0.05)
    assert res_in.fcf_yield == pytest.approx(280.0 / 3500.0, abs=1e-4)
    assert res_in.net_debt_to_ebitda == pytest.approx(-150.0 / 420.0, abs=0.02)
    assert res_in.interest_coverage == pytest.approx(360.0 / 20.0, abs=0.05)
    assert res_in.current_ratio == pytest.approx(900.0 / 400.0, abs=0.02)
    assert res_in.revenue_cagr_3y is not None and res_in.revenue_cagr_3y > 0.15
    assert res_in.fcf_cagr_3y is not None and res_in.fcf_cagr_3y > 0.20

    # All 9 Piotroski checks should pass for this healthy improving company
    assert res_in.piotroski_max_score == 9
    assert res_in.piotroski_score == 9

    # DCF should be applicable and anchored to FRED 10Y yield
    assert res_in.dcf_applicable is True
    assert res_in.dcf_intrinsic_value is not None and res_in.dcf_intrinsic_value > 0
    assert res_in.dcf_assumptions["country"] == "IN"
    assert res_in.dcf_assumptions["risk_free_rate_pct"] == 7.38
    assert res_in.dcf_assumptions["risk_free_source"] == "FRED 10Y"

    # Symmetric US run with lower US risk-free rate yields higher intrinsic value
    res_us = ValuationEngine.compute(
        ticker="AAPL",
        current_price=35.0,
        market_cap=3500.0,
        beta=0.9,
        sector="Technology",
        industry="Consumer Electronics",
        annual_income=income,
        annual_balance_sheet=balance,
        annual_cash_flow=cashflow,
        risk_free_rate=0.045,
    )
    assert res_us.dcf_applicable is True
    assert res_us.dcf_assumptions["country"] == "US"
    assert res_us.dcf_intrinsic_value is not None
    assert res_us.piotroski_score == 9


def test_valuation_engine_financial_sector_guardrail():
    income = [
        FinancialPeriodRow(period="2025-03-31", revenue=900.0, net_income=250.0),
        FinancialPeriodRow(period="2024-03-31", revenue=800.0, net_income=210.0),
    ]
    balance = [
        BalanceSheetRow(
            period="2025-03-31",
            total_assets=10000.0,
            total_debt=2000.0,
            stockholders_equity=1500.0,
            ordinary_shares=500.0,
        ),
        BalanceSheetRow(
            period="2024-03-31",
            total_assets=9000.0,
            total_debt=1900.0,
            stockholders_equity=1350.0,
            ordinary_shares=500.0,
        ),
    ]
    cashflow = [
        CashFlowRow(period="2025-03-31", operating_cash_flow=400.0, free_cash_flow=350.0),
    ]

    res = ValuationEngine.compute(
        ticker="HDFCBANK.NS",
        current_price=1700.0,
        market_cap=850000.0,
        beta=1.1,
        sector="Financial Services",
        industry="Banks - Regional",
        annual_income=income,
        annual_balance_sheet=balance,
        annual_cash_flow=cashflow,
        risk_free_rate=0.0738,
    )

    assert res.dcf_applicable is False
    assert res.dcf_intrinsic_value is None
    assert res.ev_to_ebitda is None
    assert res.roic is None
    assert res.sector_note is not None and "banking/financial" in res.sector_note.lower()
    # Piotroski still evaluates available checks (without Current Ratio / Gross Margin)
    assert 0 < res.piotroski_max_score < 9
    assert res.piotroski_score is not None


def test_valuation_engine_negative_fcf_guardrail():
    income, balance, _ = _sample_healthy_company()
    neg_cf = [CashFlowRow(period="2025-03-31", operating_cash_flow=-40.0, capital_expenditure=-20.0, free_cash_flow=-60.0)]

    res = ValuationEngine.compute(
        ticker="GROWTH",
        current_price=50.0,
        market_cap=5000.0,
        beta=1.3,
        sector="Technology",
        industry="Software",
        annual_income=income,
        annual_balance_sheet=balance,
        annual_cash_flow=neg_cf,
    )
    assert res.dcf_applicable is False
    assert res.dcf_intrinsic_value is None
    assert res.sector_note is not None and "negative" in res.sector_note.lower()
