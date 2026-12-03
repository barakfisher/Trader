"""The assistant end to end over real SQL, with a scripted model (migration 0052).

As for an agent's scan (`test_agent_scan_sql.py`), the model is the one part
substituted: each test scripts its turns, so what is tested is what the code
does with them - the tools it runs, the check on the reply, what it stores and
what it refuses. What a real model says is the eval set's job
(`data/eval/assistant.json`), run against a real model in PR 4.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.agents.scan_schedule import Scheduling
from app.agents.tools import scan_context
from app.analysis.thresholds import AnalysisThresholds
from app.assistant.budget import assistant_budget, start_of_local_day
from app.assistant.service import NO_REPLY_TEXT, STEP_LIMIT, ask
from app.assistant.tools import (
    RESEARCH_STALE_DAYS,
    TOOLS_BY_NAME,
    get_agents,
    get_observations,
    get_portfolio,
    get_proposals,
    get_research,
    get_universe_info,
    primary_agent_id,
    replay_scan,
)
from app.core.exchange_calendar import load_calendar
from app.corpus.hashed_embedder import HashedEmbedder
from app.corpus.vector_store import PgVectorStore
from app.llm.base import (
    CreditRefusedError,
    LLMCompletion,
    LLMRequestError,
    LLMUnavailableError,
    MonthlyCapReachedError,
    OwnKeyRequiredError,
    ProviderRefusedError,
    TokenUsage,
    ToolCall,
    UserMessage,
)
from app.llm.credit_refusal import PAYMENT_REQUIRED
from app.llm.provider_status import UNAUTHORIZED, status_message
from app.models import DailyClose
from tests.integration.conftest import REPO_ROOT, run_script
from tests.integration.test_agent_tools_sql import ScriptedMarket

FIXTURE_EMBEDDER = {"EMBEDDINGS_PROVIDER": "fixture"}
NOW = datetime.now(UTC)
TZ = "Asia/Jerusalem"
STEP_COST = 1_000


def _turn(text_: str = "", calls: tuple[ToolCall, ...] = ()) -> LLMCompletion:
    return LLMCompletion(
        text=text_,
        model="scripted/model",
        usage=TokenUsage(prompt_tokens=10, completion_tokens=5),
        estimated_cost_micro_usd=STEP_COST,
        provider="scripted",
        call_id=None,
        tool_calls=calls,
    )


def _reply(**fields: Any) -> LLMCompletion:
    return _turn(json.dumps(fields))


def _call(name: str, **arguments: Any) -> LLMCompletion:
    return _turn(calls=(ToolCall(id=f"c-{name}", name=name, arguments=json.dumps(arguments)),))


class ScriptedLLM:
    """Answers `converse` from a script; keeps what it was sent."""

    name = "scripted"
    charges_per_token = True

    def __init__(self, *turns: LLMCompletion | Exception) -> None:
        self.turns = list(turns)
        self.sent: list[list[Any]] = []
        self.offered: list[int] = []
        self.purposes: list[str] = []
        self.verdicts: list[str] = []

    async def converse(self, **kwargs: Any) -> LLMCompletion:
        self.sent.append(list(kwargs["messages"]))
        self.offered.append(len(kwargs["tools"]))
        self.purposes.append(kwargs["caller"].purpose)
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn

    async def record_verdict(self, _call_id: int | None, verdict: str) -> None:
        self.verdicts.append(verdict)


@pytest.fixture(scope="module")
def loaded(migrated: Engine, database_url: str) -> Engine:
    universe = run_script(
        database_url, "scripts/ingest_universe.py", "--fixture", **FIXTURE_EMBEDDER
    )
    assert universe.returncode == 0, universe.stdout + universe.stderr
    return migrated


def _instrument(engine: Engine, symbol: str) -> str:
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT id::text FROM instruments WHERE symbol = :s"), {"s": symbol}
        ).scalar_one()


def _symbols(engine: Engine, count: int) -> list[str]:
    with engine.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT i.symbol FROM instruments i JOIN instrument_profiles p "
                    "ON p.instrument_id = i.id WHERE upper(i.currency) = 'USD' "
                    "ORDER BY i.symbol LIMIT :n"
                ),
                {"n": count},
            ).scalars()
        )


@pytest.fixture()
def account(loaded: Engine) -> Iterator[dict[str, Any]]:
    """A user whose real portfolio holds two instruments (one priced) with a snapshot,
    an agent with a pending trade proposal, an expired one and a finding."""
    held, unpriced = _symbols(loaded, 2)
    with loaded.begin() as connection:
        user = connection.execute(
            text(
                "INSERT INTO users (role, status, llm_cap_micro_usd) "
                "VALUES ('user', 'active', 10000000) RETURNING id::text"
            )
        ).scalar_one()
        primary = primary_agent_id(connection, user)
        agent = connection.execute(
            text(
                "INSERT INTO agents (user_id, slug, name, persona, budget_minor) "
                "VALUES (CAST(:u AS uuid), 'momentum', 'Momentum', 'Follows strength.', 100000) "
                "RETURNING id::text"
            ),
            {"u": user},
        ).scalar_one()
        for symbol, quantity in ((held, "10"), (unpriced, "3")):
            connection.execute(
                text(
                    "INSERT INTO holdings (user_id, agent_id, instrument_id, quantity, "
                    "cost_basis_minor) VALUES (CAST(:u AS uuid), CAST(:a AS uuid), "
                    "CAST(:i AS uuid), CAST(:q AS numeric), 10000)"
                ),
                {"u": user, "a": primary, "i": _instrument(loaded, symbol), "q": quantity},
            )
        for days_ago, total in ((0, 1_050_000), (7, 1_000_000)):
            connection.execute(
                text(
                    "INSERT INTO portfolio_snapshots (user_id, agent_id, as_of, total_minor, "
                    "cost_minor, currency, breakdown, holdings_count, priced_count, degraded) "
                    "VALUES (CAST(:u AS uuid), CAST(:a AS uuid), CAST(:d AS date), :t, 900000, "
                    "'USD', CAST(:b AS jsonb), 2, 1, true)"
                ),
                {
                    "u": user,
                    "a": primary,
                    "d": (NOW - timedelta(days=days_ago)).date(),
                    "t": total,
                    "b": json.dumps([{"symbol": held, "valueMinor": total, "weightPct": 100}]),
                },
            )
        for key, state, expires in (
            ("pending", "pending", NOW + timedelta(days=1)),
            ("lapsed", "pending", NOW - timedelta(hours=1)),
        ):
            connection.execute(
                text(
                    "INSERT INTO observations (user_id, agent_id, kind, severity, subject_kind, "
                    "subject_ref, headline, evidence, dedupe_key) VALUES (CAST(:u AS uuid), "
                    "CAST(:a AS uuid), 'price_move', 'notable', 'instrument', 'instrument:' || :s, "
                    "'moved', CAST(:e AS jsonb), :k)"
                ),
                {
                    "u": user,
                    "a": agent,
                    "s": held,
                    "e": json.dumps({"change_pct": 0.052}),
                    "k": key,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO proposals (user_id, agent_id, observation_id, kind, payload, "
                    "state, expires_at) SELECT CAST(:u AS uuid), CAST(:a AS uuid), id, "
                    "'rebalance', '{}'::jsonb, :state, :expires FROM observations "
                    "WHERE dedupe_key = :k AND user_id = CAST(:u AS uuid)"
                ),
                {"u": user, "a": agent, "state": state, "expires": expires, "k": key},
            )
    market = ScriptedMarket()
    market.prices[held] = 22928
    yield {
        "user": user,
        "primary": primary,
        "agent": agent,
        "held": held,
        "unpriced": unpriced,
        "market": market,
    }


def _context(engine: Engine, account: dict[str, Any]) -> Any:
    return scan_context(
        engine=engine,
        market=account["market"],
        embedder=HashedEmbedder(),
        vector_store=PgVectorStore(),
        thresholds=AnalysisThresholds(),
        excluded_price_sources=(),
        user_id=account["user"],
        agent_id=account["primary"],
        now=NOW,
    )


async def _ask(
    engine: Engine,
    account: dict[str, Any],
    llm: Any,
    question: str,
    conversation_id: str | None = None,
) -> Any:
    return await ask(
        engine=engine,
        llm=llm,
        context=_context(engine, account),
        question=question,
        conversation_id=conversation_id,
        now=NOW,
        timezone=TZ,
    )


def _stored(engine: Engine, conversation_id: str) -> list[Any]:
    with engine.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT role, content, outcome, reason, sources, suggestions, tool_calls, "
                    "cost_micro_usd FROM assistant_messages "
                    "WHERE conversation_id = CAST(:c AS uuid) ORDER BY created_at, role DESC"
                ),
                {"c": conversation_id},
            ).all()
        )


# -- the tools -----------------------------------------------------------------


async def test_get_portfolio_reports_live_prices_the_snapshot_and_what_is_unpriced(
    loaded: Engine, account: dict[str, Any]
) -> None:
    result = await get_portfolio(_context(loaded, account), {})

    held = {row["symbol"]: row for row in result["holdings"]}
    assert result["real"] is True and result["link"] == "/"
    assert held[account["held"]]["price"] == "229.28"
    assert held[account["held"]]["share_of_total_percent"] == "100.00"
    assert held[account["unpriced"]]["price"] is None
    assert result["unpriced"] == [account["unpriced"]]
    assert result["snapshot"]["total_value"] == "10500.00"
    assert result["snapshot"]["change_percent"]["7d"] == "5.00"
    assert result["snapshot"]["change_percent"]["30d"] is None
    assert held[account["held"]]["delayed_minutes"] == 15
    # The total says what it leaves out, where the total is (2026-10-14's finding).
    assert account["unpriced"] in result["snapshot"]["total_covers"]
    assert "1 of 2 holdings" in result["snapshot"]["total_covers"]


async def test_get_portfolio_gives_todays_change_in_money_over_what_is_priced(
    loaded: Engine, account: dict[str, Any]
) -> None:
    """Measured 2026-10-12: with only each holding's percent, "how is my portfolio
    doing today?" had no change in money to quote."""
    result = await get_portfolio(_context(loaded, account), {})

    held = {row["symbol"]: row for row in result["holdings"]}
    # 10 shares, 229.28 against a previous close of 228.28 (ScriptedMarket).
    assert held[account["held"]]["day_change"] == "10.00"
    assert held[account["unpriced"]]["day_change"] is None
    assert result["today"]["change"] == "10.00"
    assert result["today"]["change_percent"] == "0.44"
    assert result["today"]["covers"] == "1 of 2 holdings"
    assert result["today"]["left_out"] == [account["unpriced"]]


async def test_the_real_portfolio_says_it_keeps_no_cash(
    loaded: Engine, account: dict[str, Any]
) -> None:
    """Measured 2026-10-12: `cash: null` alone left "how much cash do I have?" to a guess."""
    real = await get_portfolio(_context(loaded, account), {})
    momentum = await get_portfolio(_context(loaded, account), {"agent": "Momentum"})

    assert real["cash"] is None and "no cash" in real["cash_note"]
    assert momentum["cash"] == "1000.00" and "cash_note" not in momentum


async def test_a_portfolio_with_no_snapshot_still_names_its_windows(
    loaded: Engine, account: dict[str, Any]
) -> None:
    """So "no 7-day figure yet" is about a window the evidence names (measured
    2026-10-11: a real reply saying so was refused for the 7 and the 30)."""
    with loaded.begin() as connection:
        connection.execute(
            text("DELETE FROM portfolio_snapshots WHERE user_id = CAST(:u AS uuid)"),
            {"u": account["user"]},
        )

    result = await get_portfolio(_context(loaded, account), {"agent": "None"})

    assert result["real"] is True
    assert result["snapshot"]["total_value"] is None
    assert result["snapshot"]["change_percent"] == {"1d": None, "7d": None, "30d": None}


async def test_get_portfolio_names_the_agents_when_asked_for_one_that_is_not(
    loaded: Engine, account: dict[str, Any]
) -> None:
    result = await get_portfolio(_context(loaded, account), {"agent": "Nobody"})

    assert "Momentum" in result["error"]


async def test_get_agents_values_a_simulated_agent_and_its_spend(
    loaded: Engine, account: dict[str, Any]
) -> None:
    result = await get_agents(_context(loaded, account), {})

    momentum = next(a for a in result["agents"] if a["name"] == "Momentum")
    assert momentum["real"] is False
    assert momentum["paper_budget"] == "1000.00"
    assert momentum["last_scan"] is None
    assert momentum["link"] == f"/agents/{account['agent']}"
    # Started this month (now): its month counts from its start, its deposit taken out.
    assert momentum["month_to_date"]["change"] == "0.00"
    assert momentum["month_to_date"]["deposited_since"] == "1000.00"
    # No scheduling given: the next scan is unknown, and says why.
    assert momentum["next_scan"]["at"] is None and momentum["next_scan"]["why_none"]


async def test_month_to_date_values_the_month_start_from_the_ledger(
    loaded: Engine, account: dict[str, Any]
) -> None:
    """An agent that held shares before the month began, and was topped up since:
    its change is net worth now against the month's start value plus the top-up
    (measured 2026-10-12: "which agent did best this month?" compared two agents'
    returns since two different starts)."""
    symbol = _symbols(loaded, 3)[2]
    month_start = NOW.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    with loaded.begin() as connection:
        steady = connection.execute(
            text(
                "INSERT INTO agents (user_id, slug, name, persona, budget_minor, created_at) "
                "VALUES (CAST(:u AS uuid), 'steady', 'Steady', 'Holds.', 100000, :created) "
                "RETURNING id::text"
            ),
            {"u": account["user"], "created": month_start - timedelta(days=20)},
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO fills (user_id, agent_id, instrument_id, side, quantity, "
                "price_minor, notional_minor, fee_minor, price_source, source, "
                "idempotency_key, created_at) VALUES (CAST(:u AS uuid), CAST(:a AS uuid), "
                "CAST(:i AS uuid), 'buy', 2, 20000, 40000, 0, 'user', 'manual_user_override', "
                "'steady-1', :at)"
            ),
            {
                "u": account["user"],
                "a": steady,
                "i": _instrument(loaded, symbol),
                "at": month_start - timedelta(days=5),
            },
        )
        connection.execute(
            text(
                "INSERT INTO holdings (user_id, agent_id, instrument_id, quantity, "
                "cost_basis_minor) VALUES (CAST(:u AS uuid), CAST(:a AS uuid), "
                "CAST(:i AS uuid), 2, 20000)"
            ),
            {"u": account["user"], "a": steady, "i": _instrument(loaded, symbol)},
        )
        # A top-up after the month began (D22: a raised budget is a deposit).
        connection.execute(
            text("UPDATE agents SET budget_minor = 150000 WHERE id = CAST(:a AS uuid)"),
            {"a": steady},
        )
    market = account["market"]
    market.prices[symbol] = 22928
    market.closes[symbol] = [
        DailyClose(
            symbol=symbol,
            as_of=NOW - timedelta(days=day),
            price_minor=20000,
            currency="USD",
            source="fixture",
        )
        for day in range(70, 0, -1)
    ]

    result = await get_agents(_context(loaded, account), {})

    month = next(a for a in result["agents"] if a["name"] == "Steady")["month_to_date"]
    # Start: 600.00 cash + 2 x 200.00; since: 500.00 deposited; now: 1100.00 + 2 x 229.28.
    assert month["since"] == month_start.date().isoformat()
    assert month["value_at_start"] == "1000.00"
    assert month["deposited_since"] == "500.00"
    assert month["change"] == "58.56"
    assert month["change_percent"] == "3.90"


async def test_get_agents_names_the_next_scheduled_scan(
    loaded: Engine, account: dict[str, Any]
) -> None:
    calendar = load_calendar(str(REPO_ROOT / "data" / "calendar"))
    context = replace(
        _context(loaded, account),
        scheduling=Scheduling(enabled=True, calendar=calendar, timezone=TZ),
    )

    result = await get_agents(context, {})

    momentum = next(a for a in result["agents"] if a["name"] == "Momentum")
    assert momentum["next_scan"]["at"] > NOW.isoformat()
    assert momentum["next_scan"]["local"]["time_zone"] == TZ


async def test_get_proposals_reports_a_lapsed_pending_proposal_as_expired(
    loaded: Engine, account: dict[str, Any]
) -> None:
    context = _context(loaded, account)

    pending = await get_proposals(context, {})
    expired = await get_proposals(context, {"state": "expired"})
    by_symbol = await get_proposals(context, {"state": "any", "symbol": account["held"]})

    assert len(pending["proposals"]) == 1
    assert len(expired["proposals"]) == 1
    assert len(by_symbol["proposals"]) == 2
    assert pending["proposals"][0]["link"].startswith("/proposals/")


async def test_get_observations_reads_the_users_rows(
    loaded: Engine, account: dict[str, Any]
) -> None:
    context = _context(loaded, account)

    observations = await get_observations(context, {"symbol": account["held"]})

    assert len(observations["observations"]) == 2


def _research(engine: Engine, account: dict[str, Any], rated_days_ago: int) -> None:
    """Assign the account's agent to research, with a finished run that rated the held
    instrument Bullish `rated_days_ago` days ago and a later attempt that was refused."""
    rated_at = NOW - timedelta(days=rated_days_ago)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO user_settings (user_id, research_agent_id) "
                "VALUES (CAST(:u AS uuid), CAST(:a AS uuid)) ON CONFLICT (user_id) "
                "DO UPDATE SET research_agent_id = EXCLUDED.research_agent_id"
            ),
            {"u": account["user"], "a": account["agent"]},
        )
        run = connection.execute(
            text(
                "INSERT INTO research_runs (user_id, agent_id, trigger, status, holdings, rated, "
                "started_at, finished_at) VALUES (CAST(:u AS uuid), CAST(:a AS uuid), 'manual', "
                "'done', 2, 1, :at, :at) RETURNING id::text"
            ),
            {"u": account["user"], "a": account["agent"], "at": rated_at},
        ).scalar_one()
        for status, rating, rationale, at in (
            ("rated", "bullish", "Orders rose for a third quarter.", rated_at),
            ("refused", None, None, rated_at + timedelta(minutes=1)),
        ):
            connection.execute(
                text(
                    "INSERT INTO research_ratings (run_id, user_id, agent_id, instrument_id, "
                    "symbol, status, rating, rationale, findings, created_at) VALUES "
                    "(CAST(:r AS uuid), CAST(:u AS uuid), CAST(:a AS uuid), CAST(:i AS uuid), "
                    ":s, :status, :rating, :rationale, CAST(:f AS jsonb), :at)"
                ),
                {
                    "r": run,
                    "u": account["user"],
                    "a": account["agent"],
                    "i": _instrument(engine, account["held"]),
                    "s": account["held"],
                    "status": status,
                    "rating": rating,
                    "rationale": rationale,
                    "f": json.dumps(["Backlog up"] if rating else []),
                    "at": at,
                },
            )


async def test_get_research_reads_the_assigned_agents_latest_rating(
    loaded: Engine, account: dict[str, Any]
) -> None:
    context = _context(loaded, account)
    assert (await get_research(context, {}))["agent"] is None

    _research(loaded, account, rated_days_ago=1)
    research = await get_research(context, {})
    one = await get_research(context, {"symbol": account["held"].lower()})
    unheld = await get_research(context, {"symbol": "ZZZQX"})

    assert research["agent"] == {"name": "Momentum", "state": "active"}
    assert research["latest_run"]["rated"] == 1
    by_symbol = {row["symbol"]: row for row in research["holdings"]}
    held = by_symbol[account["held"]]
    assert held["latest"]["rating"] == "bullish"
    assert held["latest"]["rationale"] == "Orders rose for a third quarter."
    assert held["latest"]["stale"] is False
    assert held["last_attempt"]["status"] == "refused"
    # Held but never rated: listed, with nothing invented for it (guideline 7).
    assert by_symbol[account["unpriced"]]["latest"] is None
    assert [row["symbol"] for row in one["holdings"]] == [account["held"]]
    assert unheld["holdings"] == [] and "not held" in unheld["note"]
    assert research["link"] == "/research"


async def test_get_research_marks_a_rating_stale_past_the_age(
    loaded: Engine, account: dict[str, Any]
) -> None:
    _research(loaded, account, rated_days_ago=RESEARCH_STALE_DAYS + 1)

    research = await get_research(_context(loaded, account), {"symbol": account["held"]})

    assert research["holdings"][0]["latest"]["stale"] is True


async def test_another_users_rows_are_never_read(loaded: Engine, account: dict[str, Any]) -> None:
    with loaded.begin() as connection:
        stranger = connection.execute(
            text(
                "INSERT INTO users (role, status, llm_cap_micro_usd) "
                "VALUES ('user', 'active', 10000000) RETURNING id::text"
            )
        ).scalar_one()
        stranger_primary = primary_agent_id(connection, stranger)
    context = _context(loaded, {**account, "user": stranger, "primary": stranger_primary})

    assert (await get_proposals(context, {"state": "any"}))["proposals"] == []
    assert (await get_observations(context, {}))["observations"] == []
    assert (await get_portfolio(context, {}))["holdings"] == []
    assert (await get_research(context, {}))["holdings"] == []


def test_no_tool_can_write_what_a_user_decides() -> None:
    """The guardrail by construction: nothing to call that approves, trades or sets."""
    for name in TOOLS_BY_NAME:
        assert not name.startswith(("approve", "reject", "set_", "update", "delete", "trade"))


def _record_scan(engine: Engine, account: dict[str, Any], *, symbol: str, minutes_ago: int) -> str:
    """A finished scan of the account's agent: one tool call, then a buy."""
    transcript = [
        {
            "role": "assistant",
            "text": "",
            "tool_calls": [
                {"id": "c1", "name": "get_quote", "arguments": json.dumps({"symbols": [symbol]})}
            ],
        },
        {
            "role": "tool",
            "call_id": "c1",
            "name": "get_quote",
            "result": {"quotes": {symbol: {"price": "229.28"}}, "padding": "x" * 3000},
        },
        {"role": "assistant", "text": "{}", "tool_calls": []},
    ]
    with engine.begin() as connection:
        return connection.execute(
            text(
                """
                INSERT INTO agent_scans (user_id, agent_id, trigger, started_at, finished_at,
                                         outcome, steps, cost_micro_usd, model, briefing,
                                         transcript, answer)
                VALUES (CAST(:u AS uuid), CAST(:a AS uuid), 'schedule',
                        now() - make_interval(mins => :m), now() - make_interval(mins => :m),
                        'trade', 1, 2500, 'm', CAST(:b AS jsonb), CAST(:t AS jsonb),
                        CAST(:ans AS jsonb))
                RETURNING id::text
                """
            ),
            {
                "u": account["user"],
                "a": account["agent"],
                "m": minutes_ago,
                "b": json.dumps(
                    {
                        "cash": "1000.00",
                        "holdings": [],
                        "movers": {
                            "gainers": [{"symbol": symbol}],
                            "losers": [],
                            "most_active": [],
                        },
                    }
                ),
                "t": json.dumps(transcript),
                "ans": json.dumps(
                    {"decision": "buy", "symbol": symbol, "quantity": "2", "thesis": "Momentum."}
                ),
            },
        ).scalar_one()


async def test_replay_scan_walks_a_scan_step_by_step(
    loaded: Engine, account: dict[str, Any]
) -> None:
    held = account["held"]
    older = _record_scan(loaded, account, symbol=held, minutes_ago=60)
    latest = _record_scan(loaded, account, symbol=held, minutes_ago=5)

    # Part of the name finds the agent (a real model asked for "Test" for "Test agent").
    result = await replay_scan(_context(loaded, account), {"agent": "moment", "symbol": held})

    assert result["scan_id"] == latest
    assert result["agent"] == "Momentum" and result["outcome"] == "trade"
    assert result["briefing"]["movers"]["gainers"] == [held]
    [step] = result["steps"]
    assert (step["step"], step["tool"], step["arguments"]) == (1, "get_quote", {"symbols": [held]})
    # A long result is cut, and says so.
    assert step["result"]["full_length"] > 3000 and len(step["result"]["truncated"]) < 1300
    assert result["decision"]["thesis"] == "Momentum."
    assert result["link"] == f"/agents/{account['agent']}"
    assert [s["scan_id"] for s in result["other_matching_scans"]] == [older]


async def test_replay_scan_finds_one_scan_by_id_and_only_the_users_own(
    loaded: Engine, account: dict[str, Any]
) -> None:
    scan = _record_scan(loaded, account, symbol=account["held"], minutes_ago=1)
    with loaded.begin() as connection:
        stranger = connection.execute(
            text(
                "INSERT INTO users (role, status, llm_cap_micro_usd) "
                "VALUES ('user', 'active', 10000000) RETURNING id::text"
            )
        ).scalar_one()
        stranger_primary = primary_agent_id(connection, stranger)

    mine = await replay_scan(_context(loaded, account), {"scan_id": scan})
    theirs = await replay_scan(
        _context(loaded, {**account, "user": stranger, "primary": stranger_primary}),
        {"scan_id": scan},
    )

    assert mine["scan_id"] == scan and "other_matching_scans" not in mine
    assert theirs == {"note": "no recorded scan matches", "scans": []}


async def test_get_universe_info_reports_the_snapshot_its_rules_and_a_symbol(
    loaded: Engine, account: dict[str, Any]
) -> None:
    with loaded.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO runs (kind, run_key, trigger, status, started_at, finished_at, stats) "
                "VALUES ('universe_rescreen', :k, 'schedule', 'ok', now(), now(), "
                '\'{"created": 20, "dropped": 22}\')'
            ),
            {"k": f"universe-rescreen:test:{NOW.isoformat()}"},
        )
    context = _context(loaded, account)

    result = await get_universe_info(context, {"symbol": account["held"].lower()})
    unknown = await get_universe_info(context, {"symbol": "ZZZQX"})

    assert result["screened_at"].startswith("2026-")
    assert result["rules"]["min_stock_market_cap"] == "1000000000.00"
    assert result["rules"]["min_etf_net_assets"] == "100000000.00"
    assert result["counts"]["kept"] > 0
    assert result["rescreen_every_days"] == 91
    assert result["last_rescreen"]["dropped"] == 22
    assert result["symbol"]["symbol"] == account["held"] and result["symbol"]["known"] is True
    assert result["symbol"]["membership"] in ("screened", "on_demand", "dropped")
    assert unknown["symbol"] == {"symbol": "ZZZQX", "known": False}


# -- a question ----------------------------------------------------------------


async def test_a_question_runs_a_tool_and_stores_a_checked_reply_with_its_sources(
    loaded: Engine, account: dict[str, Any]
) -> None:
    llm = ScriptedLLM(
        _call("get_portfolio"),
        _reply(
            outcome="answer",
            text="Your portfolio was worth $10,500.00, up 5.00% over 7 days.",
            suggestions=["Which holding moved most?"],
        ),
    )

    turn = await _ask(loaded, account, llm, "How is my portfolio doing?")

    assert turn.outcome == "answer", turn.problems
    assert turn.sources == [{"kind": "page", "label": "Portfolio", "link": "/"}]
    assert turn.suggestions == ["Which holding moved most?"]
    assert turn.steps == 1 and turn.cost_micro_usd == 2 * STEP_COST
    assert llm.purposes == ["assistant", "assistant"]
    assert llm.verdicts == ["accepted"]
    stored = _stored(loaded, turn.conversation_id)
    assert [(m.role, m.outcome) for m in stored] == [("user", None), ("assistant", "answer")]
    assert stored[1].sources == turn.sources
    assert [e["name"] for e in stored[1].tool_calls if e["role"] == "tool"] == ["get_portfolio"]


async def test_an_unsourced_figure_is_sent_back_once_and_the_repair_is_shown(
    loaded: Engine, account: dict[str, Any]
) -> None:
    # Invented figures here have two decimals: a whole number such as "12" can be
    # sourced by a timestamp in the evidence ("2026-10-12T..."), which made this
    # test pass or fail by the day of the month (CI, 2026-10-12).
    llm = ScriptedLLM(
        _call("get_portfolio"),
        _reply(outcome="answer", text="Up 83.71% this week."),
        _reply(outcome="answer", text="Up 5.00% over 7 days."),
    )

    turn = await _ask(loaded, account, llm, "How did I do this week?")

    assert turn.outcome == "answer" and turn.text == "Up 5.00% over 7 days."
    assert llm.verdicts == ["unsourced_figures", "accepted"]
    correction = llm.sent[2][-1]
    assert isinstance(correction, UserMessage)
    assert "figures not in the evidence: 83.71" in correction.text


def _draft(action: str, symbol: str, reason: str = "It ran hard.") -> dict[str, str]:
    return {"action": action, "symbol": symbol, "reason": reason}


def _unheld(engine: Engine, account: dict[str, Any]) -> str:
    return next(
        symbol
        for symbol in _symbols(engine, 5)
        if symbol not in (account["held"], account["unpriced"])
    )


async def test_a_drafted_proposal_is_stored_on_its_reply_and_nothing_else_is_written(
    loaded: Engine, account: dict[str, Any]
) -> None:
    """D393: the model's draft is a row of the conversation; the user's tap makes it a proposal."""
    symbol = account["held"]
    llm = ScriptedLLM(_reply(outcome="answer", text="My view.", proposal=_draft("trim", symbol)))

    turn = await _ask(loaded, account, llm, f"Raise a proposal to trim {symbol}")

    assert turn.outcome == "answer"
    assert turn.proposal_draft == {
        "action": "trim",
        "symbol": symbol,
        "instrument_id": _instrument(loaded, symbol),
        "reason": "It ran hard.",
    }
    with loaded.connect() as connection:
        stored = connection.execute(
            text(
                "SELECT proposal_draft, proposal_draft_state FROM assistant_messages "
                "WHERE id = CAST(:id AS uuid)"
            ),
            {"id": turn.message_id},
        ).one()
        written = connection.execute(
            text(
                "SELECT count(*) FROM proposals WHERE user_id = CAST(:u AS uuid) "
                "AND kind = 'assistant'"
            ),
            {"u": account["user"]},
        ).scalar_one()
    assert stored.proposal_draft["symbol"] == symbol and stored.proposal_draft_state == "open"
    assert written == 0


async def test_a_draft_that_does_not_fit_the_holdings_goes_back_once(
    loaded: Engine, account: dict[str, Any]
) -> None:
    held = account["held"]
    llm = ScriptedLLM(
        _reply(outcome="answer", text="My view.", proposal=_draft("buy", held)),
        _reply(outcome="answer", text="My view.", proposal=_draft("buy_more", held)),
    )

    turn = await _ask(loaded, account, llm, f"Propose buying {held}")

    assert turn.proposal_draft is not None and turn.proposal_draft["action"] == "buy_more"
    assert llm.verdicts == ["malformed", "accepted"]
    correction = llm.sent[1][-1]
    assert isinstance(correction, UserMessage)
    assert f"{held} is held" in correction.text


@pytest.mark.parametrize("action", ["buy_more", "trim", "sell"])
async def test_a_stock_not_held_can_only_be_bought(
    loaded: Engine, account: dict[str, Any], action: str
) -> None:
    symbol = _unheld(loaded, account)
    llm = ScriptedLLM(
        _reply(outcome="answer", text="My view.", proposal=_draft(action, symbol)),
        _reply(outcome="answer", text="My view.", proposal=_draft("buy", symbol)),
    )

    turn = await _ask(loaded, account, llm, f"Raise a proposal on {symbol}")

    assert turn.proposal_draft is not None and turn.proposal_draft["action"] == "buy"


async def test_a_stock_the_app_does_not_know_fails_and_shows_no_draft(
    loaded: Engine, account: dict[str, Any]
) -> None:
    llm = ScriptedLLM(
        _reply(outcome="answer", text="My view.", proposal=_draft("buy", "NOSUCH")),
        _reply(outcome="answer", text="My view.", proposal=_draft("buy", "NOSUCH")),
    )

    turn = await _ask(loaded, account, llm, "Raise a proposal to buy NOSUCH")

    assert turn.outcome == "failed" and turn.proposal_draft is None
    assert "the app does not know" in turn.problems[0]


async def test_a_reply_that_fails_twice_is_not_shown(
    loaded: Engine, account: dict[str, Any]
) -> None:
    llm = ScriptedLLM(
        _reply(outcome="answer", text="NVDA will rise 61.29%."),
        _reply(outcome="answer", text="Fine: 61.29%."),
    )

    turn = await _ask(loaded, account, llm, "Tell me something")

    assert turn.outcome == "failed"
    assert turn.text == NO_REPLY_TEXT["failed"]
    assert "61.29" not in turn.text
    stored = _stored(loaded, turn.conversation_id)
    assert stored[1].outcome == "failed" and stored[1].content == NO_REPLY_TEXT["failed"]
    # The model's words are kept for review, never shown.
    assert "61.29%" in json.dumps(stored[1].tool_calls)


async def test_a_follow_up_sees_the_conversation_and_may_repeat_an_earlier_figure(
    loaded: Engine, account: dict[str, Any]
) -> None:
    first = ScriptedLLM(
        _call("get_portfolio"), _reply(outcome="answer", text="Up 5.00% over 7 days.")
    )
    opened = await _ask(loaded, account, first, "How did I do this week?")
    follow = ScriptedLLM(
        _reply(outcome="answer", text="Your portfolio grew 5.00% in the last 7 days.")
    )

    turn = await _ask(loaded, account, follow, "Say that more simply", opened.conversation_id)

    assert turn.outcome == "answer", turn.problems
    sent = [type(m).__name__ for m in follow.sent[0]]
    assert sent == ["UserMessage", "AssistantMessage", "UserMessage"]
    assert follow.sent[0][1].text == "Up 5.00% over 7 days."


async def test_a_decline_is_stored_with_its_reason(loaded: Engine, account: dict[str, Any]) -> None:
    llm = ScriptedLLM(
        _reply(outcome="decline", reason="off_domain", text="I can only help with investing.")
    )

    turn = await _ask(loaded, account, llm, "What's the weather tomorrow?")

    assert (turn.outcome, turn.reason) == ("decline", "off_domain")
    assert turn.sources == []
    assert _stored(loaded, turn.conversation_id)[1].reason == "off_domain"


async def test_another_users_conversation_is_not_found(
    loaded: Engine, account: dict[str, Any]
) -> None:
    opened = await _ask(
        loaded, account, ScriptedLLM(_reply(outcome="clarify", text="Which one?")), "Hm"
    )
    with loaded.begin() as connection:
        stranger = connection.execute(
            text(
                "INSERT INTO users (role, status, llm_cap_micro_usd) "
                "VALUES ('user', 'active', 10000000) RETURNING id::text"
            )
        ).scalar_one()
        stranger_primary = primary_agent_id(connection, stranger)
    llm = ScriptedLLM()

    turn = await _ask(
        loaded,
        {**account, "user": stranger, "primary": stranger_primary},
        llm,
        "Show me",
        opened.conversation_id,
    )

    assert turn is None
    assert llm.sent == []


async def test_a_spent_budget_answers_without_calling_the_model(
    loaded: Engine, account: dict[str, Any]
) -> None:
    with loaded.begin() as connection:
        connection.execute(
            text("UPDATE installation_settings SET assistant_daily_budget_micro_usd = 0")
        )
    llm = ScriptedLLM()
    try:
        turn = await _ask(loaded, account, llm, "How is my portfolio?")
    finally:
        with loaded.begin() as connection:
            connection.execute(
                text("UPDATE installation_settings SET assistant_daily_budget_micro_usd = 500000")
            )

    assert turn.outcome == "budget_reached"
    assert turn.text == NO_REPLY_TEXT["budget_reached"]
    assert llm.sent == []


async def test_the_monthly_cap_is_an_outcome_of_its_own(
    loaded: Engine, account: dict[str, Any]
) -> None:
    refused = MonthlyCapReachedError(1, 1, 1, datetime(2026, 11, 1, tzinfo=UTC))
    turn = await _ask(loaded, account, ScriptedLLM(refused), "How is my portfolio?")

    assert turn.outcome == "cap_reached"
    assert turn.text == NO_REPLY_TEXT["cap_reached"]
    assert [m.outcome for m in _stored(loaded, turn.conversation_id)] == [None, "cap_reached"]


@pytest.mark.parametrize("refusal", ["own_key_required", "own_key_failed"])
async def test_no_working_key_of_ones_own_is_an_outcome_and_the_question_is_kept(
    loaded: Engine, account: dict[str, Any], refusal: str
) -> None:
    llm = ScriptedLLM(OwnKeyRequiredError(refusal))
    turn = await _ask(loaded, account, llm, "How is my portfolio?")

    # D245: said as an outcome, and not asked again on anyone's key.
    assert turn.outcome == refusal
    assert turn.text == NO_REPLY_TEXT[refusal]
    assert len(llm.sent) == 1
    assert [m.outcome for m in _stored(loaded, turn.conversation_id)] == [None, refusal]


async def test_a_credit_refusal_is_an_outcome_and_is_not_asked_again(
    loaded: Engine, account: dict[str, Any]
) -> None:
    refused = CreditRefusedError(
        "scripted", "HTTP 402", status_code=PAYMENT_REQUIRED, limit="account"
    )
    llm = ScriptedLLM(refused)
    turn = await _ask(loaded, account, llm, "How is my portfolio?")

    # D436: said as its own outcome, and a second call would be refused the same way.
    assert turn.outcome == "no_credit"
    assert turn.text == NO_REPLY_TEXT["no_credit"]
    assert len(llm.sent) == 1
    assert [m.outcome for m in _stored(loaded, turn.conversation_id)] == [None, "no_credit"]


async def test_a_refused_key_fails_the_turn_and_is_not_asked_again(
    loaded: Engine, account: dict[str, Any]
) -> None:
    refused = ProviderRefusedError(
        "scripted", status_message(UNAUTHORIZED), status_code=UNAUTHORIZED
    )
    llm = ScriptedLLM(refused)
    turn = await _ask(loaded, account, llm, "How is my portfolio?")

    # D444: the provider answers a second call the same way.
    assert turn.outcome == "failed"
    assert len(llm.sent) == 1


async def test_no_model_is_an_outcome_and_the_question_is_kept(
    loaded: Engine, account: dict[str, Any]
) -> None:
    configured_but_absent = await _ask(
        loaded, account, ScriptedLLM(LLMUnavailableError("none")), "Hello?"
    )
    off = await _ask(loaded, account, None, "Hello again?")

    assert configured_but_absent.outcome == "no_model"
    assert off.outcome == "no_model"
    assert [m.role for m in _stored(loaded, off.conversation_id)] == ["user", "assistant"]


async def test_a_blank_question_asks_what_is_wanted_and_stores_nothing(
    loaded: Engine, account: dict[str, Any]
) -> None:
    llm = ScriptedLLM()

    turn = await _ask(loaded, account, llm, "   ")

    assert turn.outcome == "clarify" and turn.conversation_id is None
    assert llm.sent == []


async def test_the_step_limit_leaves_the_model_to_answer_with_what_it_has(
    loaded: Engine, account: dict[str, Any]
) -> None:
    llm = ScriptedLLM(
        *[_call("get_product_guide") for _ in range(STEP_LIMIT)],
        _reply(outcome="answer", text="Traders watches a portfolio."),
    )

    turn = await _ask(loaded, account, llm, "What is this app?")

    assert turn.outcome == "answer"
    assert llm.offered[-1] == 0
    assert turn.steps == STEP_LIMIT


def _spend(engine: Engine, user: str, purpose: str, cost: int, at: datetime) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO llm_calls (user_id, provider, outcome, latency_ms, cost_micro_usd, "
                "prompt, started_at, purpose) VALUES (CAST(:u AS uuid), 'scripted', 'ok', 1, "
                ":cost, 'p', :at, :purpose)"
            ),
            {"u": user, "cost": cost, "at": at, "purpose": purpose},
        )


def test_only_the_users_assistant_calls_since_local_midnight_count(
    loaded: Engine, account: dict[str, Any]
) -> None:
    user = account["user"]
    midnight = start_of_local_day(NOW, TZ)
    allowance = assistant_budget(loaded, user, NOW, TZ).allowance_micro_usd
    _spend(loaded, user, "narration", allowance, NOW)
    _spend(loaded, user, "assistant", allowance, midnight - timedelta(minutes=1))
    _spend(loaded, user, "assistant", 1, midnight)

    budget = assistant_budget(loaded, user, NOW, TZ)

    assert budget.spent_micro_usd == 1
    assert not budget.exhausted
    _spend(loaded, user, "assistant", allowance, NOW)
    assert assistant_budget(loaded, user, NOW, TZ).exhausted


async def test_part_of_a_name_finds_one_agent_and_never_guesses_between_two(
    loaded: Engine, account: dict[str, Any]
) -> None:
    context = _context(loaded, account)
    with loaded.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO agents (user_id, slug, name, budget_minor) "
                "VALUES (CAST(:u AS uuid), 'momentum-2', 'Momentum Two', 100000)"
            ),
            {"u": account["user"]},
        )

    exact = await get_portfolio(context, {"agent": "MOMENTUM"})
    partial = await get_portfolio(context, {"agent": "two"})
    ambiguous = await get_portfolio(context, {"agent": "mom"})

    assert exact["portfolio"] == "Momentum"
    assert partial["portfolio"] == "Momentum Two"
    assert "Momentum Two" in ambiguous["error"]
    assert "error" in await get_proposals(context, {"agent": "mom"})


async def test_a_failed_model_call_is_made_once_more(
    loaded: Engine, account: dict[str, Any]
) -> None:
    llm = ScriptedLLM(
        _call("get_portfolio"),
        LLMRequestError("openrouter", "response carried no completion text"),
        _reply(outcome="answer", text="Up 5.00% over 7 days."),
    )

    turn = await _ask(loaded, account, llm, "How did I do this week?")

    assert turn.outcome == "answer", turn.problems
    assert turn.steps == 1


async def test_a_model_call_that_fails_twice_ends_the_question(
    loaded: Engine, account: dict[str, Any]
) -> None:
    error = LLMRequestError("openrouter", "response carried no completion text")
    llm = ScriptedLLM(error, error)

    turn = await _ask(loaded, account, llm, "Hello")

    assert turn.outcome == "failed" and turn.text == NO_REPLY_TEXT["failed"]
    assert len(llm.sent) == 2


async def test_starting_a_conversation_deletes_the_users_old_ones_and_nobody_elses(
    loaded: Engine, account: dict[str, Any]
) -> None:
    from app.assistant.conversations import RETENTION_DAYS

    old = await _ask(loaded, account, ScriptedLLM(_reply(outcome="clarify", text="Which?")), "Hm")
    recent = await _ask(
        loaded, account, ScriptedLLM(_reply(outcome="clarify", text="Which?")), "Ho"
    )
    with loaded.begin() as connection:
        connection.execute(
            text(
                "UPDATE assistant_conversations SET updated_at = now() - make_interval(days => :d) "
                "WHERE id = CAST(:id AS uuid)"
            ),
            {"d": RETENTION_DAYS + 1, "id": old.conversation_id},
        )
        stranger = connection.execute(
            text(
                "INSERT INTO users (role, status, llm_cap_micro_usd) "
                "VALUES ('user', 'active', 10000000) RETURNING id::text"
            )
        ).scalar_one()
        stranger_primary = primary_agent_id(connection, stranger)
    theirs = await _ask(
        loaded,
        {**account, "user": stranger, "primary": stranger_primary},
        ScriptedLLM(_reply(outcome="clarify", text="Which?")),
        "Hi",
    )
    with loaded.begin() as connection:
        connection.execute(
            text(
                "UPDATE assistant_conversations SET updated_at = now() - make_interval(days => :d) "
                "WHERE id = CAST(:id AS uuid)"
            ),
            {"d": RETENTION_DAYS + 1, "id": theirs.conversation_id},
        )

    await _ask(loaded, account, ScriptedLLM(_reply(outcome="clarify", text="Which?")), "New")

    with loaded.connect() as connection:
        kept = set(
            connection.execute(text("SELECT id::text FROM assistant_conversations")).scalars()
        )
    assert old.conversation_id not in kept
    assert recent.conversation_id in kept
    assert theirs.conversation_id in kept
    assert _stored(loaded, old.conversation_id) == []
