"""One way to ask SEC EDGAR for JSON: the User-Agent, the spacing, and what a refusal means.

Shared by the filings provider (`edgar.py`, upcoming IPOs) and the fundamentals
provider (`app/fundamentals/edgar.py`, statements). Both talk to the same
hosts under the same fair-access limit, so they share one spacing per process:
two clients spaced separately could together ask more than ten a second.

**The User-Agent** is `edgar_user_agent`, a generic name by default. SEC asks
automated clients to identify themselves. Measured: `efts.sec.gov` and
`data.sec.gov` accept the default (2026-11-19, 2026-12-15); `www.sec.gov` -
the Archives and the ticker map under `/files/` - answers 403 "Undeclared
Automated Tool", so nothing here reads it. A 403 is reported as a refusal, so
an operator knows to change the setting rather than look for an outage. The
user's name or address never goes in it.

**No retry here.** A caller decides: a run is asked again within the hour, a
tool answers with what it has stored.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from app.filings.base import FilingsProviderError

#: SEC's fair-access limit is 10 a second; stay under it.
REQUESTS_PER_SECOND = 8
TIMEOUT_SECONDS = 30.0


@dataclass
class RequestSpacing:
    """When the next request may go: one per `1 / REQUESTS_PER_SECOND` seconds."""

    next_request_at: float = 0.0


#: The process's spacing: every client on the real clock shares it.
PROCESS_SPACING = RequestSpacing()


class NotFound(Exception):
    """HTTP 404: EDGAR has nothing at that address - a company with no XBRL facts."""


class EdgarClient:
    def __init__(
        self,
        *,
        provider: str,
        user_agent: str,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Any] | None = None,
    ) -> None:
        self._provider = provider
        self._headers = {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
        self._transport = transport
        # A test's own clock gets its own spacing, so tests do not wait on each other.
        self._spacing = PROCESS_SPACING if clock is None else RequestSpacing()
        self._clock = clock or time.monotonic
        self._sleep = sleep or asyncio.sleep

    async def get_json(self, url: str, params: Mapping[str, Any] | None = None) -> Any:
        """The JSON at `url`. Raises `NotFound` on 404, `FilingsProviderError` on anything else."""
        spacing = self._spacing
        wait = spacing.next_request_at - self._clock()
        if wait > 0:
            await self._sleep(wait)
        spacing.next_request_at = (
            max(self._clock(), spacing.next_request_at) + 1 / REQUESTS_PER_SECOND
        )
        try:
            async with httpx.AsyncClient(
                transport=self._transport, timeout=TIMEOUT_SECONDS, headers=self._headers
            ) as client:
                response = await client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise FilingsProviderError(
                self._provider, f"request failed: {exc.__class__.__name__}"
            ) from exc
        if response.status_code == 403:
            raise FilingsProviderError(
                self._provider,
                "HTTP 403: SEC refused the request; check EDGAR_USER_AGENT",
                refused=True,
            )
        if response.status_code == 404:
            raise NotFound(url)
        if response.status_code != 200:
            raise FilingsProviderError(self._provider, f"HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError as exc:
            raise FilingsProviderError(self._provider, "the answer is not JSON") from exc
