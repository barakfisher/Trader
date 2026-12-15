"""FastAPI dependencies: shared singletons and service-to-service auth."""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status

from app.config import Settings, get_settings
from app.corpus.embeddings import BaseEmbedder
from app.corpus.vector_store import VectorStore
from app.filings.base import FilingsProvider
from app.filings.registry import build_filings_provider
from app.fundamentals.base import FundamentalsProvider
from app.fundamentals.registry import build_fundamentals_provider
from app.llm.payer import PayerRefusal
from app.providers.registry import MarketDataService
from app.universe.membership import DatabaseMembership, UniverseMembership
from app.universe.profile_source import InstrumentProfileSource


def get_market_data(request: Request) -> MarketDataService:
    service = getattr(request.app.state, "market_data", None)
    if service is None:  # pragma: no cover - only reachable if startup failed
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "market data service not initialised"
        )
    return service


async def require_internal_key(
    x_internal_key: Annotated[str | None, Header(alias="x-internal-key")] = None,
    settings: Settings = Depends(get_settings),
) -> None:
    """The AI service is never exposed publicly; the orchestrator is its only client.

    This check has no development bypass. An earlier version skipped it when the
    key was still at its default value, which meant the protection silently did
    not run whenever APP_ENV was unset - a security control that is absent
    exactly when someone has forgotten to configure it. A fresh clone still
    works without ceremony, because both services read the same key from the
    same .env: whatever the value is, they agree on it.

    compare_digest keeps the comparison constant-time, so response timing cannot
    be used to recover the key one character at a time.
    """
    if x_internal_key is None or not secrets.compare_digest(
        x_internal_key, settings.internal_api_key
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid internal API key")


MarketDataDep = Annotated[MarketDataService, Depends(get_market_data)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_embedder(request: Request) -> BaseEmbedder:
    service = getattr(request.app.state, "embedder", None)
    if service is None:  # pragma: no cover - only reachable if startup failed
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "embedder not initialised")
    return service


def get_vector_store(request: Request) -> VectorStore:
    service = getattr(request.app.state, "vector_store", None)
    if service is None:  # pragma: no cover - only reachable if startup failed
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "vector store not initialised")
    return service


def get_universe_membership() -> UniverseMembership:
    """The database's answer; tests override it, so no suite needs Postgres."""
    return DatabaseMembership()


UniverseMembershipDep = Annotated[UniverseMembership, Depends(get_universe_membership)]


def get_profile_source(request: Request) -> InstrumentProfileSource | None:
    """None when the installation fetches no profiles; see `build_profile_source`."""
    return getattr(request.app.state, "profile_source", None)


def payer_refusal(request: Request, user_id: str) -> PayerRefusal | None:
    """Why this user's model work may not start (D245, D250), or None.

    Asked before a scan, a re-check or an instructions check, so the refusal is a
    reason the screen can say and a scheduled scan is skipped, not run and failed.
    The provider chain enforces the same rule on every call regardless.
    """
    gate = getattr(request.app.state, "payer", None)
    llm = getattr(request.app.state, "llm", None)
    if gate is None or llm is None:
        return None
    return gate.refusal(user_id, metered=llm.charges_per_token)


def get_filings_provider(settings: SettingsDep) -> FilingsProvider | None:
    """None when `filings_provider` is `off` (D404)."""
    return build_filings_provider(settings)


def get_fundamentals_provider(settings: SettingsDep) -> FundamentalsProvider | None:
    """None when `fundamentals_provider` is `off`: `get_fundamentals` answers from the store."""
    return build_fundamentals_provider(settings)
