"""Fresh for a day, then fetched again; the store answers when SEC cannot (phase E).

The store's SQL is `tests/integration/test_company_fundamentals_sql.py`'s; here
it is replaced by a dictionary.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.fundamentals import lookup as lookup_module
from app.fundamentals.base import FundamentalsProviderError
from app.fundamentals.fixture import FixtureFundamentalsProvider
from app.fundamentals.lookup import FRESH_FOR, MAPPING_VERSION, look_up
from app.fundamentals.store import StoredFundamentals

FIXTURE = Path(__file__).resolve().parents[3] / "data" / "fixtures" / "fundamentals.json"
NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)


class Engine:
    """Enough of an engine for `look_up`: connections that do nothing."""

    class _Connection:
        def __enter__(self) -> Engine._Connection:
            return self

        def __exit__(self, *_: object) -> None:
            return None

    def connect(self) -> _Connection:
        return self._Connection()

    def begin(self) -> _Connection:
        return self._Connection()


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> dict[str, StoredFundamentals]:
    rows: dict[str, StoredFundamentals] = {}
    monkeypatch.setattr(lookup_module, "read_fundamentals", lambda _c, symbol: rows.get(symbol))
    monkeypatch.setattr(
        lookup_module,
        "write_fundamentals",
        lambda _c, stored: rows.__setitem__(stored.symbol, stored),
    )
    return rows


class Counting(FixtureFundamentalsProvider):
    def __init__(self, *, fail: bool = False) -> None:
        super().__init__(data=json.loads(FIXTURE.read_text()))
        self.calls = 0
        self.fail = fail

    async def company_id(self, symbol: str) -> str | None:
        self.calls += 1
        if self.fail:
            raise FundamentalsProviderError("fixture", "down")
        return await super().company_id(symbol)

    async def facts(self, company_id: str) -> Mapping[str, Any] | None:
        return await super().facts(company_id)


async def test_the_first_call_fetches_and_keeps(table: dict[str, StoredFundamentals]) -> None:
    provider = Counting()
    found = await look_up(Engine(), provider, "KO", NOW)  # type: ignore[arg-type]
    assert provider.calls == 1
    assert found.stored is not None and found.stored.status == "ok"
    assert found.stored.statements is not None and found.stored.statements.annual
    assert table["KO"].fetched_at == NOW
    assert table["KO"].mapping_version == MAPPING_VERSION


async def test_a_fetch_answers_for_a_day(table: dict[str, StoredFundamentals]) -> None:
    provider = Counting()
    await look_up(Engine(), provider, "KO", NOW)  # type: ignore[arg-type]
    await look_up(Engine(), provider, "KO", NOW + FRESH_FOR - FRESH_FOR / 24)  # type: ignore[arg-type]
    assert provider.calls == 1
    await look_up(Engine(), provider, "KO", NOW + FRESH_FOR)  # type: ignore[arg-type]
    assert provider.calls == 2


async def test_an_older_mapping_is_stale_whatever_its_age(
    table: dict[str, StoredFundamentals],
) -> None:
    provider = Counting()
    await look_up(Engine(), provider, "KO", NOW)  # type: ignore[arg-type]
    table["KO"] = replace(table["KO"], mapping_version="an-older-rule")
    await look_up(Engine(), provider, "KO", NOW)  # type: ignore[arg-type]
    assert provider.calls == 2


async def test_when_sec_fails_the_store_answers_with_its_date(
    table: dict[str, StoredFundamentals],
) -> None:
    await look_up(Engine(), Counting(), "KO", NOW)  # type: ignore[arg-type]
    later = NOW + FRESH_FOR * 3
    found = await look_up(Engine(), Counting(fail=True), "KO", later)  # type: ignore[arg-type]
    assert found.refresh_failed
    assert found.stored is not None and found.stored.fetched_at == NOW


async def test_when_sec_fails_and_nothing_is_stored_there_is_nothing(
    table: dict[str, StoredFundamentals],
) -> None:
    found = await look_up(Engine(), Counting(fail=True), "KO", NOW)  # type: ignore[arg-type]
    assert found.stored is None and found.refresh_failed
    assert table == {}


async def test_a_miss_is_kept_like_a_hit(table: dict[str, StoredFundamentals]) -> None:
    provider = Counting()
    unknown = await look_up(Engine(), provider, "XYZFUND", NOW)  # type: ignore[arg-type]
    no_facts = await look_up(Engine(), provider, "NOXBRL", NOW)  # type: ignore[arg-type]
    assert unknown.stored is not None and unknown.stored.status == "no_company"
    assert no_facts.stored is not None and no_facts.stored.status == "no_facts"
    await look_up(Engine(), provider, "XYZFUND", NOW)  # type: ignore[arg-type]
    assert provider.calls == 2


async def test_no_provider_answers_from_the_store_only(
    table: dict[str, StoredFundamentals],
) -> None:
    found = await look_up(Engine(), None, "KO", NOW)  # type: ignore[arg-type]
    assert found.stored is None and found.source_off and not found.refresh_failed
    await look_up(Engine(), Counting(), "KO", NOW)  # type: ignore[arg-type]
    later = NOW + FRESH_FOR * 3
    kept = await look_up(Engine(), None, "KO", later)  # type: ignore[arg-type]
    assert kept.source_off and kept.stored is not None and kept.stored.fetched_at == NOW
