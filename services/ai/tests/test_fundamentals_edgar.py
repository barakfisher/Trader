"""SEC EDGAR as the fundamentals provider, on a mocked transport (no network)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.filings.edgar import cik10
from app.filings.edgar_client import REQUESTS_PER_SECOND, RequestSpacing
from app.fundamentals.base import FundamentalsProviderError
from app.fundamentals.edgar import FACTS_URL, EdgarFundamentalsProvider, match_ticker

USER_AGENT = "test-agent/1.0"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def provider(handler: Any, clock: Clock | None = None) -> EdgarFundamentalsProvider:
    clock = clock or Clock()
    return EdgarFundamentalsProvider(
        user_agent=USER_AGENT,
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    )


def lookup(*hits: tuple[str, str | None]) -> dict[str, Any]:
    return {
        "hits": {
            "hits": [
                {"_id": cik, "_source": {"entity": "x", "tickers": tickers}}
                for cik, tickers in hits
            ]
        }
    }


def test_only_an_exact_ticker_names_the_company() -> None:
    body = lookup(("56701", "KOSS"), ("21344", "KO"), ("771266", "KOPN"))
    assert match_ticker(body, "KO") == cik10(21344)
    assert match_ticker(body, "ko") == cik10(21344)
    assert match_ticker(lookup(("19617", "JPM, AMJB, JPM-PC")), "JPM-PC") == cik10(19617)
    assert match_ticker(lookup(("2055491", None)), "AAPL") is None
    assert match_ticker({"unexpected": True}, "KO") is None


async def test_the_lookup_and_the_facts_send_the_user_agent() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "efts.sec.gov":
            return httpx.Response(200, json=lookup(("21344", "KO")))
        return httpx.Response(200, json={"cik": 21344, "entityName": "COCA COLA CO", "facts": {}})

    edgar = provider(handler)
    cik = await edgar.company_id("KO")
    facts = await edgar.facts(cik or "")
    assert cik == cik10(21344)
    assert facts is not None and facts["entityName"] == "COCA COLA CO"
    assert str(seen[1].url) == FACTS_URL.format(cik=cik10(21344))
    assert {request.headers["user-agent"] for request in seen} == {USER_AGENT}


async def test_a_company_without_facts_is_none_not_an_error() -> None:
    edgar = provider(lambda request: httpx.Response(404))
    assert await edgar.facts("1") is None


async def test_a_refusal_is_reported_as_one() -> None:
    edgar = provider(lambda request: httpx.Response(403, text="Undeclared Automated Tool"))
    with pytest.raises(FundamentalsProviderError, match="EDGAR_USER_AGENT") as raised:
        await edgar.company_id("KO")
    assert raised.value.refused
    assert str(raised.value).count("edgar:") == 1


async def test_an_unreadable_body_is_an_error() -> None:
    edgar = provider(lambda request: httpx.Response(200, json=["not", "facts"]))
    with pytest.raises(FundamentalsProviderError):
        await edgar.facts("1")


async def test_requests_are_spaced_to_the_rate_limit() -> None:
    clock = Clock()
    edgar = provider(lambda request: httpx.Response(200, json=lookup()), clock)
    for _ in range(3):
        await edgar.company_id("KO")
    assert clock.sleeps == pytest.approx([1 / REQUESTS_PER_SECOND] * 2)


def test_clients_on_the_real_clock_share_one_spacing() -> None:
    from app.filings.edgar import EdgarFilingsProvider
    from app.filings.edgar_client import PROCESS_SPACING

    filings = EdgarFilingsProvider(user_agent=USER_AGENT)
    fundamentals = EdgarFundamentalsProvider(user_agent=USER_AGENT)
    assert filings._client._spacing is PROCESS_SPACING  # noqa: SLF001
    assert fundamentals._client._spacing is PROCESS_SPACING  # noqa: SLF001
    assert isinstance(PROCESS_SPACING, RequestSpacing)
