"""Credit warnings: a key's credit is read every hour, and a low one is said ahead (D439-D442).

PR 1 (0092) named a refusal for lack of credit once it happened. This is the
warning before it: on 2026-12-02 the account had $7.82 left, about 8 trading
days, and nothing in the app would have said so until the first refused call.

- **`llm_credit_readings`**: one row per key and hourly `credit_watch` run
  (`app/llm/credit_watch.py`). `user_id` NULL is the installation's key, set is
  that user's own key. An `ok` row has both of OpenRouter's readings - the
  key's (`GET /key`) and the account's (`GET /credits`) - and what follows from
  them: what is left (the lower of the two), which limit binds, the pace per
  day and the days left. An `unreadable` row has none of them: the read failed
  and nothing is concluded from it. Money is integer micro-USD (guideline 3).
  `account_ref` is a SHA-256 of OpenRouter's `creator_user_id`, so two keys on
  one account can be told apart from two accounts without keeping the id.
- **`llm_credit_warnings`**: one row per key and level, opened by the reading
  that reached it and closed by one that shows more left than when it opened
  (a top-up). One open a key and level, by a partial unique index
  (`NULLS NOT DISTINCT`, so the installation's NULL counts as one key).
- **`notifications.ref_kind`** gains `credit_warning`.
- **`runs.kind`** gains `credit_watch`.

The downgrade deletes the warnings' notifications and the `credit_watch` runs
and drops both tables: all of it is a report, and the next reading writes it
again.

Revision ID: 0093_credit_warnings
Revises: 0092_credit_outages
"""

from alembic import op

revision = "0093_credit_warnings"
down_revision = "0092_credit_outages"
branch_labels = None
depends_on = None

#: How a reading ended; `credit_watch.ReadingOutcome` is tested against these.
READING_OUTCOMES = ("ok", "unreadable")

#: Which of the two limits leaves less; `credit_watch.BindingLimit` is tested against these.
BINDING_LIMITS = ("account", "key")

#: Where the pace came from; `credit_watch.PaceBasis` is tested against these.
PACE_BASES = ("readings", "calls")

#: The warning levels (D440): 1 at $5 or 5 days, 2 at $1 or 1 day.
LEVELS = (1, 2)

#: 0092's notification referents.
PREVIOUS_REF_KINDS = (
    "observation",
    "proposal",
    "narration",
    "model_fallback",
    "run",
    "open_approval",
    "credit_outage",
    "credit_restored",
)
REF_KINDS = (*PREVIOUS_REF_KINDS, "credit_warning")

#: The run kinds before this migration (last changed by 0089).
PREVIOUS_KINDS = (
    "snapshot",
    "portfolio_scan",
    "topic_scan",
    "daily_digest",
    "backfill",
    "proposal_sweep",
    "instrument_metadata",
    "news_collect",
    "topic_discovery",
    "universe_rescreen",
    "agent_scans",
    "agent_scan",
    "research",
    "session_sweep",
    "auth_sweep",
    "account_erase",
    "open_approvals",
    "new_listings",
    "upcoming_ipos",
)
KINDS = (*PREVIOUS_KINDS, "credit_watch")


def _sql_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE llm_credit_readings (
            id                        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            user_id                   uuid REFERENCES users (id) ON DELETE CASCADE,
            read_at                   timestamptz NOT NULL DEFAULT now(),
            outcome                   text NOT NULL
                CONSTRAINT llm_credit_readings_outcome_check
                CHECK (outcome IN ({_sql_list(READING_OUTCOMES)})),
            account_ref               text
                CONSTRAINT llm_credit_readings_account_ref_check
                CHECK (account_ref ~ '^[0-9a-f]{{64}}$'),
            -- NULL with an `ok` outcome: the key has no limit of its own.
            key_limit_micro_usd       bigint,
            key_remaining_micro_usd   bigint,
            key_usage_micro_usd       bigint CHECK (key_usage_micro_usd >= 0),
            account_purchased_micro_usd bigint CHECK (account_purchased_micro_usd >= 0),
            account_used_micro_usd    bigint CHECK (account_used_micro_usd >= 0),
            remaining_micro_usd       bigint,
            binding                   text
                CONSTRAINT llm_credit_readings_binding_check
                CHECK (binding IN ({_sql_list(BINDING_LIMITS)})),
            pace_micro_usd_per_day    bigint CHECK (pace_micro_usd_per_day >= 0),
            pace_basis                text
                CONSTRAINT llm_credit_readings_pace_basis_check
                CHECK (pace_basis IN ({_sql_list(PACE_BASES)})),
            -- NULL with an `ok` outcome: nothing was spent, so only the amounts decide.
            days_left                 numeric(10, 2) CHECK (days_left >= 0),
            CONSTRAINT llm_credit_readings_ok_is_complete CHECK (
                outcome <> 'ok' OR (
                    key_usage_micro_usd IS NOT NULL
                    AND account_purchased_micro_usd IS NOT NULL
                    AND account_used_micro_usd IS NOT NULL
                    AND remaining_micro_usd IS NOT NULL
                    AND binding IS NOT NULL
                    AND pace_micro_usd_per_day IS NOT NULL
                    AND pace_basis IS NOT NULL
                )
            ),
            CONSTRAINT llm_credit_readings_unreadable_is_empty CHECK (
                outcome <> 'unreadable' OR (
                    key_limit_micro_usd IS NULL AND key_remaining_micro_usd IS NULL
                    AND key_usage_micro_usd IS NULL AND account_purchased_micro_usd IS NULL
                    AND account_used_micro_usd IS NULL AND remaining_micro_usd IS NULL
                    AND binding IS NULL AND pace_micro_usd_per_day IS NULL
                    AND pace_basis IS NULL AND days_left IS NULL AND account_ref IS NULL
                )
            ),
            CONSTRAINT llm_credit_readings_key_limit_pairs CHECK (
                (key_limit_micro_usd IS NULL) = (key_remaining_micro_usd IS NULL)
            )
        )
        """
    )
    # The pace's question and the page's: this key's readings, newest first.
    op.execute(
        "CREATE INDEX llm_credit_readings_key_recent_idx "
        "ON llm_credit_readings (user_id, read_at DESC)"
    )
    # The retention delete.
    op.execute("CREATE INDEX llm_credit_readings_read_at_idx ON llm_credit_readings (read_at)")
    op.execute(
        f"""
        CREATE TABLE llm_credit_warnings (
            id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id              uuid REFERENCES users (id) ON DELETE CASCADE,
            level                smallint NOT NULL
                CONSTRAINT llm_credit_warnings_level_check
                CHECK (level IN ({", ".join(str(level) for level in LEVELS)})),
            binding              text NOT NULL
                CONSTRAINT llm_credit_warnings_binding_check
                CHECK (binding IN ({_sql_list(BINDING_LIMITS)})),
            account_ref          text
                CONSTRAINT llm_credit_warnings_account_ref_check
                CHECK (account_ref ~ '^[0-9a-f]{{64}}$'),
            remaining_micro_usd  bigint NOT NULL,
            days_left            numeric(10, 2) CHECK (days_left >= 0),
            opened_at            timestamptz NOT NULL DEFAULT now(),
            closed_at            timestamptz,
            CONSTRAINT llm_credit_warnings_closes_after_it_opens
                CHECK (closed_at IS NULL OR closed_at >= opened_at)
        )
        """
    )
    # One open warning a key and level: a second reading at the same level finds this one.
    op.execute(
        "CREATE UNIQUE INDEX llm_credit_warnings_one_open "
        "ON llm_credit_warnings (user_id, level) NULLS NOT DISTINCT WHERE closed_at IS NULL"
    )
    _ref_kinds(REF_KINDS)
    _kinds(KINDS)


def downgrade() -> None:
    op.execute("DELETE FROM notifications WHERE ref_kind = 'credit_warning'")
    _ref_kinds(PREVIOUS_REF_KINDS)
    op.execute("DELETE FROM runs WHERE kind = 'credit_watch'")
    _kinds(PREVIOUS_KINDS)
    op.execute("DROP TABLE llm_credit_warnings")
    op.execute("DROP TABLE llm_credit_readings")


def _ref_kinds(values: tuple[str, ...]) -> None:
    op.execute("ALTER TABLE notifications DROP CONSTRAINT notifications_ref_kind_check")
    op.execute(
        "ALTER TABLE notifications ADD CONSTRAINT notifications_ref_kind_check "
        f"CHECK (ref_kind IN ({_sql_list(values)}))"
    )


def _kinds(values: tuple[str, ...]) -> None:
    op.execute("ALTER TABLE runs DROP CONSTRAINT IF EXISTS runs_kind_check")
    op.execute(
        f"ALTER TABLE runs ADD CONSTRAINT runs_kind_check CHECK (kind IN ({_sql_list(values)}))"
    )
