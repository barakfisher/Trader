"""The installation's balance, and the models a user may choose with what each user
chose (D244, D283, D360).

Read-only: the orchestrator writes a user's choice (`user_settings`, `agents`)
after checking it against this list; this service owns the list, the prices and
the estimate, and reads the choice on every call (`app/llm/model_choice.py`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.engine import Engine

from app.config import get_settings
from app.db import get_engine
from app.deps import require_internal_key
from app.llm.catalogue import DEFAULT_MODELS, TESTED_MODELS, Scope
from app.llm.credit_watch import (
    CreditReader,
    CreditWatchStore,
    LatestReading,
    OpenRouterCreditReader,
    WatchedKey,
    watch_credit,
)
from app.llm.credits import build_credit_source
from app.llm.factory import configured_model, models_are_choosable
from app.llm.openrouter_models import ModelList, OpenRouterModels, stand_in
from app.llm.own_key import DatabaseOwnKeyStore
from app.llm.spend_estimate import agent_basis, scan_estimate_micro_usd
from app.llm.user_models import DatabaseUserModels, ModelResolution, resolve
from app.models import (
    AgentLlmModel,
    CreditWatchResponse,
    LlmCredits,
    LlmCreditsResponse,
    LlmCreditWatch,
    LlmDefaultModels,
    LlmListedModel,
    LlmListedModelsResponse,
    LlmModelResolution,
    UserLlmModelsResponse,
    UserLlmScopeModel,
)

router = APIRouter(prefix="/llm", tags=["llm"], dependencies=[Depends(require_internal_key)])


def get_credit_reader() -> CreditReader:
    return OpenRouterCreditReader(get_settings().openrouter_base_url)


def _watch(reading: LatestReading | None) -> LlmCreditWatch | None:
    if reading is None:
        return None
    return LlmCreditWatch(
        read_at=reading.read_at,
        outcome=reading.outcome,
        key_limit_micro_usd=reading.key_limit_micro_usd,
        key_remaining_micro_usd=reading.key_remaining_micro_usd,
        account_remaining_micro_usd=reading.account_remaining_micro_usd,
        remaining_micro_usd=reading.remaining_micro_usd,
        binding=reading.binding,
        pace_micro_usd_per_day=reading.pace_micro_usd_per_day,
        pace_basis=reading.pace_basis,
        days_left=None if reading.days_left is None else format(reading.days_left, "f"),
    )


@router.post("/credit-watch", response_model=CreditWatchResponse)
async def credit_watch(
    request: Request,
    engine: Engine = Depends(get_engine),
    reader: CreditReader = Depends(get_credit_reader),
) -> CreditWatchResponse:
    """The hourly read of every key's credit (D439-D441), answered when done.

    The installation's key when the provider is OpenRouter, and every valid
    saved personal key (those are OpenRouter's by construction, D206). A key
    whose read failed is counted in `unreadable` and concludes nothing.
    """
    settings = get_settings()
    keys: list[WatchedKey] = []
    if settings.llm_provider.strip().lower() == "openrouter" and settings.openrouter_api_key:
        keys.append(WatchedKey(user_id=None, api_key=settings.openrouter_api_key))
    store: DatabaseOwnKeyStore | None = getattr(request.app.state, "own_keys", None)
    # Without a vault no saved key can be listed, so none is known to be gone.
    users_listed = store is not None and store.can_save
    if store is not None:
        keys.extend(
            WatchedKey(user_id=user, api_key=key, saved_at=saved)
            for user, key, saved in store.valid_keys()
        )
    watch_store = CreditWatchStore(engine)
    if not keys:
        # Nothing to read is not a reading; warnings of keys gone are still closed.
        closed = watch_store.close_absent([], datetime.now(UTC), users_listed=users_listed)
        return CreditWatchResponse(
            status="unavailable",
            reason="no OpenRouter key to read",
            keys=0,
            read=0,
            unreadable=0,
            opened=0,
            closed=closed,
            deleted=0,
        )
    report = await watch_credit(keys, reader, watch_store, users_listed=users_listed)
    return CreditWatchResponse(status="done", **vars(report))


@router.get("/credits", response_model=LlmCreditsResponse)
async def llm_credits(engine: Engine = Depends(get_engine)) -> LlmCreditsResponse:
    settings = get_settings()
    source = build_credit_source(settings)
    credits = await source.credits() if source is not None else None
    return LlmCreditsResponse(
        watch=_watch(CreditWatchStore(engine).latest(None)),
        provider=settings.llm_provider.strip().lower(),
        credits=(
            LlmCredits(
                purchased_usd=str(credits.purchased_usd),
                used_usd=str(credits.used_usd),
                remaining_usd=str(credits.remaining_usd),
            )
            if credits is not None
            else None
        ),
    )


def decimal_text(value: Decimal) -> str:
    """A price as a plain decimal string, never in exponent form: OpenRouter's
    per-token "0.00001" times a million is Decimal("10.00000"), which
    `normalize()` alone prints as "1E+1" - and no client parses that as money."""
    return format(value.normalize(), "f")


async def _listed(request: Request) -> ModelList:
    """OpenRouter's list as the provider chain sees it; the stand-in without one."""
    listed: OpenRouterModels | None = getattr(request.app.state, "listed_models", None)
    if listed is None:
        return stand_in(get_settings().llm_model_price_map)
    return await listed.current()


@router.get("/listed", response_model=LlmListedModelsResponse)
async def llm_listed(
    request: Request, engine: Engine = Depends(get_engine)
) -> LlmListedModelsResponse:
    listed = await _listed(request)
    agents = agent_basis(engine)
    return LlmListedModelsResponse(
        choosable=models_are_choosable(get_settings()),
        live=listed.live,
        default_models=LlmDefaultModels(**DEFAULT_MODELS),
        models=[
            LlmListedModel(
                id=model.id,
                name=model.name,
                prompt_usd_per_mtok=decimal_text(model.price.prompt_usd_per_mtok),
                completion_usd_per_mtok=decimal_text(model.price.completion_usd_per_mtok),
                tested_for=[scope for scope, ids in TESTED_MODELS.items() if model.id in ids],
                scan_estimate_micro_usd=scan_estimate_micro_usd(agents, model.price),
            )
            for model in listed.models
        ],
    )


@router.get("/users/{user_id}/models", response_model=UserLlmModelsResponse)
async def user_llm_models(
    user_id: UUID, request: Request, engine: Engine = Depends(get_engine)
) -> UserLlmModelsResponse:
    settings = get_settings()
    saved = DatabaseUserModels(engine).all_for(str(user_id))
    if saved is None:
        raise HTTPException(status_code=404, detail="no such user")
    choosable = models_are_choosable(settings)
    listed = await _listed(request)
    book: OpenRouterModels | None = getattr(request.app.state, "listed_models", None)
    prices = book.prices if book is not None else settings.llm_model_price_map

    def resolved(model: str | None, scope: Scope) -> LlmModelResolution:
        if not choosable:
            # Nothing can be chosen here: every call runs on the configured model.
            return LlmModelResolution(
                saved=model, effective=configured_model(settings), fallback=False
            )
        resolution: ModelResolution = resolve(model, listed, prices, scope=scope)
        return LlmModelResolution(**vars(resolution))

    return UserLlmModelsResponse(
        choosable=choosable,
        live=listed.live,
        choices=[
            UserLlmScopeModel(scope="explain", **resolved(saved.explain, "explain").model_dump()),
            UserLlmScopeModel(
                scope="assistant", **resolved(saved.assistant, "assistant").model_dump()
            ),
        ],
        agents=[
            AgentLlmModel(
                agent_id=UUID(agent.agent_id),
                name=agent.name,
                **resolved(agent.saved, "agent").model_dump(),
            )
            for agent in saved.agents
        ],
    )
