"""`get_fundamentals`: a company's statements as an agent or the assistant reads them.

**The agent picks the period** (the user, 2026-12-15): `annual`, the default,
for fiscal years from 10-Ks with the ratios code computes from each; or
`quarterly`, for what each 10-Q reported, as reported - every flow carries the
`months` it covers, since a 10-Q's cash flow runs from the start of the fiscal
year. No fourth quarter and no trailing twelve months are derived.

**Every figure is a decimal string** a thesis can quote and the evidence
validator finds: money in dollars ("47941000000.00"), which the validator also
reads written as "$47.9 billion" (D452); ratios as ratios under
a `_pct` key ("0.2812", written 28.12%). A figure the filing does not state is
listed in `not_reported`, never zero (guideline 7). The filing's accession
number and tags stay in the store: an accession's digits would source numbers
no figure means.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from app.core.money import minor_to_decimal_string, to_minor
from app.fundamentals.lookup import look_up
from app.fundamentals.ratios import (
    FINANCIAL_SECTOR,
    FINANCIALS_EXCLUDED,
    NOT_MEANINGFUL_FOR_FINANCIALS,
    Ratios,
    compute_ratios,
)
from app.fundamentals.statements import CONCEPTS, CONCEPTS_BY_NAME, Figure, Period, Statements

if TYPE_CHECKING:
    from app.agents.tools import ToolContext

DEFAULT_YEARS = 5
MAX_YEARS = 10
DEFAULT_QUARTERS = 4
MAX_QUARTERS = 8
CURRENCY = "USD"
SOURCE = "SEC EDGAR, the company's XBRL filings"

_SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9.^-]{0,19}$")

NOTE = (
    "Figures are as the company reported them to the SEC, in USD; a figure the filing does "
    "not state is in not_reported, never zero. Annual ratios are computed by the app from "
    "the same fiscal year. Quarterly figures are as each 10-Q reported them: a flow's "
    "`months` says how long it covers (a 10-Q's cash flow runs from the fiscal year's start)."
)


def _number(value: Decimal) -> str:
    return format(value.normalize(), "f") if value == value.to_integral() else format(value, "f")


def _money(value: Decimal) -> str:
    return minor_to_decimal_string(to_minor(value, CURRENCY), CURRENCY)


def _figure_value(name: str, figure: Figure) -> str:
    unit = CONCEPTS_BY_NAME[name].unit
    if unit == "USD":
        return _money(figure.value)
    return _number(figure.value)


def _ratios(ratios: Ratios) -> dict[str, Any]:
    shown: dict[str, Any] = {}
    for name, value in (
        ("ebit", ratios.ebit),
        ("free_cash_flow", ratios.free_cash_flow),
        ("total_debt", ratios.total_debt),
    ):
        if value is not None:
            shown[name] = _money(value)
    if ratios.ebit_basis is not None:
        shown["ebit_basis"] = ratios.ebit_basis
    for name, value in (
        ("tax_rate_pct", ratios.tax_rate_pct),
        ("roic_pct", ratios.roic_pct),
        ("roe_pct", ratios.roe_pct),
        ("debt_to_ebit", ratios.debt_to_ebit),
        ("book_value_per_share", ratios.book_value_per_share),
    ):
        if value is not None:
            shown[name] = format(value, "f")
    return shown


def _annual(period: Period, sector: str | None) -> dict[str, Any]:
    first = next(iter(period.figures.values()))
    row: dict[str, Any] = {
        "fiscal_year": period.fiscal_year,
        "fiscal_year_end": period.end.isoformat(),
        "form": first.form,
        "filed": max(figure.filed for figure in period.figures.values()).isoformat(),
    }
    for concept in CONCEPTS:
        figure = period.figures.get(concept.name)
        if figure is None:
            continue
        row[concept.name] = _figure_value(concept.name, figure)
        if figure.end != period.end:
            # The cover page's share count is at its own date, weeks after the year.
            row[f"{concept.name}_as_of"] = figure.end.isoformat()
    row.update(_ratios(compute_ratios(period, sector=sector)))
    row["not_reported"] = [c.name for c in CONCEPTS if c.name not in period.figures]
    return row


def _quarterly(period: Period) -> dict[str, Any]:
    row: dict[str, Any] = {
        "fiscal_year": period.fiscal_year,
        "fiscal_period": period.fiscal_period,
        "period_end": period.end.isoformat(),
        "filed": max(figure.filed for figure in period.figures.values()).isoformat(),
    }
    for concept in CONCEPTS:
        figure = period.figures.get(concept.name)
        if figure is None:
            continue
        value = _figure_value(concept.name, figure)
        if concept.kind == "duration":
            row[concept.name] = {"value": value, "months": figure.months}
        else:
            row[concept.name] = value
            if figure.end != period.end:
                row[f"{concept.name}_as_of"] = figure.end.isoformat()
    row["not_reported"] = [c.name for c in CONCEPTS if c.name not in period.figures]
    return row


def _sector(context: ToolContext, symbol: str) -> str | None:
    with context.engine.connect() as connection:
        return connection.execute(
            text(
                "SELECT p.sector FROM instruments i "
                "JOIN instrument_profiles p ON p.instrument_id = i.id WHERE i.symbol = :symbol"
            ),
            {"symbol": symbol},
        ).scalar_one_or_none()


def _count(arguments: Mapping[str, Any], default: int, most: int) -> int:
    value = arguments.get("periods")
    if isinstance(value, int) and not isinstance(value, bool):
        return max(1, min(value, most))
    return default


def format_statements(
    statements: Statements,
    *,
    period: str,
    count: int,
    sector: str | None,
) -> dict[str, Any]:
    if period == "quarterly":
        return {"periods": [_quarterly(p) for p in statements.quarterly[:count]]}
    answer: dict[str, Any] = {"periods": [_annual(p, sector) for p in statements.annual[:count]]}
    if sector == FINANCIAL_SECTOR:
        answer["not_applicable"] = dict.fromkeys(FINANCIALS_EXCLUDED, NOT_MEANINGFUL_FOR_FINANCIALS)
    elif sector is None:
        answer["sector"] = None
        answer["sector_note"] = (
            "not in the universe, so whether it is a bank or insurer is unknown; if it is one, "
            "EBIT, ROIC and debt to EBIT do not apply to it"
        )
    return answer


async def get_fundamentals(context: ToolContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    raw = arguments.get("symbol")
    symbol = raw.strip().upper() if isinstance(raw, str) else ""
    if not _SYMBOL.match(symbol):
        return {"error": "symbol is one ticker, e.g. KO"}
    period = arguments.get("period", "annual")
    if period not in ("annual", "quarterly"):
        return {"error": "period is 'annual' or 'quarterly'"}
    count = (
        _count(arguments, DEFAULT_QUARTERS, MAX_QUARTERS)
        if period == "quarterly"
        else _count(arguments, DEFAULT_YEARS, MAX_YEARS)
    )

    lookup = await look_up(context.engine, context.fundamentals, symbol, context.now)
    stored = lookup.stored
    if stored is None:
        return {
            "symbol": symbol,
            "statements": None,
            "note": (
                "fetching statements is switched off on this installation and nothing is stored; "
                "no figures are available"
                if lookup.source_off
                else "the SEC could not be reached and nothing is stored; no figures are available"
            ),
        }
    answer: dict[str, Any] = {
        "symbol": symbol,
        "source": SOURCE,
        "fetched_at": _iso(stored.fetched_at),
    }
    if lookup.refresh_failed:
        answer["refresh_failed"] = True
    if lookup.source_off:
        answer["source_off"] = True
    if stored.status == "no_company":
        answer["statements"] = None
        answer["note"] = (
            "the SEC lists no company under this ticker (a fund, or a company listed abroad); "
            "no figures are available"
        )
        return answer
    if stored.status == "no_facts" or stored.statements is None:
        answer["statements"] = None
        answer["note"] = "the company files no XBRL financial data with the SEC; no figures"
        return answer
    statements = stored.statements
    periods = statements.quarterly if period == "quarterly" else statements.annual
    answer["company"] = statements.name
    answer["currency"] = CURRENCY
    answer["period"] = period
    if not periods:
        answer["periods"] = []
        answer["note"] = (
            f"the company has filed no {'10-Q' if period == 'quarterly' else '10-K'} figures "
            "under this registrant (a foreign filer reports on other forms; a new registrant "
            "has no history yet)"
        )
        return answer
    answer.update(
        format_statements(statements, period=period, count=count, sector=_sector(context, symbol))
    )
    answer["note"] = NOTE
    return answer


def _iso(moment: datetime) -> str:
    return moment.isoformat()
