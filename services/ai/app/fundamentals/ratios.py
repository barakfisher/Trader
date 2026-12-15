"""What code computes from one fiscal year's figures: EBIT, free cash flow, ROIC and the rest.

Computed here, never by a model (guideline 7): a ratio a thesis quotes has to be
in a tool result for the evidence validator to find, and the arithmetic has to
be the same every time. `Decimal` throughout; each result is rounded once, at
`RATIO_PLACES`, where it leaves this module (guideline 3).

**Annual only** (the user, 2026-12-15). A ratio mixes a year's flows with the
balance sheet at that year's end, both from the same filing's period; a 10-Q's
six-month cash flow against its quarter's income would mix periods.

**Definitions** - each the common one, written down so a reader can check it:

- `ebit`: operating income as reported; where a company reports none, pre-tax
  income plus interest expense, both reported for the year. `ebit_basis` says
  which.
- `free_cash_flow`: operating cash flow less capital expenditure.
- `tax_rate_pct`: income tax over pre-tax income, only where pre-tax income is
  positive and the rate falls between 0 and 1; otherwise there is no rate.
- `roic_pct`: EBIT after tax at that rate, over invested capital (debt, short-
  and long-term, plus equity, less cash). A year with a loss has no tax to
  take off, so its after-tax EBIT is its EBIT; a profitable year with no
  usable rate has no ROIC. No invented rate fills the gap.
- `debt_to_ebit`: total debt over EBIT, only where EBIT is positive.
- `roe_pct`: net income over equity, only where equity is positive.
- `book_value_per_share`: equity over shares outstanding.

**A financial company** (a bank, an insurer: sector "Financial Services") has
no EBIT, ROIC or debt to EBIT: its debt is what it lends from and its deposits
sit among its liabilities, so the figures would mislead. Each is `None` with
`NOT_MEANINGFUL_FOR_FINANCIALS` as the reason, so an agent reads "does not
apply", not "missing". ROE and book value per share are what it is read by.

A missing input makes its result `None`, never zero.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal

from app.fundamentals.statements import Period

#: Decimal places a ratio keeps: 0.2812 is written 28.12%.
RATIO_PLACES = 4
#: Yahoo's sector for banks, insurers, brokers and asset managers.
FINANCIAL_SECTOR = "Financial Services"
NOT_MEANINGFUL_FOR_FINANCIALS = "not meaningful for a financial company"

EBIT_FROM_OPERATING_INCOME = "operating_income"
EBIT_FROM_PRETAX_PLUS_INTEREST = "pretax_income_plus_interest_expense"

#: The ratios a financial company does not get.
FINANCIALS_EXCLUDED = ("ebit", "roic_pct", "debt_to_ebit")


@dataclass(frozen=True, slots=True)
class Ratios:
    ebit: Decimal | None = None
    ebit_basis: str | None = None
    free_cash_flow: Decimal | None = None
    total_debt: Decimal | None = None
    tax_rate_pct: Decimal | None = None
    roic_pct: Decimal | None = None
    debt_to_ebit: Decimal | None = None
    roe_pct: Decimal | None = None
    book_value_per_share: Decimal | None = None
    #: Why a ratio is None when the reason is not a missing input.
    not_applicable: dict[str, str] = field(default_factory=dict)


def _round(value: Decimal) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-RATIO_PLACES), rounding=ROUND_HALF_EVEN)


def _value(period: Period, name: str) -> Decimal | None:
    figure = period.figures.get(name)
    return figure.value if figure is not None else None


def compute_ratios(period: Period, *, sector: str | None) -> Ratios:
    """One fiscal year's ratios. `sector` decides whether the company is financial."""
    operating_income = _value(period, "operating_income")
    pretax = _value(period, "pretax_income")
    interest = _value(period, "interest_expense")
    tax = _value(period, "income_tax")
    net_income = _value(period, "net_income")
    cash_flow = _value(period, "operating_cash_flow")
    capex = _value(period, "capex")
    cash = _value(period, "cash")
    equity = _value(period, "equity")
    long_term = _value(period, "long_term_debt")
    short_term = _value(period, "short_term_debt")
    shares = _value(period, "shares_outstanding")

    free_cash_flow = cash_flow - capex if cash_flow is not None and capex is not None else None
    # Long-term debt is the figure; a short-term borrowing is added where the
    # company reports one. A company that reports none has none to add.
    total_debt = long_term + (short_term or Decimal(0)) if long_term is not None else None
    roe = (
        _round(net_income / equity)
        if net_income is not None and equity is not None and equity > 0
        else None
    )
    book_value = (
        _round(equity / shares)
        if equity is not None and shares is not None and shares > 0
        else None
    )

    if sector == FINANCIAL_SECTOR:
        return Ratios(
            free_cash_flow=free_cash_flow,
            total_debt=total_debt,
            roe_pct=roe,
            book_value_per_share=book_value,
            not_applicable={name: NOT_MEANINGFUL_FOR_FINANCIALS for name in FINANCIALS_EXCLUDED},
        )

    if operating_income is not None:
        ebit, basis = operating_income, EBIT_FROM_OPERATING_INCOME
    elif pretax is not None and interest is not None:
        ebit, basis = pretax + interest, EBIT_FROM_PRETAX_PLUS_INTEREST
    else:
        ebit, basis = None, None

    tax_rate = None
    if tax is not None and pretax is not None and pretax > 0:
        rate = tax / pretax
        if Decimal(0) <= rate <= Decimal(1):
            tax_rate = rate

    after_tax = None
    if ebit is not None:
        if ebit <= 0:
            after_tax = ebit
        elif tax_rate is not None:
            after_tax = ebit * (1 - tax_rate)

    roic = None
    if after_tax is not None and total_debt is not None and equity is not None and cash is not None:
        invested = total_debt + equity - cash
        if invested > 0:
            roic = _round(after_tax / invested)

    debt_to_ebit = (
        _round(total_debt / ebit)
        if total_debt is not None and ebit is not None and ebit > 0
        else None
    )
    return Ratios(
        ebit=ebit,
        ebit_basis=basis,
        free_cash_flow=free_cash_flow,
        total_debt=total_debt,
        tax_rate_pct=_round(tax_rate) if tax_rate is not None else None,
        roic_pct=roic,
        debt_to_ebit=debt_to_ebit,
        roe_pct=roe,
        book_value_per_share=book_value,
    )
