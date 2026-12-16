"""`POST /assistant/messages`: one question to the assistant (`/ask` with tools).

Thin, like every router here: the tools' context is assembled and
`app/assistant/service.py` does the rest. The orchestrator owns the session and
calls this with the user it authenticated; listing, reading and deleting
conversations are its own SQL, as for every table the screens read.

**Every reply is a 200**, a decline and a failure included: the screen shows
each as what it is, and a 4xx would make a correct decline look like a broken
service. The one 404 is a conversation that is not this user's - the same answer
as one that does not exist.

**No model is an outcome, not a 503**: the question is kept, and the reply says
the assistant needs a model (decided 2026-10-07: no path without one).
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.engine import Engine

from app.agents.scan_schedule import Scheduling
from app.agents.tools import scan_context
from app.analysis.thresholds import AnalysisThresholds
from app.assistant.service import ask
from app.assistant.tools import primary_agent_id, user_timezone
from app.config import Settings
from app.core.exchange_calendar import load_calendar
from app.corpus.embeddings import BaseEmbedder
from app.corpus.relevance import RelevanceBands
from app.corpus.vector_store import VectorStore
from app.db import get_engine
from app.deps import (
    SettingsDep,
    get_embedder,
    get_market_data,
    get_vector_store,
    require_internal_key,
)
from app.fundamentals.registry import build_fundamentals_provider
from app.llm.factory import configured_model
from app.llm.user_models import fallback_from
from app.models import (
    AssistantMessageRequest,
    AssistantProposalDraft,
    AssistantReply,
    AssistantSource,
)
from app.news.on_demand import news_on_demand
from app.providers.price_provenance import excluded_price_sources
from app.providers.registry import MarketDataService

router = APIRouter(
    prefix="/assistant", tags=["assistant"], dependencies=[Depends(require_internal_key)]
)


def _scheduling(settings: Settings, timezone: str) -> Scheduling:
    """D71's switch and the calendar, the next scan told in the user's zone (D163);
    a calendar that cannot be read leaves the next scan unknown rather than
    failing the question."""
    try:
        calendar = load_calendar(settings.calendar_dir)
    except (OSError, ValueError):
        calendar = None
    return Scheduling(enabled=settings.enable_scheduled_scans, calendar=calendar, timezone=timezone)


@router.post("/messages", response_model=AssistantReply)
async def assistant_message(
    payload: AssistantMessageRequest,
    request: Request,
    settings: SettingsDep,
    engine: Engine = Depends(get_engine),
    market: MarketDataService = Depends(get_market_data),
    embedder: BaseEmbedder = Depends(get_embedder),
    store: VectorStore = Depends(get_vector_store),
) -> AssistantReply:
    user_id = str(payload.user_id)
    with engine.connect() as connection:
        primary = primary_agent_id(connection, user_id)
        # The user's day, not the installation's (D163): the allowance resets,
        # "today" and the next scan's time all follow it.
        timezone = user_timezone(connection, user_id) or settings.app_timezone
    if primary is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, {"code": "no_account", "message": "no such user"}
        )

    llm = getattr(request.app.state, "llm", None)
    context = scan_context(
        engine=engine,
        market=market,
        embedder=embedder,
        vector_store=store,
        thresholds=AnalysisThresholds.from_settings(settings),
        concept_bands=RelevanceBands.from_settings(settings),
        excluded_price_sources=excluded_price_sources(settings.market_data_chain),
        user_id=user_id,
        agent_id=primary,
        news=news_on_demand(settings, engine, getattr(request.app.state, "redis", None)),
        fundamentals=build_fundamentals_provider(settings),
        scheduling=_scheduling(settings, timezone),
    )
    turn = await ask(
        engine=engine,
        llm=llm if llm is not None and configured_model(settings) is not None else None,
        context=context,
        question=payload.message,
        conversation_id=str(payload.conversation_id) if payload.conversation_id else None,
        now=datetime.now(UTC),
        timezone=timezone,
    )
    if turn is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            {"code": "conversation_not_found", "message": "no such conversation"},
        )
    return AssistantReply(
        conversation_id=UUID(turn.conversation_id) if turn.conversation_id else None,
        message_id=UUID(turn.message_id) if turn.message_id else None,
        outcome=turn.outcome,
        reason=turn.reason,  # type: ignore[arg-type]
        text=turn.text,
        sources=[AssistantSource(**source) for source in turn.sources],
        suggestions=turn.suggestions,
        proposal_draft=(
            AssistantProposalDraft(
                action=turn.proposal_draft["action"],  # type: ignore[arg-type]
                symbol=turn.proposal_draft["symbol"],
                reason=turn.proposal_draft["reason"],
            )
            if turn.proposal_draft is not None
            else None
        ),
        model=turn.model,
        fallback_from=(
            await fallback_from(
                getattr(request.app.state, "user_models", None),
                getattr(request.app.state, "listed_models", None),
                user_id,
                "assistant",
            )
            if turn.model is not None
            else None
        ),
        cost_micro_usd=turn.cost_micro_usd,
        steps=turn.steps,
    )
