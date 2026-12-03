"""One adapter for every endpoint that speaks OpenAI's `/chat/completions`.

OpenRouter, OpenAI and a local Ollama all accept the same request body and
return the same response shape. The only differences are the base URL, the
credential and the model id, so they are constructor arguments rather than three
near-identical classes: a fourth compatible gateway (Together, Groq, vLLM, LM
Studio) is a line in factory.py, and every one of them inherits this module's
timeout, retry and spend-logging behaviour for free. Three subclasses would have
meant three places to forget the retry policy.

**Anthropic's native API is a deliberate extension point, not an oversight.**
`/v1/messages` differs in more than a URL: the system prompt is a top-level
field rather than a message, `max_tokens` is required, usage is reported as
`input_tokens`/`output_tokens`, and the content is a list of typed blocks. That
is a real adapter, and it buys nothing today - Anthropic models are reachable
through OpenRouter (`anthropic/claude-sonnet-4.5`), which is how LLM_PROVIDER is
configured out of the box. Write `AnthropicProvider` when someone needs direct
access (a billing relationship, prompt caching, or the beta endpoints); it
implements the same Protocol and nothing outside this package changes.

**Reasoning tokens are spent out of the same `max_tokens` as the answer.** On
every gateway that serves reasoning models, the thinking a model does before it
writes counts against the output cap, so a 700-token cap sized for "a headline
plus a short explanation" can be consumed entirely by deliberation and return an
empty or truncated narration - which the evidence validator then rejects, so the
symptom is a template fallback rather than an error. `reasoning_effort` caps the
thinking instead of the answer: measured against OpenRouter's free Nemotron
route, the default effort spent ~400-570 tokens on reasoning where "low" spends
~120. It is sent only when set, because a model that does not reason has no such
parameter and gateways differ on whether an unknown field is ignored or refused.

**The request is the `openai` package's; the policy around it is ours.** The
package builds and posts the body, authenticates, and parses the reply and its
tool calls into typed objects (decided with the user 2026-10-07; it replaced
~200 lines of hand-written `httpx`). What stays here is what no client package
knows: which purposes use which model, reasoning sent as OpenRouter spells it,
prompt caching for the models that honour it, the price of each call, and the
retry policy below. The package's own retries are off (`max_retries=0`): it
would retry a timeout and wait out a Retry-After of up to a minute, and both are
choices this product made the other way.

Retry policy: exactly one retry, on 429 and on 5xx. A 4xx will not fix itself -
a malformed request, a revoked key or a model that does not exist returns the
same answer however many times we ask, so retrying it only spends time and, for
a paid gateway, possibly money. Narration is optional in this product; one retry
is the point where persistence stops being worth the latency it adds to a
scheduled run.

The same single retry applies to a 200 whose generation failed upstream
(`finish_reason: "error"`). Measured 2026-10-14: Gemini Flash-Lite ends about one
assistant turn in ten that reads the product guide with Google's
`MALFORMED_FUNCTION_CALL` - a tool call it wrote and could not emit - reported as
an empty 200 with zero usage, so the retry costs nothing. (Much of that was one
cause: the guide named a tool the assistant lacks, and the model tried to call it -
D226.) Any other empty reply
is not retried: a model that finished normally and said nothing will say
nothing again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any

import httpx
import openai
from openai import AsyncOpenAI

from app.core.logging import get_logger
from app.llm.base import (
    AssistantMessage,
    Caller,
    CreditRefusedError,
    LLMCompletion,
    LLMRequestError,
    LLMTimeoutError,
    Message,
    ProviderRefusedError,
    TokenUsage,
    ToolCall,
    ToolResultMessage,
    ToolSpec,
    UserMessage,
    Verdict,
)
from app.llm.credit_refusal import credit_limit_refused
from app.llm.pricing import (
    DEFAULT_UNKNOWN_MODEL_PRICE_USD_PER_MTOK,
    ModelPrice,
    estimate_cost_micro_usd,
    price_for,
)
from app.llm.provider_status import REFUSED_STATUSES, status_message

log = get_logger("llm.openai_compatible")

#: Statuses worth one more attempt: rate limiting and a server-side fault are
#: both plausibly transient. Everything else in 4xx is our own request.
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504, 529})

#: Ceiling on a server-supplied Retry-After. A gateway asking us to wait two
#: minutes is asking us to hold a scheduled run open; we would rather skip
#: narration for this finding and let the next run try.
_MAX_RETRY_AFTER_SECONDS = 10.0

#: Sent as the key by a gateway configured without one (a local Ollama): never
#: a credential, and never the environment's OPENAI_API_KEY.
KEYLESS_PLACEHOLDER = "keyless"

#: The `finish_reason` of an answer that stopped at `max_tokens` rather than at
#: its own end. OpenRouter normalises every vendor's spelling to this one.
FINISH_AT_LIMIT = "length"

#: Models whose gateway honours `cache_control` on a content part. Anthropic's
#: do through OpenRouter: the marked prefix is billed at a tenth on every later
#: turn of the same conversation, which is most of an agent's scan (§14.1).
#: Other models ignore the field or reject the part shape, so it is not sent.
_PROMPT_CACHING_PREFIXES = ("anthropic/",)


def _cached_text(text: str) -> list[dict[str, Any]]:
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def _wire_message(message: Message, *, cache: bool) -> dict[str, Any]:
    if isinstance(message, UserMessage):
        return {"role": "user", "content": _cached_text(message.text) if cache else message.text}
    if isinstance(message, AssistantMessage):
        wire: dict[str, Any] = {"role": "assistant", "content": message.text or None}
        if message.tool_calls:
            wire["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                for call in message.tool_calls
            ]
        return wire
    if isinstance(message, ToolResultMessage):
        return {"role": "tool", "tool_call_id": message.call_id, "content": message.content}
    raise TypeError(f"not a message: {message!r}")


class OpenAICompatibleProvider:
    """Chat-completions client for OpenRouter, OpenAI, Ollama and lookalikes."""

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        model: str,
        api_key: str | None = None,
        prices: dict[str, ModelPrice] | None = None,
        unknown_price_usd_per_mtok: Decimal = DEFAULT_UNKNOWN_MODEL_PRICE_USD_PER_MTOK,
        charges_per_token: bool = True,
        timeout_seconds: float = 30.0,
        max_output_tokens: int = 700,
        temperature: float = 0.1,
        reasoning_effort: str | None = None,
        retry_backoff_seconds: float = 1.0,
        extra_headers: dict[str, str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = name
        self.charges_per_token = charges_per_token
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key
        self._prices = prices or {}
        self._unknown_price = unknown_price_usd_per_mtok
        self._timeout_seconds = timeout_seconds
        self._max_output_tokens = max_output_tokens
        self._temperature = temperature
        self._reasoning_effort = reasoning_effort
        self._retry_backoff_seconds = retry_backoff_seconds
        self._extra_headers = extra_headers or {}
        # Injected by tests as an httpx.MockTransport, which keeps the suite
        # offline without a mocking library or a live key.
        self._transport = transport

    @property
    def model(self) -> str:
        return self._model

    def _headers(self) -> dict[str, str]:
        headers = {"content-type": "application/json", **self._extra_headers}
        if self._api_key:
            # Never logged: the log lines in this package carry model, tokens and
            # cost, and nothing that could carry a credential (guideline 9).
            headers["authorization"] = f"Bearer {self._api_key}"
        return headers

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
        payload = self._build_payload(
            system=system,
            user=user,
            max_output_tokens=max_output_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            model=model,
        )
        return await self._completion(payload)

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
        payload = self._build_conversation_payload(
            system=system,
            messages=messages,
            tools=tools,
            max_output_tokens=max_output_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            model=model,
        )
        return await self._completion(payload, tools_offered=True)

    async def _completion(
        self, payload: dict[str, Any], *, tools_offered: bool = False
    ) -> LLMCompletion:
        """Send and parse, once more when the generation failed upstream (see the module)."""
        metered = 0
        for attempt in (1, 2):
            response = await self._post_with_one_retry(payload)
            try:
                completion = self._parse(
                    response, requested=payload["model"], tools_offered=tools_offered
                )
            except GenerationFailedError as error:
                log.warning(
                    "llm.generation_failed",
                    provider=self.name,
                    model=payload["model"],
                    native_reason=error.native_reason,
                    attempt=attempt,
                    will_retry=attempt == 1,
                )
                metered += error.metered_micro_usd
                if attempt == 2:
                    error.metered_micro_usd = metered
                    raise
                continue
            # Whatever the failed attempt was charged travels with the answer.
            return replace(
                completion,
                estimated_cost_micro_usd=completion.estimated_cost_micro_usd + metered,
            )
        raise LLMRequestError(self.name, "retry loop ended without a response")

    def _build_conversation_payload(
        self,
        *,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec],
        max_output_tokens: int | None = None,
        temperature: float | None = None,
        reasoning_effort: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """A tool-calling turn's body, built without sending it (for tests).

        The system prompt and the first user message - the instructions and the
        briefing, which every turn of a scan repeats unchanged - are marked for
        prompt caching where the model supports it. The growing tail of tool
        results is not: OpenRouter's support for marking a tool message is not
        something this code has seen work, and an unsupported field must not be
        what fails a scan.
        """
        chosen = model or self._model
        cache = chosen.startswith(_PROMPT_CACHING_PREFIXES)
        wire: list[dict[str, Any]] = [
            {"role": "system", "content": _cached_text(system) if cache else system}
        ]
        for index, message in enumerate(messages):
            first_user = index == 0 and isinstance(message, UserMessage)
            wire.append(_wire_message(message, cache=cache and first_user))
        payload = self._build_payload(
            system=None,
            user="",
            max_output_tokens=max_output_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            model=chosen,
        )
        payload["messages"] = wire
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": dict(tool.parameters),
                },
            }
            for tool in tools
        ]
        return payload

    def _build_payload(
        self,
        *,
        system: str | None,
        user: str,
        max_output_tokens: int | None = None,
        temperature: float | None = None,
        reasoning_effort: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """The request body, built without sending it.

        Separated so the request *shape* can be asserted in a test. The
        difference between `{"effort": "low"}`, `{"exclude": true}` and
        `{"enabled": false}` is invisible in a successful response and decides
        whether a reasoning model answers at all, so it is worth pinning.
        """
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})

        payload: dict[str, Any] = {
            # The model chosen for this call's purpose (D43), else the configured one.
            "model": model or self._model,
            "messages": messages,
            "max_tokens": max_output_tokens or self._max_output_tokens,
            "temperature": self._temperature if temperature is None else temperature,
            # No streaming: the caller wants one finished narration, and a
            # streamed response would have to be reassembled before the evidence
            # validator could see it anyway.
            "stream": False,
        }
        # The call decides, and falls back to the deployment's default only when
        # it has no opinion. `None` is "no opinion"; a string such as
        # `LEAST_REASONING` is an opinion, and the two must not collapse into
        # each other.
        effort = self._reasoning_effort if reasoning_effort is None else reasoning_effort
        if effort:
            # OpenRouter's normalised spelling, which it translates to whatever
            # the upstream vendor calls the same knob. `LEAST_REASONING` goes
            # through as an effort like any other: measured on Flash-Lite and
            # Sonnet 5.5, `{"effort": "minimal"}` returns `reasoning_tokens: 0`
            # and clean JSON, which is the whole requirement. (`"none"` did the
            # same until OpenRouter began refusing it - see `LEAST_REASONING`.)
            # An `{"enabled": false}` special case was written first and
            # removed - it behaves identically, so it was a second spelling of
            # something the pass-through already said.
            #
            # Why it matters at all: reasoning is billed out of
            # `max_output_tokens`, and a reply truncated mid-thought comes back
            # with the reasoning in `content` instead of the answer. Measured on
            # the narration prompt at 1707 reasoning tokens against a 700-token
            # budget - every reply unusable, and the symptom looked like a model
            # ignoring "reply with JSON only".
            payload["reasoning"] = {"effort": effort}

        return payload

    async def record_verdict(self, call_id: int | None, verdict: Verdict) -> None:
        """Nothing is recorded here; see `call_log.RecordingProvider`."""

    def _client(self) -> AsyncOpenAI:
        return AsyncOpenAI(
            base_url=self._base_url,
            # A key is always passed, so the package never reads OPENAI_API_KEY
            # from the environment behind the factory's back. With none (a local
            # Ollama), a placeholder: the package refuses to build a client
            # without one, and Ollama ignores the header - its own documented use.
            api_key=self._api_key or KEYLESS_PLACEHOLDER,
            timeout=self._timeout_seconds,
            max_retries=0,
            default_headers=self._extra_headers,
            # Injected by tests as an httpx.MockTransport, which keeps the suite
            # offline without a mocking library or a live key.
            http_client=(
                httpx.AsyncClient(transport=self._transport)
                if self._transport is not None
                else None
            ),
        )

    async def _post_with_one_retry(self, payload: dict[str, Any]) -> Any:
        """The chat completion for `payload`, under this module's retry policy.

        `reasoning` is OpenRouter's field, unknown to the package's signature,
        so it travels in `extra_body`; everything else is a named argument.
        """
        arguments = {key: value for key, value in payload.items() if key != "reasoning"}
        extra_body = {"reasoning": payload["reasoning"]} if "reasoning" in payload else None
        async with self._client() as client:
            for attempt in (1, 2):
                try:
                    return await client.chat.completions.create(**arguments, extra_body=extra_body)
                except openai.APITimeoutError as exc:
                    # Not retried. A generation that ran past the timeout was
                    # most likely long rather than unlucky, so the retry would
                    # pay the timeout a second time and fail the same way.
                    log.warning(
                        "llm.timeout",
                        provider=self.name,
                        model=payload["model"],
                        timeout_seconds=self._timeout_seconds,
                    )
                    raise LLMTimeoutError(self.name, self._timeout_seconds) from exc
                except openai.APIStatusError as exc:
                    status = exc.status_code
                    retryable = status in _RETRYABLE_STATUS
                    log.warning(
                        "llm.http_error",
                        provider=self.name,
                        model=payload["model"],
                        status=status,
                        attempt=attempt,
                        will_retry=retryable and attempt == 1,
                    )
                    if not retryable or attempt == 2:
                        whole = _body(exc.response)
                        body = whole[:SHORT_BODY_CHARS]
                        # The whole body, so its JSON parses and only the
                        # provider's own message is read (credit_refusal.py).
                        limit = credit_limit_refused(status, whole)
                        if limit is not None:
                            # Out of credit, by whichever limit (D436): its own
                            # error, so the caller can say why and not retry.
                            # The message is what a scan stores and the agent's
                            # page shows, so it carries the status and the limit
                            # and not the provider's body, which names the key's
                            # management address and what it has spent. The body
                            # stays here, in the service's log - and `from None`
                            # keeps the SDK's error, whose text is that body,
                            # out of the traceback a trace would record.
                            log.warning(
                                "llm.credit_refused",
                                provider=self.name,
                                status=status,
                                limit=limit,
                                body=body,
                            )
                            raise CreditRefusedError(
                                self.name,
                                f"HTTP {status}: no credit left ({limit} limit)",
                                status_code=status,
                                limit=limit,
                            ) from None
                        # Any other refusal: the status and fixed words, never
                        # the body (D443), which goes to the log only. `from
                        # None` for the same reason as above.
                        log.warning(
                            "llm.provider_refused",
                            provider=self.name,
                            status=status,
                            body=body,
                        )
                        error_class = (
                            ProviderRefusedError if status in REFUSED_STATUSES else LLMRequestError
                        )
                        raise error_class(
                            self.name, status_message(status), status_code=status
                        ) from None
                    await asyncio.sleep(self._retry_delay(exc.response))
                except openai.APIError as exc:
                    # A transport failure, or a 200 whose body the package could
                    # not read as a completion.
                    raise LLMRequestError(self.name, f"request failed: {exc}") from exc

        # Unreachable: the loop either returns or raises on both attempts.
        raise LLMRequestError(self.name, "retry loop ended without a response")

    def _retry_delay(self, response: httpx.Response) -> float:
        """Honour Retry-After when the gateway sends a usable one."""
        raw = response.headers.get("retry-after")
        if raw:
            try:
                return min(float(raw), _MAX_RETRY_AFTER_SECONDS)
            except ValueError:
                # Retry-After may also be an HTTP date. Parsing that for a single
                # retry is not worth a dependency; fall back to our own backoff.
                pass
        return self._retry_backoff_seconds

    def _parse(
        self, response: Any, *, requested: str, tools_offered: bool = False
    ) -> LLMCompletion:
        if not hasattr(response, "choices"):
            # The package hands back the raw text when a 200 is not JSON.
            raise LLMRequestError(self.name, "response body was not JSON")

        usage_body = response.usage
        usage = TokenUsage(
            prompt_tokens=int(getattr(usage_body, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(usage_body, "completion_tokens", 0) or 0),
        )
        # The model the gateway actually served, which OpenRouter may resolve to
        # something other than what we asked for. Priced and logged on what ran.
        model = str(getattr(response, "model", None) or requested)
        # A gateway may name a dated variant of what was asked for; when that
        # spelling has no price and the requested one does, the requested price
        # is the honest estimate, not the pessimistic unknown-model rate.
        priced_as = (
            requested
            if price_for(model, self._prices) is None
            and price_for(requested, self._prices) is not None
            else model
        )
        cost = estimate_cost_micro_usd(
            priced_as,
            usage,
            self._prices,
            unknown_price_usd_per_mtok=self._unknown_price,
            charges_per_token=self.charges_per_token,
        )

        choices = response.choices or []
        choice = choices[0] if choices else None
        message = getattr(choice, "message", None)
        text = str(getattr(message, "content", None) or "").strip()
        tool_calls = _tool_calls(message) if tools_offered and message is not None else ()
        if not text and not tool_calls:
            # A 200 with no content still consumed prompt tokens, so the charge
            # travels with the error and the budget guard records it. The finish
            # reason, and the upstream's own when OpenRouter passes it on, go in
            # the message: "no completion text" alone took a debug run to explain.
            finish = getattr(choice, "finish_reason", None)
            native = getattr(choice, "native_finish_reason", None)
            reason = f" (finish_reason {finish}{f': {native}' if native else ''})" if finish else ""
            error_type = GenerationFailedError if finish == "error" else LLMRequestError
            error = error_type(
                self.name,
                f"response carried no completion text{reason}",
                status_code=200,
                metered_micro_usd=cost,
            )
            if isinstance(error, GenerationFailedError):
                error.native_reason = native
            raise error

        return LLMCompletion(
            text=text,
            model=model,
            usage=usage,
            estimated_cost_micro_usd=cost,
            provider=self.name,
            tool_calls=tool_calls,
            truncated=getattr(choice, "finish_reason", None) == FINISH_AT_LIMIT,
        )


class GenerationFailedError(LLMRequestError):
    """A 200 whose generation failed upstream (`finish_reason: "error"`); retried once."""

    native_reason: str | None = None


def _tool_calls(message: Any) -> tuple[ToolCall, ...]:
    """The tool calls in an assistant message, skipping any without a name.

    Arguments stay the text the model wrote; a call with none gets "{}" so the
    caller's parser sees an empty object rather than a missing field.
    """
    calls = []
    for raw in getattr(message, "tool_calls", None) or []:
        function = getattr(raw, "function", None)
        name = getattr(function, "name", None)
        if not name:
            continue
        calls.append(
            ToolCall(
                id=str(getattr(raw, "id", None) or f"call_{len(calls)}"),
                name=str(name),
                arguments=str(getattr(function, "arguments", None) or "{}"),
            )
        )
    return tuple(calls)


#: How much of an error body a log line or an error message carries.
SHORT_BODY_CHARS = 300


def _body(response: httpx.Response) -> str:
    """An error body as text. Never the request headers, where the credential is."""
    try:
        return response.text
    except Exception:  # noqa: BLE001 - a diagnostic string must not raise
        return "<unreadable body>"


def _short_body(response: httpx.Response) -> str:
    """First part of an error body, for the log line: provider error bodies can be long."""
    return _body(response)[:SHORT_BODY_CHARS]
