"""The warning before credit runs out: every key's credit, read every hour (D439-D442).

PR 1 (D436-D438) said so once a call was refused. This reads ahead: the hourly
`credit_watch` run asks OpenRouter, for the installation's key and for every
valid saved personal key, two free questions -

- `GET /key`: the key's own credit limit, what is left of it, and its usage;
- `GET /credits`: what the key's account bought and used -

and keeps the answer as one `llm_credit_readings` row (migration 0093).

**What is left is the lower of the two**, and the row says which binds. On
2026-12-02 the key had $38.42 of its $50 left and the account $7.82: the key
was not what would stop the calls.

**The pace is what that limit's usage grew since the oldest reading of the
last week**, per day, once a day of readings exists. Usage totals only grow, so
a top-up between two readings does not read as negative spend, and other keys
on the same account are counted - this app's own `llm_calls` sees none of
theirs. Until a day of readings exists, the key's own `llm_calls` of the last
week over seven stand in.

**A warning is opened per key and level and closed only by a rise** (D440):
level 1 at under $5 or 5 days left, level 2 at under $1 or 1 day. A reading
that shows more left than when a warning opened, and is below its level, closes
it - that is a top-up or a raised limit. A change of pace alone never closes
one, so a quiet weekend cannot re-arm a Monday message.

**Unreadable is not "fine"** (the user's edge states): the row is
`unreadable`, nothing is opened or closed from it, and the run is `degraded`.

The orchestrator tells the people a warning concerns (`creditWarningNotices.ts`);
this module only keeps the rows true.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal, Protocol

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from app.core.logging import get_logger

log = get_logger("llm.credit_watch")

ReadingOutcome = Literal["ok", "unreadable"]
BindingLimit = Literal["account", "key"]
PaceBasis = Literal["readings", "calls"]

_MICRO = Decimal(1_000_000)
_READ_TIMEOUT_SECONDS = 10.0

#: The pace is measured over this many days of readings (the user's answer 1: "the last 7 days").
PACE_WINDOW_DAYS = 7
#: Readings must span at least this long before they are the pace; before that, `llm_calls`.
MIN_PACE_SPAN = timedelta(days=1)
#: Days left are stored up to this: far past every level, and inside `numeric(10, 2)` when a
#: pace of a few micro-USD a day meets a large balance.
DAYS_LEFT_CAP = Decimal("9999.99")
#: Readings older than this are deleted by the run that writes the next.
READING_RETENTION_DAYS = 30


@dataclass(frozen=True)
class WarningLevel:
    level: int
    #: Below this many micro-USD left, the level holds.
    under_micro_usd: int
    #: At or below this many days left at the pace, the level holds.
    days: Decimal


#: The user's answer 1 (2026-12-02): 5 days or under $5, then 1 day or under $1. Highest first.
WARNING_LEVELS: tuple[WarningLevel, ...] = (
    WarningLevel(level=2, under_micro_usd=1_000_000, days=Decimal(1)),
    WarningLevel(level=1, under_micro_usd=5_000_000, days=Decimal(5)),
)


@dataclass(frozen=True)
class OpenRouterReading:
    """What the two free reads answered, in integer micro-USD."""

    #: Null when the key has no limit of its own.
    key_limit_micro_usd: int | None
    key_remaining_micro_usd: int | None
    key_usage_micro_usd: int
    account_purchased_micro_usd: int
    account_used_micro_usd: int
    #: A SHA-256 of the OpenRouter account behind the key, or None when it does not say.
    account_ref: str | None

    @property
    def account_remaining_micro_usd(self) -> int:
        return self.account_purchased_micro_usd - self.account_used_micro_usd

    @property
    def binding(self) -> BindingLimit:
        key = self.key_remaining_micro_usd
        return "key" if key is not None and key < self.account_remaining_micro_usd else "account"

    @property
    def remaining_micro_usd(self) -> int:
        if self.binding == "key" and self.key_remaining_micro_usd is not None:
            return self.key_remaining_micro_usd
        return self.account_remaining_micro_usd

    def used_micro_usd(self, binding: BindingLimit) -> int:
        """The usage total the binding limit is spent from."""
        return self.key_usage_micro_usd if binding == "key" else self.account_used_micro_usd


def micro(value: object) -> int:
    """A JSON number of dollars as integer micro-USD, rounded once, here (guideline 3)."""
    amount = value if isinstance(value, Decimal) else Decimal(str(value))
    return int((amount * _MICRO).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def account_ref(key_data: dict[str, object]) -> str | None:
    """Which OpenRouter account a key spends from, without keeping OpenRouter's id (D441).

    An organization's key spends the organization's credit; any other, its
    creator's. A key that names neither is its own account.
    """
    for name, prefix in (("organization_id", "org"), ("creator_user_id", "user")):
        value = key_data.get(name)
        if isinstance(value, str) and value:
            return hashlib.sha256(f"{prefix}:{value}".encode()).hexdigest()
    return None


def parse_reading(key_body: object, credits_body: object) -> OpenRouterReading | None:
    """`GET /key` and `GET /credits` as one reading; None when either is not OpenRouter's shape."""
    if not isinstance(key_body, dict) or not isinstance(credits_body, dict):
        return None
    key = key_body.get("data")
    credits = credits_body.get("data")
    if not isinstance(key, dict) or not isinstance(credits, dict):
        return None
    try:
        limit = key.get("limit")
        remaining = key.get("limit_remaining")
        # A limit without what is left of it cannot be compared; treat the key as unlimited.
        has_limit = limit is not None and remaining is not None
        return OpenRouterReading(
            key_limit_micro_usd=micro(limit) if has_limit else None,
            key_remaining_micro_usd=micro(remaining) if has_limit else None,
            key_usage_micro_usd=micro(key["usage"]),
            account_purchased_micro_usd=micro(credits["total_credits"]),
            account_used_micro_usd=micro(credits["total_usage"]),
            account_ref=account_ref(key),
        )
    except (KeyError, TypeError, ValueError, ArithmeticError, InvalidOperation):
        return None


def days_left(remaining_micro_usd: int, pace_micro_usd_per_day: int) -> Decimal | None:
    """Days of spend left at the pace, rounded down to the hundredth; None when nothing is spent."""
    if pace_micro_usd_per_day <= 0:
        return None
    left = Decimal(max(remaining_micro_usd, 0)) / Decimal(pace_micro_usd_per_day)
    return min(left.quantize(Decimal("0.01"), rounding=ROUND_DOWN), DAYS_LEFT_CAP)


def level_of(remaining_micro_usd: int, days: Decimal | None) -> int:
    """The highest warning level the reading reaches; 0 for none."""
    for level in WARNING_LEVELS:
        if remaining_micro_usd < level.under_micro_usd:
            return level.level
        if days is not None and days <= level.days:
            return level.level
    return 0


def pace_from_readings(used_now: int, used_then: int, span: timedelta) -> int:
    """Micro-USD a day between two usage totals; a total that went down (a reset) is no spend."""
    seconds = span.total_seconds()
    if seconds <= 0:
        return 0
    per_day = Decimal(max(used_now - used_then, 0)) * Decimal(86_400) / Decimal(str(seconds))
    return int(per_day.quantize(Decimal(1), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class OpenWarning:
    id: str
    level: int
    #: The lowest any reading of the key has left since the warning opened. Spending only
    #: lowers what is left, so a reading above this one follows a top-up or a raised limit.
    lowest_micro_usd: int


@dataclass(frozen=True)
class WarningChanges:
    open_levels: tuple[int, ...]
    close_ids: tuple[str, ...]


def warning_changes(
    level: int, remaining_micro_usd: int, open_warnings: list[OpenWarning]
) -> WarningChanges:
    """What one reading does to a key's warnings (D440).

    A warning closes when the reading is below its level and shows more left
    than the lowest reading since it opened: a top-up or a raised limit, never a
    pace alone. Every level the reading reaches that has no open warning opens.
    """
    close = tuple(
        warning.id
        for warning in open_warnings
        if level < warning.level and remaining_micro_usd > warning.lowest_micro_usd
    )
    still_open = {warning.level for warning in open_warnings if warning.id not in close}
    opens = tuple(
        sorted(
            entry.level
            for entry in WARNING_LEVELS
            if entry.level <= level and entry.level not in still_open
        )
    )
    return WarningChanges(open_levels=opens, close_ids=close)


class CreditReader(Protocol):
    async def read(self, api_key: str) -> OpenRouterReading | None:
        """Both reads for this key, or None when either failed. Never raises."""
        ...


class OpenRouterCreditReader:
    """`GET {base}/key` and `GET {base}/credits`, both free."""

    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._transport = transport

    async def read(self, api_key: str) -> OpenRouterReading | None:
        bodies: list[object] = []
        try:
            async with httpx.AsyncClient(
                timeout=_READ_TIMEOUT_SECONDS, transport=self._transport
            ) as client:
                for path in ("/key", "/credits"):
                    # Sent to the provider it belongs to; logged nowhere (guideline 9).
                    response = await client.get(
                        f"{self._base}{path}", headers={"authorization": f"Bearer {api_key}"}
                    )
                    if response.status_code != 200:
                        log.warning(
                            "llm.credit_watch_refused", path=path, status=response.status_code
                        )
                        return None
                    bodies.append(json.loads(response.text, parse_float=Decimal))
        except (httpx.HTTPError, ValueError) as error:
            log.warning("llm.credit_watch_unreachable", error=type(error).__name__)
            return None
        reading = parse_reading(bodies[0], bodies[1])
        if reading is None:
            log.warning("llm.credit_watch_unexpected_shape")
        return reading


@dataclass(frozen=True)
class WatchedKey:
    #: None for the installation's key.
    user_id: str | None
    #: Never printed: a repr reaches logs, tracebacks and test output (guideline 9).
    api_key: str = field(repr=False)
    #: When a personal key was saved: readings before it were of the key it replaced.
    saved_at: datetime | None = None


@dataclass(frozen=True)
class LatestReading:
    read_at: datetime
    outcome: ReadingOutcome
    key_limit_micro_usd: int | None
    key_remaining_micro_usd: int | None
    account_remaining_micro_usd: int | None
    remaining_micro_usd: int | None
    binding: BindingLimit | None
    pace_micro_usd_per_day: int | None
    pace_basis: PaceBasis | None
    days_left: Decimal | None


@dataclass
class CreditWatchReport:
    keys: int = 0
    read: int = 0
    unreadable: int = 0
    opened: int = 0
    closed: int = 0
    deleted: int = 0


# The installation's key is `user_id IS NULL`; `IS NOT DISTINCT FROM` lets one statement serve both.
_SAME_KEY = "user_id IS NOT DISTINCT FROM CAST(:user AS uuid)"


class CreditWatchStore:
    """`llm_credit_readings` and `llm_credit_warnings` (0093)."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def pace(
        self,
        connection: Connection,
        user_id: str | None,
        reading: OpenRouterReading,
        now: datetime,
        saved_at: datetime | None = None,
    ) -> tuple[int, PaceBasis]:
        binding = reading.binding
        since = now - timedelta(days=PACE_WINDOW_DAYS)
        # A key saved since: the readings before it are another key's usage totals.
        readings_since = max(since, saved_at) if saved_at is not None else since
        oldest = connection.execute(
            text(
                f"""
                SELECT read_at, key_usage_micro_usd, account_used_micro_usd
                  FROM llm_credit_readings
                 WHERE {_SAME_KEY} AND outcome = 'ok' AND read_at >= :since
                 ORDER BY read_at
                 LIMIT 1
                """
            ),
            {"user": user_id, "since": readings_since},
        ).one_or_none()
        if oldest is not None and now - oldest.read_at >= MIN_PACE_SPAN:
            used_then = (
                oldest.key_usage_micro_usd if binding == "key" else oldest.account_used_micro_usd
            )
            return pace_from_readings(
                reading.used_micro_usd(binding), used_then, now - oldest.read_at
            ), "readings"
        spent = connection.execute(
            text(
                """
                SELECT coalesce(sum(cost_micro_usd), 0)
                  FROM llm_calls
                 WHERE started_at >= :since
                   AND CASE WHEN CAST(:user AS uuid) IS NULL THEN paid_by = 'installation'
                            ELSE paid_by = 'own_key' AND user_id = CAST(:user AS uuid) END
                """
            ),
            {"user": user_id, "since": since},
        ).scalar_one()
        per_day = (Decimal(int(spent)) / Decimal(PACE_WINDOW_DAYS)).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
        return int(per_day), "calls"

    def record(
        self,
        user_id: str | None,
        reading: OpenRouterReading | None,
        now: datetime,
        saved_at: datetime | None = None,
    ) -> tuple[int, int]:
        """Write one reading and what it does to the key's warnings; (opened, closed)."""
        with self._engine.begin() as connection:
            if reading is None:
                connection.execute(
                    text(
                        "INSERT INTO llm_credit_readings (user_id, read_at, outcome) "
                        "VALUES (CAST(:user AS uuid), :now, 'unreadable')"
                    ),
                    {"user": user_id, "now": now},
                )
                return 0, 0
            pace, basis = self.pace(connection, user_id, reading, now, saved_at)
            remaining = reading.remaining_micro_usd
            days = days_left(remaining, pace)
            connection.execute(
                text(
                    """
                    INSERT INTO llm_credit_readings (
                        user_id, read_at, outcome, account_ref,
                        key_limit_micro_usd, key_remaining_micro_usd, key_usage_micro_usd,
                        account_purchased_micro_usd, account_used_micro_usd,
                        remaining_micro_usd, binding, pace_micro_usd_per_day, pace_basis, days_left)
                    VALUES (CAST(:user AS uuid), :now, 'ok', :account_ref,
                        :key_limit, :key_remaining, :key_usage,
                        :purchased, :used, :remaining, :binding, :pace, :basis, :days)
                    """
                ),
                {
                    "user": user_id,
                    "now": now,
                    "account_ref": reading.account_ref,
                    "key_limit": reading.key_limit_micro_usd,
                    "key_remaining": reading.key_remaining_micro_usd,
                    "key_usage": reading.key_usage_micro_usd,
                    "purchased": reading.account_purchased_micro_usd,
                    "used": reading.account_used_micro_usd,
                    "remaining": remaining,
                    "binding": reading.binding,
                    "pace": pace,
                    "basis": basis,
                    "days": days,
                },
            )
            open_rows = connection.execute(
                # The lowest left since each warning opened, this reading included: a top-up is
                # a reading above it (D440). The warning's own figure counts for readings deleted.
                text(
                    f"""
                    SELECT w.id, w.level,
                           LEAST(w.remaining_micro_usd, (
                               SELECT min(r.remaining_micro_usd) FROM llm_credit_readings r
                                WHERE r.user_id IS NOT DISTINCT FROM w.user_id
                                  AND r.outcome = 'ok' AND r.read_at >= w.opened_at
                           )) AS lowest
                      FROM llm_credit_warnings w
                     WHERE w.{_SAME_KEY} AND w.closed_at IS NULL
                    """
                ),
                {"user": user_id},
            ).all()
            changes = warning_changes(
                level_of(remaining, days),
                remaining,
                [OpenWarning(str(row.id), row.level, row.lowest) for row in open_rows],
            )
            if changes.close_ids:
                connection.execute(
                    text(
                        "UPDATE llm_credit_warnings SET closed_at = :now "
                        "WHERE id = ANY(CAST(:ids AS uuid[])) AND closed_at IS NULL"
                    ),
                    {"ids": list(changes.close_ids), "now": now},
                )
            opened = 0
            for level in changes.open_levels:
                opened += connection.execute(
                    text(
                        """
                        INSERT INTO llm_credit_warnings
                            (user_id, level, binding, account_ref, remaining_micro_usd,
                             days_left, opened_at)
                        VALUES (CAST(:user AS uuid), :level, :binding, :account_ref, :remaining,
                                :days, :now)
                        ON CONFLICT DO NOTHING
                        """
                    ),
                    {
                        "user": user_id,
                        "level": level,
                        "binding": reading.binding,
                        "account_ref": reading.account_ref,
                        "remaining": remaining,
                        "days": days,
                        "now": now,
                    },
                ).rowcount
            return opened, len(changes.close_ids)

    def close_absent(
        self, watched: list[str | None], now: datetime, *, users_listed: bool = True
    ) -> int:
        """Close the warnings of every key not watched any more: removed, failed, or unset.

        `users_listed` False: saved keys could not be listed here (no vault), so
        their absence says nothing and their warnings are left as they are.
        """
        users = [user for user in watched if user is not None]
        with self._engine.begin() as connection:
            return connection.execute(
                text(
                    """
                    UPDATE llm_credit_warnings SET closed_at = :now
                     WHERE closed_at IS NULL
                       AND CASE WHEN user_id IS NULL THEN NOT :installation
                                ELSE :users_listed
                                     AND NOT (user_id = ANY(CAST(:users AS uuid[]))) END
                    """
                ),
                {
                    "now": now,
                    "installation": None in watched,
                    "users": users,
                    "users_listed": users_listed,
                },
            ).rowcount

    def latest(self, user_id: str | None) -> LatestReading | None:
        """The key's newest reading, whatever its outcome, for the Admin page (D442)."""
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    f"""
                    SELECT read_at, outcome, key_limit_micro_usd, key_remaining_micro_usd,
                           account_purchased_micro_usd, account_used_micro_usd,
                           remaining_micro_usd, binding, pace_micro_usd_per_day, pace_basis,
                           days_left
                      FROM llm_credit_readings
                     WHERE {_SAME_KEY}
                     ORDER BY read_at DESC, id DESC
                     LIMIT 1
                    """
                ),
                {"user": user_id},
            ).one_or_none()
        if row is None:
            return None
        account = (
            row.account_purchased_micro_usd - row.account_used_micro_usd
            if row.account_purchased_micro_usd is not None
            and row.account_used_micro_usd is not None
            else None
        )
        return LatestReading(
            read_at=row.read_at,
            outcome=row.outcome,
            key_limit_micro_usd=row.key_limit_micro_usd,
            key_remaining_micro_usd=row.key_remaining_micro_usd,
            account_remaining_micro_usd=account,
            remaining_micro_usd=row.remaining_micro_usd,
            binding=row.binding,
            pace_micro_usd_per_day=row.pace_micro_usd_per_day,
            pace_basis=row.pace_basis,
            days_left=row.days_left,
        )

    def delete_old(self, now: datetime) -> int:
        with self._engine.begin() as connection:
            return connection.execute(
                text("DELETE FROM llm_credit_readings WHERE read_at < :before"),
                {"before": now - timedelta(days=READING_RETENTION_DAYS)},
            ).rowcount


async def watch_credit(
    keys: list[WatchedKey],
    reader: CreditReader,
    store: CreditWatchStore,
    now: datetime | None = None,
    *,
    users_listed: bool = True,
) -> CreditWatchReport:
    """Read every key once, record it, and keep the warnings true. One key's failure is its own."""
    at = now or datetime.now(UTC)
    report = CreditWatchReport(keys=len(keys))
    for key in keys:
        reading = await reader.read(key.api_key)
        try:
            opened, closed = store.record(key.user_id, reading, at, key.saved_at)
        except SQLAlchemyError as error:
            # One key's failure is its own: counted as unreadable, so the run is degraded.
            log.error(
                "llm.credit_watch_record_failed", user_id=key.user_id, error=type(error).__name__
            )
            report.unreadable += 1
            continue
        if reading is None:
            report.unreadable += 1
        else:
            report.read += 1
        report.opened += opened
        report.closed += closed
    report.closed += store.close_absent(
        [key.user_id for key in keys], at, users_listed=users_listed
    )
    report.deleted = store.delete_old(at)
    return report
