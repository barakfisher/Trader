"""The statements mapping: which fact is a concept's value for a period (phase E)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.fundamentals.statements import (
    ANNUAL_FORMS,
    ANNUAL_MAX_DAYS,
    COVER_SHARES_TAG,
    build_statements,
    months_between,
)

FIXTURE = Path(__file__).resolve().parents[3] / "data" / "fixtures" / "fundamentals.json"


def body(
    facts: dict[str, dict[str, list[dict[str, Any]]]], dei: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "cik": 1,
        "entityName": "Example Co",
        "facts": {
            "us-gaap": {tag: {"units": units} for tag, units in facts.items()},
            "dei": {tag: {"units": units} for tag, units in (dei or {}).items()},
        },
    }


def row(
    val: Any, end: str, *, start: str | None, form: str = "10-K", filed: str, accn: str = "a"
) -> dict[str, Any]:
    fact = {"val": val, "end": end, "form": form, "filed": filed, "accn": accn}
    if start is not None:
        fact["start"] = start
    return fact


def year(val: Any, end_year: int, *, filed: str | None = None, accn: str = "a") -> dict[str, Any]:
    return row(
        val,
        f"{end_year}-12-31",
        start=f"{end_year}-01-01",
        filed=filed or f"{end_year + 1}-02-20",
        accn=accn,
    )


def test_a_fiscal_year_is_read_from_the_10k() -> None:
    statements = build_statements(
        body({"Revenues": {"USD": [year(100, 2024), year(110, 2025)]}}), years=5, quarters=0
    )
    assert [period.end for period in statements.annual] == [date(2025, 12, 31), date(2024, 12, 31)]
    figure = statements.annual[0].figures["revenue"]
    assert figure.value == Decimal(110)
    assert figure.months == 12
    assert figure.tags == ("Revenues",)


def test_a_restatement_replaces_the_first_report() -> None:
    first = year(100, 2024, filed="2025-02-20", accn="first")
    restated = year(95, 2024, filed="2026-02-20", accn="later")
    statements = build_statements(
        body({"Revenues": {"USD": [first, restated]}}), years=5, quarters=0
    )
    assert statements.annual[0].figures["revenue"].value == Decimal(95)
    assert statements.annual[0].figures["revenue"].accession == "later"


def test_the_alternative_is_chosen_per_period_not_per_company() -> None:
    # ASC 606 moved revenue to a new tag; the old years keep the old one.
    statements = build_statements(
        body(
            {
                "SalesRevenueNet": {"USD": [year(80, 2017)]},
                "RevenueFromContractWithCustomerExcludingAssessedTax": {"USD": [year(90, 2018)]},
            }
        ),
        years=5,
        quarters=0,
    )
    by_end = {period.end.year: period.figures["revenue"] for period in statements.annual}
    assert by_end[2018].tags == ("RevenueFromContractWithCustomerExcludingAssessedTax",)
    assert by_end[2017].tags == ("SalesRevenueNet",)


def test_a_summed_alternative_needs_every_part() -> None:
    instant = lambda val: row(val, "2025-12-31", start=None, filed="2026-02-20")  # noqa: E731
    both = build_statements(
        body(
            {
                "Revenues": {"USD": [year(1, 2025)]},
                "LongTermDebtNoncurrent": {"USD": [instant(40)]},
                "LongTermDebtCurrent": {"USD": [instant(5)]},
            }
        ),
        years=1,
        quarters=0,
    )
    debt = both.annual[0].figures["long_term_debt"]
    assert debt.value == Decimal(45)
    assert debt.tags == ("LongTermDebtNoncurrent", "LongTermDebtCurrent")

    # Without the current part, the noncurrent figure stands alone and says so:
    # a missing part is never read as zero.
    alone = build_statements(
        body(
            {"Revenues": {"USD": [year(1, 2025)]}, "LongTermDebtNoncurrent": {"USD": [instant(40)]}}
        ),
        years=1,
        quarters=0,
    )
    assert alone.annual[0].figures["long_term_debt"].tags == ("LongTermDebtNoncurrent",)


def test_a_duration_longer_than_a_year_is_not_a_year() -> None:
    long = row(100, "2025-12-31", start="2024-01-01", filed="2026-02-20")
    assert (date(2025, 12, 31) - date(2024, 1, 1)).days + 1 > ANNUAL_MAX_DAYS
    statements = build_statements(body({"Revenues": {"USD": [long]}}), years=5, quarters=0)
    assert statements.annual == ()


def test_a_quarter_is_as_reported_with_the_months_it_covers() -> None:
    three = row(30, "2026-06-30", start="2026-04-01", form="10-Q", filed="2026-07-29")
    six = row(55, "2026-06-30", start="2026-01-01", form="10-Q", filed="2026-07-29")
    cash_flow_ytd = row(70, "2026-06-30", start="2026-01-01", form="10-Q", filed="2026-07-29")
    statements = build_statements(
        body(
            {
                "Revenues": {"USD": [three, six]},
                "NetCashProvidedByUsedInOperatingActivities": {"USD": [cash_flow_ytd]},
            }
        ),
        years=0,
        quarters=4,
    )
    quarter = statements.quarterly[0]
    assert quarter.figures["revenue"].value == Decimal(30)
    assert quarter.figures["revenue"].months == 3
    # A 10-Q states cash flow from the year's start only: six months, given as six.
    assert quarter.figures["operating_cash_flow"].value == Decimal(70)
    assert quarter.figures["operating_cash_flow"].months == 6


def test_shares_come_from_the_cover_of_the_filing_that_reported_the_year() -> None:
    cover = row(4_300, "2026-02-18", start=None, filed="2026-02-20", accn="ten-k")
    statements = build_statements(
        body(
            {"Revenues": {"USD": [year(1, 2025, accn="ten-k")]}},
            dei={"EntityCommonStockSharesOutstanding": {"shares": [cover]}},
        ),
        years=1,
        quarters=0,
    )
    shares = statements.annual[0].figures["shares_outstanding"]
    assert shares.value == Decimal(4_300)
    assert shares.tags == (COVER_SHARES_TAG,)
    # The cover's own date, never the year's end.
    assert shares.end == date(2026, 2, 18)


def test_a_fact_in_another_currency_is_not_read() -> None:
    statements = build_statements(
        body({"Revenues": {"EUR": [year(100, 2025)]}}), years=5, quarters=0
    )
    assert statements.annual == ()


def test_unreadable_rows_are_skipped() -> None:
    bad = [{"val": "x", "end": "2025-12-31"}, {"end": "nope"}, {"val": True, "end": "2025-12-31"}]
    statements = build_statements(
        body({"Revenues": {"USD": [*bad, year(5, 2025)]}}), years=5, quarters=0
    )
    assert statements.annual[0].figures["revenue"].value == Decimal(5)


def test_months_count_a_fiscal_quarter_as_three() -> None:
    assert months_between(date(2026, 4, 4), date(2026, 7, 3)) == 3
    assert months_between(date(2026, 1, 1), date(2026, 7, 3)) == 6


def test_the_fixture_reads_like_the_filings() -> None:
    """KO's FY 2025 10-K and Q3 2026 10-Q, as SEC published them on 2026-12-15."""
    data = json.loads(FIXTURE.read_text())
    ko = build_statements(data["companies"]["21344"], years=10, quarters=8)
    newest = ko.annual[0]
    assert newest.end == date(2025, 12, 31)
    assert newest.figures["revenue"].value == Decimal(47_941_000_000)
    assert newest.figures["operating_cash_flow"].value == Decimal(7_408_000_000)
    q3 = next(period for period in ko.quarterly if period.end == date(2026, 10, 2))
    assert q3.figures["operating_cash_flow"].months == 9
    assert q3.figures["revenue"].months == 3


def labelled(
    val: Any, end_year: int, *, fy: int, accn: str, filed: str, form: str = "10-K"
) -> dict:
    fact = year(val, end_year, filed=filed, accn=accn)
    return {**fact, "fy": fy, "fp": "FY", "form": form}


def test_a_period_is_named_by_its_own_filing_not_a_later_comparative() -> None:
    # SEC's fy belongs to the filing: the FY2025 10-K labels the 2023 and 2024
    # columns it repeats fy=2025. Our history starts with that 10-K, so 2023 and
    # 2024 have no filing of their own - and no name, rather than a wrong one.
    tenk = "2026-02-20"
    facts = [
        labelled(100, 2023, fy=2025, accn="k25", filed=tenk),
        labelled(110, 2024, fy=2025, accn="k25", filed=tenk),
        labelled(120, 2025, fy=2025, accn="k25", filed=tenk),
        labelled(130, 2026, fy=2026, accn="k26", filed="2027-02-20"),
        labelled(120, 2025, fy=2026, accn="k26", filed="2027-02-20"),
    ]
    statements = build_statements(body({"Revenues": {"USD": facts}}), years=10, quarters=0)
    names = {period.end.year: period.fiscal_year for period in statements.annual}
    assert names == {2026: 2026, 2025: 2025, 2024: None, 2023: None}


def test_a_quarter_repeated_a_year_later_keeps_its_own_name() -> None:
    def quarter(val: int, end: str, start: str, *, fy: int, accn: str, filed: str) -> dict:
        fact = row(val, end, start=start, form="10-Q", filed=filed, accn=accn)
        return {**fact, "fy": fy, "fp": "Q3"}

    facts = [
        quarter(10, "2024-09-30", "2024-07-01", fy=2024, accn="q24", filed="2024-10-30"),
        quarter(12, "2025-09-30", "2025-07-01", fy=2025, accn="q25", filed="2025-10-30"),
        quarter(10, "2024-09-30", "2024-07-01", fy=2025, accn="q25", filed="2025-10-30"),
        # A quarter is named against its fiscal year's end, which a 10-K gives.
        year(40, 2024),
    ]
    statements = build_statements(body({"Revenues": {"USD": facts}}), years=0, quarters=8)
    names = {period.end.year: period.fiscal_year for period in statements.quarterly}
    assert names == {2025: 2025, 2024: 2024}


def test_an_amended_10k_restates_like_a_10k() -> None:
    assert "10-K/A" in ANNUAL_FORMS
    original = year(100, 2024, filed="2025-02-20", accn="orig")
    amended = {**year(97, 2024, filed="2025-06-01", accn="amend"), "form": "10-K/A"}
    statements = build_statements(
        body({"Revenues": {"USD": [original, amended]}}), years=5, quarters=0
    )
    assert statements.annual[0].figures["revenue"].value == Decimal(97)


def test_years_and_quarters_are_capped_newest_first() -> None:
    years = [year(100 + n, 2010 + n) for n in range(15)]
    statements = build_statements(body({"Revenues": {"USD": years}}), years=10, quarters=0)
    assert len(statements.annual) == 10
    assert statements.annual[0].end == date(2024, 12, 31)


def test_no_quarter_is_made_from_a_year() -> None:
    # A fiscal year's end has a 10-K, not a 10-Q: no fourth quarter appears.
    facts = [
        year(400, 2024),
        row(100, "2024-09-30", start="2024-07-01", form="10-Q", filed="2024-10-30"),
    ]
    statements = build_statements(body({"Revenues": {"USD": facts}}), years=5, quarters=8)
    assert [period.end for period in statements.quarterly] == [date(2024, 9, 30)]


def test_a_label_the_dates_contradict_is_dropped() -> None:
    # As CrowdStrike filed it: years end January 31, and the 10-K for the year
    # ending January 2025 (its fiscal 2025) says fy=2024; its next 10-K says 2026.
    def jan(val: int, end_year: int, *, fy: int, accn: str) -> dict:
        fact = row(
            val,
            f"{end_year}-01-31",
            start=f"{end_year - 1}-02-01",
            filed=f"{end_year}-03-05",
            accn=accn,
        )
        return {**fact, "fy": fy, "fp": "FY"}

    def q1(val: int, end_year: int, *, fy: int, accn: str) -> dict:
        fact = row(
            val,
            f"{end_year}-04-30",
            start=f"{end_year}-02-01",
            form="10-Q",
            filed=f"{end_year}-06-04",
            accn=accn,
        )
        return {**fact, "fy": fy, "fp": "Q1"}

    facts = [
        jan(10, 2025, fy=2024, accn="k25"),
        jan(12, 2026, fy=2026, accn="k26"),
        q1(3, 2025, fy=2025, accn="q25"),
        q1(4, 2026, fy=2027, accn="q26"),
    ]
    statements = build_statements(body({"Revenues": {"USD": facts}}), years=5, quarters=8)
    assert [(p.end.year, p.fiscal_year) for p in statements.annual] == [(2026, 2026), (2025, None)]
    assert [(p.end.year, p.fiscal_year, p.fiscal_period) for p in statements.quarterly] == [
        (2026, 2027, "Q1"),
        (2025, None, None),
    ]
