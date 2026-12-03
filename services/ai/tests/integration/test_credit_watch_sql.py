"""The hourly credit reading against the real readings and warnings tables (D439-D441)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.llm.credit_watch import (
    PACE_WINDOW_DAYS,
    READING_RETENTION_DAYS,
    WARNING_LEVELS,
    CreditWatchStore,
    OpenRouterReading,
    WatchedKey,
    watch_credit,
)

NOW = datetime(2026, 12, 3, 13, 0, tzinfo=UTC)
LEVEL_2, LEVEL_1 = WARNING_LEVELS
ACCOUNT = "a" * 64


def _user(engine: Engine) -> str:
    with engine.begin() as connection:
        return connection.execute(
            text(
                "INSERT INTO users (role, status, llm_cap_micro_usd, timezone) "
                "VALUES ('user', 'active', 5000000, 'Asia/Jerusalem') RETURNING id::text"
            )
        ).scalar_one()


def _clear(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM llm_credit_readings"))
        connection.execute(text("DELETE FROM llm_credit_warnings"))
        connection.execute(text("DELETE FROM llm_calls"))


def _reading(left: int, used: int = 10_000_000) -> OpenRouterReading:
    """An account with `left` micro-USD left; the key's limit is far away."""
    return OpenRouterReading(
        key_limit_micro_usd=None,
        key_remaining_micro_usd=None,
        key_usage_micro_usd=used,
        account_purchased_micro_usd=used + left,
        account_used_micro_usd=used,
        account_ref=ACCOUNT,
    )


def _warnings(engine: Engine) -> list[tuple[str | None, int, bool]]:
    """(owner, level, open) for every warning."""
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT user_id::text, level, closed_at IS NULL FROM llm_credit_warnings "
                "ORDER BY opened_at, level"
            )
        ).all()
    return [(row[0], row[1], row[2]) for row in rows]


class _Reader:
    def __init__(self, readings: dict[str, OpenRouterReading | None]) -> None:
        self.readings = readings

    async def read(self, api_key: str) -> OpenRouterReading | None:
        return self.readings[api_key]


def test_a_reading_under_a_level_opens_its_warning_once(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)

    assert store.record(None, _reading(LEVEL_1.under_micro_usd - 1), NOW) == (1, 0)
    assert store.record(None, _reading(LEVEL_1.under_micro_usd - 2), NOW + timedelta(hours=1)) == (
        0,
        0,
    )

    assert _warnings(migrated) == [(None, 1, True)]


def test_a_top_up_closes_the_warning_and_a_new_drop_opens_another(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)

    store.record(None, _reading(LEVEL_1.under_micro_usd - 1), NOW)
    assert store.record(None, _reading(LEVEL_1.under_micro_usd * 4), NOW + timedelta(hours=1)) == (
        0,
        1,
    )
    store.record(None, _reading(LEVEL_1.under_micro_usd - 1), NOW + timedelta(hours=2))

    assert _warnings(migrated) == [(None, 1, False), (None, 1, True)]


def test_each_key_has_warnings_of_its_own(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)
    user = _user(migrated)

    store.record(None, _reading(LEVEL_2.under_micro_usd - 1), NOW)
    store.record(user, _reading(LEVEL_1.under_micro_usd - 1), NOW)

    assert sorted(_warnings(migrated), key=str) == sorted(
        [(None, 1, True), (None, 2, True), (user, 1, True)], key=str
    )


def test_the_pace_comes_from_readings_once_a_day_of_them_exists(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)
    # $2 a day: 20 days of $40 is no warning by days.
    store.record(None, _reading(40_000_000, used=10_000_000), NOW - timedelta(days=2))
    store.record(None, _reading(36_000_000, used=14_000_000), NOW)

    latest = store.latest(None)

    assert latest is not None
    assert (latest.pace_basis, latest.pace_micro_usd_per_day) == ("readings", 2_000_000)
    assert str(latest.days_left) == "18.00"


def test_before_a_day_of_readings_the_pace_is_this_apps_own_calls(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO llm_calls (provider, outcome, latency_ms, cost_micro_usd, prompt, "
                "purpose, paid_by, started_at) VALUES "
                "('openrouter', 'ok', 1, :cost, 'p', 'narration', 'installation', :at)"
            ),
            {"cost": 7_000_000, "at": NOW - timedelta(days=1)},
        )

    # $7 in a week is $1 a day: $6 left is 6 days, no warning.
    store.record(None, _reading(6_000_000), NOW)
    latest = store.latest(None)

    assert latest is not None
    assert latest.pace_basis == "calls"
    assert latest.pace_micro_usd_per_day == 7_000_000 // PACE_WINDOW_DAYS
    assert str(latest.days_left) == "6.00"
    assert _warnings(migrated) == []


def test_days_left_open_a_level_the_amount_does_not(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)
    # $3 a day measured by readings, $12 left: 4 days, above the $5 line.
    store.record(None, _reading(18_000_000, used=10_000_000), NOW - timedelta(days=2))
    store.record(None, _reading(12_000_000, used=16_000_000), NOW)

    assert _warnings(migrated) == [(None, 1, True)]


def test_an_unreadable_key_concludes_nothing(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)
    store.record(None, _reading(LEVEL_1.under_micro_usd - 1), NOW)

    assert store.record(None, None, NOW + timedelta(hours=1)) == (0, 0)

    latest = store.latest(None)
    assert latest is not None
    assert latest.outcome == "unreadable"
    assert latest.remaining_micro_usd is None
    assert _warnings(migrated) == [(None, 1, True)]


async def test_a_key_no_longer_there_has_its_warnings_closed(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)
    user = _user(migrated)
    store.record(None, _reading(LEVEL_1.under_micro_usd - 1), NOW)
    store.record(user, _reading(LEVEL_1.under_micro_usd - 1), NOW)

    # The user removed their key; the installation's could not be read this hour.
    report = await watch_credit(
        [WatchedKey(None, "installation")], _Reader({"installation": None}), store, NOW
    )

    assert (report.unreadable, report.closed) == (1, 1)
    assert sorted(_warnings(migrated), key=str) == sorted(
        [(None, 1, True), (user, 1, False)], key=str
    )


async def test_old_readings_are_deleted_by_the_run(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)
    store.record(None, _reading(40_000_000), NOW - timedelta(days=READING_RETENTION_DAYS + 1))

    report = await watch_credit(
        [WatchedKey(None, "installation")],
        _Reader({"installation": _reading(40_000_000)}),
        store,
        NOW,
    )

    assert (report.read, report.deleted) == (1, 1)


async def test_without_a_vault_a_users_warnings_are_left_as_they_are(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)
    user = _user(migrated)
    store.record(user, _reading(LEVEL_1.under_micro_usd - 1), NOW)

    # No saved key could be listed: their absence is not a removal.
    report = await watch_credit([], _Reader({}), store, NOW, users_listed=False)

    assert report.closed == 0
    assert _warnings(migrated) == [(user, 1, True)]


def test_a_top_up_closes_a_warning_the_days_line_opened(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)
    # $5 a day by readings: $20 left is 4 days, level 1 above the $5 line.
    store.record(None, _reading(30_000_000, used=10_000_000), NOW - timedelta(days=2))
    store.record(None, _reading(20_000_000, used=20_000_000), NOW)
    assert _warnings(migrated) == [(None, 1, True)]

    # Spent down to $8, then topped up by $10: $18 is more than the lowest since it opened.
    store.record(None, _reading(8_000_000, used=32_000_000), NOW + timedelta(days=2))
    store.record(None, _reading(18_000_000, used=32_000_000), NOW + timedelta(days=2, hours=1))
    store.record(None, _reading(18_000_000, used=32_100_000), NOW + timedelta(days=8))

    assert _warnings(migrated) == [(None, 1, False)]


def test_a_replaced_key_is_paced_only_from_its_own_readings(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)
    user = _user(migrated)
    # The old key had used $30; the new one, saved since, has used $1.
    store.record(user, _reading(40_000_000, used=30_000_000), NOW - timedelta(days=3))
    store.record(user, _reading(40_000_000, used=1_000_000), NOW, saved_at=NOW - timedelta(hours=2))

    latest = store.latest(user)

    assert latest is not None
    assert latest.pace_basis == "calls"


async def test_one_keys_failure_to_record_does_not_stop_the_others(migrated: Engine) -> None:
    _clear(migrated)
    store = CreditWatchStore(migrated)
    # Not a user: the reading's foreign key refuses it.
    ghost = "00000000-0000-0000-0000-0000000000ff"

    report = await watch_credit(
        [WatchedKey(ghost, "ghost"), WatchedKey(None, "installation")],
        _Reader({"ghost": _reading(40_000_000), "installation": _reading(40_000_000)}),
        store,
        NOW,
    )

    assert (report.read, report.unreadable) == (1, 1)
    assert store.latest(None) is not None
