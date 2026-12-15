"""A company's financial statements from SEC `companyfacts`: our own bounded mapping (phase E).

`companyfacts` is every XBRL fact a company has filed, by tag: thousands of
tags, each with every period it was reported for, in every filing that
reported it. This module reads a short, fixed list of them into the few
concepts an agent asks about, per period, and nothing else.

**Our own mapping, not `edgartools`** (the user's choice, 2026-11-09; measured
in `docs/PROPOSAL-AGENT-PERFORMANCE.md` section 4.2: on the 75 largest
non-financial stocks it covered 47 against 30 at five years, 40 against 14 at
ten). Do not re-propose the library without new evidence.

**A concept is a list of alternatives, tried in order, per period.** A company
changes tags over the years - revenue moved to
`RevenueFromContractWithCustomerExcludingAssessedTax` with ASC 606 in 2018 - so
the first alternative with a value *for that period* wins, not the first the
company ever used. An alternative may be several tags summed, and then every
part must be reported for the period; a missing part is never read as zero.

**Annual** periods are a 10-K's (10-K/A included) durations of about a year
and the balance-sheet instants at those years' ends. **Quarterly** periods are
the 10-Qs', **as reported**: a 10-Q states its cash-flow lines from the start of
the fiscal year, so Q2's operating cash flow covers six months, and it is given
as six months, with its dates. Nothing here derives a fourth quarter or a
trailing twelve months: every figure is one a filing states (the user,
2026-12-15).

**A restatement wins.** The same period appears again in later filings as a
comparative; the latest filed value is the one kept.

Values are `Decimal` from the filing's own number (guideline 3). Money is in
the fact's unit, USD only: a company reporting in another currency has no USD
facts and comes back without figures, never converted.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Literal

Kind = Literal["duration", "instant"]
Unit = Literal["USD", "shares", "USD/shares"]

#: A year is 365 days; a fiscal year of 52 or 53 weeks is 364 or 371.
ANNUAL_MIN_DAYS = 350
ANNUAL_MAX_DAYS = 380
#: Forms whose figures count. Amendments restate; the latest filed wins.
ANNUAL_FORMS = frozenset({"10-K", "10-K/A"})
QUARTERLY_FORMS = frozenset({"10-Q", "10-Q/A"})
#: Days in a month, for the `months` a reported duration covers.
DAYS_PER_MONTH = Decimal("30.44")


@dataclass(frozen=True, slots=True)
class Concept:
    name: str
    kind: Kind
    unit: Unit
    #: Alternatives in order; each is one tag or several summed. A tag is
    #: `us-gaap` unless it names its taxonomy (`dei:...`).
    alternatives: tuple[tuple[str, ...], ...]


def _one(*tags: str) -> tuple[tuple[str, ...], ...]:
    return tuple((tag,) for tag in tags)


CONCEPTS: tuple[Concept, ...] = (
    Concept(
        "revenue",
        "duration",
        "USD",
        _one(
            "Revenues",
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "SalesRevenueNet",
            "SalesRevenueGoodsNet",
        ),
    ),
    Concept("operating_income", "duration", "USD", _one("OperatingIncomeLoss")),
    Concept(
        "pretax_income",
        "duration",
        "USD",
        _one(
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        ),
    ),
    Concept("income_tax", "duration", "USD", _one("IncomeTaxExpenseBenefit")),
    Concept(
        "interest_expense",
        "duration",
        "USD",
        _one(
            "InterestExpense",
            "InterestExpenseNonoperating",
            "InterestExpenseDebt",
            "InterestAndDebtExpense",
        ),
    ),
    Concept(
        "net_income",
        "duration",
        "USD",
        _one("NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"),
    ),
    Concept("eps_diluted", "duration", "USD/shares", _one("EarningsPerShareDiluted")),
    Concept(
        "operating_cash_flow",
        "duration",
        "USD",
        _one(
            "NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
        ),
    ),
    Concept(
        "capex",
        "duration",
        "USD",
        _one(
            "PaymentsToAcquirePropertyPlantAndEquipment",
            "PaymentsToAcquireProductiveAssets",
            "PaymentsForCapitalImprovements",
        ),
    ),
    Concept(
        "cash",
        "instant",
        "USD",
        _one(
            "CashAndCashEquivalentsAtCarryingValue",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
            "Cash",
        ),
    ),
    Concept("total_assets", "instant", "USD", _one("Assets")),
    Concept(
        "equity",
        "instant",
        "USD",
        _one(
            "StockholdersEquity",
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        ),
    ),
    Concept(
        "long_term_debt",
        "instant",
        "USD",
        (
            ("LongTermDebt",),
            ("LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",),
            ("LongTermDebtNoncurrent", "LongTermDebtCurrent"),
            (
                "LongTermDebtAndCapitalLeaseObligations",
                "LongTermDebtAndCapitalLeaseObligationsCurrent",
            ),
            ("LongTermDebtNoncurrent",),
            ("LongTermDebtAndCapitalLeaseObligations",),
        ),
    ),
    #: Borrowings due within a year that are not long-term debt's current part:
    #: `DebtCurrent` is left out, because it includes that part and would count it twice.
    Concept(
        "short_term_debt",
        "instant",
        "USD",
        _one("ShortTermBorrowings", "CommercialPaper", "LoansPayableCurrent"),
    ),
    #: At the period's end where the balance sheet states it; otherwise the
    #: cover page's count in the filing that reported the period, at its own date
    #: (`_cover_shares`).
    Concept(
        "shares_outstanding",
        "instant",
        "shares",
        _one("CommonStockSharesOutstanding"),
    ),
    Concept(
        "diluted_shares",
        "duration",
        "shares",
        _one("WeightedAverageNumberOfDilutedSharesOutstanding"),
    ),
)
CONCEPTS_BY_NAME: dict[str, Concept] = {concept.name: concept for concept in CONCEPTS}


@dataclass(frozen=True, slots=True)
class Fact:
    """One reported value: a tag's number for a period, in one filing."""

    tag: str
    value: Decimal
    start: date | None
    end: date
    form: str
    filed: date
    accession: str
    #: The filing's fiscal year and period ("FY", "Q3"), as the company names them.
    fiscal_year: int | None = None
    fiscal_period: str | None = None


@dataclass(frozen=True, slots=True)
class Figure:
    """A concept's value for one period, and where it came from."""

    value: Decimal
    #: The tag or tags it was read from, summed when more than one.
    tags: tuple[str, ...]
    start: date | None
    end: date
    #: Whole months the duration covers; None for an instant.
    months: int | None
    form: str
    filed: date
    accession: str


@dataclass(frozen=True, slots=True)
class Period:
    """One period's figures: a fiscal year, or what one 10-Q reported."""

    end: date
    figures: dict[str, Figure] = field(default_factory=dict)
    #: How the filing whose own period this is names it: fiscal 2025, Q3 (`_own_filing`).
    #: A fiscal year ending in January is named by the company, not by its calendar.
    #: None when only a later filing's comparative reports the period, or when the
    #: filing's own label contradicts its dates (`_label`): a wrong name would be
    #: sourced by the figure check.
    fiscal_year: int | None = None
    fiscal_period: str | None = None


@dataclass(frozen=True, slots=True)
class Statements:
    cik: str
    name: str
    #: Newest first.
    annual: tuple[Period, ...]
    quarterly: tuple[Period, ...]


def months_between(start: date, end: date) -> int:
    days = (end - start).days + 1
    return int((Decimal(days) / DAYS_PER_MONTH).to_integral_value())


def _parse_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def facts_of(body: Mapping[str, Any], tag: str, unit: Unit) -> list[Fact]:
    """Every fact `companyfacts` holds for a tag in a unit, unreadable rows skipped."""
    taxonomy, _, name = tag.rpartition(":")
    rows = (
        body.get("facts", {})
        .get(taxonomy or "us-gaap", {})
        .get(name, {})
        .get("units", {})
        .get(unit, [])
    )
    found: list[Fact] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping):
            continue
        end = _parse_date(row.get("end"))
        filed = _parse_date(row.get("filed"))
        start = _parse_date(row.get("start")) if row.get("start") else None
        value = row.get("val")
        if (
            end is None
            or filed is None
            or isinstance(value, bool)
            or not isinstance(value, int | float | str)
        ):
            continue
        try:
            number = Decimal(str(value))
        except ArithmeticError:
            continue
        if not number.is_finite():
            continue
        fiscal_year = row.get("fy")
        fiscal_period = row.get("fp")
        found.append(
            Fact(
                tag=tag,
                value=number,
                start=start,
                end=end,
                form=str(row.get("form", "")),
                filed=filed,
                accession=str(row.get("accn", "")),
                fiscal_year=fiscal_year if isinstance(fiscal_year, int) else None,
                fiscal_period=fiscal_period if isinstance(fiscal_period, str) else None,
            )
        )
    return found


def _is_annual_duration(fact: Fact) -> bool:
    if fact.start is None:
        return False
    return ANNUAL_MIN_DAYS <= (fact.end - fact.start).days + 1 <= ANNUAL_MAX_DAYS


def _latest(facts: Iterable[Fact]) -> Fact | None:
    """The latest filed of the facts: a restatement replaces the first report."""
    return max(facts, key=lambda fact: (fact.filed, fact.accession), default=None)


def _pick(
    by_tag: Mapping[str, list[Fact]],
    concept: Concept,
    end: date,
    annual: bool,
) -> Figure | None:
    """The concept's value at `end`: the first alternative every part of which is reported."""
    forms = ANNUAL_FORMS if annual else QUARTERLY_FORMS | ANNUAL_FORMS
    for alternative in concept.alternatives:
        parts: list[Fact] = []
        for tag in alternative:
            candidates = [
                fact
                for fact in by_tag.get(tag, [])
                if fact.end == end and fact.form in forms and _fits(fact, concept, annual)
            ]
            if not annual and concept.kind == "duration" and candidates:
                # As reported: the shortest duration a filing states for this end -
                # three months where the 10-Q gives them, the year to date where it
                # gives only that (cash flow).
                shortest = min((fact.end - fact.start).days for fact in candidates if fact.start)
                candidates = [
                    fact
                    for fact in candidates
                    if fact.start and (fact.end - fact.start).days == shortest
                ]
            chosen = _latest(candidates)
            if chosen is None:
                break
            parts.append(chosen)
        else:
            first = max(parts, key=lambda fact: (fact.filed, fact.accession))
            start = parts[0].start
            return Figure(
                value=sum((part.value for part in parts), Decimal(0)),
                tags=alternative,
                start=start,
                end=end,
                months=months_between(start, end) if start else None,
                form=first.form,
                filed=first.filed,
                accession=first.accession,
            )
    return None


def _fits(fact: Fact, concept: Concept, annual: bool) -> bool:
    if concept.kind == "instant":
        return fact.start is None
    if fact.start is None:
        return False
    return _is_annual_duration(fact) if annual else not _is_annual_duration(fact)


COVER_SHARES_TAG = "dei:EntityCommonStockSharesOutstanding"


def _own_filing(every: Sequence[Fact], end: date, annual: bool) -> Fact | None:
    """A fact of the filing whose own period ends at `end`: the 10-K of that year, the 10-Q
    of that quarter - never a later filing that repeats the period as a comparative.

    SEC's `fy` and `fp` belong to the filing, not to the fact: the FY 2025 10-K labels
    the 2023 and 2024 columns it repeats `fy=2025` too. A filing's own period is the
    latest it reports, of a year for a 10-K and of less than a year for a 10-Q. The
    earliest filed such filing is the original; None when no filing's own period ends
    there (a history that starts with a later filing's comparatives).
    """
    forms = ANNUAL_FORMS if annual else QUARTERLY_FORMS
    latest: dict[str, date] = {}
    for fact in every:
        if fact.form not in forms or fact.start is None:
            continue
        if _is_annual_duration(fact) != annual:
            continue
        if fact.end > latest.get(fact.accession, date.min):
            latest[fact.accession] = fact.end
    own = [fact for fact in every if latest.get(fact.accession) == end and fact.form in forms]
    return min(own, key=lambda fact: (fact.filed, fact.accession), default=None)


def _cover_shares(
    body: Mapping[str, Any], every: Sequence[Fact], end: date, annual: bool
) -> Figure | None:
    """The shares count on the cover of the filing that first reported `end`.

    A cover states shares outstanding at a date a few weeks after the period,
    and that date is the figure's own `end`, never the period's.
    """
    own = _own_filing(every, end, annual)
    if own is None:
        return None
    cover = _latest(
        fact
        for fact in facts_of(body, COVER_SHARES_TAG, "shares")
        if fact.accession == own.accession
    )
    if cover is None:
        return None
    return Figure(
        value=cover.value,
        tags=(COVER_SHARES_TAG,),
        start=None,
        end=cover.end,
        months=None,
        form=cover.form,
        filed=cover.filed,
        accession=cover.accession,
    )


def _year_ending_after(day: date, year_end: date) -> int:
    """The calendar year in which the fiscal year holding `day` ends, for a company whose
    fiscal years end on `year_end`'s month and day (a 52/53-week year moves a few days,
    never a quarter)."""
    candidate = date(day.year, year_end.month, min(year_end.day, 28))
    return day.year if day <= candidate else day.year + 1


def _label(
    own: Fact | None, end: date, year_end: date | None, annual: bool
) -> tuple[int | None, str | None]:
    """The filing's `fy`/`fp` when its dates agree with them, else no name at all.

    SEC's `fy` is what the filer typed: CrowdStrike's 10-K for the year ending January
    2025 (which it calls fiscal 2025) says `fy=2024`. A name is a figure the check will
    source, so one the dates contradict is dropped; a fiscal year named for the year it
    started (some retailers) is dropped too - a true name refused, never a false one passed.
    """
    if own is None or own.fiscal_year is None:
        return None, None
    if annual:
        expected = end.year
    elif year_end is None:
        return None, None
    else:
        expected = _year_ending_after(end, year_end)
    if own.fiscal_year != expected:
        return None, None
    return own.fiscal_year, own.fiscal_period


def build_statements(body: Mapping[str, Any], *, years: int, quarters: int) -> Statements:
    """The newest `years` fiscal years and `quarters` 10-Q periods of a `companyfacts` body."""
    by_tag: dict[str, list[Fact]] = {}
    for concept in CONCEPTS:
        for alternative in concept.alternatives:
            for tag in alternative:
                if tag not in by_tag:
                    by_tag[tag] = facts_of(body, tag, concept.unit)

    every = [fact for facts in by_tag.values() for fact in facts]
    every_annual_end = sorted(
        {fact.end for fact in every if fact.form in ANNUAL_FORMS and _is_annual_duration(fact)},
        reverse=True,
    )
    annual_ends = every_annual_end[:years]
    year_end = every_annual_end[0] if every_annual_end else None
    quarter_ends = sorted(
        {
            fact.end
            for fact in every
            if fact.form in QUARTERLY_FORMS
            and fact.start is not None
            and not _is_annual_duration(fact)
        },
        reverse=True,
    )[:quarters]

    def periods(ends: Sequence[date], annual: bool) -> tuple[Period, ...]:
        built: list[Period] = []
        for end in ends:
            figures = {
                concept.name: figure
                for concept in CONCEPTS
                if (figure := _pick(by_tag, concept, end, annual)) is not None
            }
            if figures and "shares_outstanding" not in figures:
                cover = _cover_shares(body, every, end, annual)
                if cover is not None:
                    figures["shares_outstanding"] = cover
            if figures:
                fiscal_year, fiscal_period = _label(
                    _own_filing(every, end, annual), end, year_end, annual
                )
                built.append(
                    Period(
                        end=end,
                        figures=figures,
                        fiscal_year=fiscal_year,
                        fiscal_period=fiscal_period,
                    )
                )
        return tuple(built)

    return Statements(
        cik=f"{int(body.get('cik', 0)):010d}",
        name=str(body.get("entityName", "")),
        annual=periods(annual_ends, annual=True),
        quarterly=periods(quarter_ends, annual=False),
    )
