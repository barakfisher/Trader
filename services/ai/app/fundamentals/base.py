"""The fundamentals provider contract (guideline 6): a company's reported financial facts.

The fourth such contract, beside market data, news and filings, and the same
shape: a provider names itself, returns what it can, and raises
`FundamentalsProviderError` to mean "unusable right now".

Two questions, because a ticker is not how a regulator files a company:

  * `company_id` - the regulator's own number for a ticker (SEC's CIK), or
    None when it lists no company under it: a fund, a foreign listing.
  * `facts` - that company's facts as the regulator publishes them, or None
    when it publishes none: a company that files no XBRL.

What the facts mean - which tags are revenue, which periods are years - is
`statements.py`'s, not the provider's, so a second provider publishing the
same shape needs no change there, and one publishing another shape maps it
to `companyfacts` before returning.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


class FundamentalsProviderError(RuntimeError):
    """The provider could not answer: the request failed, or the answer was unreadable."""

    def __init__(self, provider: str, message: str, *, refused: bool = False) -> None:
        super().__init__(f"{provider}: {message}")
        self.provider = provider
        #: The source refused this client (HTTP 403), not one request.
        self.refused = refused


@runtime_checkable
class FundamentalsProvider(Protocol):
    name: str

    async def company_id(self, symbol: str) -> str | None:
        """The regulator's ten-digit number for `symbol`, or None when it lists none."""
        ...

    async def facts(self, company_id: str) -> Mapping[str, Any] | None:
        """The company's facts in SEC `companyfacts` shape, or None when there are none."""
        ...
