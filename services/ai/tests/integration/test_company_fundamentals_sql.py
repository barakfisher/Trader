"""`company_fundamentals` (0095) through the real SQL: a round trip, the day's reuse, the CHECKs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from app.fundamentals.fixture import FixtureFundamentalsProvider
from app.fundamentals.lookup import FRESH_FOR, look_up
from app.fundamentals.store import read_fundamentals

FIXTURE = Path(__file__).resolve().parents[4] / "data" / "fixtures" / "fundamentals.json"
NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)


class Counting(FixtureFundamentalsProvider):
    def __init__(self) -> None:
        super().__init__(data=json.loads(FIXTURE.read_text()))
        self.calls = 0

    async def company_id(self, symbol: str) -> str | None:
        self.calls += 1
        return await super().company_id(symbol)


@pytest.fixture
def clean(migrated: Engine) -> Engine:
    with migrated.begin() as connection:
        connection.execute(text("DELETE FROM company_fundamentals"))
    return migrated


async def test_a_fetch_is_stored_and_read_back_whole(clean: Engine) -> None:
    provider = Counting()
    fetched = await look_up(clean, provider, "KO", NOW)
    with clean.connect() as connection:
        again = read_fundamentals(connection, "KO")
    assert again is not None and fetched.stored is not None
    assert again.statements == fetched.stored.statements
    assert again.fetched_at == NOW

    await look_up(clean, provider, "KO", NOW + FRESH_FOR / 2)
    assert provider.calls == 1
    await look_up(clean, provider, "KO", NOW + FRESH_FOR)
    assert provider.calls == 2


async def test_a_miss_is_stored_without_statements(clean: Engine) -> None:
    await look_up(clean, Counting(), "XYZFUND", NOW)
    with clean.connect() as connection:
        row = read_fundamentals(connection, "XYZFUND")
    assert row is not None and row.status == "no_company" and row.statements is None


@pytest.mark.parametrize(
    "values",
    [
        # ok without statements
        "('KO', 'edgar', 'ok', '0000021344', NULL, NULL, 'v', now())",
        # a miss with statements
        "('KO', 'edgar', 'no_facts', '0000021344', NULL, '{}', 'v', now())",
        # no_facts names the company it looked at
        "('KO', 'edgar', 'no_facts', NULL, NULL, NULL, 'v', now())",
        # a ticker is upper case
        "('ko', 'edgar', 'no_company', NULL, NULL, NULL, 'v', now())",
        # a CIK is ten digits
        "('KO', 'edgar', 'no_facts', '21344', NULL, NULL, 'v', now())",
    ],
)
def test_the_table_refuses_an_inconsistent_row(clean: Engine, values: str) -> None:
    with pytest.raises(IntegrityError), clean.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO company_fundamentals (symbol, provider, status, company_id, "
                f"company_name, statements, mapping_version, fetched_at) VALUES {values}"
            )
        )
