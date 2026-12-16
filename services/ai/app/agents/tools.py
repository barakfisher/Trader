"""The read-only tools an agent's scan may call (D15).

Each wraps a component the product already has - topic resolution, the market
data registry, the analysis rules, the news store, the ledger, the concept
corpus - and answers with compact JSON the model reads and the evidence
validator later checks the thesis against (§6.2). **No tool writes anything a
user owns**: the scan's only output is its answer, which the server validates
(D14). The one write any tool makes is the price store's - `get_price_history`
backfills closes for an instrument nobody has looked at yet - which is the same
shared cache a chart fills, and decides nothing.

A tool never raises for something the model got wrong (an unknown symbol, too
many symbols): it answers `{"error": ...}`, so the model can correct itself
within its step limit. A failure of ours (the database, a provider) does raise,
and the scan records it.

Money leaves here as decimal strings in the instrument's currency ("182.40"):
the form a thesis will quote it in, and the form the validator matches. Never a
float, never minor units the model would have to divide (guideline 3).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.agents.scan_schedule import Scheduling
from app.analysis.backfill import backfill_history
from app.analysis.drawdown import drawdown_findings
from app.analysis.price_move import price_move_findings
from app.analysis.quote_history import load_daily_closes, load_price_series
from app.analysis.sigma_move import sigma_move_findings
from app.analysis.thresholds import AnalysisThresholds
from app.core.money import minor_to_decimal_string
from app.corpus.embeddings import BaseEmbedder
from app.corpus.relevance import RelevanceBands, judge
from app.corpus.retrieval import hybrid_search
from app.corpus.vector_store import VectorStore
from app.fundamentals.answer import MAX_QUARTERS as MAX_FUNDAMENTAL_QUARTERS
from app.fundamentals.answer import MAX_YEARS as MAX_FUNDAMENTAL_YEARS
from app.fundamentals.answer import get_fundamentals
from app.fundamentals.base import FundamentalsProvider
from app.llm.base import ToolSpec
from app.models import BackfillInstrument
from app.news.entities import InstrumentRef
from app.news.on_demand import NewsOnDemand
from app.providers.registry import MarketDataService
from app.topics.resolution import resolve_topic

#: Symbols one `get_quote` may ask for: enough to compare a few names, few
#: enough that a quote request stays one cheap call.
MAX_QUOTE_SYMBOLS = 5
#: The longest history a tool returns, in trading days: about a year of sessions,
#: which is what the backfill stores.
MAX_HISTORY_DAYS = 252
DEFAULT_HISTORY_DAYS = 60
#: Calendar days loaded beyond `days * 7 / 5`, so that `days` sessions are in the
#: window across holidays. Measured 2026-10-12: `days=5` read as calendar days
#: held three closes over a weekend, and the answer's own "5d" was null.
HOLIDAY_MARGIN_DAYS = 10
#: Points in a history answer: weekly beyond this, so a year is ~52 rows, not 252.
MAX_HISTORY_POINTS = 60
#: How far back the findings rules look, as the portfolio scan does.
FINDINGS_DAYS = 120
MAX_NEWS_DAYS = 7
DEFAULT_NEWS_DAYS = 3
MAX_NEWS_ARTICLES = 8
MAX_SEARCH_RESULTS = 10
MAX_CONCEPT_CHUNKS = 2
#: A concept excerpt is cut here: enough to define a term, not a chapter.
MAX_CONCEPT_CHARS = 1200
#: What `explain_concept` says when the glossary does not cover a question (D455).
#: A description, not an instruction: tool results are data to the model, and
#: what to do with an empty answer is the assistant's rule 1.
CONCEPT_NOT_COVERED = "the glossary does not cover this"
#: Fewer stored closes than this and a history or findings call backfills first.
MIN_STORED_CLOSES = 20


@dataclass(frozen=True)
class ToolContext:
    """What the tools reach, scoped to one agent's scan."""

    engine: Engine
    market: MarketDataService
    embedder: BaseEmbedder
    vector_store: VectorStore
    thresholds: AnalysisThresholds
    excluded_price_sources: tuple[str, ...]
    user_id: str
    agent_id: str
    now: datetime
    #: Fetches a symbol's news before `get_news` reads it (D57); None reads only what is stored.
    news: NewsOnDemand | None = None
    #: When agents' scans are scheduled, for the assistant's `get_agents`; None is unknown.
    scheduling: Scheduling | None = None
    #: Where `get_fundamentals` fetches statements; None answers only from what is stored.
    fundamentals: FundamentalsProvider | None = None
    #: The bands `explain_concept` judges a glossary match by (D455).
    concept_bands: RelevanceBands = field(default_factory=RelevanceBands)


Handler = Callable[[ToolContext, Mapping[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class Tool:
    spec: ToolSpec
    handler: Handler


def money(minor: int, currency: str) -> str:
    """Minor units as the decimal string a thesis would quote."""
    return minor_to_decimal_string(minor, currency)


def _symbol(arguments: Mapping[str, Any], key: str = "symbol") -> str | None:
    value = arguments.get(key)
    return value.strip().upper() if isinstance(value, str) and value.strip() else None


@dataclass(frozen=True)
class Listing:
    instrument_id: str
    symbol: str
    name: str | None
    currency: str
    exchange: str | None
    tradable: bool
    asset_class: str = "unknown"


def find_listing(engine: Engine, symbol: str) -> Listing | None:
    """An instrument and whether an agent may trade it - the rule
    `services/fills.ts:resolveTradable` applies: in the universe (not dropped) and
    priced in USD (D7, D8). The server re-checks it when a proposal is written."""
    with engine.connect() as connection:
        row = connection.execute(
            text(
                """
                SELECT i.id::text AS id, i.symbol, i.name, i.currency, i.exchange, i.asset_class,
                       p.membership
                  FROM instruments i
                  LEFT JOIN instrument_profiles p ON p.instrument_id = i.id
                 WHERE i.symbol = :symbol
                """
            ),
            {"symbol": symbol},
        ).one_or_none()
    if row is None:
        return None
    return Listing(
        instrument_id=row.id,
        symbol=row.symbol,
        name=row.name,
        currency=row.currency,
        exchange=row.exchange,
        tradable=row.membership not in (None, "dropped") and row.currency.upper() == "USD",
        asset_class=row.asset_class,
    )


def _unknown(symbol: str) -> dict[str, Any]:
    return {"error": f"{symbol} is not an instrument this system knows; try search_universe"}


# -- search_universe -----------------------------------------------------------


async def search_universe(context: ToolContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    query = arguments.get("query")
    if not isinstance(query, str) or not query.strip():
        return {"error": "query is a short description, e.g. 'gene editing' or 'regional banks'"}
    with context.engine.connect() as connection:
        resolution = await resolve_topic(connection, context.embedder, query.strip())
    candidates = [
        candidate
        for interpretation in resolution.interpretations
        for candidate in interpretation.candidates
    ][:MAX_SEARCH_RESULTS]
    return {
        "query": query.strip(),
        "matches": [
            {
                "symbol": candidate.symbol,
                "name": candidate.name,
                "kind": candidate.asset_class,
                "industry": candidate.industry,
                "confidence": candidate.confidence,
            }
            for candidate in candidates
        ],
        **({} if candidates else {"note": "nothing in the universe matches this closely"}),
    }


# -- get_quote -----------------------------------------------------------------


async def get_quote(context: ToolContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    raw = arguments.get("symbols")
    if not isinstance(raw, list) or not raw or not all(isinstance(s, str) for s in raw):
        return {"error": "symbols is a list of one to five tickers"}
    symbols = list(dict.fromkeys(s.strip().upper() for s in raw if s.strip()))
    if len(symbols) > MAX_QUOTE_SYMBOLS:
        return {"error": f"at most {MAX_QUOTE_SYMBOLS} symbols per call"}
    quotes, missing = await context.market.quotes(symbols)
    answer: dict[str, Any] = {}
    for quote in quotes:
        listing = find_listing(context.engine, quote.symbol)
        answer[quote.symbol] = {
            "price": money(quote.price_minor, quote.currency),
            "currency": quote.currency,
            "previous_close": (
                money(quote.previous_close_minor, quote.currency)
                if quote.previous_close_minor is not None
                else None
            ),
            "day_change_percent": quote.day_change_pct,
            "as_of": quote.as_of.isoformat(),
            "delayed_minutes": quote.delay_seconds // 60,
            "tradable": bool(listing and listing.tradable),
        }
    return {"quotes": answer, **({"unpriced": missing} if missing else {})}


# -- get_price_history ---------------------------------------------------------


async def _stored_closes(context: ToolContext, listing: Listing, days: int) -> list[Any]:
    """Stored closes, backfilled first when fewer than a few weeks are held."""

    def load() -> list[Any]:
        with context.engine.connect() as connection:
            return load_daily_closes(
                connection,
                listing.instrument_id,
                days=days,
                now=context.now,
                excluded_sources=context.excluded_price_sources,
            )

    points = load()
    if len(points) < MIN_STORED_CLOSES:
        with context.engine.begin() as connection:
            await backfill_history(
                connection,
                context.market,
                [BackfillInstrument(instrument_id=listing.instrument_id, symbol=listing.symbol)],
                max(days, FINDINGS_DAYS),
                now=context.now,
            )
        points = load()
    return points


def _change_pct(start: int, end: int) -> str:
    return str(((Decimal(end) - Decimal(start)) / Decimal(start) * 100).quantize(Decimal("0.01")))


async def get_price_history(context: ToolContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    symbol = _symbol(arguments)
    if symbol is None:
        return {"error": "symbol is a ticker, e.g. NVDA"}
    days = arguments.get("days", DEFAULT_HISTORY_DAYS)
    if not isinstance(days, int) or not 5 <= days <= MAX_HISTORY_DAYS:
        return {"error": f"days is a whole number from 5 to {MAX_HISTORY_DAYS}"}
    listing = find_listing(context.engine, symbol)
    if listing is None:
        return _unknown(symbol)
    # At least the backfill's minimum is loaded, so a short window over a stored
    # history reads it rather than asking the provider again; then `days` trading
    # days back from the last close: that close and the `days` before it.
    span = max(days, MIN_STORED_CLOSES) * 7 // 5 + HOLIDAY_MARGIN_DAYS
    loaded = await _stored_closes(context, listing, span)
    points = loaded[-(days + 1) :]
    if len(points) < 2:
        return {"symbol": symbol, "closes": [], "note": "no daily closes are available"}
    currency = points[-1].currency
    step = max(1, -(-len(points) // MAX_HISTORY_POINTS))
    sampled = points[::-1][::step][::-1]
    prices = [point.price_minor for point in points]

    def back(n: int) -> str | None:
        return _change_pct(prices[-1 - n], prices[-1]) if len(prices) > n else None

    return {
        "symbol": symbol,
        "currency": currency,
        "last_close": money(prices[-1], currency),
        "last_close_date": points[-1].as_of.date().isoformat(),
        # The window this answer covers, which a reply quotes ("over the last 63
        # trading days") - it was the model's own argument and in no result, so
        # the figure check refused it (2026-10-14). The span actually loaded,
        # never the one asked for: a shorter history makes the asked span untrue.
        "trading_days": len(points) - 1,
        "change_percent": {
            "5d": back(5),
            "20d": back(20),
            "60d": back(60),
            "period": back(len(prices) - 1),
        },
        "high": money(max(prices), currency),
        "low": money(min(prices), currency),
        "closes": [
            {"date": point.as_of.date().isoformat(), "close": money(point.price_minor, currency)}
            for point in sampled
        ],
        **({"sampling": f"every {step} trading days"} if step > 1 else {}),
    }


# -- get_findings --------------------------------------------------------------


async def get_findings(context: ToolContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    symbol = _symbol(arguments)
    if symbol is None:
        return {"error": "symbol is a ticker, e.g. NVDA"}
    listing = find_listing(context.engine, symbol)
    if listing is None:
        return _unknown(symbol)
    await _stored_closes(context, listing, FINDINGS_DAYS)
    with context.engine.connect() as connection:
        points = load_price_series(
            connection,
            listing.instrument_id,
            since=context.now - timedelta(days=FINDINGS_DAYS),
            excluded_sources=context.excluded_price_sources,
        )
    if len(points) < 2:
        return {"symbol": symbol, "findings": [], "note": "not enough price history to analyse"}
    findings = [
        *price_move_findings(symbol, points, context.thresholds),
        *sigma_move_findings(symbol, points, context.thresholds),
        *drawdown_findings(symbol, points, context.thresholds),
    ]
    return {
        "symbol": symbol,
        "findings": [
            {
                "kind": finding.kind,
                "severity": finding.severity,
                "as_of": finding.as_of.isoformat(),
                "evidence": finding.evidence,
            }
            for finding in findings
        ],
        **({} if findings else {"note": "no rule found anything notable"}),
    }


# -- get_news ------------------------------------------------------------------


async def get_news(context: ToolContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    symbol = _symbol(arguments)
    if symbol is None:
        return {"error": "symbol is a ticker, e.g. NVDA"}
    days = arguments.get("days", DEFAULT_NEWS_DAYS)
    if not isinstance(days, int) or not 1 <= days <= MAX_NEWS_DAYS:
        return {"error": f"days is a whole number from 1 to {MAX_NEWS_DAYS}"}
    listing = find_listing(context.engine, symbol)
    if listing is None:
        return _unknown(symbol)
    if context.news is not None:
        await context.news.refresh(
            InstrumentRef(
                symbol=listing.symbol,
                name=listing.name,
                asset_class=listing.asset_class,
                instrument_id=listing.instrument_id,
            ),
            context.now,
        )
    with context.engine.connect() as connection:
        rows = connection.execute(
            text(
                """
                SELECT DISTINCT ON (a.id) a.title, a.source, a.url, a.published_at, s.score
                  FROM article_entities e
                  JOIN articles a ON a.id = e.article_id AND a.duplicate_of_id IS NULL
                  LEFT JOIN article_sentiment s ON s.article_id = a.id
                 WHERE e.instrument_id = CAST(:instrument AS uuid)
                   AND a.published_at >= :since
                 ORDER BY a.id, s.created_at DESC
                """
            ),
            {"instrument": listing.instrument_id, "since": context.now - timedelta(days=days)},
        ).all()
    articles = sorted(rows, key=lambda row: row.published_at, reverse=True)[:MAX_NEWS_ARTICLES]
    return {
        "symbol": symbol,
        "days": days,
        "articles": [
            {
                "title": row.title,
                "source": row.source,
                "url": row.url,
                "published": row.published_at.isoformat(),
                "sentiment": None if row.score is None else f"{row.score.normalize():f}",
            }
            for row in articles
        ],
        **(
            {}
            if articles
            else {"note": f"no news names {symbol} in its headline in the last {days} days"}
        ),
    }


# -- get_position --------------------------------------------------------------


async def get_position(context: ToolContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    symbol = _symbol(arguments)
    with context.engine.connect() as connection:
        cash = connection.execute(
            text(
                "SELECT balance_minor, currency FROM agent_cash "
                "WHERE agent_id = CAST(:agent AS uuid) AND user_id = CAST(:user AS uuid)"
            ),
            {"agent": context.agent_id, "user": context.user_id},
        ).one_or_none()
        rows = connection.execute(
            text(
                """
                SELECT i.symbol, i.currency, h.quantity, h.cost_basis_minor, h.opened_at
                  FROM holdings h
                  JOIN instruments i ON i.id = h.instrument_id
                 WHERE h.agent_id = CAST(:agent AS uuid) AND h.user_id = CAST(:user AS uuid)
                   AND (CAST(:symbol AS text) IS NULL OR i.symbol = :symbol)
                 ORDER BY i.symbol
                """
            ),
            {"agent": context.agent_id, "user": context.user_id, "symbol": symbol},
        ).all()
    return {
        "cash": money(cash.balance_minor, cash.currency) if cash else None,
        "holdings": [
            {
                "symbol": row.symbol,
                "quantity": f"{Decimal(row.quantity).normalize():f}",
                "cost_per_share": (
                    money(row.cost_basis_minor, row.currency)
                    if row.cost_basis_minor is not None
                    else None
                ),
                "opened": row.opened_at.isoformat() if row.opened_at else None,
            }
            for row in rows
        ],
        **({"note": f"no position in {symbol}"} if symbol and not rows else {}),
    }


# -- explain_concept -----------------------------------------------------------


async def explain_concept(context: ToolContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The glossary's excerpts on a term, or none when it does not cover it (D455).

    Retrieval always returns its nearest chunks, so without a judgement a
    question the glossary knows nothing about ("what is a straddle") came back
    with drawdown's excerpt and the model explained the term from memory beside
    an unrelated citation. The best cosine is judged against `concept_bands`:
    below the floor no excerpt is returned. An excerpt the vector half itself
    scored below the floor is dropped too, so a covered term does not bring an
    unrelated second excerpt with it. On the fixture embedder the judgement
    abstains (`judge`) and every excerpt is kept, as before.
    """
    query = arguments.get("query")
    if not isinstance(query, str) or not query.strip():
        return {"error": "query is a term, e.g. 'drawdown' or 'expense ratio'"}
    with context.engine.connect() as connection:
        result = await hybrid_search(
            connection,
            context.vector_store,
            context.embedder,
            query=query.strip(),
            limit=MAX_CONCEPT_CHUNKS,
        )
    bands = context.concept_bands
    judgement = judge(
        result.best_similarity,
        vector_is_semantic=result.vector_is_semantic,
        refuse_below=bands.refuse_below,
        confident_above=bands.confident_above,
    )
    chunks = (
        [
            chunk
            for chunk in result.chunks
            if not result.vector_is_semantic
            or chunk.vector_similarity is None
            or chunk.vector_similarity >= bands.refuse_below
        ]
        if judgement.is_answerable
        else []
    )
    if not chunks:
        return {
            "query": query.strip(),
            "covered": False,
            "note": CONCEPT_NOT_COVERED,
            "excerpts": [],
        }
    return {
        "query": query.strip(),
        "covered": True,
        "excerpts": [
            {
                "concept": chunk.concept_slug,
                "title": chunk.title,
                "text": chunk.text[:MAX_CONCEPT_CHARS],
            }
            for chunk in chunks
        ],
    }


# -- the set -------------------------------------------------------------------


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


_SYMBOL = {"type": "string", "description": "A ticker, e.g. NVDA."}

TOOLS: tuple[Tool, ...] = (
    Tool(
        ToolSpec(
            "search_universe",
            "Find instruments in the tradable universe by what they do, e.g. 'gene editing'.",
            _object({"query": {"type": "string"}}, ["query"]),
        ),
        search_universe,
    ),
    Tool(
        ToolSpec(
            "get_quote",
            f"Delayed quotes for up to {MAX_QUOTE_SYMBOLS} symbols, and whether each is tradable.",
            _object(
                {"symbols": {"type": "array", "items": _SYMBOL, "maxItems": MAX_QUOTE_SYMBOLS}},
                ["symbols"],
            ),
        ),
        get_quote,
    ),
    Tool(
        ToolSpec(
            "get_price_history",
            "Daily closes over the last `days` trading days (sessions; 5 is a week, 21 a "
            "month), with returns over 5, 20 and 60 trading days and the high and low.",
            _object(
                {
                    "symbol": _SYMBOL,
                    "days": {"type": "integer", "minimum": 5, "maximum": MAX_HISTORY_DAYS},
                },
                ["symbol"],
            ),
        ),
        get_price_history,
    ),
    Tool(
        ToolSpec(
            "get_findings",
            "What the rules find in a symbol's recent prices: big or unusual moves, drawdowns.",
            _object({"symbol": _SYMBOL}, ["symbol"]),
        ),
        get_findings,
    ),
    Tool(
        ToolSpec(
            "get_news",
            "Recent stored news articles about a symbol, with a sentiment score from -1 to 1.",
            _object(
                {
                    "symbol": _SYMBOL,
                    "days": {"type": "integer", "minimum": 1, "maximum": MAX_NEWS_DAYS},
                },
                ["symbol"],
            ),
        ),
        get_news,
    ),
    Tool(
        ToolSpec(
            "get_position",
            "Your cash and your holdings (all of them, or one symbol's), with cost per share.",
            _object({"symbol": _SYMBOL}, []),
        ),
        get_position,
    ),
    Tool(
        ToolSpec(
            "explain_concept",
            "A short excerpt from the product's finance glossary, e.g. 'sharpe ratio'. "
            "No excerpts, with covered false, when the glossary does not cover the term.",
            _object({"query": {"type": "string"}}, ["query"]),
        ),
        explain_concept,
    ),
    Tool(
        ToolSpec(
            "get_fundamentals",
            "A US-listed company's financial statements as filed with the SEC. annual (the "
            f"default): up to {MAX_FUNDAMENTAL_YEARS} fiscal years of revenue, income, cash "
            "flow, capex, debt, equity and shares, with EBIT, free cash flow, ROIC, ROE and "
            "debt to EBIT computed from each year. quarterly: up to "
            f"{MAX_FUNDAMENTAL_QUARTERS} 10-Q periods as reported, each flow with the months "
            "it covers. A figure the filing lacks is listed as not reported.",
            _object(
                {
                    "symbol": _SYMBOL,
                    "period": {"type": "string", "enum": ["annual", "quarterly"]},
                    "periods": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_FUNDAMENTAL_YEARS,
                        "description": "How many years or quarters, newest first.",
                    },
                },
                ["symbol"],
            ),
        ),
        get_fundamentals,
    ),
)

TOOLS_BY_NAME: dict[str, Tool] = {tool.spec.name: tool for tool in TOOLS}


async def run_tool(
    context: ToolContext,
    name: str,
    arguments_text: str,
    tools: Mapping[str, Tool] = TOOLS_BY_NAME,
) -> str:
    """Run one tool call as the model wrote it and answer the JSON the model will read.

    `tools` is the set the caller offered: an agent's by default, the
    assistant's from `app/assistant/tools.py`. The model's mistakes - an unknown
    tool, arguments that are not a JSON object - come back as an error it can
    read and correct; ours raise.
    """
    tool = tools.get(name)
    if tool is None:
        return json.dumps({"error": f"no tool named {name}; the tools are {sorted(tools)}"})
    try:
        arguments = json.loads(arguments_text or "{}")
    except json.JSONDecodeError:
        return json.dumps({"error": "arguments were not valid JSON"})
    if not isinstance(arguments, dict):
        return json.dumps({"error": "arguments must be a JSON object"})
    return json.dumps(await tool.handler(context, arguments), ensure_ascii=False, default=str)


def scan_context(
    *,
    engine: Engine,
    market: MarketDataService,
    embedder: BaseEmbedder,
    vector_store: VectorStore,
    thresholds: AnalysisThresholds,
    excluded_price_sources: tuple[str, ...],
    user_id: str,
    agent_id: str,
    now: datetime | None = None,
    news: NewsOnDemand | None = None,
    scheduling: Scheduling | None = None,
    fundamentals: FundamentalsProvider | None = None,
    concept_bands: RelevanceBands | None = None,
) -> ToolContext:
    return ToolContext(
        engine=engine,
        market=market,
        embedder=embedder,
        vector_store=vector_store,
        thresholds=thresholds,
        excluded_price_sources=excluded_price_sources,
        user_id=user_id,
        agent_id=agent_id,
        now=now or datetime.now(UTC),
        news=news,
        scheduling=scheduling,
        fundamentals=fundamentals,
        concept_bands=concept_bands or RelevanceBands(),
    )
