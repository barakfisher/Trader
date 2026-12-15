"""Which fundamentals provider this installation reads, from `fundamentals_provider`."""

from __future__ import annotations

from app.config import Settings
from app.fundamentals.base import FundamentalsProvider
from app.fundamentals.edgar import EdgarFundamentalsProvider
from app.fundamentals.fixture import FixtureFundamentalsProvider


def build_fundamentals_provider(settings: Settings) -> FundamentalsProvider | None:
    """The configured provider; None when the setting is `off`."""
    if settings.fundamentals_provider == "edgar":
        return EdgarFundamentalsProvider(user_agent=settings.edgar_user_agent)
    if settings.fundamentals_provider == "fixture":
        return FixtureFundamentalsProvider(settings.fixtures_dir)
    return None
