"""What a provider's error status is called, without the provider's body (D443).

An error body from OpenRouter can carry the key's management address, what the
key has spent, and - for a moderation refusal - the text it flagged. Until
2026-12 the body travelled in the error's message into a scan's stored error,
the agent's page, the account export, `llm_calls` and a research rating's
problems. Now a message carries the status and a reason from this fixed list,
and the body is written to the service's log only.

`REFUSED_STATUSES` are the refusals no retry can change: a key the provider
does not accept (401), or a request it will not serve for a reason that is not
credit (403 - a moderated prompt, a model the key may not use). A refusal for
credit is recognised first (`credit_refusal.py`) and is not one of these.
"""

from __future__ import annotations

UNAUTHORIZED = 401
FORBIDDEN = 403

#: A refusal that ends a scan or a research run at once (D444).
REFUSED_STATUSES = frozenset({UNAUTHORIZED, FORBIDDEN})

_REASONS: dict[int, str] = {
    400: "the provider could not read the request",
    UNAUTHORIZED: "the provider did not accept the key",
    FORBIDDEN: "the provider refused the request",
    404: "the provider does not know the model or the address",
    408: "the provider timed out",
    413: "the request was too large for the provider",
    422: "the provider could not read the request",
    429: "the provider is rate limiting",
}


def status_reason(status: int | None) -> str:
    """The fixed words for `status`: never anything the provider wrote."""
    if status is None:
        return "the provider answered unusably"
    if status in _REASONS:
        return _REASONS[status]
    if status >= 500:
        return "the provider had a fault"
    return "the provider returned an error"


def status_message(status: int | None) -> str:
    """`HTTP <status>: <reason>`, the form a stored error takes."""
    return f"HTTP {status}: {status_reason(status)}"
