"""`explain_concept` refuses what the glossary does not cover (D455).

Retrieval always returns its nearest chunks, so before this gate a question the
glossary knows nothing about came back with an unrelated excerpt, and Ask
explained the term from memory beside it. Hermetic: retrieval is replaced by a
scripted `HybridResult`, so the judgement is what is tested, not the SQL.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

import app.agents.tools as tools_module
from app.agents.tools import CONCEPT_NOT_COVERED, explain_concept, scan_context
from app.analysis.thresholds import AnalysisThresholds
from app.assistant.instructions import instructions
from app.config import Settings
from app.corpus.relevance import CONFIDENT_ABOVE, REFUSE_BELOW, RelevanceBands
from app.corpus.retrieval import HybridResult, ScoredChunk

SEMANTIC_MODEL = "openai/text-embedding-3-small"
FIXTURE_MODEL = "fixture/hashed-v1"
#: A score inside each band, written through the constants (CLAUDE.md, convention 1).
BELOW_FLOOR = REFUSE_BELOW - 0.05
ABOVE_FLOOR = (REFUSE_BELOW + CONFIDENT_ABOVE) / 2


class _Engine:
    @contextmanager
    def connect(self) -> Iterator[None]:
        yield None


def _chunk(slug: str, similarity: float | None) -> ScoredChunk:
    return ScoredChunk(
        chunk_id=f"{slug}-0",
        document_id=slug,
        concept_slug=slug,
        title=slug.replace("-", " ").title(),
        heading="What it is",
        ord=0,
        text=f"{slug} is defined here.",
        score=0.03,
        vector_rank=1 if similarity is not None else None,
        text_rank=None,
        vector_similarity=similarity,
    )


def _retrieval(
    monkeypatch: pytest.MonkeyPatch, *chunks: ScoredChunk, model: str = SEMANTIC_MODEL
) -> None:
    similarities = [c.vector_similarity for c in chunks if c.vector_similarity is not None]

    async def scripted(*_args: Any, query: str, **_kwargs: Any) -> HybridResult:
        return HybridResult(
            query=query,
            chunks=chunks,
            embedding_model=model,
            vector_is_semantic=model != FIXTURE_MODEL,
            best_similarity=max(similarities, default=None),
        )

    monkeypatch.setattr(tools_module, "hybrid_search", scripted)


def _context(bands: RelevanceBands | None = None) -> Any:
    return scan_context(
        engine=_Engine(),  # type: ignore[arg-type]
        market=None,  # type: ignore[arg-type]
        embedder=None,  # type: ignore[arg-type]
        vector_store=None,  # type: ignore[arg-type]
        thresholds=AnalysisThresholds(),
        excluded_price_sources=(),
        user_id="user",
        agent_id="agent",
        now=datetime(2026, 12, 16, tzinfo=UTC),
        concept_bands=bands,
    )


async def test_a_question_below_the_floor_gets_no_excerpt(monkeypatch: pytest.MonkeyPatch) -> None:
    _retrieval(monkeypatch, _chunk("drawdown", BELOW_FLOOR), _chunk("volatility", BELOW_FLOOR))

    answer = await explain_concept(_context(), {"query": "what is a straddle"})

    assert answer == {
        "query": "what is a straddle",
        "covered": False,
        "note": CONCEPT_NOT_COVERED,
        "excerpts": [],
    }


async def test_a_covered_question_still_gets_its_excerpt(monkeypatch: pytest.MonkeyPatch) -> None:
    _retrieval(monkeypatch, _chunk("drawdown", CONFIDENT_ABOVE), _chunk("peak-to-trough", None))

    answer = await explain_concept(_context(), {"query": "drawdown"})

    assert answer["covered"] is True
    assert [e["concept"] for e in answer["excerpts"]] == ["drawdown", "peak-to-trough"]


async def test_an_unrelated_second_excerpt_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    """The vector half scored it below the floor itself; only the lexical half
    (None) is kept on trust, because strict lexical matches are confident."""
    _retrieval(monkeypatch, _chunk("rebalancing", ABOVE_FLOOR), _chunk("z-score", BELOW_FLOOR))

    answer = await explain_concept(_context(), {"query": "bring my weights back"})

    assert [e["concept"] for e in answer["excerpts"]] == ["rebalancing"]


async def test_the_floor_abstains_on_the_fixture_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its scores measure shared words, not meaning (`judge`): nothing is refused on it."""
    _retrieval(monkeypatch, _chunk("drawdown", BELOW_FLOOR), model=FIXTURE_MODEL)

    answer = await explain_concept(_context(), {"query": "what is a straddle"})

    assert answer["covered"] is True
    assert [e["concept"] for e in answer["excerpts"]] == ["drawdown"]


async def test_the_floor_is_the_configured_one(monkeypatch: pytest.MonkeyPatch) -> None:
    _retrieval(monkeypatch, _chunk("drawdown", ABOVE_FLOOR))
    raised = RelevanceBands(refuse_below=ABOVE_FLOOR + 0.01, confident_above=CONFIDENT_ABOVE)

    assert (await explain_concept(_context(), {"query": "drawdown"}))["covered"] is True
    assert (await explain_concept(_context(raised), {"query": "drawdown"}))["covered"] is False


def test_the_settings_mirror_the_measured_bands_and_can_retune_them() -> None:
    default = RelevanceBands.from_settings(Settings(_env_file=None))
    assert default == RelevanceBands(REFUSE_BELOW, CONFIDENT_ABOVE)

    retuned = Settings(_env_file=None, concept_refuse_below=REFUSE_BELOW + 0.01)
    assert RelevanceBands.from_settings(retuned).refuse_below == REFUSE_BELOW + 0.01


def test_inverted_bands_refuse_to_start() -> None:
    with pytest.raises(ValueError, match="refuse_below < confident_above"):
        Settings(
            _env_file=None,
            concept_refuse_below=CONFIDENT_ABOVE,
            concept_confident_above=REFUSE_BELOW,
        )


def test_ask_explains_a_concept_only_from_the_excerpts() -> None:
    prompt = instructions(now=datetime(2026, 12, 16, tzinfo=UTC), timezone="UTC", step_limit=8)

    assert "Explain a concept only from the excerpts" in prompt
    assert "don't have information on that concept" in prompt
    assert "do not explain it from general knowledge" in prompt
