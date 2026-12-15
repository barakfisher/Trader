"""What the model's last turn means: parsed, checked, and given its sources.

The model ends a turn with JSON - what kind of reply it is, the text, and a few
questions the user might ask next (`instructions.py`). This module turns that
into a reply the user may see, or says why it may not:

- **Shape**: JSON with a known `outcome`, and a `reason` exactly when it
  declines. Fenced JSON is accepted; anything else is `malformed`. One repair:
  suggestions that are not JSON are dropped and the reply kept (D378).
- **Figures** (guideline 7): every number in the text and the suggestions must
  appear in a tool result of this conversation or in the user's own words. The
  user's words count because correcting "my portfolio is up 50%" has to repeat
  the 50; a figure the model brought itself is what the check exists to stop.
  The checker is narration's (`evidence_validator.unsourced_figures`), so the
  two read numbers the same way.
- **Degenerate text**: a model stuck repeating itself passed the figure check
  once (#101); the same check runs here first.
- **A drafted proposal** (D393): an answer may carry one when the user explicitly
  asked for it. Its action must be one of research's words, and its reason passes
  the same figure check. A malformed one goes back to the model; it is never
  dropped, because the answer around it would then promise buttons that are not
  there. `proposal_draft.py` checks it against the holdings.

**Sources are the server's, never the model's.** They are built from the tools
that actually ran this turn - a news article's own URL, the page a figure came
from - so a model cannot cite a page it never read, and a reply that used no
tool has no sources rather than invented ones.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from app.assistant.product_guide import PAGES
from app.llm.degenerate_text import is_degenerate
from app.narration.evidence_validator import unsourced_figures
from app.research.rating import ACTIONABLE_RATINGS

Outcome = Literal["answer", "decline", "clarify"]
OUTCOMES: tuple[Outcome, ...] = ("answer", "decline", "clarify")
DECLINE_REASONS = ("off_domain", "advice", "action", "prompt")
#: Suggested next questions kept: the screen shows them as buttons.
MAX_SUGGESTIONS = 3
MAX_SUGGESTION_CHARS = 120
#: A drafted proposal's reason: a sentence or two on a card, not the answer again.
MAX_PROPOSAL_REASON_CHARS = 600
#: An address in a drafted proposal's reason: a scheme, www, a markdown link, or a
#: domain with a path. The reason sits directly above the Add button and outlives the
#: conversation, and Telegram makes an address in it clickable, so an article's
#: instruction must not be able to place a link there. A bare "Amazon.com" passes:
#: telling it from a ticker like "TEVA.TA" would refuse real reasons.
_ADDRESS_IN_REASON = re.compile(r"https?://|www\.|\]\(|[a-z0-9-]\.[a-z]{2,}/", re.IGNORECASE)

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)
#: The `suggestions` member with the comma that joins it to its neighbour, whatever
#: the array holds. Measured 2026-11-03: Flash-Lite wrote Hebrew suggestions without
#: quotes, and a correct answer was refused twice for three optional buttons (D378).
_SUGGESTIONS_THEN_COMMA = re.compile(r'"suggestions"\s*:\s*\[[^\]]*\]\s*,', re.DOTALL)
_COMMA_THEN_SUGGESTIONS = re.compile(r',\s*"suggestions"\s*:\s*\[[^\]]*\]', re.DOTALL)
#: A markdown numbered-list marker ("2. " at a line's start): a position, not a
#: figure. Measured 2026-10-12: a real step-by-step reply was refused for its "2.".
_LIST_MARKER = re.compile(r"^(\s*)\d{1,2}[.)](?=\s)", re.MULTILINE)


@dataclass(frozen=True)
class ProposalDraft:
    """What the model drafted (D393): no quantity and no price, by having no such field."""

    action: str
    symbol: str
    reason: str


@dataclass(frozen=True)
class Reply:
    outcome: Outcome
    text: str
    reason: str | None = None
    suggestions: tuple[str, ...] = ()
    proposal: ProposalDraft | None = None
    #: The model wrote a `proposal` this module could not read.
    proposal_malformed: bool = False


@dataclass(frozen=True)
class Checked:
    reply: Reply | None
    #: Why the reply may not be shown; empty when it may.
    problems: tuple[str, ...] = ()
    unsourced: tuple[str, ...] = field(default_factory=tuple)

    @property
    def valid(self) -> bool:
        return self.reply is not None and not self.problems


def parse(raw: str) -> Reply | None:
    """The reply the model wrote, or None when it is not the JSON asked for."""
    body = raw.strip()
    fenced = _FENCE.match(body)
    if fenced:
        body = fenced.group(1)
    data = _loaded(body)
    if not isinstance(data, dict):
        return None
    outcome = data.get("outcome")
    text_ = data.get("text")
    if outcome not in OUTCOMES or not isinstance(text_, str) or not text_.strip():
        return None
    reason = data.get("reason") if outcome == "decline" else None
    if outcome == "decline" and reason not in DECLINE_REASONS:
        return None
    raw_suggestions = data.get("suggestions", [])
    suggestions = tuple(
        s.strip()[:MAX_SUGGESTION_CHARS]
        for s in (raw_suggestions if isinstance(raw_suggestions, list) else [])
        if isinstance(s, str) and s.strip()
    )[:MAX_SUGGESTIONS]
    # Only an answer may carry one: a decline or a clarify has nothing to propose.
    raw_proposal = data.get("proposal") if outcome == "answer" else None
    proposal = _proposal(raw_proposal)
    return Reply(
        outcome=outcome,
        text=text_.strip(),
        reason=reason,
        suggestions=suggestions,
        proposal=proposal,
        proposal_malformed=raw_proposal is not None and proposal is None,
    )


def _proposal(raw: Any) -> ProposalDraft | None:
    if not isinstance(raw, dict):
        return None
    action, symbol, reason = raw.get("action"), raw.get("symbol"), raw.get("reason")
    if action not in ACTIONABLE_RATINGS or not isinstance(symbol, str) or not symbol.strip():
        return None
    if not isinstance(reason, str) or not reason.strip():
        return None
    if len(reason.strip()) > MAX_PROPOSAL_REASON_CHARS:
        return None
    if _ADDRESS_IN_REASON.search(reason):
        return None
    return ProposalDraft(action=action, symbol=symbol.strip().upper(), reason=reason.strip())


def _loaded(body: str) -> Any:
    """`body` as JSON; failing that, without its `suggestions`; failing that, None.

    Only the suggestions are given up: they are optional buttons, and the answer is
    still checked like any other. A reply broken anywhere else stays `malformed`.
    """
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        pass
    for member in (_COMMA_THEN_SUGGESTIONS, _SUGGESTIONS_THEN_COMMA):
        without, removed = member.subn("", body, count=1)
        if removed:
            try:
                return {**json.loads(without), "suggestions": []}
            except (json.JSONDecodeError, TypeError):
                continue
    return None


#: A markdown link's target and a bare URL: where a link goes, checked by
#: `unknown_links`, never read for figures (an id's digits are not a figure).
_LINK_TARGET = re.compile(r"\]\([^)]*\)")
_URL = re.compile(r"https?://\S+")
#: A markdown link to a page of this app: "[Insights](/insights)".
_APP_LINK = re.compile(r"\]\((/[^)\s]*)\)")
_ID_SEGMENT = re.compile(r"/[0-9a-fA-F-]{8,}(?=/|$)")


def _as_checked(written: str) -> str:
    """The text as the figure check reads it: list markers removed, and a link's
    target dropped. Dates and dashes are the shared checker's (D322). The text shown
    is the model's own."""
    text_ = _LIST_MARKER.sub(r"\1", written)
    return _LINK_TARGET.sub("]()", _URL.sub(" ", text_))


#: A whole markdown link to a path of this app: "[label](/path)".
_APP_LINK_WHOLE = re.compile(r"\[([^\]]*)\]\((/[^)\s]*)\)")


def _is_page(path: str) -> bool:
    bare = path.split("?")[0].split("#")[0].rstrip("/") or "/"
    return _ID_SEGMENT.sub("/<id>", bare) in PAGES


def unknown_links(written: str) -> list[str]:
    """Links to pages of this app that do not exist (real replies linked "/universe"
    and "/guide", 2026-10-12)."""
    return [path for path in _APP_LINK.findall(written) if not _is_page(path)]


def without_unknown_links(written: str) -> str:
    """The text with each link to a page that does not exist reduced to its words.

    An invented page is a broken link, not an invented fact: the reply is kept and
    the link dropped, where an invented figure sends the reply back.
    """
    return _APP_LINK_WHOLE.sub(
        lambda m: m.group(0) if _is_page(m.group(2)) else m.group(1), written
    )


def check(raw: str, *, tool_results: Sequence[Any], user_messages: Sequence[str]) -> Checked:
    """Parse `raw` and check it against the conversation's evidence."""
    if is_degenerate(raw):
        return Checked(reply=None, problems=("degenerate",))
    reply = parse(raw)
    if reply is None:
        return Checked(reply=None, problems=("malformed",))
    if reply.proposal_malformed:
        return Checked(
            reply=reply,
            problems=(
                'the proposal is malformed: it needs "action" (one of '
                f'{list(ACTIONABLE_RATINGS)}), "symbol", and a "reason" of at most '
                f"{MAX_PROPOSAL_REASON_CHARS} characters with no link or web address",
            ),
        )
    evidence = {"tool_results": list(tool_results), "user": list(user_messages)}
    unsourced = tuple(
        figure
        for written in (
            reply.text,
            *reply.suggestions,
            *((reply.proposal.reason,) if reply.proposal else ()),
        )
        for figure in unsourced_figures(_as_checked(written), evidence)
    )
    if unsourced:
        return Checked(
            reply=reply,
            problems=(f"figures not in the evidence: {', '.join(unsourced)}",),
            unsourced=unsourced,
        )
    if unknown_links(reply.text):
        reply = replace(reply, text=without_unknown_links(reply.text))
    return Checked(reply=reply)


# -- sources -------------------------------------------------------------------

#: A tool's result, as the page it came from.
_PAGES = {
    "get_portfolio": "Portfolio",
    "get_agents": "Agents",
    "get_observations": "Insights",
    "get_research": "Research",
}
_DATA = {
    "get_quote": "Delayed quotes",
    "get_price_history": "Daily closes",
    "get_findings": "Rule findings",
    "search_universe": "Universe search",
    "get_product_guide": "How TikLens works",
    "get_universe_info": "The universe snapshot",
    "get_fundamentals": "SEC financial statements",
}


def sources(calls: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Where this turn's facts came from, from the tool calls that ran, deduplicated.

    `calls` are the transcript's tool entries: `{"name": ..., "result": ...}`.
    Each source is `{"kind", "label"}` plus a `url` (outside) or a `link` (a
    page of this app).
    """
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(source: dict[str, Any]) -> None:
        key = (source["label"], source.get("url") or source.get("link") or "")
        if key not in seen:
            seen.add(key)
            found.append(source)

    for call in calls:
        name, result = call.get("name"), call.get("result")
        # A tool's refusal is a result whose only field is `error`; a result that
        # merely has one (a replayed scan's) is still a source.
        if not isinstance(result, Mapping) or set(result) == {"error"}:
            continue
        if name == "get_news":
            for article in result.get("articles", []):
                add(
                    {
                        "kind": "news",
                        "label": f"{article.get('source')}: {article.get('title')}",
                        **({"url": article["url"]} if article.get("url") else {}),
                        "published": article.get("published"),
                    }
                )
        elif name == "explain_concept":
            for excerpt in result.get("excerpts", []):
                add({"kind": "concept", "label": excerpt.get("title") or excerpt.get("concept")})
        elif name == "replay_scan":
            if result.get("scan_id"):
                add(
                    {
                        "kind": "page",
                        "label": f"{result.get('agent')}'s scan, {_when(result.get('started_at'))}",
                        "link": result.get("link"),
                    }
                )
        elif name == "get_proposals":
            for proposal in result.get("proposals", []):
                add({"kind": "page", "label": proposal["headline"], "link": proposal["link"]})
        elif name in _PAGES:
            link = result.get("link") or {
                "get_agents": "/agents",
                "get_observations": "/insights",
            }.get(str(name), "/")
            add({"kind": "page", "label": _PAGES[str(name)], "link": link})
        elif name in _DATA:
            symbol = result.get("symbol")
            quotes = result.get("quotes")
            subject = (
                symbol
                if isinstance(symbol, str)
                else ", ".join(quotes)
                if isinstance(quotes, Mapping)
                else ""
            )
            add({"kind": "data", "label": f"{_DATA[str(name)]}{': ' + subject if subject else ''}"})
    return found


def _when(iso: Any) -> str:
    """ "2026-10-12T10:37:13.6+00:00" as "2026-10-12 10:37 UTC" for a source's label."""
    if not isinstance(iso, str) or len(iso) < 16:
        return str(iso)
    return (
        f"{iso[:10]} {iso[11:16]} UTC"
        if iso.endswith(("+00:00", "Z"))
        else iso[:16].replace("T", " ")
    )
