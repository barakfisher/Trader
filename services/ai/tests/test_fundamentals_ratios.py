"""What code computes from a fiscal year: each definition, and None for what it cannot."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.fundamentals.ratios import (
    EBIT_FROM_OPERATING_INCOME,
    EBIT_FROM_PRETAX_PLUS_INTEREST,
    FINANCIAL_SECTOR,
    FINANCIALS_EXCLUDED,
    NOT_MEANINGFUL_FOR_FINANCIALS,
    RATIO_PLACES,
    compute_ratios,
)
from app.fundamentals.statements import Figure, Period

END = date(2025, 12, 31)
PLACES = Decimal(1).scaleb(-RATIO_PLACES)


def period(**values: int) -> Period:
    return Period(
        end=END,
        figures={
            name: Figure(
                value=Decimal(value),
                tags=(name,),
                start=None,
                end=END,
                months=None,
                form="10-K",
                filed=date(2026, 2, 20),
                accession="a",
            )
            for name, value in values.items()
        },
    )


COMPANY = dict(
    operating_income=200,
    pretax_income=180,
    income_tax=36,
    interest_expense=20,
    net_income=144,
    operating_cash_flow=250,
    capex=50,
    cash=100,
    equity=600,
    long_term_debt=400,
    short_term_debt=100,
    shares_outstanding=50,
)


def test_a_company_gets_every_ratio_by_its_definition() -> None:
    ratios = compute_ratios(period(**COMPANY), sector="Consumer Defensive")
    tax_rate = Decimal(36) / Decimal(180)
    invested = Decimal(400 + 100 + 600 - 100)
    assert ratios.ebit == Decimal(200)
    assert ratios.ebit_basis == EBIT_FROM_OPERATING_INCOME
    assert ratios.free_cash_flow == Decimal(200)
    assert ratios.total_debt == Decimal(500)
    assert ratios.tax_rate_pct == tax_rate.quantize(PLACES)
    assert ratios.roic_pct == (Decimal(200) * (1 - tax_rate) / invested).quantize(PLACES)
    assert ratios.debt_to_ebit == (Decimal(500) / Decimal(200)).quantize(PLACES)
    assert ratios.roe_pct == (Decimal(144) / Decimal(600)).quantize(PLACES)
    assert ratios.book_value_per_share == (Decimal(600) / Decimal(50)).quantize(PLACES)
    assert ratios.not_applicable == {}


def test_ebit_is_derived_only_from_both_of_its_parts() -> None:
    without_operating = {k: v for k, v in COMPANY.items() if k != "operating_income"}
    derived = compute_ratios(period(**without_operating), sector=None)
    assert derived.ebit == Decimal(180 + 20)
    assert derived.ebit_basis == EBIT_FROM_PRETAX_PLUS_INTEREST

    neither = {k: v for k, v in without_operating.items() if k != "interest_expense"}
    missing = compute_ratios(period(**neither), sector=None)
    assert missing.ebit is None
    assert missing.roic_pct is None
    assert missing.debt_to_ebit is None


def test_a_profitable_year_with_no_usable_tax_rate_has_no_roic() -> None:
    # A tax above pre-tax income is no rate; no invented one fills the gap.
    ratios = compute_ratios(period(**{**COMPANY, "income_tax": 400}), sector=None)
    assert ratios.tax_rate_pct is None
    assert ratios.roic_pct is None


def test_a_loss_year_has_no_tax_to_take_off() -> None:
    loss = {**COMPANY, "operating_income": -50, "pretax_income": -70, "income_tax": 5}
    ratios = compute_ratios(period(**loss), sector=None)
    assert ratios.tax_rate_pct is None
    assert ratios.roic_pct == (Decimal(-50) / Decimal(400 + 100 + 600 - 100)).quantize(PLACES)
    assert ratios.debt_to_ebit is None


def test_a_missing_short_term_borrowing_adds_nothing_but_missing_debt_is_none() -> None:
    no_short = {k: v for k, v in COMPANY.items() if k != "short_term_debt"}
    assert compute_ratios(period(**no_short), sector=None).total_debt == Decimal(400)
    no_debt = {k: v for k, v in no_short.items() if k != "long_term_debt"}
    ratios = compute_ratios(period(**no_debt), sector=None)
    assert ratios.total_debt is None
    assert ratios.roic_pct is None


def test_a_financial_company_is_read_by_roe_and_book_value() -> None:
    ratios = compute_ratios(period(**COMPANY), sector=FINANCIAL_SECTOR)
    for name in FINANCIALS_EXCLUDED:
        assert getattr(ratios, name) is None
        assert ratios.not_applicable[name] == NOT_MEANINGFUL_FOR_FINANCIALS
    assert ratios.roe_pct == (Decimal(144) / Decimal(600)).quantize(PLACES)
    assert ratios.book_value_per_share is not None


def test_negative_equity_has_no_roe_but_states_its_book_value() -> None:
    # A return on negative equity reads as its opposite; a negative book value
    # per share is what the balance sheet says (buybacks beyond earnings).
    ratios = compute_ratios(period(**{**COMPANY, "equity": -10}), sector=None)
    assert ratios.roe_pct is None
    assert ratios.book_value_per_share is not None and ratios.book_value_per_share < 0
