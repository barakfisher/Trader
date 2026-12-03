"""0094 rewrites every stored provider body, in the four places production held one (D443).

The rows carry the bodies as production stored them on 2026-11-27 (the address
and the spend are stand-ins): a scan's error, its attempt's `runs.stats.error`,
a call's error and a research rating's problem. After the rewrite none of them
holds any of the body, each keeps its status, and an error that never held a
body is left as it was.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

from sqlalchemy import text
from sqlalchemy.engine import Engine

from tests.integration.conftest import alembic, reset_schema

VERSIONS = Path(__file__).parents[2] / "alembic" / "versions"
SEED = Path(__file__).with_name("seed_head.sql")
ADDRESS = "https://openrouter.ai/settings/keys"
#: How the embedder's error read before D443 (`openrouter_embedder.py`).
EMBEDDER_PREFIX = "EmbeddingError: openai/text-embedding-3-small: embeddings endpoint returned "

KEY_LIMIT_BODY = json.dumps(
    {
        "error": {
            "message": f"Key limit exceeded (total limit). Manage it using {ADDRESS}. "
            "$10.04 of $10.00 used; does not reset.",
            "code": 403,
        }
    }
)
OTHER_BODY = json.dumps({"error": {"message": f"Forbidden. See {ADDRESS}", "code": 403}})
UNTOUCHED = "LLMRequestError: openrouter: HTTP 503: the provider had a fault"


def _migration() -> ModuleType:
    path = VERSIONS / "0094_provider_refusals.py"
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _at_head_with_bodies(engine: Engine, database_url: str) -> None:
    reset_schema(engine)
    result = alembic(database_url, "upgrade", "head")
    assert result.returncode == 0, result.stderr
    with engine.begin() as connection:
        connection.exec_driver_sql(SEED.read_text())
        connection.execute(
            text("UPDATE agent_scans SET error = :credit WHERE outcome = 'failed'"),
            {"credit": f"LLMRequestError: openrouter: HTTP 403: {KEY_LIMIT_BODY}"},
        )
        connection.execute(
            text("UPDATE agent_scans SET error = :embedder WHERE outcome = 'provider_refused'"),
            {"embedder": f"{EMBEDDER_PREFIX}403: {KEY_LIMIT_BODY}"},
        )
        connection.execute(
            text("UPDATE agent_scans SET error = :untouched WHERE outcome = 'own_key_failed'"),
            {"untouched": UNTOUCHED},
        )
        connection.execute(
            text("UPDATE llm_calls SET error = :other WHERE id = (SELECT min(id) FROM llm_calls)"),
            {"other": f"openrouter: HTTP 403: {OTHER_BODY}"},
        )
        connection.execute(
            text(
                "UPDATE runs SET stats = CAST(:stats AS jsonb) "
                "WHERE id = (SELECT min(id::text)::uuid FROM runs)"
            ),
            {
                "stats": json.dumps(
                    {"cause": "scan_failed", "error": f"x: HTTP 403: {KEY_LIMIT_BODY}"}
                )
            },
        )
        connection.execute(
            text(
                "UPDATE research_ratings SET problems = CAST(:problems AS jsonb) "
                "WHERE id = (SELECT min(id::text)::uuid FROM research_ratings)"
            ),
            {
                "problems": json.dumps(
                    [f"the model call failed: openrouter: HTTP 402: {OTHER_BODY}", "kept"]
                )
            },
        )


def _scrub(engine: Engine) -> None:
    with engine.begin() as connection:
        for statement in _migration().SCRUB_STATEMENTS:
            connection.exec_driver_sql(statement)


def test_no_stored_row_keeps_any_of_the_body_and_each_keeps_its_status(
    engine: Engine, database_url: str
) -> None:
    _at_head_with_bodies(engine, database_url)
    _scrub(engine)
    with engine.connect() as connection:
        left = connection.execute(
            text(
                """
                SELECT (SELECT count(*) FROM agent_scans WHERE error ~ 'openrouter.ai|Manage it')
                     + (SELECT count(*) FROM llm_calls WHERE error ~ 'openrouter.ai|Forbidden')
                     + (SELECT count(*) FROM runs WHERE stats::text ~ 'openrouter.ai|Manage it')
                     + (SELECT count(*) FROM research_ratings
                         WHERE problems::text ~ 'openrouter.ai|Forbidden')
                """
            )
        ).scalar_one()
        scan = connection.execute(
            text("SELECT error FROM agent_scans WHERE outcome = 'failed'")
        ).scalar_one()
        embedder = connection.execute(
            text("SELECT error FROM agent_scans WHERE outcome = 'provider_refused'")
        ).scalar_one()
        untouched = connection.execute(
            text("SELECT error FROM agent_scans WHERE outcome = 'own_key_failed'")
        ).scalar_one()
        call = connection.execute(
            text("SELECT error FROM llm_calls WHERE id = (SELECT min(id) FROM llm_calls)")
        ).scalar_one()
        run = connection.execute(
            text("SELECT stats FROM runs WHERE id = (SELECT min(id::text)::uuid FROM runs)")
        ).scalar_one()
        problems = connection.execute(
            text(
                "SELECT problems FROM research_ratings "
                "WHERE id = (SELECT min(id::text)::uuid FROM research_ratings)"
            )
        ).scalar_one()
    assert left == 0
    # A credit refusal reads as one does since #410.
    assert scan == "LLMRequestError: openrouter: HTTP 403: no credit left (key limit)"
    # The embedder's form, which a scan stores when a tool call's embedding fails.
    assert embedder == f"{EMBEDDER_PREFIX}403: no credit left (key limit)"
    assert run == {"cause": "scan_failed", "error": "x: HTTP 403: no credit left (key limit)"}
    # Any other refusal keeps its status and loses its words.
    assert call == "openrouter: HTTP 403: the provider returned an error"
    assert problems == [
        "the model call failed: openrouter: HTTP 402: no credit left (account limit)",
        "kept",
    ]
    assert untouched == UNTOUCHED


def test_the_rewrite_a_second_time_changes_nothing(engine: Engine, database_url: str) -> None:
    _at_head_with_bodies(engine, database_url)
    _scrub(engine)
    with engine.connect() as connection:
        before = connection.execute(
            text("SELECT array_agg(error ORDER BY id) FROM agent_scans")
        ).scalar_one()
    _scrub(engine)
    with engine.connect() as connection:
        after = connection.execute(
            text("SELECT array_agg(error ORDER BY id) FROM agent_scans")
        ).scalar_one()
    assert after == before


def test_alembic_reads_the_statements_as_this_test_runs_them() -> None:
    """`op.execute` wraps a string in `text()`, which reads `:name` as a bind.

    The test runs the statements through the driver; with no bind in any of
    them, the two read the same SQL.
    """
    for statement in _migration().SCRUB_STATEMENTS:
        assert text(statement).compile().params == {}
