"""Credit outages: a refusal for lack of credit has a name, a record and a notice (D435-D437).

Found on production 2026-12-02: OpenRouter refused every call from 2026-11-25
21:19 UTC for two days ("Key limit exceeded (total limit)", HTTP 403). Only 402
was read as "no credit", and only on a user's own key, so 67 calls were
recorded as an ordinary provider error, nine scans as `failed`, and the first
Telegram message came 43 hours later and said only that a model call had failed.

- **`llm_credit_outages`**: one row per stretch of refusals for credit on one
  key (`app/llm/credit_outage.py`). `user_id` NULL is the installation's key,
  set is that user's own key; `limit_kind` is which limit the provider named.
  It opens with the first refused call and `ended_at` is set by the first call
  the provider answers. One open outage a key, by a partial unique index
  (`NULLS NOT DISTINCT`, so the installation's NULL counts as one key).
- **`no_credit`** joins the outcomes of a scan and of an assistant reply. Like
  the other refusals, a re-check that ends with it reached no answer and does
  not use the proposal's one re-check up (D213), so `agent_scans_one_refresh`
  is rebuilt without it.
- **`notifications.ref_kind`** gains `credit_outage` and `credit_restored`: the
  message that an outage started and the one that it ended, each pointing at
  the outage's row.
- **`user_llm_keys.failure` loses `no_credit`** (D437). A key that is out of
  credit is no longer marked failed: its next call simply tries again, so a
  top-up is enough. A key marked that way before this migration is made valid
  again; if it is still out of credit its next call opens an outage.

The downgrade refuses while any `no_credit` scan or reply exists (0091 cannot
name them). It deletes the two kinds of notification row and drops the outages:
both are reports, and an outage still under way is found again by its next
refused call.

Revision ID: 0092_credit_outages
Revises: 0091_telegram_proposal_messages
"""

from alembic import op

revision = "0092_credit_outages"
down_revision = "0091_telegram_proposal_messages"
branch_labels = None
depends_on = None

#: Which limit the provider named; `app.llm.base.CreditLimit` is tested against these.
CREDIT_LIMITS = ("account", "key", "workspace")

#: 0068's scan outcomes; code Literals are tested against `SCAN_OUTCOMES`.
PREVIOUS_SCAN_OUTCOMES = (
    "trade",
    "no_trade",
    "invalid_answer",
    "budget_reached",
    "step_limit",
    "failed",
    "rule_rejected",
    "cap_reached",
    "own_key_failed",
    "own_key_required",
)
SCAN_OUTCOMES = (*PREVIOUS_SCAN_OUTCOMES, "no_credit")

#: 0068's reply outcomes; code Literals are tested against `REPLY_OUTCOMES`.
PREVIOUS_REPLY_OUTCOMES = (
    "answer",
    "decline",
    "clarify",
    "failed",
    "budget_reached",
    "no_model",
    "cap_reached",
    "own_key_failed",
    "own_key_required",
)
REPLY_OUTCOMES = (*PREVIOUS_REPLY_OUTCOMES, "no_credit")

#: 0068's re-checks that reached no answer; `recheck.UNANSWERED_OUTCOMES` is tested against these.
PREVIOUS_UNANSWERED_OUTCOMES = (
    "failed",
    "budget_reached",
    "cap_reached",
    "own_key_failed",
    "own_key_required",
)
UNANSWERED_OUTCOMES = (*PREVIOUS_UNANSWERED_OUTCOMES, "no_credit")

#: 0087's notification referents.
PREVIOUS_REF_KINDS = (
    "observation",
    "proposal",
    "narration",
    "model_fallback",
    "run",
    "open_approval",
)
REF_KINDS = (*PREVIOUS_REF_KINDS, "credit_outage", "credit_restored")

#: 0065's reasons a saved key is marked failed; `own_key.KeyFailure` is tested against
#: `KEY_FAILURES`.
PREVIOUS_KEY_FAILURES = ("rejected", "no_credit")
KEY_FAILURES = ("rejected",)


def _sql_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE llm_credit_outages (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id     uuid REFERENCES users (id) ON DELETE CASCADE,
            limit_kind  text NOT NULL
                CONSTRAINT llm_credit_outages_limit_kind_check
                CHECK (limit_kind IN ({_sql_list(CREDIT_LIMITS)})),
            started_at  timestamptz NOT NULL DEFAULT now(),
            ended_at    timestamptz,
            CONSTRAINT llm_credit_outages_ends_after_it_starts
                CHECK (ended_at IS NULL OR ended_at >= started_at)
        )
        """
    )
    # One open outage a key: the insert of a second refusal conflicts here.
    op.execute(
        "CREATE UNIQUE INDEX llm_credit_outages_one_open ON llm_credit_outages (user_id) "
        "NULLS NOT DISTINCT WHERE ended_at IS NULL"
    )
    # The orchestrator's question after an outage ends: which were announced.
    op.execute("CREATE INDEX llm_credit_outages_recent_idx ON llm_credit_outages (started_at DESC)")
    _outcomes(SCAN_OUTCOMES, REPLY_OUTCOMES)
    _one_refresh(UNANSWERED_OUTCOMES)
    _ref_kinds(REF_KINDS)
    op.execute(
        "UPDATE user_llm_keys SET status = 'valid', failure = NULL, failed_at = NULL "
        "WHERE failure = 'no_credit'"
    )
    _key_failures(KEY_FAILURES)


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM agent_scans WHERE outcome = 'no_credit')
               OR EXISTS (SELECT 1 FROM assistant_messages WHERE outcome = 'no_credit') THEN
                RAISE EXCEPTION 'no_credit rows exist; 0091 cannot name them';
            END IF;
        END
        $$
        """
    )
    _key_failures(PREVIOUS_KEY_FAILURES)
    op.execute("DELETE FROM notifications WHERE ref_kind IN ('credit_outage', 'credit_restored')")
    _ref_kinds(PREVIOUS_REF_KINDS)
    _one_refresh(PREVIOUS_UNANSWERED_OUTCOMES)
    _outcomes(PREVIOUS_SCAN_OUTCOMES, PREVIOUS_REPLY_OUTCOMES)
    op.execute("DROP TABLE llm_credit_outages")


def _outcomes(scans: tuple[str, ...], replies: tuple[str, ...]) -> None:
    op.execute("ALTER TABLE agent_scans DROP CONSTRAINT agent_scans_outcome_check")
    op.execute(
        "ALTER TABLE agent_scans ADD CONSTRAINT agent_scans_outcome_check "
        f"CHECK (outcome IN ({_sql_list(scans)}))"
    )
    op.execute("ALTER TABLE assistant_messages DROP CONSTRAINT assistant_messages_outcome_check")
    op.execute(
        "ALTER TABLE assistant_messages ADD CONSTRAINT assistant_messages_outcome_check "
        f"CHECK (outcome IN ({_sql_list(replies)}))"
    )


def _one_refresh(unanswered: tuple[str, ...]) -> None:
    op.execute("DROP INDEX agent_scans_one_refresh")
    op.execute(
        "CREATE UNIQUE INDEX agent_scans_one_refresh ON agent_scans (refreshes_proposal_id) "
        f"WHERE outcome IS NULL OR outcome NOT IN ({_sql_list(unanswered)})"
    )


def _ref_kinds(values: tuple[str, ...]) -> None:
    op.execute("ALTER TABLE notifications DROP CONSTRAINT notifications_ref_kind_check")
    op.execute(
        "ALTER TABLE notifications ADD CONSTRAINT notifications_ref_kind_check "
        f"CHECK (ref_kind IN ({_sql_list(values)}))"
    )


def _key_failures(values: tuple[str, ...]) -> None:
    op.execute("ALTER TABLE user_llm_keys DROP CONSTRAINT user_llm_keys_failure_check")
    op.execute(
        "ALTER TABLE user_llm_keys ADD CONSTRAINT user_llm_keys_failure_check "
        f"CHECK (failure IN ({_sql_list(values)}))"
    )
