"""Why allocation drift was skipped, and which reason an account is given.

The orchestrator does not read the reason's text (D435). It knows whether the
user set any targets, and with none it takes the skip as the user's choice and
leaves the run `ok`. That holds only while an account without targets is given
the one reason that says so, whatever else is wrong with it: a reason added
ahead of that check would be filed under "nobody set targets" and no run would
say `degraded` for it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.analysis.pipeline import ScanSubject, run_portfolio_scan
from app.analysis.price_series import PricePoint
from app.analysis.thresholds import AnalysisThresholds

NOW = datetime(2026, 9, 16, 14, 0, tzinfo=UTC)

PRICED = ScanSubject(instrument_id="i1", symbol="HELD", value_minor=100_000, currency="USD")
UNPRICED = ScanSubject(instrument_id="i1", symbol="HELD", value_minor=None, currency="USD")


class StubConnection:
    """Serves one flat history, so the pipeline needs no database."""

    def execute(self, _statement, _parameters):
        start = NOW - timedelta(days=30)
        return [
            type(
                "Row",
                (),
                {"as_of": point.as_of, "price_minor": point.price_minor, "currency": "USD"},
            )
            for point in (
                PricePoint(as_of=start + timedelta(days=day), price_minor=10_000, currency="USD")
                for day in range(30)
            )
        ]


async def _reason(subject: ScanSubject, targets: dict[str, str]) -> str | None:
    _, stats = await run_portfolio_scan(
        StubConnection(),
        [subject],
        targets,
        base_currency="USD",
        thresholds=AnalysisThresholds(),
        llm=None,
        now=NOW,
    )
    return stats.drift_skipped_reason


async def test_an_account_without_targets_is_told_only_that_whatever_else_is_wrong():
    no_targets = await _reason(PRICED, {})
    assert no_targets is not None, "drift with nothing to measure against is recorded"
    assert await _reason(UNPRICED, {}) == no_targets


async def test_an_unpriced_holding_is_the_reason_once_targets_are_set():
    no_targets = await _reason(PRICED, {})
    unpriced = await _reason(UNPRICED, {"HELD": "1.0"})
    assert unpriced is not None
    assert unpriced != no_targets
    assert UNPRICED.symbol in unpriced
