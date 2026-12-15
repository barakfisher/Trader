"""`company_fundamentals`: statements from SEC, fetched on demand and kept a day (phase E).

One row per ticker an agent or the assistant asked `get_fundamentals` about:

- **`statements`** is what `app/fundamentals/statements.py` mapped from the
  company's `companyfacts` - fiscal years and 10-Q periods, each figure with
  its tags, dates and filing. Not the raw file (median 3.1 MB): only what the
  mapping read, a few kilobytes.
- **`status`** says what the last fetch found: `ok`, or `no_company` (SEC
  lists no company under the ticker: a fund, a foreign listing) or `no_facts`
  (the company files no XBRL). A miss is kept like a hit, so a ticker SEC does
  not know is not looked up again on every call.
- **`mapping_version`**: a row mapped by an older rule is stale whatever its age.
- **`fetched_at`**: fresh for a day (`FRESH_FOR`, the user's choice 2026-12-15);
  after that the next call fetches again, and keeps answering from this row,
  with its date, when SEC cannot be reached.

**No `user_id`** (D406's reason): these are public filings, the installation's
like `instruments` and `upcoming_listings`; no account owns or changes them,
and guideline 5 is for user-owned tables. **Keyed by ticker**, not instrument:
the assistant may ask about a symbol the app has never stored.

Downgrade drops the table: a cache, refilled from SEC on the next call.

Revision ID: 0095_company_fundamentals
Revises: 0094_provider_refusals
"""

from alembic import op

revision = "0095_company_fundamentals"
down_revision = "0094_provider_refusals"
branch_labels = None
depends_on = None

#: `app/fundamentals/store.py` STATUSES.
STATUSES = ("ok", "no_company", "no_facts")


def upgrade() -> None:
    statuses = ", ".join(f"'{status}'" for status in STATUSES)
    op.execute(
        f"""
        CREATE TABLE company_fundamentals (
            symbol          text PRIMARY KEY CHECK (symbol ~ '^[A-Z0-9][A-Z0-9.^-]{{0,19}}$'),
            provider        text NOT NULL CHECK (length(provider) <= 40),
            status          text NOT NULL CHECK (status IN ({statuses})),
            company_id      text CHECK (company_id ~ '^[0-9]{{10}}$'),
            company_name    text CHECK (length(company_name) <= 300),
            statements      jsonb,
            mapping_version text NOT NULL CHECK (length(mapping_version) <= 40),
            fetched_at      timestamptz NOT NULL,
            CHECK ((status = 'ok') = (statements IS NOT NULL)),
            CHECK (status = 'no_company' OR company_id IS NOT NULL)
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE company_fundamentals")
