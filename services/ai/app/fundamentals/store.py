"""`company_fundamentals` (0095): a ticker's mapped statements, kept a day.

The row holds `Statements` as JSON - every `Decimal` as its exact string, every
date as ISO - and reads back to the same `Statements`, so a stored answer and a
fresh one go through the same formatting.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.fundamentals.statements import Figure, Period, Statements

Status = Literal["ok", "no_company", "no_facts"]
#: 0095's STATUSES; a test holds the two equal.
STATUSES: tuple[Status, ...] = ("ok", "no_company", "no_facts")


@dataclass(frozen=True, slots=True)
class StoredFundamentals:
    symbol: str
    provider: str
    status: Status
    company_id: str | None
    company_name: str | None
    statements: Statements | None
    mapping_version: str
    fetched_at: datetime


def _figure_json(figure: Figure) -> dict[str, Any]:
    return {
        "value": str(figure.value),
        "tags": list(figure.tags),
        "start": figure.start.isoformat() if figure.start else None,
        "end": figure.end.isoformat(),
        "months": figure.months,
        "form": figure.form,
        "filed": figure.filed.isoformat(),
        "accession": figure.accession,
    }


def _figure(body: dict[str, Any]) -> Figure:
    return Figure(
        value=Decimal(body["value"]),
        tags=tuple(body["tags"]),
        start=date.fromisoformat(body["start"]) if body.get("start") else None,
        end=date.fromisoformat(body["end"]),
        months=body.get("months"),
        form=body["form"],
        filed=date.fromisoformat(body["filed"]),
        accession=body["accession"],
    )


def _periods_json(periods: tuple[Period, ...]) -> list[dict[str, Any]]:
    return [
        {
            "end": period.end.isoformat(),
            "fiscal_year": period.fiscal_year,
            "fiscal_period": period.fiscal_period,
            "figures": {name: _figure_json(figure) for name, figure in period.figures.items()},
        }
        for period in periods
    ]


def _periods(body: list[dict[str, Any]]) -> tuple[Period, ...]:
    return tuple(
        Period(
            end=date.fromisoformat(period["end"]),
            figures={name: _figure(figure) for name, figure in period["figures"].items()},
            fiscal_year=period.get("fiscal_year"),
            fiscal_period=period.get("fiscal_period"),
        )
        for period in body
    )


def statements_json(statements: Statements) -> dict[str, Any]:
    return {
        "cik": statements.cik,
        "name": statements.name,
        "annual": _periods_json(statements.annual),
        "quarterly": _periods_json(statements.quarterly),
    }


def statements_from_json(body: dict[str, Any]) -> Statements:
    return Statements(
        cik=body["cik"],
        name=body["name"],
        annual=_periods(body["annual"]),
        quarterly=_periods(body["quarterly"]),
    )


def read_fundamentals(connection: Connection, symbol: str) -> StoredFundamentals | None:
    row = connection.execute(
        text(
            """
            SELECT symbol, provider, status, company_id, company_name, statements,
                   mapping_version, fetched_at
              FROM company_fundamentals
             WHERE symbol = :symbol
            """
        ),
        {"symbol": symbol},
    ).one_or_none()
    if row is None:
        return None
    return StoredFundamentals(
        symbol=row.symbol,
        provider=row.provider,
        status=row.status,
        company_id=row.company_id,
        company_name=row.company_name,
        statements=statements_from_json(row.statements) if row.statements is not None else None,
        mapping_version=row.mapping_version,
        fetched_at=row.fetched_at,
    )


def write_fundamentals(connection: Connection, stored: StoredFundamentals) -> None:
    connection.execute(
        text(
            """
            INSERT INTO company_fundamentals (
                symbol, provider, status, company_id, company_name, statements,
                mapping_version, fetched_at
            ) VALUES (
                :symbol, :provider, :status, :company_id, :company_name,
                CAST(:statements AS jsonb), :mapping_version, :fetched_at
            )
            ON CONFLICT (symbol) DO UPDATE
               SET provider        = EXCLUDED.provider,
                   status          = EXCLUDED.status,
                   company_id      = EXCLUDED.company_id,
                   company_name    = EXCLUDED.company_name,
                   statements      = EXCLUDED.statements,
                   mapping_version = EXCLUDED.mapping_version,
                   fetched_at      = EXCLUDED.fetched_at
            """
        ),
        {
            "symbol": stored.symbol,
            "provider": stored.provider,
            "status": stored.status,
            "company_id": stored.company_id,
            "company_name": stored.company_name[:300] if stored.company_name else None,
            "statements": (
                json.dumps(statements_json(stored.statements))
                if stored.statements is not None
                else None
            ),
            "mapping_version": stored.mapping_version,
            "fetched_at": stored.fetched_at,
        },
    )
