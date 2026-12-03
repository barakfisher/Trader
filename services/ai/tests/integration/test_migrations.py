"""Every migration, down to base and back up, over rows that exercise its CHECKs.

CI's other jobs migrate an *empty* database, which proves the SQL parses and
nothing else. Both migration bugs that cost real time were invisible there:
0006 retyped `runs_kind_check` and dropped a value, so every database holding a
backfill run refused it; 0021's downgrade relabelled rows while the CHECK it was
about to drop still stood. A constraint is exercised only by data.

So: upgrade an empty database to head, load `seed_head.sql`, and walk down one
revision at a time to base. **Each step is a round trip over data**: down one,
back up over whatever rows that downgrade left, and down again. Walking down
alone tests only downgrades, and 0006's fault was in an *upgrade* meeting a
`backfill` row that 0005 had legitimately written. The seed must contain every
value any CHECK enumerates at head - checked here from `pg_constraint`, so a
migration that adds a value cannot pass until a row carries it down the chain.
"""

from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine

from tests.integration.conftest import SERVICE_DIR, alembic, current_revision, reset_schema

SEED = Path(__file__).with_name("seed_head.sql")

#: Downgrades that refuse, on purpose, to discard data - and what an operator
#: would do to proceed. A refusal not listed here is a failure; one listed here
#: that stops happening fails too, so the list cannot go stale.
KNOWN_REFUSALS: dict[str, tuple[str, str]] = {
    # Revoked intents are the audit of an undo. 0013's schema has nowhere to
    # keep them, so 0014 refuses rather than drop them silently.
    "0014_intent_revocation": (
        "intents holds revoked rows; downgrading would discard them",
        "DELETE FROM intents WHERE revoked_at IS NOT NULL",
    ),
    # The admin audit cannot be deleted while its triggers stand, so clearing
    # it takes the deliberate DDL act the error names (decision 84).
    "0026_admin_audit": (
        "admin_audit holds rows; downgrading would discard the audit",
        "ALTER TABLE admin_audit DISABLE TRIGGER USER; DELETE FROM admin_audit",
    ),
    # Removing `agent_id` would fold a simulated agent's rows into the real
    # portfolio, so 0036 refuses while one exists.
    "0036_agents": (
        "agents holds non-primary agents",
        "DELETE FROM observations WHERE agent_id IN (SELECT id FROM agents WHERE NOT is_primary); "
        "DELETE FROM agents WHERE NOT is_primary",
    ),
    # Fills and top-ups are the ledger's history (D23); opening deposits are
    # re-derived from budgets, so only the other two block the downgrade.
    "0040_ledger": (
        "the ledger holds fills or top-ups",
        "ALTER TABLE cash_movements DISABLE TRIGGER USER; ALTER TABLE fills DISABLE TRIGGER USER; "
        "DELETE FROM cash_movements WHERE kind <> 'opening_deposit'; DELETE FROM fills",
    ),
    # A withdrawal, income or a charge is a kind 0078 has no name for, and a
    # primary's deposits and corrections mean something else there, so 0080
    # refuses rather than discard or miscount the real portfolio's movements.
    "0080_cash_movement_kinds": (
        "cash movements of a named kind exist",
        "ALTER TABLE cash_movements DISABLE TRIGGER USER; "
        "DELETE FROM cash_movements WHERE kind IN ('withdrawal', 'income', 'charge') "
        "OR (kind IN ('top_up', 'adjustment') "
        "AND agent_id IN (SELECT id FROM agents WHERE is_primary)); "
        "ALTER TABLE cash_movements ENABLE TRIGGER USER;",
    ),
    # A real portfolio's fills and movements are real trades (D328): 0040's
    # triggers would refuse them, so 0078 refuses rather than discard them.
    "0078_primary_ledger": (
        "a real portfolio has a cash ledger",
        "ALTER TABLE cash_movements DISABLE TRIGGER USER; ALTER TABLE fills DISABLE TRIGGER USER; "
        "DELETE FROM cash_movements WHERE agent_id IN (SELECT id FROM agents WHERE is_primary); "
        "DELETE FROM fills WHERE agent_id IN (SELECT id FROM agents WHERE is_primary); "
        "DELETE FROM agent_cash WHERE agent_id IN (SELECT id FROM agents WHERE is_primary); "
        "ALTER TABLE cash_movements ENABLE TRIGGER USER; ALTER TABLE fills ENABLE TRIGGER USER; "
        "UPDATE agents SET budget_minor = NULL, opening_holdings_cost_minor = NULL "
        "WHERE is_primary",
    ),
    # A rule_rejected scan is a record of what an agent tried; 0056's outcomes
    # cannot name it, so 0057 refuses rather than relabel it.
    "0057_agent_mandate": (
        "agent_scans holds rule_rejected scans",
        "DELETE FROM agent_scans WHERE outcome = 'rule_rejected'",
    ),
    # A cap_reached scan or reply resets on a different day than budget_reached;
    # 0063 cannot name it, so 0064 refuses rather than relabel it.
    "0064_monthly_cap": (
        "cap_reached rows exist",
        "DELETE FROM agent_scans WHERE outcome = 'cap_reached'; "
        "DELETE FROM assistant_messages WHERE outcome = 'cap_reached'",
    ),
    # 0064 cannot tell an own-key call from the installation's and would count
    # it against the cap, and has nowhere to keep a saved key (D206).
    "0065_own_llm_keys": (
        "own-key rows exist",
        "DELETE FROM llm_calls WHERE paid_by = 'own_key'; "
        "DELETE FROM agent_scans WHERE outcome = 'own_key_failed'; "
        "DELETE FROM assistant_messages WHERE outcome = 'own_key_failed'; "
        "DELETE FROM user_llm_keys",
    ),
    # A refusal for want of a key has no name in 0067's outcomes (D245).
    "0068_own_key_only": (
        "own_key_required rows exist",
        "DELETE FROM agent_scans WHERE outcome = 'own_key_required'; "
        "DELETE FROM assistant_messages WHERE outcome = 'own_key_required'",
    ),
    # A refusal for lack of credit has no name in 0091's outcomes (D436).
    "0092_credit_outages": (
        "no_credit rows exist",
        "DELETE FROM agent_scans WHERE outcome = 'no_credit'; "
        "DELETE FROM assistant_messages WHERE outcome = 'no_credit'",
    ),
    # A refusal that is not about credit has no name in 0093's outcomes (D444).
    "0094_provider_refusals": (
        "provider_refused rows exist",
        "DELETE FROM agent_scans WHERE outcome = 'provider_refused'",
    ),
    # A re-check names the proposal it was for; 0065's triggers cannot (D212).
    "0066_proposal_refresh": (
        "agent_scans holds re-checks",
        "DELETE FROM agent_scans WHERE trigger = 'refresh'",
    ),
    # D393's proposals from Ask: 0085's trigger refuses them.
    "0086_assistant_proposal": (
        "assistant proposals exist",
        "DELETE FROM proposals WHERE kind = 'assistant'",
    ),
    # D392's rating words and research proposals: 0084's CHECK and trigger refuse them.
    "0085_research_advice": (
        "research ratings use D392",
        "DELETE FROM proposals WHERE kind = 'research'; "
        "DELETE FROM research_ratings WHERE rating NOT IN ('bullish', 'bearish', 'neutral')",
    ),
    # Research calls are the agent's spend records (D254); 0069 cannot name them.
    "0070_holding_research": (
        "llm_calls holds research calls",
        "DELETE FROM llm_calls WHERE purpose = 'research'",
    ),
    # A check's calls are spend records; relabelling them as scans would put
    # them in the scan averages, so 0059 refuses.
    "0059_mandate_check": (
        "llm_calls holds mandate_check calls",
        "DELETE FROM llm_calls WHERE purpose = 'mandate_check'",
    ),
    # 0041's `agent` column names only narration and ask; a scan's call has no value there.
    "0042_agent_scan_inputs": (
        "llm_calls holds agent_scan calls",
        "DELETE FROM llm_calls WHERE purpose = 'agent_scan'",
    ),
    # A trade proposal without its scan is what 0044's CHECK forbids, so the
    # downgrade refuses; clearing it takes the agent's fills with it (D23).
    "0044_trade_proposals": (
        "proposals holds trade proposals",
        "ALTER TABLE cash_movements DISABLE TRIGGER USER; ALTER TABLE fills DISABLE TRIGGER USER; "
        "DELETE FROM cash_movements WHERE fill_id IN "
        "(SELECT id FROM fills WHERE proposal_id IS NOT NULL); "
        "DELETE FROM fills WHERE proposal_id IS NOT NULL; "
        "ALTER TABLE cash_movements ENABLE TRIGGER USER; ALTER TABLE fills ENABLE TRIGGER USER; "
        "DELETE FROM proposals WHERE kind IN ('buy', 'sell')",
    ),
    # A reset's backup is the only copy of what it erased (task 18).
    "0045_account_reset": (
        "account_resets holds backups",
        "DELETE FROM account_resets",
    ),
    # 0057 has no status, so a disabled or rejected user would silently become
    # an ordinary one; letting them in takes a deliberate act (D160).
    "0058_user_accounts": (
        "users holds users who are not active",
        "UPDATE users SET status = 'active', llm_cap_micro_usd = coalesce(llm_cap_micro_usd, 0) "
        "WHERE status <> 'active'",
    ),
}

#: Columns of a one-row table (`installation_settings`, `CHECK (id)`): the row
#: holds one value at a time, so no seed can carry every value down the chain.
#: The seed sets the value the downgrade has to handle - `closed`, which 0074's
#: downgrade keeps closed - and the others are the default or set by the admin.
SINGLE_ROW_COLUMNS: frozenset[tuple[str, str]] = frozenset(
    {("installation_settings", "signup_mode")}
)

#: `col = ANY (ARRAY['a'::text, 'b'::text])` as `pg_get_constraintdef` prints it.
_ENUMERATION = re.compile(r"\(?(\w+)\)? = ANY \(ARRAY\[([^\]]*)\]")
_VALUE = re.compile(r"'([^']*)'")


def _enumerated_values(engine: Engine) -> set[tuple[str, str, str]]:
    """(table, column, value) for every value a table CHECK enumerates."""
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                """
                SELECT conrelid::regclass::text AS table_name,
                       pg_get_constraintdef(oid) AS definition
                  FROM pg_constraint
                 WHERE contype = 'c' AND conrelid <> 0
                """
            )
        ).all()
    found: set[tuple[str, str, str]] = set()
    for row in rows:
        for column, values in _ENUMERATION.findall(row.definition):
            found |= {(row.table_name, column, value) for value in _VALUE.findall(values)}
    return found


def _load_seed(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql(SEED.read_text())


def test_the_seed_covers_every_enumerated_value(migrated: Engine) -> None:
    _load_seed(migrated)
    enumerated = _enumerated_values(migrated)
    assert len(enumerated) > 50, "the constraint parser found almost nothing - check the regex"

    missing = []
    with migrated.connect() as connection:
        for table, column, value in sorted(enumerated):
            if (table, column) in SINGLE_ROW_COLUMNS:
                continue
            present = connection.execute(
                text(f'SELECT EXISTS (SELECT 1 FROM "{table}" WHERE "{column}" = :value)'),
                {"value": value},
            ).scalar()
            if not present:
                missing.append(f"{table}.{column} = {value!r}")
    assert not missing, (
        "seed_head.sql has no row for these enumerated values, so no downgrade is tested "
        "against them: " + ", ".join(missing)
    )


def test_every_migration_steps_down_to_base_over_data_and_back(
    engine: Engine, database_url: str
) -> None:
    reset_schema(engine)
    result = alembic(database_url, "upgrade", "head")
    assert result.returncode == 0, result.stderr
    head = current_revision(engine)
    _load_seed(engine)

    visited: list[str] = []
    refused: set[str] = set()
    while (revision := current_revision(engine)) is not None:
        step = alembic(database_url, "downgrade", "-1")
        if step.returncode != 0 and revision not in refused:
            known = KNOWN_REFUSALS.get(revision)
            assert known is not None and known[0] in step.stderr, (
                f"downgrade from {revision} failed over seeded rows:\n{step.stderr[-2000:]}"
            )
            refused.add(revision)
            with engine.begin() as connection:
                connection.execute(text(known[1]))
            step = alembic(database_url, "downgrade", "-1")
            assert step.returncode == 0, (
                f"downgrade from {revision} still failed after its refusal was cleared:\n"
                f"{step.stderr[-2000:]}"
            )
        assert step.returncode == 0, f"downgrade from {revision} failed:\n{step.stderr[-2000:]}"

        # Back up over the rows the downgrade left - the older schema's own data.
        again = alembic(database_url, "upgrade", "+1")
        assert again.returncode == 0, (
            f"upgrading to {revision} failed over rows the previous revision holds:\n"
            f"{again.stderr[-2000:]}"
        )
        assert current_revision(engine) == revision
        down = alembic(database_url, "downgrade", "-1")
        assert down.returncode == 0, (
            f"downgrade from {revision} failed on its second pass:\n{down.stderr[-2000:]}"
        )
        visited.append(revision)
        assert len(visited) <= 200, "the downgrade loop is not converging"

    migrations = len(list((SERVICE_DIR / "alembic" / "versions").glob("[0-9]*.py")))
    assert len(visited) == migrations, f"walked {len(visited)} of {migrations} revisions"
    assert refused == set(KNOWN_REFUSALS), (
        f"refusals listed but never raised: {sorted(set(KNOWN_REFUSALS) - refused)} - "
        "remove them from KNOWN_REFUSALS if the downgrade no longer refuses"
    )

    result = alembic(database_url, "upgrade", "head")
    assert result.returncode == 0, result.stderr
    assert current_revision(engine) == head
