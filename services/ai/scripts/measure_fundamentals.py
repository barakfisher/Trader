"""Measure the statements mapping on real filings: coverage, and agreement with yfinance.

Reads SEC EDGAR live (free, keyless, spaced under its limit) and, with
`--compare`, yfinance for the same companies. Writes nothing. Run from
`services/ai`:

    .venv/bin/python scripts/measure_fundamentals.py SAMPLE.txt [--compare]

SAMPLE.txt holds one `SYMBOL|SECTOR|GROUP` line per company - the measurement
of 2026-12-15 used the universe's 100 largest stocks and 120 drawn at random.

Counts per group: companies SEC lists, companies with any annual year, and
those whose newest five and ten years all hold the six fields the plan names
(operating cash flow, capex, EBIT, debt, equity, shares), and how many have a
ROIC (non-financial) or a ROE (financial) for their newest year.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import DEFAULT_EDGAR_USER_AGENT  # noqa: E402
from app.fundamentals.edgar import EdgarFundamentalsProvider  # noqa: E402
from app.fundamentals.ratios import FINANCIAL_SECTOR, compute_ratios  # noqa: E402
from app.fundamentals.statements import Period, build_statements  # noqa: E402

SIX = ("operating_cash_flow", "capex", "ebit", "debt", "equity", "shares_outstanding")
#: Within this of yfinance counts as agreeing.
AGREE_WITHIN = Decimal("0.02")


def six_fields(period: Period, sector: str) -> bool:
    ratios = compute_ratios(period, sector=sector)
    present = {
        "operating_cash_flow": "operating_cash_flow" in period.figures,
        "capex": "capex" in period.figures,
        "ebit": ratios.ebit is not None,
        "debt": ratios.total_debt is not None,
        "equity": "equity" in period.figures,
        "shares_outstanding": "shares_outstanding" in period.figures,
    }
    return all(present[name] for name in SIX)


def yfinance_latest(symbol: str) -> dict[str, Decimal]:
    import yfinance

    ticker = yfinance.Ticker(symbol)
    found: dict[str, Decimal] = {}
    for frame, rows in (
        (ticker.income_stmt, {"revenue": "Total Revenue", "net_income": "Net Income"}),
        (
            ticker.cashflow,
            {"operating_cash_flow": "Operating Cash Flow", "capex": "Capital Expenditure"},
        ),
        (
            ticker.balance_sheet,
            {"equity": "Stockholders Equity", "cash": "Cash And Cash Equivalents"},
        ),
    ):
        if frame is None or frame.empty:
            continue
        column = frame.columns[0]
        for name, row in rows.items():
            if row in frame.index:
                value = frame.loc[row, column]
                if value == value:  # not NaN
                    found[name] = abs(Decimal(str(value)))
    return found


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("sample", type=Path)
    parser.add_argument("--compare", action="store_true")
    args = parser.parse_args()

    edgar = EdgarFundamentalsProvider(user_agent=DEFAULT_EDGAR_USER_AGENT)
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    missing: dict[str, Counter[str]] = defaultdict(Counter)
    differences: list[dict[str, str]] = []
    agreement: Counter[str] = Counter()

    for line in args.sample.read_text().splitlines():
        symbol, sector, group = line.split("|")
        kind = "financial" if sector == FINANCIAL_SECTOR else "non-financial"
        key = f"{group}/{kind}"
        counts[key]["companies"] += 1
        cik = await edgar.company_id(symbol)
        if cik is None:
            counts[key]["no CIK"] += 1
            continue
        body = await edgar.facts(cik)
        if body is None or "us-gaap" not in body.get("facts", {}):
            counts[key]["no us-gaap facts"] += 1
            continue
        statements = build_statements(body, years=10, quarters=4)
        if not statements.annual:
            counts[key]["no annual year"] += 1
            continue
        counts[key]["with a year"] += 1
        if statements.quarterly:
            counts[key]["with a quarter"] += 1
        newest = statements.annual[0]
        for at in (5, 10):
            years = statements.annual[:at]
            if len(years) == at and all(six_fields(period, sector) for period in years):
                counts[key][f"all six, {at} years"] += 1
        if kind == "non-financial":
            ratios = compute_ratios(newest, sector=sector)
            for name in SIX:
                ok = {
                    "ebit": ratios.ebit is not None,
                    "debt": ratios.total_debt is not None,
                }.get(name, name in newest.figures)
                if not ok:
                    missing[key][name] += 1
            if ratios.roic_pct is not None:
                counts[key]["ROIC newest year"] += 1
            if ratios.ebit_basis == "pretax_income_plus_interest_expense":
                counts[key]["EBIT derived"] += 1
        else:
            if compute_ratios(newest, sector=sector).roe_pct is not None:
                counts[key]["ROE newest year"] += 1
        if args.compare and group == "top" and kind == "non-financial":
            try:
                theirs = await asyncio.to_thread(yfinance_latest, symbol)
            except Exception as exc:  # a comparison, not a dependency
                print(f"yfinance {symbol}: {exc.__class__.__name__}", file=sys.stderr)
                continue
            for name, their_value in theirs.items():
                figure = newest.figures.get(name)
                if figure is None:
                    agreement["absent"] += 1
                    continue
                ours = abs(figure.value)
                if their_value == 0:
                    continue
                gap = abs(ours - their_value) / their_value
                if gap <= AGREE_WITHIN:
                    agreement["within 2%"] += 1
                else:
                    agreement["differ"] += 1
                    differences.append(
                        {
                            "symbol": symbol,
                            "field": name,
                            "ours": str(ours),
                            "yfinance": str(their_value),
                            "tag": ",".join(figure.tags),
                            "year_end": newest.end.isoformat(),
                            "accession": figure.accession,
                        }
                    )

    print(
        json.dumps({"counts": counts, "missing_newest": missing, "agreement": agreement}, indent=1)
    )
    if differences:
        print(json.dumps(differences, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
