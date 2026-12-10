"""
Deep Equity Research Pipeline Service.
Orchestrates institutional-grade equity research reports incorporating fundamentals,
multi-angle web retrieval, risks, catalysts, valuation, and ReportLab PDF export.
"""

import asyncio
from datetime import datetime, timezone
from io import BytesIO
import re
from typing import Optional, List, Dict
from app.core.logging import logger
from app.domain.interfaces.llm import LLMClient
from app.domain.interfaces.macro import MacroDataClient
from app.domain.interfaces.market import MarketDataClient
from app.domain.interfaces.scraper import WebScraper
from app.domain.interfaces.search import SearchEngine
from app.domain.schemas.market import (
    MacroSnapshot,
    StockDeepFundamentals,
    StockFundamentals,
    StockQuote,
)
from app.domain.schemas.rag import DeepResearchResult, SourceCitation
from app.infrastructure.llm.gemini import GeminiLLMClient
from app.infrastructure.macro.fred_client import FREDMacroClient
from app.infrastructure.market.yfinance_client import YFinanceMarketClient
from app.infrastructure.scrapers.web_scraper import TrafilaturaWebScraper
from app.infrastructure.search.factory import SearchEngineFactory


class DeepResearchService:
    """Automated institutional equity research report orchestrator."""

    SYSTEM_PROMPT = (
        "You are a CFA Charterholder and Lead Equity Research Analyst at a premier investment bank. "
        "Your task is to write an institutional-grade, exhaustive Equity Research Report. "
        "Your report must be thoroughly grounded in empirical financial metrics, verified news, "
        "and clear strategic reasoning.\n\n"
        "Formatting Guidelines:\n"
        "- Use clear, professional Markdown headings (## and ###).\n"
        "- Format balance sheet and valuation metrics in structured Markdown tables.\n"
        "- Every critical section must have concrete takeaways.\n"
        "- Emphasize risk asymmetry and catalyst timing."
    )

    def __init__(
        self,
        llm_client: Optional[LLMClient] = None,
        market_client: Optional[MarketDataClient] = None,
        search_engine: Optional[SearchEngine] = None,
        scraper: Optional[WebScraper] = None,
        macro_client: Optional[MacroDataClient] = None,
    ):
        self.llm = llm_client or GeminiLLMClient()
        self.market = market_client or YFinanceMarketClient()
        self.macro = macro_client if macro_client is not None else FREDMacroClient()
        self.search_engine = search_engine or SearchEngineFactory.get_search_engine()
        self.scraper = scraper or TrafilaturaWebScraper(timeout_seconds=8)

    async def generate_research_report(
        self,
        company_or_ticker: str,
        country: str = "IN",
        section_by_section: Optional[bool] = None
    ) -> DeepResearchResult:
        """
        Runs the end-to-end equity research pipeline for a company.
        Supports both single-pass synthesis and modular section-by-section multi-prompt generation.
        """
        from app.core.config import get_settings
        settings = get_settings()
        use_sectional = section_by_section if section_by_section is not None else settings.RESEARCH_SECTION_BY_SECTION

        logger.info(
            f"[DeepResearchService] Starting deep equity research on: '{company_or_ticker}' "
            f"(country={country}, section_by_section={use_sectional})"
        )
        created_time = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

        # Step 1: Resolve Ticker
        ticker = await self.market.resolve_ticker(company_or_ticker) or company_or_ticker
        logger.info(f"[DeepResearchService] Resolved ticker symbol: '{company_or_ticker}' -> '{ticker}'")

        # Step 2: Fetch Fundamentals, Market Quote, FRED Macro Snapshot & Deep 3-Statement Valuation in Parallel
        ticker_country = "IN" if (ticker.upper().endswith(".NS") or ticker.upper().endswith(".BO")) else (
            country.upper() if country.upper() in ("IN", "US") else "US"
        )
        logger.info(
            f"[DeepResearchService] Concurrently fetching quote, fundamentals, deep valuation, "
            f"and macro backdrop ({ticker_country}) for '{ticker}'..."
        )

        async def _safe_macro() -> Optional[MacroSnapshot]:
            if self.macro is None:
                return None
            try:
                return await self.macro.get_macro_snapshot(ticker_country)
            except Exception as exc:
                logger.debug(f"[DeepResearchService] Non-fatal macro fetch error: {exc}")
                return None

        async def _safe_deep(rf: Optional[float]) -> Optional[StockDeepFundamentals]:
            if not hasattr(self.market, "get_deep_fundamentals"):
                return None
            try:
                return await self.market.get_deep_fundamentals(ticker, risk_free_rate=rf)
            except Exception as exc:
                logger.debug(f"[DeepResearchService] Non-fatal deep fundamentals fetch error: {exc}")
                return None

        fundamentals_task = self.market.get_fundamentals(ticker)
        quote_task = self.market.get_quote(ticker)
        macro_task = _safe_macro()
        fundamentals, quote, macro_snapshot = await asyncio.gather(
            fundamentals_task, quote_task, macro_task
        )

        rf_rate: Optional[float] = None
        if macro_snapshot:
            for ind in macro_snapshot.indicators:
                if ind.key == "bond_yield_10y" and ind.value > 0:
                    rf_rate = round(ind.value / 100.0, 4)
                    break

        deep_fundamentals = await _safe_deep(rf_rate)

        company_name = (
            (fundamentals.company_name if fundamentals else None)
            or (quote.company_name if quote else None)
            or company_or_ticker.title()
        )
        logger.info(f"[DeepResearchService] Target Company Name: '{company_name}' ({ticker})")

        # Step 3: Multi-Angle Web Research
        search_queries = [
            f"{company_name} quarterly financial results earnings revenue profit",
            f"{company_name} competitive moat industry growth market share",
            f"{company_name} key risks headwinds regulatory challenges",
            f"{company_name} future catalysts capital expenditure strategic expansion",
        ]

        logger.info(f"[DeepResearchService] Conducting multi-angle web searches for '{company_name}' across {len(search_queries)} queries...")
        per_query_limit = max(2, settings.MAX_SEARCH_RESULTS // 2)
        search_tasks = [
            self.search_engine.search_news(q, max_results=per_query_limit, country=country, timelimit="m")
            for q in search_queries[:2]
        ] + [
            self.search_engine.search(q, max_results=per_query_limit, country=country, timelimit="y")
            for q in search_queries[2:]
        ]

        search_batches = await asyncio.gather(*search_tasks, return_exceptions=True)
        unique_citations: List[SourceCitation] = []
        seen_urls = set()

        for batch in search_batches:
            if isinstance(batch, list):
                for cit in batch:
                    if cit.url not in seen_urls:
                        seen_urls.add(cit.url)
                        unique_citations.append(cit)

        top_citations = unique_citations[:settings.MAX_SEARCH_RESULTS]
        for idx, c in enumerate(top_citations, start=1):
            c.id = idx
        logger.info(f"[DeepResearchService] Identified {len(top_citations)} unique citations for research grounding.")

        # Step 4: Parallel Scrape of Top Sources
        urls_to_scrape = [c.url for c in top_citations[:5]]
        logger.info(f"[DeepResearchService] Concurrently scraping {len(urls_to_scrape)} top URLs...")
        scraped_docs = await self.scraper.scrape_many(urls_to_scrape)
        
        extracted_contexts = []
        for doc in scraped_docs:
            if doc.success and doc.content:
                extracted_contexts.append(f"### Source: {doc.url}\n{doc.content[:2000]}")

        # Fallback to snippets if scraping is empty
        if not extracted_contexts:
            logger.info("[DeepResearchService] No complete document bodies extracted. Relying on search snippets.")
            extracted_contexts = [f"### Source: {c.title}\n{c.snippet}" for c in top_citations if c.snippet]

        web_context_text = "\n\n---\n\n".join(extracted_contexts)
        logger.debug(f"[DeepResearchService] Web intelligence context compiled ({len(web_context_text):,} chars).")

        # Step 5: Format Financial Fundamentals, 4Y Tables, Quantitative Valuation & Macro Context
        fundamentals_context = self._format_fundamentals_context(
            company_name,
            ticker,
            quote,
            fundamentals,
            deep=deep_fundamentals,
            macro=macro_snapshot,
        )

        # Step 6: Generate Research Report (Modular Sections vs Single Pass)
        if use_sectional:
            logger.info(f"[DeepResearchService] Generating report via MODULAR SECTION-BY-SECTION prompts...")
            markdown_report = await self._generate_section_by_section(
                company_name=company_name,
                ticker=ticker,
                created_time=created_time,
                country=country,
                fundamentals_context=fundamentals_context,
                web_context=web_context_text,
                temperature=settings.LLM_TEMPERATURE
            )
        else:
            logger.info(f"[DeepResearchService] Generating report via SINGLE-PASS cohesive prompt...")
            markdown_report = await self._generate_single_pass(
                company_name=company_name,
                ticker=ticker,
                created_time=created_time,
                country=country,
                fundamentals_context=fundamentals_context,
                web_context=web_context_text,
                temperature=settings.LLM_TEMPERATURE
            )

        # Extract executive summary preview
        exec_match = re.search(r"## 1\. Executive Summary.*?\n(.*?)(?=\n## 2|\Z)", markdown_report, re.DOTALL)
        exec_summary = exec_match.group(1).strip() if exec_match else f"Comprehensive equity research report for {company_name} ({ticker})."

        logger.info(f"[DeepResearchService] Research report compilation complete ({len(markdown_report):,} chars).")
        return DeepResearchResult(
            ticker=ticker,
            company_name=company_name,
            executive_summary=exec_summary,
            markdown_report=markdown_report,
            recommendation="Institutional Analysis",
            sources=top_citations,
            created_at=created_time,
            pdf_available=True
        )

    async def _generate_single_pass(
        self,
        company_name: str,
        ticker: str,
        created_time: str,
        country: str,
        fundamentals_context: str,
        web_context: str,
        temperature: float
    ) -> str:
        """Synthesizes the entire 7-section report in a single cohesive prompt."""
        report_prompt = f"""Target Company: {company_name} ({ticker})
Date of Report: {created_time}
Country: {country}

{fundamentals_context}

Extracted Web & Industry Intelligence:
{web_context or "No web articles extracted. Rely on fundamental metrics and market data provided above."}

Please synthesize an exhaustive, institutional Equity Research Report organized into the following mandatory sections:
## 1. Executive Summary & Investment Thesis
- High-level investment verdict (Overweight / Neutral / Underweight)
- Core thesis pillars (3-4 bullet points)
- Target price context and key catalysts

## 2. Company Profile & Core Business Model
- Operations, revenue segment breakdown, and key customer segments

## 3. Fundamental & Valuation Analysis
- Detailed evaluation of P/E, P/B, EPS, margins, and debt ratios
- Clean Markdown comparison table of key financial ratios
- Free cash flow generation and balance sheet resilience

## 4. Industry Dynamics & Competitive Moat
- Sector growth trends, regulatory environment, and barrier to entry
- Competitive advantages (pricing power, network effects, cost leadership)

## 5. Key Risk Factors
- Operational, regulatory, interest rate, and commodity price risks

## 6. Strategic Catalysts & Outlook
- Upcoming product launches, capacity additions, or market expansions

## 7. Valuation Conclusion & Rating Recommendation
- Bull, Base, and Bear case price targets or expected returns
- Final concluding verdict for investors
"""
        try:
            return await self.llm.generate_text(
                prompt=report_prompt,
                system_prompt=self.SYSTEM_PROMPT,
                temperature=temperature
            )
        except Exception as e:
            logger.error(f"[DeepResearchService] Error generating single-pass research report: {e}")
            return f"# Equity Research Report: {company_name} ({ticker})\n\nReport generation encountered an error: {str(e)}"

    async def _generate_section_by_section(
        self,
        company_name: str,
        ticker: str,
        created_time: str,
        country: str,
        fundamentals_context: str,
        web_context: str,
        temperature: float
    ) -> str:
        """
        Generates each of the 7 sections with dedicated, specialized prompts
        to maximize granularity, table depth, and analytical rigor.
        """
        sections_meta = [
            ("1. Executive Summary & Investment Thesis", "Synthesize a sharp executive summary, investment verdict (Overweight/Neutral/Underweight), target price expectations, and 3-4 core investment pillars."),
            ("2. Company Profile & Core Business Model", "Detail the company's operating divisions, revenue model, geographic split, manufacturing footprint, and core value proposition."),
            ("3. Fundamental & Valuation Analysis", f"Conduct an exhaustive financial ratio analysis. Include a structured Markdown table comparing P/E, P/B, EV/EBITDA, EPS, ROE, debt-to-equity, and free cash flow based on:\n{fundamentals_context}"),
            ("4. Industry Dynamics & Competitive Moat", "Analyze industry secular trends, market share dynamics, competitive rivalry, pricing power, and barriers to entry."),
            ("5. Key Risk Factors", "Examine critical operational risks, regulatory challenges, interest rate sensitivities, currency risks, and competitive threats."),
            ("6. Strategic Catalysts & Outlook", "Identify upcoming catalysts: capacity additions, product roadmap, expansion into new markets, margin turnaround triggers."),
            ("7. Valuation Conclusion & Rating Recommendation", "Provide Bull, Base, and Bear case valuation scenarios with estimated price targets and final institutional investment recommendation."),
        ]

        generated_sections = []
        for idx, (title, instruction) in enumerate(sections_meta, start=1):
            logger.info(f"[DeepResearchService] Generating Section {idx}/7: '{title}'...")
            section_prompt = f"""Target Company: {company_name} ({ticker})
Country: {country}
Date: {created_time}

Financial Context:
{fundamentals_context}

Web Intelligence:
{web_context[:2500] if web_context else 'Rely on company fundamentals.'}

TASK:
Write the complete Section: "## {title}".
Instructions: {instruction}

Focus solely on providing exhaustive, deeply researched content for this section in Markdown. Do not repeat titles of other sections.
"""
            try:
                content = await self.llm.generate_text(
                    prompt=section_prompt,
                    system_prompt=self.SYSTEM_PROMPT,
                    temperature=temperature
                )
                generated_sections.append(content.strip())
                logger.debug(f"[DeepResearchService] Section {idx}/7 completed ({len(content)} chars).")
            except Exception as e:
                logger.error(f"[DeepResearchService] Error generating section {title}: {e}")
                generated_sections.append(f"## {title}\n\nSection analysis temporarily unavailable: {str(e)}")

        combined_report = f"# Equity Research Report: {company_name} ({ticker})\n\n" + "\n\n".join(generated_sections)
        return combined_report

    @staticmethod
    def _fmt_num(val: Optional[float], curr: str) -> str:
        if val is None:
            return "N/A"
        c = (curr or "USD").upper()
        if c == "INR":
            if abs(val) >= 1e7:
                return f"INR {val / 1e7:,.2f} Cr"
            if abs(val) >= 1e5:
                return f"INR {val / 1e5:,.2f} L"
            return f"INR {val:,.2f}"
        if abs(val) >= 1e12:
            return f"{c} {val / 1e12:,.2f}T"
        if abs(val) >= 1e9:
            return f"{c} {val / 1e9:,.2f}B"
        if abs(val) >= 1e6:
            return f"{c} {val / 1e6:,.2f}M"
        return f"{c} {val:,.2f}"

    def _format_fundamentals_context(
        self,
        name: str,
        ticker: str,
        quote: Optional[StockQuote],
        f: Optional[StockFundamentals],
        deep: Optional[StockDeepFundamentals] = None,
        macro: Optional[MacroSnapshot] = None,
    ) -> str:
        """Formats quote, 4Y 3-statement tables, quantitative valuation, consensus, and macro context."""
        curr = (
            (quote.currency if quote else None)
            or (deep.currency if deep else None)
            or ("INR" if (ticker.upper().endswith(".NS") or ticker.upper().endswith(".BO")) else "USD")
        )
        lines = [f"### Fundamental Financial Data for {name} ({ticker}):"]
        if quote:
            lines.append(f"- Current Stock Price: {quote.currency} {quote.current_price:.2f} ({quote.change:+.2f} / {quote.change_percent:+.2f}%)")
            lines.append(f"- Day High/Low: {quote.day_low} - {quote.day_high}")
            lines.append(f"- 52-Week Range: {quote.year_low} - {quote.year_high}")

        if f:
            lines.append(f"- Sector: {f.sector or 'N/A'} | Industry: {f.industry or 'N/A'}")
            lines.append(f"- Market Cap: {self._fmt_num(f.market_cap, curr) if f.market_cap else 'N/A'}")
            lines.append(f"- Trailing P/E Ratio: {f.pe_ratio or 'N/A'} | Price-to-Book (P/B): {f.pb_ratio or 'N/A'}")
            lines.append(f"- Trailing EPS: {f.eps or 'N/A'} | Return on Equity (ROE): {f'{f.roe * 100:.2f}%' if f.roe is not None else 'N/A'}")
            lines.append(f"- Debt-to-Equity Ratio: {f.debt_to_equity or 'N/A'}")
            lines.append(f"- Total Revenue: {self._fmt_num(f.revenue, curr) if f.revenue else 'N/A'} | Net Income: {self._fmt_num(f.net_income, curr) if f.net_income else 'N/A'} | Free Cash Flow: {self._fmt_num(f.free_cash_flow, curr) if f.free_cash_flow else 'N/A'}")
            if f.financials:
                lines.append(f"- Margins: Gross {f.financials.get('gross_margins')}, Operating {f.financials.get('operating_margins')}, Profit {f.financials.get('profit_margins')}")

        if deep:
            if deep.valuation:
                v = deep.valuation
                lines.append("\n### Quantitative Valuation & Accounting Quality (Computed):")
                ratio_parts = []
                if v.roic is not None:
                    ratio_parts.append(f"ROIC: {v.roic * 100:.2f}%")
                if v.ev_to_ebitda is not None:
                    ratio_parts.append(f"EV/EBITDA: {v.ev_to_ebitda:.2f}x")
                if v.fcf_yield is not None:
                    ratio_parts.append(f"FCF Yield: {v.fcf_yield * 100:.2f}%")
                if v.net_debt_to_ebitda is not None:
                    ratio_parts.append(f"Net Debt/EBITDA: {v.net_debt_to_ebitda:.2f}x")
                if v.interest_coverage is not None:
                    ratio_parts.append(f"Interest Coverage: {v.interest_coverage:.2f}x")
                if v.current_ratio is not None:
                    ratio_parts.append(f"Current Ratio: {v.current_ratio:.2f}x")
                if v.revenue_cagr_3y is not None:
                    ratio_parts.append(f"Revenue CAGR: {v.revenue_cagr_3y * 100:+.2f}%")
                if v.fcf_cagr_3y is not None:
                    ratio_parts.append(f"FCF CAGR: {v.fcf_cagr_3y * 100:+.2f}%")
                if ratio_parts:
                    lines.append("- Derived Multiples & Growth: " + " | ".join(ratio_parts))
                if v.piotroski_score is not None and v.piotroski_max_score > 0:
                    lines.append(f"- Piotroski F-Score: {v.piotroski_score}/{v.piotroski_max_score}")
                if v.dcf_applicable and v.dcf_intrinsic_value is not None:
                    upside = f" ({v.dcf_upside_pct:+.2f}% implied)" if v.dcf_upside_pct is not None else ""
                    a = v.dcf_assumptions
                    lines.append(
                        f"- 2-Stage DCF Intrinsic Value: {curr} {v.dcf_intrinsic_value:.2f}{upside} "
                        f"[Rf={a.get('risk_free_rate_pct')}% ({a.get('risk_free_source')}), "
                        f"WACC={a.get('wacc_pct')}%, Stage1 g={a.get('stage1_growth_pct')}%, "
                        f"Terminal g={a.get('terminal_growth_pct')}%]"
                    )
                elif v.sector_note:
                    lines.append(f"- DCF Valuation Note: {v.sector_note}")

            if deep.analyst_consensus:
                ac = deep.analyst_consensus
                target_bits = []
                if ac.target_low is not None:
                    target_bits.append(f"Low {curr} {ac.target_low:.2f}")
                if ac.target_mean is not None:
                    target_bits.append(f"Mean {curr} {ac.target_mean:.2f}")
                if ac.target_high is not None:
                    target_bits.append(f"High {curr} {ac.target_high:.2f}")
                upside_str = f" ({ac.implied_upside_pct:+.2f}% vs current)" if ac.implied_upside_pct is not None else ""
                ratings_str = (
                    f"Strong Buy {ac.strong_buy} / Buy {ac.buy} / Hold {ac.hold} / Sell {ac.sell} / Strong Sell {ac.strong_sell}"
                    if ac.total_analysts > 0
                    else (ac.recommendation_key or "N/A")
                )
                lines.append(
                    f"- Analyst Consensus ({ac.total_analysts} analysts): {ratings_str}"
                    + (f" | Targets: {', '.join(target_bits)}{upside_str}" if target_bits else "")
                )

            if deep.ownership:
                ow = deep.ownership
                own_bits = []
                if ow.insiders_percent is not None:
                    own_bits.append(f"Insiders/Promoters: {ow.insiders_percent:.2f}%")
                if ow.institutions_percent is not None:
                    own_bits.append(f"Institutions: {ow.institutions_percent:.2f}%")
                if ow.institutions_count is not None:
                    own_bits.append(f"Institutional Holders: {ow.institutions_count}")
                if own_bits:
                    lines.append("- Ownership Structure: " + " | ".join(own_bits))

            if deep.earnings_schedule:
                es = deep.earnings_schedule
                sched_bits = []
                if es.next_earnings_date:
                    sched_bits.append(f"Next Earnings: {es.next_earnings_date}")
                if es.eps_estimate_avg is not None:
                    sched_bits.append(f"Consensus EPS: {curr} {es.eps_estimate_avg:.2f}")
                if es.revenue_estimate_avg is not None:
                    sched_bits.append(f"Consensus Revenue: {self._fmt_num(es.revenue_estimate_avg, curr)}")
                if es.ex_dividend_date:
                    sched_bits.append(f"Ex-Dividend: {es.ex_dividend_date}")
                if sched_bits:
                    lines.append("- Upcoming Calendar: " + " | ".join(sched_bits))

            if deep.annual_income:
                lines.append(f"\n#### Annual Income Statement ({curr}):")
                lines.append("| Period | Revenue | Operating Income | EBITDA | Net Income |")
                lines.append("| --- | --- | --- | --- | --- |")
                for row in deep.annual_income[:4]:
                    lines.append(
                        f"| {row.period} | {self._fmt_num(row.revenue, curr)} | "
                        f"{self._fmt_num(row.operating_income, curr)} | "
                        f"{self._fmt_num(row.ebitda, curr)} | {self._fmt_num(row.net_income, curr)} |"
                    )

            if deep.annual_balance_sheet:
                lines.append(f"\n#### Annual Balance Sheet ({curr}):")
                lines.append("| Period | Total Assets | Cash & Equiv | Total Debt | Net Debt | Stockholders Equity |")
                lines.append("| --- | --- | --- | --- | --- | --- |")
                for row in deep.annual_balance_sheet[:4]:
                    lines.append(
                        f"| {row.period} | {self._fmt_num(row.total_assets, curr)} | "
                        f"{self._fmt_num(row.cash_and_equivalents, curr)} | "
                        f"{self._fmt_num(row.total_debt, curr)} | {self._fmt_num(row.net_debt, curr)} | "
                        f"{self._fmt_num(row.stockholders_equity, curr)} |"
                    )

            if deep.annual_cash_flow:
                lines.append(f"\n#### Annual Cash Flow Statement ({curr}):")
                lines.append("| Period | Operating CF | CapEx | Free Cash Flow | Dividends Paid |")
                lines.append("| --- | --- | --- | --- | --- |")
                for row in deep.annual_cash_flow[:4]:
                    lines.append(
                        f"| {row.period} | {self._fmt_num(row.operating_cash_flow, curr)} | "
                        f"{self._fmt_num(row.capital_expenditure, curr)} | "
                        f"{self._fmt_num(row.free_cash_flow, curr)} | {self._fmt_num(row.dividends_paid, curr)} |"
                    )

        macro_block = FREDMacroClient.format_macro_context(macro)
        if macro_block:
            lines.append("\n" + macro_block)

        return "\n".join(lines)

    @staticmethod
    def export_pdf(markdown_content: str, company_name: str) -> bytes:
        """
        Converts Markdown research report into a professional PDF byte stream using ReportLab.
        Operates entirely in-memory with zero disk temporary files.
        """
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import inch
        from reportlab.lib import colors
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable

        buffer = BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=letter,
            rightMargin=0.75 * inch,
            leftMargin=0.75 * inch,
            topMargin=0.75 * inch,
            bottomMargin=0.75 * inch
        )

        styles = getSampleStyleSheet()

        # Custom institutional typography styles
        title_style = ParagraphStyle(
            "DocTitle",
            parent=styles["Heading1"],
            fontSize=22,
            leading=26,
            textColor=colors.HexColor("#1e293b"),
            spaceAfter=6
        )
        h2_style = ParagraphStyle(
            "DocH2",
            parent=styles["Heading2"],
            fontSize=14,
            leading=18,
            textColor=colors.HexColor("#0f172a"),
            spaceBefore=14,
            spaceAfter=6,
            keepWithNext=True
        )
        h3_style = ParagraphStyle(
            "DocH3",
            parent=styles["Heading3"],
            fontSize=11,
            leading=15,
            textColor=colors.HexColor("#334155"),
            spaceBefore=10,
            spaceAfter=4,
            keepWithNext=True
        )
        body_style = ParagraphStyle(
            "DocBody",
            parent=styles["BodyText"],
            fontSize=9.5,
            leading=14,
            textColor=colors.HexColor("#374151"),
            spaceAfter=6
        )
        bullet_style = ParagraphStyle(
            "DocBullet",
            parent=styles["BodyText"],
            fontSize=9.5,
            leading=14,
            textColor=colors.HexColor("#374151"),
            leftIndent=15,
            spaceAfter=3
        )

        story = []

        # Document Header Banner
        story.append(Paragraph(f"<b>MarketMind Institutional Research</b>", ParagraphStyle("HeaderSub", fontSize=10, textColor=colors.HexColor("#64748b"))))
        story.append(Paragraph(f"<b>Equity Research Report: {company_name}</b>", title_style))
        story.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor("#0284c7"), spaceAfter=12))

        lines = markdown_content.split("\n")
        table_rows = []
        in_table = False

        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                if in_table and table_rows:
                    # Flush table
                    t = Table(table_rows, hAlign="LEFT")
                    t.setStyle(TableStyle([
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ]))
                    story.append(t)
                    story.append(Spacer(1, 8))
                    table_rows = []
                    in_table = False
                continue

            # Markdown Table Row Detection
            if line.startswith("|") and line.endswith("|"):
                in_table = True
                cells = [c.strip() for c in line.split("|")[1:-1]]
                # Skip markdown separator row |---|---|
                if any(c.startswith("---") for c in cells):
                    continue
                row_paras = [Paragraph(c, body_style) for c in cells]
                table_rows.append(row_paras)
                continue
            elif in_table and table_rows:
                # Flush table before processing regular text
                t = Table(table_rows, hAlign="LEFT")
                t.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ]))
                story.append(t)
                story.append(Spacer(1, 8))
                table_rows = []
                in_table = False

            # Convert markdown formatting to XML-safe tags
            clean_text = line
            # Escape raw & not in entities
            clean_text = re.sub(r"&(?!(amp|lt|gt|quot|apos);)", "&amp;", clean_text)
            # Replace bold markdown **text** with <b>text</b>
            clean_text = re.sub(r"\*\*(.*?)\*\*", r"<b>\1</b>", clean_text)
            # Replace italics *text* with <i>text</i>
            clean_text = re.sub(r"(?<!\*)\*(?!\*)(.*?)\*(?!\*)", r"<i>\1</i>", clean_text)

            if clean_text.startswith("## "):
                story.append(Paragraph(clean_text[3:], h2_style))
            elif clean_text.startswith("### "):
                story.append(Paragraph(clean_text[4:], h3_style))
            elif clean_text.startswith(("- ", "* ", "• ")):
                story.append(Paragraph(f"&bull; {clean_text[2:]}", bullet_style))
            else:
                story.append(Paragraph(clean_text, body_style))

        # Final table flush if document ended with table
        if in_table and table_rows:
            t = Table(table_rows, hAlign="LEFT")
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ]))
            story.append(t)

        doc.build(story)
        pdf_bytes = buffer.getvalue()
        buffer.close()
        logger.info(f"[DeepResearchService] PDF successfully compiled: {len(pdf_bytes):,} bytes.")
        return pdf_bytes
