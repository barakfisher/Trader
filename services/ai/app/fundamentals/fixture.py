"""Offline fundamentals provider backed by `data/fixtures/fundamentals.json`.

What CI and the offline demo run on: no network, no SEC. The file holds a
ticker map and `companyfacts` bodies in SEC's own shape, read by the same
mapping as the real provider's, so a fixture that drifts from what SEC answers
fails the same way.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.filings.edgar import cik10

FIXTURE_FILENAME = "fundamentals.json"


class FixtureFundamentalsProvider:
    name = "fixture"

    def __init__(self, fixtures_dir: str | Path | None = None, *, data: Any = None) -> None:
        if data is None:
            path = Path(str(fixtures_dir)) / FIXTURE_FILENAME
            data = json.loads(path.read_text(encoding="utf-8"))
        self._tickers: dict[str, str] = {
            symbol.upper(): cik10(cik) for symbol, cik in data.get("tickers", {}).items()
        }
        self._facts: dict[str, Any] = {
            cik10(cik): body for cik, body in data.get("companies", {}).items()
        }

    async def company_id(self, symbol: str) -> str | None:
        return self._tickers.get(symbol.upper())

    async def facts(self, company_id: str) -> Mapping[str, Any] | None:
        return self._facts.get(cik10(company_id))
