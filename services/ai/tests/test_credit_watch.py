"""The warning ahead's arithmetic and its read of OpenRouter (D439-D441)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import typing
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import ModuleType

import httpx
import pytest

from app.llm.credit_watch import (
    DAYS_LEFT_CAP,
    MIN_PACE_SPAN,
    WARNING_LEVELS,
    BindingLimit,
    OpenRouterCreditReader,
    OpenWarning,
    PaceBasis,
    ReadingOutcome,
    WatchedKey,
    account_ref,
    days_left,
    level_of,
    pace_from_readings,
    parse_reading,
    warning_changes,
)

MIGRATION = Path(__file__).parents[1] / "alembic" / "versions" / "0093_credit_warnings.py"

LEVEL_2, LEVEL_1 = WARNING_LEVELS


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location(MIGRATION.stem, MIGRATION)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _key(**data: object) -> dict[str, object]:
    return {"data": {"limit": 50, "limit_remaining": 37.795158865, "usage": 12.204841135, **data}}


def _credits(total: object = 40, used: object = 32.804751822) -> dict[str, object]:
    return {"data": {"total_credits": total, "total_usage": used}}


def test_the_database_accepts_exactly_what_the_code_writes() -> None:
    migration = _migration()
    assert set(migration.READING_OUTCOMES) == set(typing.get_args(ReadingOutcome))
    assert set(migration.BINDING_LIMITS) == set(typing.get_args(BindingLimit))
    assert set(migration.PACE_BASES) == set(typing.get_args(PaceBasis))
    assert set(migration.LEVELS) == {level.level for level in WARNING_LEVELS}


def test_the_levels_are_ordered_highest_first_and_each_is_stricter() -> None:
    # The user's answer 1 (2026-12-02): level 2 is the closer line on both counts.
    assert LEVEL_2.level > LEVEL_1.level
    assert LEVEL_2.under_micro_usd < LEVEL_1.under_micro_usd
    assert LEVEL_2.days < LEVEL_1.days


def test_the_account_binds_when_it_has_less_left_than_the_key() -> None:
    # Production, 2026-12-03: the key had $37.80 of $50 left, the account $7.20.
    reading = parse_reading(_key(), _credits())

    assert reading is not None
    assert reading.binding == "account"
    assert reading.remaining_micro_usd == 7_195_248
    assert reading.key_remaining_micro_usd == 37_795_159


def test_the_key_binds_when_its_limit_has_less_left() -> None:
    reading = parse_reading(_key(limit_remaining=2), _credits())

    assert reading is not None
    assert (reading.binding, reading.remaining_micro_usd) == ("key", 2_000_000)


def test_a_key_with_no_limit_is_read_by_its_account_alone() -> None:
    reading = parse_reading(_key(limit=None, limit_remaining=None), _credits())

    assert reading is not None
    assert reading.key_limit_micro_usd is None
    assert reading.binding == "account"


def test_a_body_that_is_not_openrouters_shape_is_no_reading() -> None:
    assert parse_reading({"data": {"limit": 1}}, _credits()) is None
    assert parse_reading(_key(), {"error": "nope"}) is None
    assert parse_reading(_key(), _credits(total="many")) is None


def test_an_account_is_known_by_a_hash_never_by_openrouters_id() -> None:
    reading = parse_reading(_key(creator_user_id="user_abc"), _credits())

    assert reading is not None
    assert reading.account_ref == hashlib.sha256(b"user:user_abc").hexdigest()
    # An organization's key spends the organization's credit, whoever created it.
    assert account_ref({"organization_id": "org_1", "creator_user_id": "user_abc"}) == (
        hashlib.sha256(b"org:org_1").hexdigest()
    )
    assert account_ref({}) is None


def test_the_pace_is_the_usage_that_grew_per_day() -> None:
    assert pace_from_readings(3_000_000, 1_000_000, timedelta(days=2)) == 1_000_000
    assert pace_from_readings(1_500_000, 1_000_000, timedelta(hours=12)) == 1_000_000


def test_a_usage_total_that_went_down_is_no_spend() -> None:
    assert pace_from_readings(1_000_000, 3_000_000, MIN_PACE_SPAN) == 0


def test_days_left_round_down_and_are_none_without_spend() -> None:
    assert days_left(7_195_248, 334_000) == Decimal("21.54")
    assert days_left(7_195_248, 0) is None
    assert days_left(-5, 1_000) == Decimal("0.00")


@pytest.mark.parametrize(
    ("remaining", "days", "level"),
    [
        (LEVEL_1.under_micro_usd, None, 0),
        (LEVEL_1.under_micro_usd - 1, None, 1),
        (LEVEL_1.under_micro_usd * 10, LEVEL_1.days, 1),
        (LEVEL_1.under_micro_usd * 10, LEVEL_1.days + Decimal("0.01"), 0),
        (LEVEL_2.under_micro_usd - 1, None, 2),
        (LEVEL_1.under_micro_usd * 10, LEVEL_2.days, 2),
    ],
)
def test_a_level_holds_under_its_amount_or_at_its_days(
    remaining: int, days: Decimal | None, level: int
) -> None:
    assert level_of(remaining, days) == level


def test_a_reading_that_reaches_a_level_opens_it_once() -> None:
    first = warning_changes(1, 4_000_000, [])
    assert first.open_levels == (1,)

    again = warning_changes(1, 3_900_000, [OpenWarning("w1", 1, 4_000_000)])
    assert again.open_levels == ()
    assert again.close_ids == ()


def test_a_drop_past_both_levels_opens_both() -> None:
    assert warning_changes(2, 500_000, []).open_levels == (1, 2)


def test_a_slower_pace_alone_does_not_close_a_warning() -> None:
    # Opened at 4.9 days by the pace; a quiet weekend lifts it to 5.2 with less money left.
    changes = warning_changes(0, 4_800_000, [OpenWarning("w1", 1, 4_900_000)])

    assert changes.close_ids == ()


def test_a_top_up_closes_the_warnings_it_lifts_the_key_above() -> None:
    open_warnings = [OpenWarning("w1", 1, 4_000_000), OpenWarning("w2", 2, 800_000)]

    above_both = warning_changes(0, 20_000_000, open_warnings)
    assert set(above_both.close_ids) == {"w1", "w2"}

    above_level_2_only = warning_changes(1, 3_000_000, open_warnings)
    assert above_level_2_only.close_ids == ("w2",)
    assert above_level_2_only.open_levels == ()


def test_a_top_up_closes_a_warning_the_days_line_opened_above_the_amount_line() -> None:
    # QA, 2026-12-03: opened at $20 by 4 days, spent down to $8, topped up to $18 at a slower pace.
    opened_by_days = OpenWarning("w1", 1, 8_000_000)

    changes = warning_changes(0, 18_000_000, [opened_by_days])

    assert changes.close_ids == ("w1",)


def test_a_level_closed_by_a_top_up_and_reached_again_opens_again() -> None:
    closed = warning_changes(0, LEVEL_1.under_micro_usd * 4, [OpenWarning("w1", 1, 4_000_000)])
    assert closed.close_ids == ("w1",)

    # The next reading finds no open warning and is under the line again.
    assert warning_changes(1, LEVEL_1.under_micro_usd - 1, []).open_levels == (1,)


def test_days_left_are_capped_inside_the_column() -> None:
    assert days_left(100_000_000_000, 1) == DAYS_LEFT_CAP
    assert Decimal("100000000") > DAYS_LEFT_CAP


def _transport(routes: dict[str, httpx.Response]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer sk-test"
        return routes[request.url.path]

    return httpx.MockTransport(handle)


async def test_the_reader_reads_both_and_keeps_decimals_exact() -> None:
    reader = OpenRouterCreditReader(
        "https://openrouter.test/api/v1",
        transport=_transport(
            {
                "/api/v1/key": httpx.Response(200, text=json.dumps(_key())),
                "/api/v1/credits": httpx.Response(200, text=json.dumps(_credits())),
            }
        ),
    )

    reading = await reader.read("sk-test")

    assert reading is not None
    assert reading.account_used_micro_usd == 32_804_752


@pytest.mark.parametrize("failing", ["/api/v1/key", "/api/v1/credits"])
async def test_either_read_refused_is_no_reading(failing: str) -> None:
    routes = {
        "/api/v1/key": httpx.Response(200, text=json.dumps(_key())),
        "/api/v1/credits": httpx.Response(200, text=json.dumps(_credits())),
    }
    routes[failing] = httpx.Response(401, text="{}")
    reader = OpenRouterCreditReader("https://openrouter.test/api/v1", transport=_transport(routes))

    assert await reader.read("sk-test") is None


async def test_an_unreachable_provider_is_no_reading() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    reader = OpenRouterCreditReader(
        "https://openrouter.test/api/v1", transport=httpx.MockTransport(fail)
    )

    assert await reader.read("sk-test") is None


def test_a_watched_key_never_prints_the_key() -> None:
    assert "sk-or-secret" not in repr(WatchedKey(user_id=None, api_key="sk-or-secret"))
