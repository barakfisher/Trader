"""AI & analytics microservice entrypoint.

Milestone 1 surface: market data (quotes, instrument resolution, FX) behind the
provider chain. The analysis pipeline (M2) and RAG engine (M3) mount onto this
same app as additional routers.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from app.config import get_settings
from app.core.cache import Cache
from app.core.logging import configure_logging, get_logger, request_id_var
from app.core.ratelimit import RateLimiter
from app.corpus.embedder_factory import build_embedder
from app.corpus.vector_store import PgVectorStore
from app.db import get_engine
from app.llm import tracing
from app.llm.call_log import DatabaseCallLog
from app.llm.credit_outage import DatabaseCreditOutageLedger
from app.llm.factory import build_llm, models_are_choosable
from app.llm.key_vault import build_vault
from app.llm.monthly_cap import DatabaseSafetyLimitLedger
from app.llm.openrouter_models import OpenRouterModels
from app.llm.own_key import DatabaseOwnKeyStore
from app.llm.payer import PayerGate
from app.llm.pricing import PriceBook
from app.llm.user_models import DatabaseUserModels
from app.providers.registry import MarketDataService, build_providers
from app.routers import (
    agents,
    analysis,
    assistant,
    concepts,
    filings,
    health,
    installation_keys,
    llm,
    market,
    narration,
    news,
    own_keys,
    research,
    universe,
)
from app.universe.profile_source import build_profile_source

settings = get_settings()
configure_logging(settings.log_level, json_output=settings.is_production)
log = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    log.info("startup", env=settings.app_env, providers=settings.market_data_chain)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    app.state.redis = redis
    cache = Cache(redis)
    limiter = RateLimiter(redis)
    app.state.market_data = MarketDataService(build_providers(settings), cache, limiter, settings)
    # Built once, with the spend guard wired to the same Redis. A misconfigured
    # provider raises here in production and degrades to null elsewhere, so the
    # quotes API is never taken down by a narration setting.
    # Every call through it is recorded in `llm_calls` for the admin page.
    # Users' own OpenRouter keys (D206), encrypted with LLM_KEY_ENCRYPTION_KEYS;
    # without it saved keys can be read about and removed, never used - and then
    # nobody but the admin can make a metered call (D245).
    key_store = DatabaseOwnKeyStore(get_engine(), build_vault(settings.llm_key_encryption_keys))
    app.state.own_keys = key_store
    payer = PayerGate(
        key_store,
        DatabaseSafetyLimitLedger(get_engine()),
        own_keys_usable=key_store.can_save and models_are_choosable(settings),
    )
    app.state.payer = payer
    # OpenRouter's model list, for a user's own choice (D244, D283); its prices
    # are written into the one price book every adapter charges from.
    prices = PriceBook(settings.llm_model_prices)
    app.state.listed_models = OpenRouterModels(settings.openrouter_base_url, prices)
    app.state.user_models = DatabaseUserModels(get_engine())
    # Every model call is also a Langfuse trace when both keys are set (D375).
    tracing.install(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key,
        base_url=settings.langfuse_base_url,
        environment=settings.app_env,
        capture_text=settings.langfuse_capture_text,
    )
    app.state.llm = build_llm(
        settings,
        redis,
        call_log=DatabaseCallLog(get_engine(), settings.llm_call_retention_days),
        payer=payer,
        prices=prices,
        users=app.state.user_models,
        listed=app.state.listed_models,
        credit_outages=DatabaseCreditOutageLedger(get_engine()),
    )
    # Unlike the LLM above, a misconfigured embedder raises here in every
    # environment and stops the service starting. There is no honest null
    # embedding - see app/corpus/embedder_factory.py - and the default
    # (`fixture`) needs no key and no network, so the only way to reach this
    # is to have typed a provider name that does not exist.
    app.state.embedder = build_embedder(settings)
    app.state.vector_store = PgVectorStore()
    # None on a fixture-only chain: on-demand profiles are then answered
    # `unavailable` rather than fetched from a source the installation avoids.
    app.state.profile_source = build_profile_source(settings)
    try:
        yield
    finally:
        await redis.aclose()
        # Sends what is still buffered: a deploy's restart would otherwise lose it.
        tracing.shutdown()
        log.info("shutdown")


app = FastAPI(
    title="Traders AI Service",
    version=health.VERSION,
    description="Market data, analysis pipeline and RAG engine for the portfolio copilot.",
    lifespan=lifespan,
)

# The AI service is not browser-facing; CORS exists only for local API exploration.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    """Adopt the orchestrator's request id so one user action has one id end to end."""
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    token = request_id_var.set(request_id)
    try:
        response = await call_next(request)
    finally:
        request_id_var.reset(token)
    response.headers["x-request-id"] = request_id
    return response


app.include_router(health.router)
app.include_router(market.router)
app.include_router(analysis.router)
app.include_router(narration.router)
app.include_router(concepts.router)
app.include_router(news.router)
app.include_router(universe.router)
app.include_router(filings.router)
app.include_router(llm.router)
app.include_router(own_keys.router)
app.include_router(installation_keys.router)
app.include_router(agents.router)
app.include_router(assistant.router)
app.include_router(research.router)
