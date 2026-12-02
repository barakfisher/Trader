"""Whether a key is out of credit right now, learned from the calls themselves (D437).

**An outage is a stretch of refusals for credit on one key**: it opens with the
first call the provider refuses for credit (`CreditRefusedError`) and closes
with the first call on that key the provider answers. One row in
`llm_credit_outages` each, and at most one open per key:

- `user_id IS NULL`: the installation's key, which pays the admin's calls when
  the admin has no key of their own, and the installation's own work;
- `user_id` set: that user's own saved key.

**The call is the test, not a balance reading** (the user, 2026-12-02). Nothing
is paused while an outage is open: every piece of work makes its call, a
refused call costs nothing (41 on 2026-11-27, $0.00), and the first answered
one ends the outage with no state to clear. Pausing on a reading was rejected:
`GET /credits` reported no credit while calls were succeeding (2026-10), and a
workspace's budget is in no reading at all.

The orchestrator reads the table to tell the key's owner once when an outage
starts and once when it ends (`creditOutages.ts`), and to show it on the
screen. This module only keeps the row true.

`CreditOutageProvider` sits outside `OwnKeyProvider`, which is what knows whose
key a call ran on (`paid_by`), and inside the recorder:

    ChoosingProvider(RecordingProvider(CreditOutageProvider(OwnKeyProvider(...))))

A ledger that cannot be written never fails the call: the outage is a report
about the call, and the call has already had its answer.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.core.logging import get_logger
from app.llm.base import (
    Caller,
    CreditLimit,
    CreditRefusedError,
    LLMCompletion,
    LLMProvider,
    Message,
    ToolSpec,
    Verdict,
)

log = get_logger("llm.credit_outage")


class CreditOutageLedger(Protocol):
    def refused(self, key_owner: str | None, limit: CreditLimit) -> None:
        """A call on this key was refused for credit: open its outage unless one is open."""
        ...

    def answered(self, key_owner: str | None) -> None:
        """A call on this key was answered: close its open outage, if any."""
        ...


class DatabaseCreditOutageLedger:
    """`llm_credit_outages`: `key_owner` None is the installation's key."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def refused(self, key_owner: str | None, limit: CreditLimit) -> None:
        with self._engine.begin() as connection:
            # The partial unique index allows one open outage a key, so a
            # second refusal - or a concurrent first - writes nothing. The
            # limit kept is the one that opened it.
            connection.execute(
                text(
                    """
                    INSERT INTO llm_credit_outages (user_id, limit_kind)
                    VALUES (CAST(:owner AS uuid), :limit)
                    ON CONFLICT (user_id) WHERE ended_at IS NULL DO NOTHING
                    """
                ),
                {"owner": key_owner, "limit": limit},
            )

    def answered(self, key_owner: str | None) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    """
                    UPDATE llm_credit_outages
                       SET ended_at = now()
                     WHERE ended_at IS NULL
                       AND user_id IS NOT DISTINCT FROM CAST(:owner AS uuid)
                    """
                ),
                {"owner": key_owner},
            )


class CreditOutageProvider:
    """Keeps the ledger in step with what the provider answered, call by call."""

    def __init__(self, inner: LLMProvider, ledger: CreditOutageLedger) -> None:
        self._inner = inner
        self._ledger = ledger
        self.name = inner.name
        self.charges_per_token = inner.charges_per_token

    async def complete(
        self,
        *,
        system: str | None,
        user: str,
        max_output_tokens: int | None = None,
        temperature: float | None = None,
        reasoning_effort: str | None = None,
        caller: Caller | None = None,
        model: str | None = None,
    ) -> LLMCompletion:
        return await self._watched(
            lambda: self._inner.complete(
                system=system,
                user=user,
                max_output_tokens=max_output_tokens,
                temperature=temperature,
                reasoning_effort=reasoning_effort,
                caller=caller,
                model=model,
            ),
            caller,
        )

    async def converse(
        self,
        *,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec],
        max_output_tokens: int | None = None,
        temperature: float | None = None,
        reasoning_effort: str | None = None,
        caller: Caller | None = None,
        model: str | None = None,
    ) -> LLMCompletion:
        return await self._watched(
            lambda: self._inner.converse(
                system=system,
                messages=messages,
                tools=tools,
                max_output_tokens=max_output_tokens,
                temperature=temperature,
                reasoning_effort=reasoning_effort,
                caller=caller,
                model=model,
            ),
            caller,
        )

    async def _watched(
        self, call: Callable[[], Awaitable[LLMCompletion]], caller: Caller | None
    ) -> LLMCompletion:
        user_id = caller.user_id if caller is not None else None
        try:
            completion = await call()
        except CreditRefusedError as error:
            owner = user_id if error.paid_by == "own_key" else None
            limit = error.limit
            log.warning("llm.credit_outage_noted", key_owner=owner, limit=limit)
            self._note(lambda: self._ledger.refused(owner, limit))
            raise
        owner = user_id if completion.paid_by == "own_key" else None
        self._note(lambda: self._ledger.answered(owner))
        return completion

    def _note(self, write: Callable[[], None]) -> None:
        try:
            write()
        except Exception as error:  # noqa: BLE001 - the call has had its answer either way
            log.error("llm.credit_outage_not_recorded", error=str(error))

    async def record_verdict(self, call_id: int | None, verdict: Verdict) -> None:
        await self._inner.record_verdict(call_id, verdict)
