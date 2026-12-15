"""The mechanism behind guideline 7: no figure without evidence."""

from __future__ import annotations

import pytest

from app.narration.evidence_validator import (
    is_supported,
    quotes_any,
    sourced_values,
    unsourced_figures,
)

EVIDENCE = {
    "symbol": "NVDA",
    "currency": "USD",
    "price_minor": 11845,
    "previous_price_minor": 12945,
    "change_pct": -0.085,
    "z_score": -3.8167,
    "sample_size": 60,
    "articles": [
        {
            "title": "Nvidia slumps after a 20-year supply deal lapses",
            "published_at": "2026-09-16T11:30:00+00:00",
        }
    ],
}


@pytest.mark.parametrize(
    "text",
    [
        "NVDA fell 8.5% to $118.45.",
        "NVDA fell from $129.45 to $118.45.",
        "A 3.8 standard deviation move.",
        "Measured over 60 daily moves.",
        "Reported alongside a 20-year supply deal lapsing.",  # figure from a headline
        "Published on 2026-09-16.",  # figure from a date in evidence
        "NVDA fell about 9%.",  # a coarser rounding of 8.5 is still 8.5
        "NVDA fell 8%.",  # and so is the other direction
    ],
)
def test_supported_figures_are_accepted(text):
    assert unsourced_figures(text, EVIDENCE) == []


@pytest.mark.parametrize(
    ("text", "offender"),
    [
        ("NVDA fell 8.5% on 12% lower volume.", "12"),  # volume is not in evidence
        ("NVDA dropped to $118.40.", "118.40"),  # close, and wrong
        ("A 4.2 standard deviation move.", "4.2"),
        ("NVDA has fallen 30% this year.", "30"),
        ("Its market capitalisation is $2.9 trillion.", "2.9"),
    ],
)
def test_invented_figures_are_rejected(text, offender):
    assert offender in unsourced_figures(text, EVIDENCE)


@pytest.mark.parametrize(
    ("text", "reported"),
    [
        ("NVDA זינקה ב-39.69%.", "39.69"),  # a Hebrew prefix's hyphen, not a minus
        ("NVDA moved -39.69% today.", "-39.69"),  # a minus after a space is the writer's
        ("NVDA moved (-39.69%) today.", "-39.69"),
    ],
)
def test_a_figure_is_reported_as_its_writer_wrote_it(text, reported):
    assert unsourced_figures(text, EVIDENCE) == [reported]


def test_a_single_bad_figure_condemns_the_whole_narration():
    # Partial trust in a sentence is not something this product can offer.
    text = "NVDA fell 8.5% to $118.45, its worst day in 14 months."
    assert not is_supported(text, EVIDENCE)


def test_minor_units_are_matched_in_major_form():
    assert unsourced_figures("The price is $118.45", {"price_minor": 11845}) == []


def test_minor_units_written_raw_are_a_hundredfold_overstatement():
    # Seen live (2026-09-29): a model wrote "fell to 4016 from a high of 4750"
    # for URA at $40.16, and the validator approved it because the digits were
    # in the evidence. They were cents.
    evidence = {"currency": "USD", "price_minor": 4016, "high_price_minor": 4750}
    assert unsourced_figures("fell to 4016 from a high of 4750", evidence) == ["4016", "4750"]
    assert unsourced_figures("fell to $40.16 from a high of $47.50", evidence) == []
    assert unsourced_figures("The price is $11845", {"price_minor": 11845}) == ["11845"]


def test_minor_units_follow_the_currency_exponent():
    # A yen has no cents. Accepting "150.00" for 15000 JPY would approve a figure
    # understated a hundredfold, which is the one thing this check exists to stop.
    evidence = {"currency": "JPY", "price_minor": 15000}
    assert unsourced_figures("It trades at ¥15,000.", evidence) == []
    assert unsourced_figures("It trades at 150.00 JPY.", evidence) == ["150.00"]


def test_a_nested_currency_overrides_the_outer_one():
    evidence = {
        "currency": "USD",
        "positions": [{"currency": "JPY", "value_minor": 15000}, {"value_minor": 11845}],
    }
    assert unsourced_figures("15,000 yen and $118.45", evidence) == []
    assert unsourced_figures("150.00 yen", evidence) == ["150.00"]


def test_ratios_are_matched_as_percentages():
    assert unsourced_figures("down 8.5%", {"change_pct": -0.085}) == []
    assert unsourced_figures("down 0.085", {"change_pct": -0.085}) == []


def test_precision_is_the_writers_choice_not_a_licence_to_change_the_value():
    evidence = {"change_pct": 0.08502}
    assert unsourced_figures("rose 8.5%", evidence) == []
    assert unsourced_figures("rose 8.50%", evidence) == []
    assert unsourced_figures("rose 8.6%", evidence) == ["8.6"]


def test_booleans_are_flags_not_figures():
    # True is an int in Python; treating it as the figure 1 would let a model
    # write "1" and have it silently accepted.
    assert unsourced_figures("it moved 1%", {"floor_applied": True}) == ["1"]


def test_text_without_figures_is_always_supported():
    assert is_supported("NVDA fell sharply after the announcement.", {})


def test_sourced_values_walks_nested_evidence():
    values = sourced_values({"outer": {"inner": [{"deep": 42}]}})
    assert any(value == 42 for value in values)


# -- measured 2026-10-07 over 38 rejected narrations ------------------------------


DRAWDOWN = {
    "symbol": "SMR",
    "currency": "USD",
    "price_minor": 790,
    "high_price_minor": 1118,
    "drawdown_pct": -0.29338103756708406,
    "thresholds_pct": {"info": 0.1, "notable": 0.15, "high": 0.25},
}


def test_a_threshold_is_a_percentage_like_the_block_it_sits_in():
    # 34 of 38 rejections quoted a true threshold: `high` names no ratio, the block does.
    text = "SMR is 29.3% below its high, past the 25% high threshold."
    assert unsourced_figures(text, DRAWDOWN) == []
    weights = {"thresholds_weight": {"info": 0.05}}
    assert unsourced_figures("beyond the 5% information band", weights) == []


def test_a_mapping_in_a_list_does_not_inherit_the_lists_name():
    # "weights" is a list of positions, not a ratio: their dollar values stay dollars.
    evidence = {"currency": "USD", "weights": [{"value_minor": 832550}]}
    assert unsourced_figures("worth $8,325.50", evidence) == []
    assert unsourced_figures("worth 832550", evidence) == ["832550"]


def test_a_ratios_bare_digits_with_a_percent_sign_are_a_hundredfold_too_small():
    # Passed before: "the 0.03% information threshold" for a threshold of 3%.
    evidence = {"change_pct": -0.036, "thresholds_pct": {"info": 0.03}}
    assert unsourced_figures("past the 0.03% threshold", evidence) == ["0.03"]
    assert unsourced_figures("past the 0.03 % threshold", evidence) == ["0.03"]
    assert unsourced_figures("past the 3% threshold", evidence) == []


# Seen live 2026-10-14 (Flash-Lite, CIFR down 12.8%): the ratio's bare digits
# with the word instead of the sign, which the sign-only rule read as sourced.
CIFR = {"change_pct": -0.1276923076923077, "price_minor": 1134, "currency": "USD"}


@pytest.mark.parametrize(
    "text",
    [
        "a change of -0.1276923076923077 percent",
        "a change of -0.13 Percent",
        "a change of -0.13 per cent",
        "a change of -0.13 percentage points",
        "שינוי של -0.13 אחוז",
        "שינוי של -0.13 אחוזים",
    ],
)
def test_a_ratios_bare_digits_with_the_word_percent_are_a_hundredfold_too_small(text):
    assert unsourced_figures(text, CIFR) != []


@pytest.mark.parametrize(
    "text",
    ["a change of -12.8 percent", "a fall of 12.77 per cent", "ירידה של 12.8 אחוזים"],
)
def test_a_ratio_written_as_a_percentage_in_words_is_accepted(text):
    assert unsourced_figures(text, CIFR) == []


def test_a_word_that_only_begins_with_percent_is_not_a_percentage():
    # "percentile" names a rank, not a percentage of the figure before it.
    assert unsourced_figures("in the 20 percentile band", {"window": 20}) == []


def test_a_genuinely_small_percentage_is_still_accepted():
    assert unsourced_figures("moved 0.03%", {"change_pct": 0.0003}) == []


def test_a_copied_minor_unit_price_is_still_refused():
    # 30 of 38 rejections wrote "fell to 790" for $7.90; that stays wrong.
    assert unsourced_figures("fell to 790 from 1118", DRAWDOWN) == ["790", "1118"]
    assert unsourced_figures("fell to $7.90 from $11.18", DRAWDOWN) == []


def test_a_window_the_evidence_names_is_not_a_figure():
    # Measured 2026-10-07: two of four real scans were refused for "60-day",
    # which the history tool names in a key ("60d") and never as a value.
    evidence = {"high": "239.24", "change_percent": {"5d": "5.29", "20d": "5.99", "60d": None}}
    for text in (
        "Its close of 239.24 is the 60-day high.",
        "Up 5.29% over 5 days, and 5.99% over 20 trading days.",
        "הסגירה 239.24 היא השיא של 60 יום, אחרי 5 ימי מסחר.",
        "שיא של 60־יום.",
    ):
        assert unsourced_figures(text, evidence) == [], text


def test_a_window_no_key_names_is_still_a_figure():
    evidence = {"high": "239.24", "change_percent": {"5d": "5.29", "60d": None}}
    # A claim about history nobody supplied.
    assert unsourced_figures("Its worst day in 14 months.", evidence) == ["14"]
    # The right length in the wrong unit is not the window the key names.
    assert unsourced_figures("A 60-week high.", evidence) == ["60"]
    # The figure a window qualifies is checked as ever.
    assert unsourced_figures("Up 7.10% over 5 days.", evidence) == ["7.10"]
    assert unsourced_figures("A 60-dayish range.", evidence) == ["60"]


#: Shaped like a real `get_price_history` answer (`app/agents/tools.py`): each window
#: is a key of `change_percent`, and no value is within half a unit of 20 or 45. The
#: first attempt to reproduce the refusal passed because its made-up evidence held a
#: "-20.2", which sourced the "20" by rounding (2026-11-20).
PRICE_HISTORY = {
    "symbol": "NVDA",
    "currency": "USD",
    "last_close": "142.87",
    "last_close_date": "2026-11-19",
    "trading_days": 60,
    "change_percent": {"5d": "-8.14", "20d": "-25.31", "60d": "-12.66", "period": "-12.66"},
    "high": "196.38",
    "low": "139.02",
    "closes": [
        {"date": "2026-08-26", "close": "163.58"},
        {"date": "2026-10-22", "close": "191.28"},
        {"date": "2026-11-19", "close": "142.87"},
    ],
}


@pytest.mark.parametrize(
    "text",
    [
        "המניה ירדה 25.31% ב-20 ימים.",
        "ירידה של 25.31% ב-20 יום.",
        "ירידה של 25.31% ב-20 ימי מסחר.",
        "ירידה של 25.31% ב‑20 ימים.",  # U+2011, the hyphen a model often writes
        "ירידה של 12.66% ב-60 הימים האחרונים, ושל 8.14% ב-5 הימים האחרונים.",
        "ירידה של 25.31% במהלך 20 הימים האחרונים.",
    ],
)
def test_a_hebrew_window_after_a_prefix_hyphen_is_not_a_figure(text):
    # Measured on production 2026-11-20: "ב-20 ימים" ("in 20 days") was refused as an
    # unsourced "20" in 8 of an agent's 18 scans, though a key named the window. The
    # prefix's hyphen was read as a minus, and "הימים" ("the days") was no unit.
    assert unsourced_figures(text, PRICE_HISTORY) == [], text


def test_a_hebrew_prefix_hyphen_sources_nothing_a_key_does_not_name():
    # No key names 45 days.
    assert unsourced_figures("ירידה של 25.31% ב-45 ימים.", PRICE_HISTORY) == ["45"]
    assert unsourced_figures("ירידה של 25.31% ב-45 הימים האחרונים.", PRICE_HISTORY) == ["45"]
    # Twenty shares are a quantity, not a window.
    assert unsourced_figures("ירידה של 25.31% ב-20 מניות.", PRICE_HISTORY) == ["20"]
    # The right length in the wrong unit is not the window the key names.
    assert unsourced_figures("ירידה של 25.31% ב-20 השבועות האחרונים.", PRICE_HISTORY) == ["20"]
    # A minus the writer wrote is a minus: only a hyphen glued to a Hebrew word is a prefix's.
    assert unsourced_figures("שינוי של -20 ימים.", PRICE_HISTORY) == ["-20"]
    # In English a hyphen before a number joins a qualifier, and "sub-20" is not 20.
    assert unsourced_figures("A sub-20 day slide.", PRICE_HISTORY) == ["20"]
    # A whole Hebrew word before the hyphen is no prefix, whichever dash was written.
    assert unsourced_figures("ירידה-20 ימים.", PRICE_HISTORY) == ["20"]
    assert unsourced_figures("ירידה−20 ימים.", PRICE_HISTORY) == ["20"]


@pytest.mark.parametrize("prefix", ["ב", "כ", "ל", "מ", "וב", "שב", "בכ"])
def test_each_hebrew_prefix_before_a_window_is_read(prefix):
    assert unsourced_figures(f"ירידה של 25.31% {prefix}-20 ימים.", PRICE_HISTORY) == []


def test_a_hebrew_window_with_the_article_is_read_in_every_unit():
    evidence = {"range": {"52w": None, "6m": None, "5y": None}}
    for text in ("ב-52 השבועות האחרונים.", "ב-6 החודשים האחרונים.", "ב-5 השנים האחרונות."):
        assert unsourced_figures(text, evidence) == [], text


def test_quotes_any_finds_one_figure_of_the_evidence_in_the_text() -> None:
    idle = {"amount": "750.00", "percent_of_capital": "75"}
    assert quotes_any("Holding 750.00 for now.", idle)
    assert quotes_any("75% of capital waits.", idle)
    assert not quotes_any("Nothing fits; 12.00 is the price.", idle)
    assert not quotes_any("Nothing fits.", idle)


# -- dates and dashes, measured 2026-10-26 over 517 stored narrations (D322, D323) --

SIGMA_MOVE = {
    "symbol": "NET",
    "currency": "USD",
    "price": "325.73",
    "as_of": "2026-10-23T20:00:00+00:00",
    "previous_as_of": "2026-10-22T20:00:00+00:00",
    "change_pct": 0.0729,
    "change_percent": {"60d": "5.29"},
}


def test_a_timestamp_the_evidence_states_is_one_date_not_its_clock_digits():
    # 34 of 41 refusals on Flash-Lite: a true narration quoting the timestamp whole
    # was refused for the "20" and "00" of its time.
    text = "NET rose 7.29%. This move was observed on 2026-10-23T20:00:00+00:00."
    assert unsourced_figures(text, SIGMA_MOVE) == []
    assert unsourced_figures("Compared with 2026-10-22 20:00 UTC.", SIGMA_MOVE) == []


def test_a_dates_digits_source_no_figure():
    # The 23rd of the month sourced an invented "23%", and the year an invented 2026.
    assert unsourced_figures("NET rose 23% on heavy volume.", SIGMA_MOVE) == ["23"]
    assert unsourced_figures("Its 2026 low was 290.", SIGMA_MOVE) == ["2026", "290"]


def test_a_date_the_evidence_does_not_state_is_checked():
    assert unsourced_figures("Observed on 2026-10-24.", SIGMA_MOVE) != []


QUOTE = {
    "symbol": "XYZ",
    "price": "76.46",
    "previous_close": "79.02",
    "as_of": "2026-10-24T13:15:00+00:00",
}


@pytest.mark.parametrize(
    "written",
    [
        # llm_calls 589 (2026-10-24): a true Block quote, refused for the 13 of its time.
        "נכון לתאריך 2026-10-24 בשעה 13:15:00+00:00, המחיר הוא 76.46 USD.",
        "As of 13:15 UTC the price was 76.46 USD.",
        "At 13:15:00 it traded at 76.46.",
    ],
)
def test_a_time_of_day_the_evidence_states_is_not_a_figure(written):
    assert unsourced_figures(written, QUOTE) == []


@pytest.mark.parametrize(
    ("written", "offender"),
    [
        ("As of 14:15 UTC the price was 76.46 USD.", "14"),
        ("At 13:45 it traded at 76.46.", "45"),
        ("At 13:15:30 it traded at 76.46.", "30"),
    ],
)
def test_a_time_of_day_the_evidence_does_not_state_is_checked(written, offender):
    assert offender in unsourced_figures(written, QUOTE)


def test_a_ratio_with_a_colon_is_still_checked():
    # Only a time the evidence states is passed whole; "13:1" is not a time of day.
    assert "13" in unsourced_figures("A ratio of 13:1 against.", QUOTE)


def test_a_dash_a_model_writes_for_a_hyphen_is_a_hyphen():
    # Measured 2026-10-11 on the assistant: every hyphen came back as U+2011.
    assert unsourced_figures("Up 5.29% over the 60‑day window.", SIGMA_MOVE) == []
    assert unsourced_figures("A change of −7.29% would be a fall.", SIGMA_MOVE) == []


@pytest.mark.parametrize(
    "written",
    [
        "23 October",
        "Oct 23, 2026",
        "October 23rd",
        "the 23rd of October 2026",
        "23 באוקטובר 2026",
        "ל-23 באוקטובר",
    ],
)
def test_a_date_in_words_the_evidence_states_passes(written):
    assert unsourced_figures(f"NET rose 7.29% on {written}.", SIGMA_MOVE) == []


@pytest.mark.parametrize(
    ("written", "offender"),
    [
        # llm_calls 476 (2026-10-21): a 20 October snapshot given as November.
        ("20 בנובמבר 2026", "20"),
        ("November 22", "22"),
        ("22 במרס", "22"),
        ("Oct 23, 2025", "2025"),
    ],
)
def test_a_date_in_words_the_evidence_does_not_state_is_refused(written, offender):
    assert offender in unsourced_figures(f"NET rose 7.29% on {written}.", SIGMA_MOVE)


# -- scale words (2026-12-15) --------------------------------------------------

SCALED = {"currency": "USD", "revenue": "47941000000.00", "change_pct": 0.025}


@pytest.mark.parametrize(
    "text",
    [
        "revenue of $47.9 billion",
        "revenue of $47.94B",
        "revenue of $48 billion",
        "revenue of $47,941 million",
        "revenue of 47.9 bn",
        "הכנסות של 47.9 מיליארד דולר",
        "הכנסות של 47,941 מיליון דולר",
    ],
)
def test_a_sum_written_with_its_scale_is_the_sum(text: str) -> None:
    assert unsourced_figures(text, SCALED) == []


@pytest.mark.parametrize(
    "text",
    [
        # A different sum, at the precision written.
        "revenue of $47.8 billion",
        # The loophole closed: 2.5 sits in the evidence as a 2.5% move, and
        # "$2.5 billion" used to pass on it.
        "revenue of $2.5 billion",
        "an invented 2.5 מיליארד",
    ],
)
def test_a_sum_the_evidence_does_not_state_is_refused(text: str) -> None:
    assert unsourced_figures(text, SCALED) != []


def test_a_letter_scales_only_after_a_currency_sign() -> None:
    # "3M" alone is as often the company as three million; read as 3.
    assert unsourced_figures("3M reported", {"count": 3}) == []
    assert unsourced_figures("$3M raised", {"count": 3}) == ["3"]


def test_a_scaled_sum_in_evidence_text_sources_its_quote() -> None:
    evidence = {"title": "Acme raised $2.5 billion in its listing"}
    assert unsourced_figures("Acme raised $2.5 billion", evidence) == []
    assert unsourced_figures("Acme raised $2.5 million", evidence) == ["2.5"]
