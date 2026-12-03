"""A call the provider refused for lack of credit: recognised, recorded as an
outage, and never a reason to mark a key (D436-D438).

The refusal bodies are OpenRouter's own wording, as recorded on production
(2026-11-25, the key's limit) and in the assistant eval (2026-10-12, the
workspace's budget), without the key's address.
"""

from __future__ import annotations

import traceback
from typing import Any

import httpx
import pytest

from app.agents.scan import _outcome_for
from app.llm.base import (
    Caller,
    CreditLimit,
    CreditRefusedError,
    LLMCompletion,
    LLMRequestError,
    OwnKeyFailedError,
    TokenUsage,
)
from app.llm.credit_outage import CreditOutageProvider
from app.llm.credit_refusal import FORBIDDEN, PAYMENT_REQUIRED, credit_limit_refused
from app.llm.own_key import OwnKeyProvider, UsableKey
from app.llm.payer import Payer, PayerGate
from app.llm.tool_loop import LoopStop
from app.research.run import STOP_NO_CREDIT, _payer_stop
from tests.test_llm_provider import _provider

USER = "00000000-0000-0000-0000-0000000000c1"
MODEL = "vendor/model"

KEY_LIMIT_BODY = (
    '{"error":{"message":"Key limit exceeded (total limit). Manage it using '
    'https://openrouter.test/keys $10.04 of $10.00 used; does not reset.","code":403}}'
)
WORKSPACE_BODY = '{"error":{"message":"Workspace lifetime budget of $1.00 exceeded","code":403}}'
ACCOUNT_BODY = '{"error":{"message":"Insufficient credits. Add more to continue.","code":402}}'
MODERATED_BODY = '{"error":{"message":"The input was flagged by moderation","code":403}}'
# A moderation refusal that quotes what it flagged: the user's words, not the provider's.
MODERATED_QUOTING_BODY = (
    '{"error":{"message":"The input was flagged by moderation","code":403,'
    '"metadata":{"flagged_input":"my key limit exceeded and the budget was exceeded"}}}'
)


# -- recognising it -------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "limit"),
    [
        (PAYMENT_REQUIRED, ACCOUNT_BODY, "account"),
        # A 402 with nothing readable in it is still a refusal to be paid.
        (PAYMENT_REQUIRED, "", "account"),
        (PAYMENT_REQUIRED, KEY_LIMIT_BODY, "key"),
        (FORBIDDEN, KEY_LIMIT_BODY, "key"),
        (FORBIDDEN, WORKSPACE_BODY, "workspace"),
        # 403 is also how a prompt or a model is refused: not about credit.
        (FORBIDDEN, MODERATED_BODY, None),
        # Only the provider's own message is read, never text it quotes back.
        (FORBIDDEN, MODERATED_QUOTING_BODY, None),
        # Not the provider's JSON (a proxy's page): read as it is.
        (FORBIDDEN, "Key limit exceeded", "key"),
        (FORBIDDEN, "", None),
        (429, KEY_LIMIT_BODY, None),
        (None, KEY_LIMIT_BODY, None),
    ],
)
def test_a_refusal_names_the_limit_that_ran_out_or_is_not_about_credit(
    status: int | None, body: str, limit: CreditLimit | None
) -> None:
    assert credit_limit_refused(status, body) == limit


@pytest.mark.parametrize(
    ("status", "body", "limit"),
    [
        (PAYMENT_REQUIRED, ACCOUNT_BODY, "account"),
        (FORBIDDEN, KEY_LIMIT_BODY, "key"),
        (FORBIDDEN, WORKSPACE_BODY, "workspace"),
    ],
)
async def test_the_adapter_raises_a_credit_refusal_once_and_says_which_limit(
    status: int, body: str, limit: CreditLimit
) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(status, text=body)

    with pytest.raises(CreditRefusedError) as raised:
        await _provider(handler).complete(system=None, user="q")
    assert (raised.value.limit, raised.value.status_code) == (limit, status)
    assert raised.value.metered_micro_usd == 0
    # What a scan stores and the agent's page shows: the status and the limit,
    # never the provider's body with the key's address and its spend.
    assert f"HTTP {status}" in str(raised.value)
    assert "openrouter.test" not in str(raised.value)
    assert "$" not in str(raised.value)
    # Nor on the exception's chain: the SDK's error is that body, and a trace
    # records the whole traceback.
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert "openrouter.test" not in "".join(traceback.format_exception(raised.value))
    # Paying fixes it; asking again does not.
    assert attempts == 1


async def test_a_403_that_is_not_about_credit_stays_a_provider_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(FORBIDDEN, text=MODERATED_BODY)

    with pytest.raises(LLMRequestError) as raised:
        await _provider(handler).complete(system=None, user="q")
    assert not isinstance(raised.value, CreditRefusedError)


# -- the outage ledger ----------------------------------------------------------


class _Ledger:
    def __init__(self, error: Exception | None = None) -> None:
        self.events: list[tuple[str, str | None, str | None]] = []
        self._error = error

    def refused(self, key_owner: str | None, limit: CreditLimit) -> None:
        if self._error is not None:
            raise self._error
        self.events.append(("refused", key_owner, limit))

    def answered(self, key_owner: str | None) -> None:
        if self._error is not None:
            raise self._error
        self.events.append(("answered", key_owner, None))


class _Provider:
    name = "stub"
    charges_per_token = True

    def __init__(self, error: Exception | None = None, *, paid_by: str = "installation") -> None:
        self._error = error
        self._paid_by = paid_by

    async def complete(self, **_: Any) -> LLMCompletion:
        if self._error is not None:
            raise self._error
        return LLMCompletion("ok", MODEL, TokenUsage(1, 1), 7, self.name, paid_by=self._paid_by)  # type: ignore[arg-type]

    async def converse(self, **_: Any) -> LLMCompletion:
        return await self.complete()

    async def record_verdict(self, call_id: int | None, verdict: str) -> None:
        return None


def _refusal(limit: CreditLimit = "key", *, paid_by: str = "installation") -> CreditRefusedError:
    error = CreditRefusedError("stub", "HTTP 403", status_code=FORBIDDEN, limit=limit)
    error.paid_by = paid_by  # type: ignore[assignment]
    return error


async def test_a_refusal_on_the_installations_key_opens_the_installations_outage() -> None:
    ledger = _Ledger()
    provider = CreditOutageProvider(_Provider(_refusal("key")), ledger)
    with pytest.raises(CreditRefusedError):
        await provider.complete(system=None, user="q", caller=Caller("agent_scan", USER))
    # The admin's call, paid by the installation: the installation's key, not the user's.
    assert ledger.events == [("refused", None, "key")]


async def test_a_refusal_on_a_users_own_key_opens_that_users_outage() -> None:
    ledger = _Ledger()
    refused = _Provider(_refusal("account", paid_by="own_key"))
    with pytest.raises(CreditRefusedError):
        await CreditOutageProvider(refused, ledger).converse(
            system="s", messages=[], tools=[], caller=Caller("ask", USER)
        )
    assert ledger.events == [("refused", USER, "account")]


@pytest.mark.parametrize(("paid_by", "owner"), [("installation", None), ("own_key", USER)])
async def test_an_answered_call_closes_the_outage_of_the_key_that_paid(
    paid_by: str, owner: str | None
) -> None:
    ledger = _Ledger()
    provider = CreditOutageProvider(_Provider(paid_by=paid_by), ledger)
    completion = await provider.complete(system=None, user="q", caller=Caller("ask", USER))
    assert completion.text == "ok"
    assert ledger.events == [("answered", owner, None)]


async def test_any_other_failure_says_nothing_about_credit() -> None:
    ledger = _Ledger()
    failing = _Provider(LLMRequestError("stub", "HTTP 503", status_code=503))
    with pytest.raises(LLMRequestError):
        await CreditOutageProvider(failing, ledger).complete(system=None, user="q")
    # Neither refused for credit nor answered: an open outage stays open.
    assert ledger.events == []


async def test_a_ledger_that_cannot_be_written_never_fails_the_call() -> None:
    broken = _Ledger(RuntimeError("database down"))
    completion = await CreditOutageProvider(_Provider(), broken).complete(system=None, user="q")
    assert completion.text == "ok"
    with pytest.raises(CreditRefusedError):
        await CreditOutageProvider(_Provider(_refusal()), broken).complete(system=None, user="q")


# -- a user's own key is not marked for it (D438) ---------------------------------


class _Store:
    def __init__(self) -> None:
        self.failed: list[tuple[str, str, str]] = []

    def payer(self, user_id: str) -> Payer:
        return Payer(key=UsableKey("sk-or-v1-own", "token"))

    def mark_failed(self, user_id: str, token: str, failure: str) -> None:
        self.failed.append((user_id, token, failure))


class _NoLimit:
    def month(self, user_id: str, now: Any) -> None:
        return None


@pytest.mark.parametrize("limit", ["account", "key", "workspace"])
async def test_a_credit_refusal_on_an_own_key_leaves_the_key_as_it_is(limit: CreditLimit) -> None:
    store = _Store()
    inner = _Provider()
    refusal = CreditRefusedError("stub", "HTTP 402", status_code=PAYMENT_REQUIRED, limit=limit)
    own = _Provider(refusal)
    provider = OwnKeyProvider(
        inner, PayerGate(store, _NoLimit(), own_keys_usable=True), lambda _key: own
    )
    with pytest.raises(CreditRefusedError) as raised:
        await provider.complete(system=None, user="q", caller=Caller("ask", USER))
    # Not the refused-key error, and nothing marked: the next call tries again.
    assert not isinstance(raised.value, OwnKeyFailedError)
    assert raised.value.paid_by == "own_key"
    assert store.failed == []


# -- what the work that made the call ends as -----------------------------------


def test_a_scan_stopped_by_a_credit_refusal_ends_as_no_credit() -> None:
    stop = LoopStop("failed", error="CreditRefusedError: x", cause=_refusal("account"))
    assert _outcome_for(stop) == "no_credit"


def test_a_scan_stopped_by_any_other_refusal_still_ends_as_failed() -> None:
    cause = LLMRequestError("stub", "HTTP 403", status_code=FORBIDDEN)
    assert _outcome_for(LoopStop("failed", error="x", cause=cause)) == "failed"


def test_a_credit_refusal_is_a_reason_no_further_research_call_can_succeed() -> None:
    assert _payer_stop(_refusal("workspace")) == STOP_NO_CREDIT
    # A passing fault is the holding's, and the run goes on to the next.
    assert _payer_stop(LLMRequestError("stub", "HTTP 503", status_code=503)) is None
