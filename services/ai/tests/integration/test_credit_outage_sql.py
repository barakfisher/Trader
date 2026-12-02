"""Credit outages against the real `llm_credit_outages` (D437)."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.llm.credit_outage import DatabaseCreditOutageLedger


def _user(engine: Engine) -> str:
    with engine.begin() as connection:
        return connection.execute(
            text(
                "INSERT INTO users (role, status, llm_cap_micro_usd, timezone) "
                "VALUES ('user', 'active', 5000000, 'Asia/Jerusalem') RETURNING id::text"
            )
        ).scalar_one()


def _outages(engine: Engine) -> list[tuple[str | None, str, bool]]:
    """(owner, limit, open) for every outage, oldest first."""
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT user_id::text, limit_kind, ended_at IS NULL FROM llm_credit_outages "
                "ORDER BY started_at, id"
            )
        ).all()
    return [(row[0], row[1], row[2]) for row in rows]


def _clear(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM llm_credit_outages"))


def test_a_second_refusal_on_a_key_does_not_open_a_second_outage(migrated: Engine) -> None:
    _clear(migrated)
    ledger = DatabaseCreditOutageLedger(migrated)

    ledger.refused(None, "key")
    # The limit kept is the one that opened it.
    ledger.refused(None, "account")

    assert _outages(migrated) == [(None, "key", True)]


def test_the_installations_key_and_each_users_own_have_outages_of_their_own(
    migrated: Engine,
) -> None:
    _clear(migrated)
    ledger = DatabaseCreditOutageLedger(migrated)
    first, second = _user(migrated), _user(migrated)

    ledger.refused(None, "key")
    ledger.refused(first, "account")
    ledger.refused(second, "workspace")
    ledger.refused(first, "account")

    assert sorted(_outages(migrated), key=str) == sorted(
        [(None, "key", True), (first, "account", True), (second, "workspace", True)], key=str
    )


def test_an_answered_call_closes_only_the_outage_of_the_key_that_paid(migrated: Engine) -> None:
    _clear(migrated)
    ledger = DatabaseCreditOutageLedger(migrated)
    user = _user(migrated)
    ledger.refused(None, "key")
    ledger.refused(user, "account")

    ledger.answered(user)

    assert sorted(_outages(migrated), key=str) == sorted(
        [(None, "key", True), (user, "account", False)], key=str
    )
    ledger.answered(None)
    assert all(not still_open for _, _, still_open in _outages(migrated))


def test_a_refusal_after_an_outage_ended_opens_a_new_one(migrated: Engine) -> None:
    _clear(migrated)
    ledger = DatabaseCreditOutageLedger(migrated)

    ledger.refused(None, "key")
    ledger.answered(None)
    ledger.refused(None, "account")

    assert _outages(migrated) == [(None, "key", False), (None, "account", True)]


def test_an_answered_call_with_no_outage_open_writes_nothing(migrated: Engine) -> None:
    _clear(migrated)
    DatabaseCreditOutageLedger(migrated).answered(None)
    assert _outages(migrated) == []


def test_erasing_a_user_takes_their_outages_with_them(migrated: Engine) -> None:
    _clear(migrated)
    ledger = DatabaseCreditOutageLedger(migrated)
    user = _user(migrated)
    ledger.refused(user, "account")

    with migrated.begin() as connection:
        connection.execute(text("DELETE FROM users WHERE id = CAST(:user AS uuid)"), {"user": user})

    assert _outages(migrated) == []
