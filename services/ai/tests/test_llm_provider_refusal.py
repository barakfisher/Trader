"""A refusal that is not about credit: no body kept, a name of its own, the work stops.

D443 and D444.

The bodies carry what production's did on 2026-11-27 - the key's management
address and its spend - so a test fails if any of it reaches the message.
"""

from __future__ import annotations

import traceback

import httpx
import pytest

from app.agents.scan import _outcome_for
from app.llm.base import (
    Caller,
    CreditRefusedError,
    LLMRequestError,
    OwnKeyFailedError,
    ProviderRefusedError,
)
from app.llm.own_key import OwnKeyProvider, UsableKey
from app.llm.payer import Payer, PayerGate
from app.llm.provider_status import (
    FORBIDDEN,
    REFUSED_STATUSES,
    UNAUTHORIZED,
    status_message,
    status_reason,
)
from app.llm.tool_loop import LoopStop
from app.research.run import STOP_PROVIDER_REFUSED, _payer_stop
from tests.test_llm_credit_refusal import _Provider
from tests.test_llm_provider import _provider

USER = "00000000-0000-0000-0000-0000000000c1"
ADDRESS = "openrouter.test/settings/keys"
SPEND = "$10.04"
UNAUTHORIZED_BODY = (
    '{"error":{"message":"User not found. Manage your keys at https://' + ADDRESS + '","code":401}}'
)
MODERATED_BODY = (
    '{"error":{"message":"The input was flagged by moderation. Spent '
    + SPEND
    + " at https://"
    + ADDRESS
    + '","code":403,"metadata":{"flagged_input":"my portfolio"}}}'
)
BAD_REQUEST_BODY = '{"error":{"message":"Bad model id; see https://' + ADDRESS + '","code":400}}'
SERVER_BODY = "<html><body>Bad gateway - " + ADDRESS + "</body></html>"


def _leaks(error: BaseException) -> bool:
    text = "".join(traceback.format_exception(error))
    return any(part in text for part in (ADDRESS, SPEND, "flagged", "my portfolio", "<html"))


# -- the words ------------------------------------------------------------------


def test_every_status_has_fixed_words_and_none_come_from_the_provider() -> None:
    assert status_message(UNAUTHORIZED) == f"HTTP {UNAUTHORIZED}: {status_reason(UNAUTHORIZED)}"
    # A rate limit keeps its number: the orchestrator reads `429` to say so (D74).
    assert "429" in status_message(429)
    assert status_reason(599) == status_reason(500)
    assert status_reason(None)
    assert {UNAUTHORIZED, FORBIDDEN} == REFUSED_STATUSES


# -- the adapter ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body"), [(UNAUTHORIZED, UNAUTHORIZED_BODY), (FORBIDDEN, MODERATED_BODY)]
)
async def test_a_refusal_is_its_own_error_asked_once_and_keeps_none_of_the_body(
    status: int, body: str
) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(status, text=body)

    with pytest.raises(ProviderRefusedError) as raised:
        await _provider(handler).complete(system=None, user="q")
    assert not isinstance(raised.value, CreditRefusedError)
    assert raised.value.status_code == status
    assert str(raised.value).endswith(status_message(status))
    assert not _leaks(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert attempts == 1


@pytest.mark.parametrize(("status", "body"), [(400, BAD_REQUEST_BODY), (502, SERVER_BODY)])
async def test_any_other_status_keeps_none_of_the_body_either(status: int, body: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=body)

    with pytest.raises(LLMRequestError) as raised:
        await _provider(handler).complete(system=None, user="q")
    assert not isinstance(raised.value, ProviderRefusedError)
    assert str(raised.value).endswith(status_message(status))
    assert not _leaks(raised.value)


# -- a user's own key -------------------------------------------------------------


class _Store:
    def __init__(self) -> None:
        self.failed: list[tuple[str, str, str]] = []

    def payer(self, user_id: str) -> Payer:
        return Payer(key=UsableKey("sk-or-v1-own", "token"))

    def mark_failed(self, user_id: str, token: str, failure: str) -> None:
        self.failed.append((user_id, token, failure))


class _NoLimit:
    def month(self, user_id: str, now: object) -> None:
        return None


async def test_a_401_on_an_own_key_still_marks_that_key_failed() -> None:
    store = _Store()
    refused = ProviderRefusedError("stub", status_message(UNAUTHORIZED), status_code=UNAUTHORIZED)
    provider = OwnKeyProvider(
        _Provider(refused),
        PayerGate(store, _NoLimit(), own_keys_usable=True),
        lambda _key: _Provider(refused),
    )
    with pytest.raises(OwnKeyFailedError):
        await provider.complete(system=None, user="q", caller=Caller("ask", USER))
    assert [failure for _, _, failure in store.failed] == ["rejected"]


# -- what the work ends as ------------------------------------------------------


def _refused(status: int = UNAUTHORIZED) -> ProviderRefusedError:
    return ProviderRefusedError("stub", status_message(status), status_code=status)


@pytest.mark.parametrize("status", sorted(REFUSED_STATUSES))
def test_a_scan_stopped_by_a_refusal_ends_as_provider_refused(status: int) -> None:
    stop = LoopStop(
        "failed", error=f"ProviderRefusedError: {_refused(status)}", cause=_refused(status)
    )
    assert _outcome_for(stop) == "provider_refused"


def test_a_refusal_stops_a_research_run_and_a_passing_fault_does_not() -> None:
    assert _payer_stop(_refused()) == STOP_PROVIDER_REFUSED
    assert _payer_stop(LLMRequestError("stub", status_message(503), status_code=503)) is None
