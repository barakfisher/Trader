"""Typed configuration for the AI service.

Every setting is read from the environment exactly once, at import time, and
validated here. A missing or malformed required value raises at boot rather than
surfacing as a confusing runtime error later.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.corpus.relevance import CONFIDENT_ABOVE, REFUSE_BELOW, RelevanceBands
from app.llm.key_vault import build_vault
from app.llm.monthly_cap import MIN_RETENTION_DAYS
from app.llm.pricing import ModelPrice, parse_model_prices

#: Where the container copies the fixtures to (see infra/docker/Dockerfile.ai).
_CONTAINER_FIXTURES_DIR = "/app/data/fixtures"

#: Where the container copies the concept corpus to (same Dockerfile).
_CONTAINER_CORPUS_DIR = "/app/data/corpus"
_CONTAINER_CALENDAR_DIR = "/app/data/calendar"


def _default_fixtures_dir() -> str:
    """Locate `data/fixtures` in both places this service runs.

    In a container the code lives at /app and the fixtures are copied to
    /app/data/fixtures. Run natively from a checkout, this file is at
    <repo>/services/ai/app/config.py and the fixtures are at <repo>/data/fixtures.
    Guessing wrong is quiet and nasty: the provider loads nothing, every symbol
    falls through to the live provider, and the "works offline" promise breaks.
    """
    try:
        checkout = Path(__file__).resolve().parents[3] / "data" / "fixtures"
    except IndexError:  # pragma: no cover - only when the path is unusually short
        return _CONTAINER_FIXTURES_DIR
    return str(checkout) if checkout.is_dir() else _CONTAINER_FIXTURES_DIR


def _default_corpus_dir() -> str:
    """Locate `data/corpus`, in both places this service runs.

    Same problem and same answer as the fixtures above. Guessing wrong here is
    quieter still: the ingester reports "no documents found" and exits, and the
    concept chips then point at an empty corpus - which looks exactly like the
    dead labels M3 exists to remove.
    """
    try:
        checkout = Path(__file__).resolve().parents[3] / "data" / "corpus"
    except IndexError:  # pragma: no cover - only when the path is unusually short
        return _CONTAINER_CORPUS_DIR
    return str(checkout) if checkout.is_dir() else _CONTAINER_CORPUS_DIR


def _default_calendar_dir() -> str:
    """Locate `data/calendar`, in both places this service runs, as the corpus is.

    Guessing wrong is loud: the calendar endpoint answers 503 rather than
    calling every weekday a trading day.
    """
    try:
        checkout = Path(__file__).resolve().parents[3] / "data" / "calendar"
    except IndexError:  # pragma: no cover - only when the path is unusually short
        return _CONTAINER_CALENDAR_DIR
    return str(checkout) if checkout.is_dir() else _CONTAINER_CALENDAR_DIR


#: Placeholder shipped in .env.example. Usable in development because both
#: services read the same file; rejected outright in production.
DEFAULT_INTERNAL_API_KEY = "change-me-internal"


#: Sent to SEC by default (D404): a tool's name, never a person's name or address.
DEFAULT_EDGAR_USER_AGENT = "TradersResearch/0.1 research-tool"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Core
    app_env: Literal["development", "production", "test"] = "development"
    log_level: Literal["debug", "info", "warn", "error"] = "info"
    base_currency: str = "USD"
    app_timezone: str = "Asia/Jerusalem"
    ai_service_port: int = 8000
    # D71: whether this installation runs agents' scheduled scans. The
    # orchestrator runs them; this service reads the same variable from the same
    # environment only to tell the assistant whether a next scan exists.
    enable_scheduled_scans: bool = False

    # Datastores
    database_url: str = "postgresql://traders:traders@localhost:5432/traders"
    redis_url: str = "redis://localhost:6379/0"

    # Service-to-service auth for the market routes. There is no development
    # bypass (see app/deps.py); the default value below only works because both
    # services read it from the same .env and therefore agree on it.
    internal_api_key: str = DEFAULT_INTERNAL_API_KEY

    # Market data: ordered fallback chain, first provider that answers wins.
    # Kept as a raw comma-separated string because pydantic-settings decodes
    # list-typed fields as JSON when they come from a .env file; `market_data_chain`
    # is the parsed accessor every caller should use.
    market_data_providers: str = "fixture,yfinance"
    polygon_api_key: str | None = None
    alphavantage_api_key: str | None = None
    finnhub_api_key: str | None = None
    coingecko_api_key: str | None = None

    # Cache TTLs (seconds).
    # CACHE_TTL_QUOTE is the MINIMUM quote TTL, not the TTL. The effective value
    # per quote comes from app/core/cache_policy.py, which stretches it to the
    # serving provider's delay during market hours and to an hour when the market
    # is closed. This floor only matters for providers that declare no delay.
    cache_ttl_quote: int = 60
    cache_ttl_history: int = 43_200
    cache_ttl_news: int = 900

    # Per-provider outbound request budget, requests per minute.
    provider_rate_limit_per_minute: int = 60

    # Per-provider daily caps, "alphavantage=25,finnhub=60". Free tiers are
    # capped per day as well as per minute, and a per-minute limiter cannot
    # protect a daily cap. Raw string for the same reason as
    # market_data_providers (pydantic-settings decodes dict-typed fields from a
    # .env file as JSON); `provider_daily_limit_map` is the parsed accessor.
    # Empty means no daily cap for any provider.
    provider_daily_limits: str = ""

    # Analysis rule layer (app/analysis). Fractions, never percentages: 0.03 is
    # 3%. Each rule has three ascending bands - the emit floor, then notable,
    # then high - and a finding's severity is whichever band its statistic
    # clears; see app/analysis/findings.py. The defaults live in
    # AnalysisThresholds and are mirrored here so an operator can retune without
    # touching code.
    analysis_price_move_pct: float = 0.03
    analysis_price_move_notable_pct: float = 0.05
    analysis_price_move_high_pct: float = 0.08

    # Sigma move: today's return over the trailing standard deviation of returns.
    # ANALYSIS_SIGMA_MIN_MOVE_PCT keeps a quiet instrument's 0.3% wiggle from
    # reading as a 4-sigma event, and ANALYSIS_SIGMA_STDEV_FLOOR keeps a
    # near-flat series from becoming a small denominator.
    analysis_sigma_z: float = 2.0
    analysis_sigma_notable_z: float = 3.0
    analysis_sigma_high_z: float = 4.0
    analysis_sigma_window_days: int = 30
    analysis_sigma_min_observations: int = 10
    analysis_sigma_min_move_pct: float = 0.01
    analysis_sigma_stdev_floor: float = 0.0025

    # Drawdown from the trailing high inside a window ("local high", FR-6).
    analysis_drawdown_pct: float = 0.10
    analysis_drawdown_notable_pct: float = 0.15
    analysis_drawdown_high_pct: float = 0.25
    analysis_drawdown_window_days: int = 30
    analysis_drawdown_min_observations: int = 5

    # Allocation drift, in weight difference: 0.05 is five percentage points of
    # portfolio weight away from the target, not 5% of the target.
    analysis_drift_pct: float = 0.05
    analysis_drift_notable_pct: float = 0.10
    analysis_drift_high_pct: float = 0.15

    # Widest calendar gap, in days, that two consecutive observations may span and
    # still be described as a one-day move. Four covers a Friday-to-Tuesday
    # holiday weekend; five covers the awkward ones.
    analysis_max_gap_days: float = 5.0

    # The market line on a move finding (decision 149): said when the holding's
    # best-fitting benchmark moved this much the same way, fitted over this window.
    analysis_market_frame_min_move_pct: float = 0.01
    analysis_market_fit_window_days: int = 90
    analysis_market_fit_min_observations: int = 20

    # Absolute path to the fixture data directory. Resolved for the current
    # runtime; FIXTURES_DIR in the environment always wins.
    fixtures_dir: str = Field(default_factory=_default_fixtures_dir)

    # Absolute path to the concept corpus. Resolved for the current runtime;
    # CORPUS_DIR in the environment always wins.
    corpus_dir: str = Field(default_factory=_default_corpus_dir)

    # A writable directory that outlives the process: a compose volume, a
    # Kubernetes PersistentVolumeClaim. The rescreen (M8) writes each new
    # universe snapshot under `snapshots/` here, with its fetch caches under
    # `cache/`, and the universe loader reads the newest snapshot found here or
    # in the image. Unset, the installation cannot rescreen - a configuration,
    # answered as such - and the loader reads the image's snapshot alone.
    universe_snapshot_dir: str | None = None

    calendar_dir: str = Field(default_factory=_default_calendar_dir)

    # Which embedder turns corpus text into vectors. One gateway module
    # (app/corpus/embedder_factory.py) reads this; no call site names a
    # provider. `fixture` is deterministic, keyless and offline, which is what
    # CI and a fresh clone need - and unlike the LLM chain, an unusable value
    # here raises rather than degrading, because retrieval that silently ranks
    # by nothing is indistinguishable from retrieval that works.
    embeddings_provider: str = "fixture"

    # Which model the paid embedder asks for. Only consulted when
    # EMBEDDINGS_PROVIDER names a real provider; the fixture has no model to
    # choose. The default is the model `kb_chunks.embedding` was sized for -
    # see migration 0013, which records why 1536 and not another width.
    #
    # Switching this to `openai/text-embedding-3-large` needs one more line in
    # app/corpus/openrouter_embedder.py (`"dimensions": 1536`), because it is
    # natively 3072 wide. Without that line it fails on its first call with both
    # numbers named rather than storing anything, which is the safe direction.
    embeddings_model: str = "openai/text-embedding-3-small"

    # Embedding a batch of 64 chunks is one request and is not on a user's
    # critical path during ingestion; a query embedding is, but it is ten tokens
    # and returns in well under a second. Thirty seconds is the same ceiling the
    # LLM adapter uses and exists to stop a wedged request holding a run open.
    embeddings_timeout_seconds: float = 30.0

    # The relevance bands `explain_concept` judges a glossary match by (D455):
    # below CONCEPT_REFUSE_BELOW's best cosine the glossary is judged not to
    # cover the question and no excerpt is returned, so Ask says it has no
    # information on it. The defaults are the measured constants in
    # app/corpus/relevance.py, mirrored here so an operator can retune without
    # touching code. The fixture embedder's scores are not cosines of meaning,
    # so on it the floor abstains and nothing is refused.
    concept_refuse_below: float = REFUSE_BELOW
    concept_confident_above: float = CONFIDENT_ABOVE

    # News providers: ordered chain, same comma-separated convention as
    # market_data_providers and for the same pydantic-settings reason. Unlike the
    # quote chain this one is not a fallback - `app/news/ingestion.py` queries
    # every provider in it, because two news sources carry different outlets
    # while two quote sources carry the same price. `news_chain` is the parsed
    # accessor every caller should use.
    news_providers: str = "fixture"
    newsapi_key: str | None = None
    #: Where an agent's `get_news` fetches a symbol's headlines on demand (D57):
    #: `yahoo` (keyless), `fixture`, or `off` to read only what collection stored.
    agent_news_provider: Literal["yahoo", "fixture", "off"] = "yahoo"

    # Filings (D404): where the daily `upcoming_ipos` run reads companies on
    # their way to an IPO. `edgar` is SEC EDGAR, keyless; `fixture` reads
    # data/fixtures/filings.json; `off` skips the run and says why.
    filings_provider: Literal["edgar", "fixture", "off"] = "edgar"
    #: Sent to SEC with every request; SEC asks automated clients to name
    #: themselves. A generic name by default - never a person's name or address.
    edgar_user_agent: str = DEFAULT_EDGAR_USER_AGENT
    #: Where `get_fundamentals` reads a company's statements: `edgar` (SEC
    #: companyfacts, keyless, the same User-Agent), `fixture` reads
    #: data/fixtures/fundamentals.json, `off` answers from what is stored.
    fundamentals_provider: Literal["edgar", "fixture", "off"] = "edgar"

    # LLM access. One gateway module (app/llm) reads all of this; no call site
    # names a provider. An unusable value here degrades to no narration rather
    # than failing at boot - see app/llm/factory.py for why this differs from
    # the internal-key check below.
    llm_provider: str = "openrouter"
    # A `:free` OpenRouter route by default, so a fresh clone with a key can
    # narrate without a spending decision. Free routes are a shared pool and
    # answer 429 under load; the adapter retries once and the pipeline falls
    # back to a template, which is the same degradation as any other provider
    # failure. Point this at a paid model when narration quality matters more
    # than it costs.
    llm_model: str = "nvidia/nemotron-3-super-120b-a12b:free"
    llm_temperature: float = 0.1

    # How much thinking a reasoning model may do before it answers. Empty means
    # "send nothing and let the model decide", which is right for a model that
    # does not reason. It matters because reasoning is billed out of
    # llm_max_output_tokens - see app/llm/openai_compatible.py.
    llm_reasoning_effort: str = "low"

    # Hard ceiling on estimated LLM spend per UTC day, enforced in
    # app/llm/budget.py. Decimal, never float, per guideline 3. Zero means no
    # paid calls at all: unlike the per-provider request limits above, 0 does
    # NOT mean unlimited here, because an unset spend ceiling reading as
    # "unlimited" is the worst way for this setting to fail.
    llm_daily_budget_usd: Decimal = Decimal("5")

    # How long a recorded model call (prompt and completion included, which
    # hold portfolio data) is kept in `llm_calls` before the next insert
    # deletes it (decision 87). Never less than a month: the monthly cap sums
    # this log since the user's month began (D204).
    llm_call_retention_days: int = Field(default=MIN_RETENTION_DAYS, ge=MIN_RETENTION_DAYS)

    # Langfuse, where every model call is also sent as a trace (`app/llm/tracing.py`,
    # D375). Off unless both keys are set, so tests, CI and a stack without an
    # account send nothing. The base URL is the EU cloud by default.
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_base_url: str = "https://cloud.langfuse.com"
    # Whether prompts, replies and tool results go too, or only names, models,
    # tokens, cost and timing. On while the installation is its owner's alone;
    # it must be off (or Langfuse self-hosted) before anyone else's portfolio
    # would reach it (D375).
    langfuse_capture_text: bool = True

    @field_validator("langfuse_capture_text", mode="before")
    @classmethod
    def _capture_text_default_when_empty(cls, value: object) -> object:
        # `LANGFUSE_CAPTURE_TEXT=` - a line copied and left blank - means the
        # default, not a boot failure: tracing never stops the service (D375).
        if isinstance(value, str) and not value.strip():
            return cls.model_fields["langfuse_capture_text"].default
        return value

    # Per-call limits. A narration is a headline plus a short explanation, so the
    # output cap is small on purpose: it bounds both the latency of a scheduled
    # run and the cost of a model that decides to be expansive.
    llm_max_output_tokens: int = 700
    llm_timeout_seconds: float = 30.0

    # Token prices, "model=input_per_mtok/output_per_mtok" in USD per million
    # tokens, layered over the documented defaults in app/llm/pricing.py. Raw
    # string for the same reason as provider_daily_limits (pydantic-settings
    # decodes dict-typed fields from a .env file as JSON); the parsed accessor is
    # `llm_model_price_map`. Prices drift, so this is configuration rather than a
    # constant: repricing a model must not need a release.
    llm_model_prices: str = ""

    # Charged for a model with no configured price. Not zero: an unpriced model
    # treated as free would run all day against a budget that never moves. See
    # app/llm/pricing.py for the full reasoning.
    llm_unknown_model_price_usd_per_mtok: Decimal = Decimal("20")

    openrouter_api_key: str | None = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    # Fernet keys that encrypt the OpenRouter keys users save (`app/llm/key_vault.py`,
    # D208): comma-separated, the first encrypts and every one decrypts. Empty
    # turns users' own keys off. Generate one with
    # `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
    llm_key_encryption_keys: str = ""
    anthropic_api_key: str | None = None
    openai_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    # Ollama's root URL; the adapter appends the /v1 compatibility prefix.
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2"

    @model_validator(mode="after")
    def _reject_default_secrets_in_production(self) -> Settings:
        """Refuse to start a production deployment with the shipped default key.

        Failing at boot is loud and costs one restart. Failing at request time,
        or not failing at all, means shipping an unprotected internal API.
        """
        if self.app_env == "production" and self.internal_api_key == DEFAULT_INTERNAL_API_KEY:
            raise ValueError(
                "INTERNAL_API_KEY is still the default value; set a real one before "
                "running with APP_ENV=production"
            )
        return self

    @model_validator(mode="after")
    def _validate_concept_bands(self) -> Settings:
        """Surface an inverted or out-of-range pair of concept bands at boot."""
        _ = RelevanceBands.from_settings(self)
        return self

    @model_validator(mode="after")
    def _validate_daily_limits(self) -> Settings:
        """Surface a malformed PROVIDER_DAILY_LIMITS at boot, not mid-request."""
        _ = self.provider_daily_limit_map
        return self

    @model_validator(mode="after")
    def _validate_llm_prices(self) -> Settings:
        """Surface a malformed LLM_MODEL_PRICES at boot, not on the first call."""
        _ = self.llm_model_price_map
        return self

    @model_validator(mode="after")
    def _validate_key_encryption_keys(self) -> Settings:
        """A malformed LLM_KEY_ENCRYPTION_KEYS refuses to start, rather than reading
        as "own keys off" and quietly moving every own-key user onto the cap."""
        try:
            build_vault(self.llm_key_encryption_keys)
        except ValueError as error:
            raise ValueError(
                "LLM_KEY_ENCRYPTION_KEYS holds a value that is not a Fernet key"
            ) from error
        return self

    @property
    def llm_model_price_map(self) -> dict[str, ModelPrice]:
        """Parse LLM_MODEL_PRICES over app/llm/pricing.py's documented defaults."""
        return parse_model_prices(self.llm_model_prices)

    @property
    def market_data_chain(self) -> list[str]:
        return [
            item.strip().lower() for item in self.market_data_providers.split(",") if item.strip()
        ]

    @property
    def news_chain(self) -> list[str]:
        return [item.strip().lower() for item in self.news_providers.split(",") if item.strip()]

    @property
    def provider_daily_limit_map(self) -> dict[str, int]:
        """Parse PROVIDER_DAILY_LIMITS into {provider: requests_per_day}.

        A malformed entry raises, and `_validate_daily_limits` calls this at boot
        so it raises there rather than on the first quote request. A typo in a
        budget would otherwise read as "no cap on that provider", which is
        exactly the failure this setting exists to prevent.
        """
        limits: dict[str, int] = {}
        for item in self.provider_daily_limits.split(","):
            entry = item.strip()
            if not entry:
                continue
            name, separator, raw_limit = entry.partition("=")
            if not separator or not name.strip():
                raise ValueError(
                    f"PROVIDER_DAILY_LIMITS entry {entry!r} is not in the form provider=limit"
                )
            try:
                limits[name.strip().lower()] = int(raw_limit.strip())
            except ValueError as exc:
                raise ValueError(
                    f"PROVIDER_DAILY_LIMITS entry {entry!r} has a non-integer limit"
                ) from exc
        return limits

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
