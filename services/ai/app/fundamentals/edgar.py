"""SEC EDGAR as a fundamentals provider: a ticker's CIK, then its `companyfacts`.

**Which feeds** (measured 2026-12-15):

  * `efts.sec.gov/LATEST/search-index?keysTyped=<ticker>` - EDGAR's company
    lookup. Each hit names an entity, its CIK and its tickers; the CIK kept is
    the one whose ticker list holds the symbol exactly, so "KO" is never Koss.
  * `data.sec.gov/api/xbrl/companyfacts/CIK##########.json` - every XBRL fact
    the company filed (median 3.1 MB, measured 2026-11-09). 404 means none.
  * Not `www.sec.gov/files/company_tickers.json`, the usual ticker map: it
    answered 403 to the default User-Agent on 2026-12-15, like the Archives.

A ticker SEC moved to a new registrant has that registrant's facts only:
since 2026, XOM's CIK is ExxonMobil Holdings Corp, which has no annual history
yet. Following a predecessor is not built; such a company has no years, and
says so.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import httpx

from app.filings.base import FilingsProviderError
from app.filings.edgar import cik10
from app.filings.edgar_client import EdgarClient, NotFound
from app.fundamentals.base import FundamentalsProviderError

LOOKUP_URL = "https://efts.sec.gov/LATEST/search-index"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"


def match_ticker(body: Any, symbol: str) -> str | None:
    """The CIK of the hit whose tickers include `symbol` exactly, or None."""
    try:
        hits = body["hits"]["hits"]
    except (KeyError, TypeError):
        return None
    wanted = symbol.upper()
    for hit in hits if isinstance(hits, list) else []:
        if not isinstance(hit, Mapping):
            continue
        source = hit.get("_source")
        tickers = source.get("tickers") if isinstance(source, Mapping) else None
        if not isinstance(tickers, str):
            continue
        if wanted in {ticker.strip().upper() for ticker in tickers.split(",")}:
            try:
                return cik10(str(hit.get("_id", "")))
            except ValueError:
                return None
    return None


class EdgarFundamentalsProvider:
    name = "edgar"

    def __init__(
        self,
        *,
        user_agent: str,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Any] | None = None,
    ) -> None:
        self._client = EdgarClient(
            provider=self.name, user_agent=user_agent, transport=transport, clock=clock, sleep=sleep
        )

    async def company_id(self, symbol: str) -> str | None:
        body = await self._get(LOOKUP_URL, {"keysTyped": symbol})
        return match_ticker(body, symbol) if body is not None else None

    async def facts(self, company_id: str) -> Mapping[str, Any] | None:
        body = await self._get(FACTS_URL.format(cik=cik10(company_id)), None)
        if body is None:
            return None
        if not isinstance(body, Mapping) or not isinstance(body.get("facts"), Mapping):
            raise FundamentalsProviderError(self.name, f"{company_id}: unreadable companyfacts")
        return body

    async def _get(self, url: str, params: Mapping[str, Any] | None) -> Any:
        try:
            return await self._client.get_json(url, params)
        except NotFound:
            return None
        except FilingsProviderError as exc:
            raise FundamentalsProviderError(
                self.name, str(exc).removeprefix(f"{exc.provider}: "), refused=exc.refused
            ) from exc
