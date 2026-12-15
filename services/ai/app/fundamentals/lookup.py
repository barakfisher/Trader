"""A ticker's statements: from the store while fresh, else from the provider, else the store anyway.

**On demand, kept a day** (the user's choices, 2026-12-15). The first call
about a ticker fetches its facts and keeps the mapped statements; calls within
`FRESH_FOR` read them; the next call after that fetches again, so a 10-Q filed
yesterday reaches an agent today. A row mapped by an older `MAPPING_VERSION`
is stale whatever its age.

**When the provider fails**, a stored row answers, with the date it was
fetched and `refresh_failed`, so an agent sees how old it is rather than
nothing; with no row, the lookup says the source is unavailable and the tool
answers `null` figures (guideline 7). A miss (`no_company`, `no_facts`) is
kept for a day like a hit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.engine import Engine

from app.core.logging import get_logger
from app.fundamentals.base import FundamentalsProvider, FundamentalsProviderError
from app.fundamentals.statements import build_statements
from app.fundamentals.store import StoredFundamentals, read_fundamentals, write_fundamentals

log = get_logger("fundamentals.lookup")

#: How long a fetch answers before the next call fetches again.
FRESH_FOR = timedelta(days=1)
#: Part of every row: bump it when `statements.py`'s mapping changes, and every
#: stored row is fetched again on its next call.
MAPPING_VERSION = "edgar-map-v1"
#: What is kept of a company: enough for the ten years an investor reads and
#: two years of quarters; a tool call asks for fewer.
KEPT_YEARS = 10
KEPT_QUARTERS = 8


@dataclass(frozen=True, slots=True)
class Lookup:
    stored: StoredFundamentals | None
    #: The provider was asked and failed; `stored` is older than a day, or None.
    refresh_failed: bool = False
    #: No provider is configured (`FUNDAMENTALS_PROVIDER=off`): only the store answers.
    source_off: bool = False


def is_fresh(stored: StoredFundamentals, now: datetime) -> bool:
    return stored.mapping_version == MAPPING_VERSION and now - stored.fetched_at < FRESH_FOR


async def look_up(
    engine: Engine, provider: FundamentalsProvider | None, symbol: str, now: datetime
) -> Lookup:
    with engine.connect() as connection:
        stored = read_fundamentals(connection, symbol)
    if stored is not None and is_fresh(stored, now):
        return Lookup(stored)
    if provider is None:
        return Lookup(stored, source_off=True)
    try:
        fetched = await _fetch(provider, symbol, now)
    except FundamentalsProviderError as exc:
        log.warning("fundamentals.fetch_failed", symbol=symbol, error=str(exc), refused=exc.refused)
        return Lookup(stored, refresh_failed=True)
    with engine.begin() as connection:
        write_fundamentals(connection, fetched)
    return Lookup(fetched)


async def _fetch(provider: FundamentalsProvider, symbol: str, now: datetime) -> StoredFundamentals:
    def miss(status: str, company_id: str | None) -> StoredFundamentals:
        return StoredFundamentals(
            symbol=symbol,
            provider=provider.name,
            status=status,  # type: ignore[arg-type]
            company_id=company_id,
            company_name=None,
            statements=None,
            mapping_version=MAPPING_VERSION,
            fetched_at=now,
        )

    company_id = await provider.company_id(symbol)
    if company_id is None:
        return miss("no_company", None)
    body = await provider.facts(company_id)
    if body is None:
        return miss("no_facts", company_id)
    statements = build_statements(body, years=KEPT_YEARS, quarters=KEPT_QUARTERS)
    return StoredFundamentals(
        symbol=symbol,
        provider=provider.name,
        status="ok",
        company_id=company_id,
        company_name=statements.name or None,
        statements=statements,
        mapping_version=MAPPING_VERSION,
        fetched_at=now,
    )
