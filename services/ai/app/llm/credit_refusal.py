"""Recognising a call the provider refused for lack of credit (D435).

Three different limits stop a paid call at OpenRouter, and it does not answer
them with one status:

- **the account's balance** is spent: HTTP 402;
- **the credit limit set on the key** is reached: HTTP 403, "Key limit exceeded
  (total limit). ... $10.04 of $10.00 used; does not reset." - measured on
  production, 2026-11-25, where 67 calls over two days were recorded as an
  ordinary provider error because only 402 was read as "no credit";
- **the workspace's budget** is spent: HTTP 403, "Workspace lifetime budget of
  $1.00 exceeded" - seen 2026-10-12, with credit left on the account.

403 is also how OpenRouter refuses for reasons that paying does not fix (a
moderated prompt, a model the key may not use), so a 403 is a credit refusal
only when its message names a limit or a budget as exceeded. That reads the
provider's wording, which can change: a 403 this does not recognise stays what
it was before, a provider error, and nothing is claimed about credit.

What is read is the error's own `message`. A refusal's body can carry more than
that - a moderation refusal quotes the text it flagged - and words a user wrote
must not be able to turn a refused prompt into "no credit". Only a body that is
not the provider's JSON is read whole.

Which limit is reported, because the remedy differs: top up the account, or
raise the limit on the key, or raise the workspace's budget.
"""

from __future__ import annotations

import json

from app.llm.base import CreditLimit

PAYMENT_REQUIRED = 402
FORBIDDEN = 403


def credit_limit_refused(status_code: int | None, body: str) -> CreditLimit | None:
    """The limit a refusal names as spent, or None when it is not about credit."""
    text = _message(body).lower()
    key_limit = "key limit" in text and "exceeded" in text
    if status_code == PAYMENT_REQUIRED:
        return "key" if key_limit else "account"
    if status_code != FORBIDDEN:
        return None
    if key_limit:
        return "key"
    if "budget" in text and "exceeded" in text:
        return "workspace"
    return None


def _message(body: str) -> str:
    """The provider's own sentence: `error.message` of its JSON, else the body as it is."""
    try:
        parsed = json.loads(body)
    except ValueError:
        return body
    error = parsed.get("error") if isinstance(parsed, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    return message if isinstance(message, str) else body
