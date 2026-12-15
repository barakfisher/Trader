"""`get_fundamentals` as a model reads it: what it says, and that a thesis quoting it passes."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.fundamentals import answer as answer_module
from app.fundamentals.answer import (
    DEFAULT_QUARTERS,
    DEFAULT_YEARS,
    MAX_YEARS,
    get_fundamentals,
)
from app.fundamentals.fixture import FixtureFundamentalsProvider
from app.fundamentals.lookup import KEPT_QUARTERS, KEPT_YEARS, Lookup
from app.fundamentals.ratios import (
    FINANCIAL_SECTOR,
    FINANCIALS_EXCLUDED,
    NOT_MEANINGFUL_FOR_FINANCIALS,
)
from app.fundamentals.statements import build_statements
from app.fundamentals.store import StoredFundamentals
from app.narration.evidence_validator import unsourced_figures

FIXTURE = Path(__file__).resolve().parents[3] / "data" / "fixtures" / "fundamentals.json"
NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
KO, JPM = "21344", "19617"


class Context:
    engine = None
    fundamentals = FixtureFundamentalsProvider(data=json.loads(FIXTURE.read_text()))
    now = NOW


def stored(cik: str, symbol: str) -> StoredFundamentals:
    body = json.loads(FIXTURE.read_text())["companies"][cik]
    statements = build_statements(body, years=KEPT_YEARS, quarters=KEPT_QUARTERS)
    return StoredFundamentals(
        symbol=symbol,
        provider="fixture",
        status="ok",
        company_id=statements.cik,
        company_name=statements.name,
        statements=statements,
        mapping_version="v",
        fetched_at=NOW,
    )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"lookup": None, "sector": "Consumer Defensive"}

    async def fake_look_up(*_: Any) -> Lookup:
        return state["lookup"]

    monkeypatch.setattr(answer_module, "look_up", fake_look_up)
    monkeypatch.setattr(answer_module, "_sector", lambda _c, _s: state["sector"])
    return state


async def test_annual_years_carry_figures_ratios_and_what_is_not_reported(
    world: dict[str, Any],
) -> None:
    world["lookup"] = Lookup(stored(KO, "KO"))
    result = await get_fundamentals(Context(), {"symbol": "ko"})  # type: ignore[arg-type]
    assert result["symbol"] == "KO"
    assert result["period"] == "annual"
    newest = result["periods"][0]
    assert newest["fiscal_year_end"] == "2025-12-31"
    assert newest["fiscal_year"] == 2025
    assert newest["revenue"] == "47941000000.00"
    assert newest["eps_diluted"] == "3.04"
    assert "roic_pct" in newest and "roe_pct" in newest
    assert newest["ebit_basis"] == "operating_income"
    assert isinstance(newest["not_reported"], list)


async def test_a_thesis_quoting_the_answer_passes_the_figure_check(
    world: dict[str, Any],
) -> None:
    world["lookup"] = Lookup(stored(KO, "KO"))
    result = await get_fundamentals(Context(), {"symbol": "KO"})  # type: ignore[arg-type]
    roe = Decimal(result["periods"][0]["roe_pct"]) * 100
    thesis = (
        f"Coca-Cola's revenue was $47.9 billion in fiscal 2025 (הכנסות של 47.9 מיליארד), "
        f"operating cash flow $7.41B, and its ROE {roe:.1f}%."
    )
    assert unsourced_figures(thesis, result) == []
    # A sum it does not state is still refused.
    assert unsourced_figures("revenue of $52.3 billion", result) == ["52.3"]


async def test_quarters_are_as_reported_with_their_months(world: dict[str, Any]) -> None:
    world["lookup"] = Lookup(stored(KO, "KO"))
    result = await get_fundamentals(Context(), {"symbol": "KO", "period": "quarterly"})  # type: ignore[arg-type]
    assert len(result["periods"]) <= DEFAULT_QUARTERS
    q3 = next(p for p in result["periods"] if p["period_end"] == "2026-10-02")
    assert (q3["fiscal_year"], q3["fiscal_period"]) == (2026, "Q3")
    assert q3["revenue"]["months"] == 3
    assert q3["operating_cash_flow"]["months"] == 9
    assert "roic_pct" not in q3


async def test_a_bank_is_read_by_roe_and_says_what_does_not_apply(
    world: dict[str, Any],
) -> None:
    world["lookup"] = Lookup(stored(JPM, "JPM"))
    world["sector"] = FINANCIAL_SECTOR
    result = await get_fundamentals(Context(), {"symbol": "JPM"})  # type: ignore[arg-type]
    assert result["not_applicable"] == dict.fromkeys(
        FINANCIALS_EXCLUDED, NOT_MEANINGFUL_FOR_FINANCIALS
    )
    newest = result["periods"][0]
    assert "roe_pct" in newest
    for name in FINANCIALS_EXCLUDED:
        assert name not in newest


async def test_a_symbol_outside_the_universe_says_its_sector_is_unknown(
    world: dict[str, Any],
) -> None:
    world["lookup"] = Lookup(stored(KO, "KO"))
    world["sector"] = None
    result = await get_fundamentals(Context(), {"symbol": "KO"})  # type: ignore[arg-type]
    assert result["sector"] is None and "sector_note" in result


async def test_a_stale_answer_says_so(world: dict[str, Any]) -> None:
    world["lookup"] = Lookup(stored(KO, "KO"), refresh_failed=True)
    result = await get_fundamentals(Context(), {"symbol": "KO"})  # type: ignore[arg-type]
    assert result["refresh_failed"] is True
    assert result["fetched_at"] == NOW.isoformat()


@pytest.mark.parametrize(
    ("status", "phrase"),
    [("no_company", "lists no company"), ("no_facts", "files no XBRL")],
)
async def test_a_miss_has_no_figures(world: dict[str, Any], status: str, phrase: str) -> None:
    world["lookup"] = Lookup(
        StoredFundamentals("ABC", "fixture", status, None, None, None, "v", NOW)  # type: ignore[arg-type]
    )
    result = await get_fundamentals(Context(), {"symbol": "ABC"})  # type: ignore[arg-type]
    assert result["statements"] is None
    assert phrase in result["note"]


async def test_nothing_reachable_and_nothing_stored(world: dict[str, Any]) -> None:
    world["lookup"] = Lookup(None, refresh_failed=True)
    result = await get_fundamentals(Context(), {"symbol": "KO"})  # type: ignore[arg-type]
    assert result["statements"] is None


@pytest.mark.parametrize(
    "arguments",
    [{}, {"symbol": "not a ticker"}, {"symbol": "KO", "period": "monthly"}],
)
async def test_a_wrong_argument_is_an_error_the_model_can_read(
    world: dict[str, Any], arguments: dict[str, Any]
) -> None:
    result = await get_fundamentals(Context(), arguments)  # type: ignore[arg-type]
    assert set(result) == {"error"}


def many_years(count: int) -> StoredFundamentals:
    facts = [
        {
            "val": 100 + n,
            "start": f"{2000 + n}-01-01",
            "end": f"{2000 + n}-12-31",
            "form": "10-K",
            "filed": f"{2001 + n}-02-20",
            "accn": f"a{n}",
        }
        for n in range(KEPT_YEARS + 3)
    ]
    body = {
        "cik": 1,
        "entityName": "X",
        "facts": {"us-gaap": {"Revenues": {"units": {"USD": facts}}}},
    }
    statements = build_statements(body, years=KEPT_YEARS, quarters=KEPT_QUARTERS)
    return StoredFundamentals("X", "fixture", "ok", "0000000001", "X", statements, "v", NOW)


async def test_periods_defaults_and_is_bounded(world: dict[str, Any]) -> None:
    world["lookup"] = Lookup(many_years(KEPT_YEARS + 3))
    default = await get_fundamentals(Context(), {"symbol": "X"})  # type: ignore[arg-type]
    assert len(default["periods"]) == DEFAULT_YEARS
    most = await get_fundamentals(Context(), {"symbol": "X", "periods": 999})  # type: ignore[arg-type]
    assert len(most["periods"]) == MAX_YEARS


async def test_switched_off_and_nothing_stored_says_so(world: dict[str, Any]) -> None:
    world["lookup"] = Lookup(None, source_off=True)
    result = await get_fundamentals(Context(), {"symbol": "KO"})  # type: ignore[arg-type]
    assert result["statements"] is None and "switched off" in result["note"]
