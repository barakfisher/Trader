"""Provider refusals: no stored error keeps the provider's body; a refusal has a name (D443-D446).

Read on production 2026-12-03: 127 rows still held OpenRouter's error body,
which names the key's management address and what the key has spent - 9 scans'
`error` (shown on the agent's page and in the account export), those 9 attempts'
`runs.stats.error`, 67 `llm_calls.error` (the Admin page) and 42 research
ratings' `problems`. All were the 403 "Key limit exceeded" of 2026-11-25..27.

- **The stored bodies are rewritten** (D443). An error of the form `HTTP <n>:
  <body>` keeps what comes before the body and its status, and the body becomes
  fixed words: a body that names a key limit or a budget becomes `no credit left
  (<limit> limit)`, the words a credit refusal is stored with since #410; any
  other becomes `the provider returned an error`. Only a body is touched: it
  starts with `{`, `[` or `<`, as OpenRouter's JSON and a gateway's HTML do. The
  rewrite cannot be undone, and the downgrade leaves the rewritten text as it is.
- **`provider_refused`** joins a scan's outcomes (D444): a key the provider does
  not accept, or a request it will not serve, ended the scan. Like the other
  refusals, a re-check that ends with it reached no answer and does not use the
  proposal's one re-check up (D213), so `agent_scans_one_refresh` is rebuilt.
- **`notifications.ref_kind` gains `research`** (D446): the message that a
  scheduled research run stopped for a reason the user has to act on, pointing
  at the attempt's `runs` row. The digest counts it apart from a scan that gave
  up.

The downgrade refuses while a `provider_refused` scan exists (0093 cannot name
it) and deletes the `research` notices, which are reports.

Revision ID: 0094_provider_refusals
Revises: 0093_credit_warnings
"""

from alembic import op

revision = "0094_provider_refusals"
down_revision = "0093_credit_warnings"
branch_labels = None
depends_on = None

#: 0092's scan outcomes; code Literals are tested against `SCAN_OUTCOMES`.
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
    "no_credit",
)
SCAN_OUTCOMES = (*PREVIOUS_SCAN_OUTCOMES, "provider_refused")

#: 0092's re-checks that reached no answer; `recheck.UNANSWERED_OUTCOMES` is tested against these.
PREVIOUS_UNANSWERED_OUTCOMES = (
    "failed",
    "budget_reached",
    "cap_reached",
    "own_key_failed",
    "own_key_required",
    "no_credit",
)
UNANSWERED_OUTCOMES = (*PREVIOUS_UNANSWERED_OUTCOMES, "provider_refused")

#: 0093's notification referents.
PREVIOUS_REF_KINDS = (
    "observation",
    "proposal",
    "narration",
    "model_fallback",
    "run",
    "open_approval",
    "credit_outage",
    "credit_restored",
    "credit_warning",
)
REF_KINDS = (*PREVIOUS_REF_KINDS, "research")

#: Where a body begins after `HTTP <n>: ` (the chat client) or `returned <n>: `
#: (the embedder, whose error reaches a scan through a tool call): JSON, a JSON
#: list, or HTML.
_BODY = r"(HTTP|returned) ([0-9]{3}): [\{\[<].*$"

#: The rewrite of one stored error. A function for the session only (`pg_temp`),
#: so the four tables share one rule and nothing of it outlives the migration.
_SCRUB = rf"""
CREATE FUNCTION pg_temp.scrub_provider_body(message text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN message IS NULL OR message !~ '{_BODY}' THEN message
        WHEN message ~* 'key limit[^"]*exceeded'
            THEN regexp_replace(message, '{_BODY}', '\1 \2: no credit left (key limit)')
        WHEN message ~* 'budget[^"]*exceeded'
            THEN regexp_replace(message, '{_BODY}', '\1 \2: no credit left (workspace limit)')
        WHEN message ~ '(HTTP|returned) 402: '
            THEN regexp_replace(message, '{_BODY}', '\1 \2: no credit left (account limit)')
        ELSE regexp_replace(message, '{_BODY}', '\1 \2: the provider returned an error')
    END
$$
"""


def _sql_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    _scrub()
    _outcomes(SCAN_OUTCOMES)
    _one_refresh(UNANSWERED_OUTCOMES)
    _ref_kinds(REF_KINDS)


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM agent_scans WHERE outcome = 'provider_refused') THEN
                RAISE EXCEPTION 'provider_refused rows exist; 0093 cannot name them';
            END IF;
        END
        $$
        """
    )
    op.execute("DELETE FROM notifications WHERE ref_kind = 'research'")
    _ref_kinds(PREVIOUS_REF_KINDS)
    _one_refresh(PREVIOUS_UNANSWERED_OUTCOMES)
    _outcomes(PREVIOUS_SCAN_OUTCOMES)


#: The rewrite, statement by statement; a test runs the same statements over rows at head.
SCRUB_STATEMENTS = (
    _SCRUB,
    f"UPDATE agent_scans SET error = pg_temp.scrub_provider_body(error) WHERE error ~ '{_BODY}'",
    f"UPDATE llm_calls SET error = pg_temp.scrub_provider_body(error) WHERE error ~ '{_BODY}'",
    f"""
    UPDATE runs
       SET stats = jsonb_set(stats, '{{error}}',
                             to_jsonb(pg_temp.scrub_provider_body(stats->>'error')))
     WHERE jsonb_typeof(stats->'error') = 'string' AND stats->>'error' ~ '{_BODY}'
    """,
    """
    UPDATE research_ratings r
       SET problems = (
             SELECT jsonb_agg(
                      CASE WHEN jsonb_typeof(p.value) = 'string'
                           THEN to_jsonb(pg_temp.scrub_provider_body(p.value #>> '{}'))
                           ELSE p.value END
                      ORDER BY p.ordinality)
               FROM jsonb_array_elements(r.problems) WITH ORDINALITY AS p(value, ordinality))
     WHERE jsonb_typeof(r.problems) = 'array'
       AND jsonb_array_length(r.problems) > 0
       AND r.problems::text ~ '(HTTP|returned) [0-9]{3}: '
    """,
    "DROP FUNCTION pg_temp.scrub_provider_body(text)",
)


def _scrub() -> None:
    for statement in SCRUB_STATEMENTS:
        op.execute(statement)


def _outcomes(scans: tuple[str, ...]) -> None:
    op.execute("ALTER TABLE agent_scans DROP CONSTRAINT agent_scans_outcome_check")
    op.execute(
        "ALTER TABLE agent_scans ADD CONSTRAINT agent_scans_outcome_check "
        f"CHECK (outcome IN ({_sql_list(scans)}))"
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
