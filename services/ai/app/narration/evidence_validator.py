"""Refuse any figure the evidence does not support.

This is where guideline 7 stops being a principle and becomes a mechanism. A
language model asked to explain a price move will, given the chance, supply
numbers that were never in its input: a plausible previous close, a market cap,
a percentage that reads well. In a product whose entire output is claims about
someone's money, a fabricated figure with a confident sentence around it is the
worst thing we can ship - worse than saying nothing, because it is indetectable
by the reader.

So every number in generated text is checked against the finding's evidence, and
a narration containing even one unsupported figure is discarded whole. The
caller falls back to a deterministic template. The failure mode is deliberately
blunt: partial trust in a sentence is not a thing we can offer.

Matching has to tolerate how a number is *written* without tolerating a
different number:

  * minor units in evidence, major units in prose - `price_minor: 11845` is
    written "$118.45", and ONLY that: "$11845" is the same digits a hundred
    times too large, and a model reading raw evidence writes exactly that;
  * ratios in evidence, percentages in prose - `change_pct: -0.085` is written
    "-8.5%" or "8.5%";
  * rounding - a value is accepted if it rounds to the written figure at the
    precision the writer chose, so "8.5%" matches -0.08502 but "8.6%" does not;
  * an unsigned mention - "fell 8.5%" drops the minus that "-8.5%" carries;
  * a scale word - "$47.9 billion", "$47.9B", "47.9 מיליארד" is 47,900,000,000
    and ONLY that, checked at the precision written (half of 0.1 billion). Until
    2026-12-15 the word was ignored and "$2.5 billion" read as 2.5, so an
    invented sum of billions passed whenever a 2.5 sat anywhere in the evidence
    (a 2.5% move). A letter (B, M, K, T) scales only after a currency sign:
    "3M" alone is the company as often as three million. Evidence text is read
    the same way, so a headline's "$2.5 billion" sources the thesis that quotes it;
  * numbers quoted from evidence strings, such as a headline containing "20-year"
    or a date containing 2026;
  * a window the evidence names in a key: tools label their windows as keys
    (`"60d": null`, `"5d": "5.29"`), which hold no number to match, and two of
    four real scans were refused for "a 60-day range" (2026-10-07). So a whole
    number written straight before a unit of time - "60-day", "over 5 days",
    "60 יום", "ב-20 הימים האחרונים" - is sourced when a key names that window
    (`60d`). A window no key names is still a figure: "its worst day in 14
    months" is a claim about history nobody supplied. The figure a window
    qualifies - "up 5.29% over 5 days" - is checked as ever.

Everything else is unsourced, including a figure that is merely plausible.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation

from app.core.logging import get_logger
from app.core.money import minor_unit_exponent

log = get_logger("narration.validator")

#: Numbers as they appear in prose: optional sign, thousands separators, decimals.
#: A leading currency symbol or a trailing % is stripped by the caller, because
#: the unit is irrelevant to whether the VALUE is supported.
_NUMBER_PATTERN = re.compile(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?")

#: Keys whose values are integer minor units, so prose will divide them by 10 to
#: the power of the currency's exponent: 100 for USD, 1 for JPY.
_MINOR_SUFFIX = "_minor"

#: Markers identifying a key whose value is a ratio, so prose will multiply it by
#: 100. Matched anywhere in the key rather than as a suffix: the drift rule names
#: its central figure `drift`, not `drift_pct`, and a suffix rule left a correct
#: template failing its own check.
_RATIO_MARKERS = ("pct", "ratio", "weight", "drift")

#: A percentage after a number, allowing one space: the sign ("3%", "3 %") or
#: the word, in English and Hebrew ("3 percent", "3 per cent", "3 percentage
#: points", "3 אחוז", "3 אחוזים"). The word was missing until 2026-10-14: a
#: model wrote "a change of -0.1276923076923077 percent" for a 12.8% fall - the
#: stored ratio's bare digits, a hundred times too small - and it read as sourced
#: because the sign rule never saw it.
_PERCENT_AFTER = re.compile(
    r" ?(?:%|percent(?:age)?(?![a-z])|per cent(?![a-z])|אחוז)", re.IGNORECASE
)

#: A scale straight after a number: a word (one space allowed) in English or
#: Hebrew, or - after a currency sign only - a letter joined to it. Longest
#: first, so "billion" is not read as "b".
_SCALES = {
    "trillion": 12, "tn": 12, "טריליון": 12,
    "billion": 9, "bn": 9, "מיליארד": 9, "מיליארדים": 9,
    "million": 6, "mn": 6, "mm": 6, "מיליון": 6, "מיליונים": 6,
    "thousand": 3, "אלף": 3, "אלפים": 3,
}  # fmt: skip
_SCALE_WORD = re.compile(
    r" ?(" + "|".join(sorted(_SCALES, key=len, reverse=True)) + r")(?![a-zא-ת])", re.IGNORECASE
)
_SCALE_LETTERS = {"t": 12, "b": 9, "m": 6, "k": 3}
_SCALE_LETTER = re.compile(r"([TBMKtbmk])(?![A-Za-z])")
#: Currency signs a letter scale may follow: "$47.9B", "₪3.2M".
_CURRENCY_SIGNS = "$€£₪¥"

#: Dashes a model writes for "-": hyphen, non-breaking hyphen, figure dash, en
#: dash, minus. Read as "-" for the check only, so "7‑day" names the window
#: "7-day" does and "−9.03%" is the figure "-9.03%" is; the text shown is
#: the model's. Measured 2026-10-11: a real assistant reply wrote every hyphen as U+2011.
_DASHES = str.maketrans(dict.fromkeys("‐‑‒–−", "-"))

#: A date, optionally with a time and zone: "2026-10-12", "2026-10-12T09:57:05.19+00:00",
#: "2026-10-12 09:57". Read as a date, never as the numbers 2026, 10 and 12.
_DATE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2})(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2}| ?UTC)?)?"
)

#: A time of day on its own, after its date was written apart from it: "13:15",
#: "13:15:00+00:00", "13:15 UTC". Read whole only when the evidence states that time.
_CLOCK = re.compile(
    r"(?<![\d:.])(\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2}| ?UTC)?(?![\d:])"
)
#: The time inside an evidence timestamp, as (hour, minute, second).
_STAMPED_CLOCK = re.compile(r"\d{4}-\d{2}-\d{2}[T ](\d{2}):(\d{2})(?::(\d{2}))?")

#: A month's name, in English (whole, three letters, "Sept") and Hebrew ("מרס" and
#: "מרץ" are both March), as its number.
_MONTH_NUMBERS = {
    **{
        name: number
        for number, names in enumerate(
            (
                ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"),
                ("may",), ("june", "jun"), ("july", "jul"), ("august", "aug"),
                ("september", "sept", "sep"), ("october", "oct"), ("november", "nov"),
                ("december", "dec"),
            ),
            start=1,
        )
        for name in names
    },
    "ינואר": 1, "פברואר": 2, "מרץ": 3, "מרס": 3, "אפריל": 4, "מאי": 5, "יוני": 6,
    "יולי": 7, "אוגוסט": 8, "ספטמבר": 9, "אוקטובר": 10, "נובמבר": 11, "דצמבר": 12,
}  # fmt: skip
#: A month's name, longest first so "October" is not read as "Oct". Hebrew joins
#: a preposition to it ("באוקטובר", "in October").
_MONTH = r"(?:[בלמה]-?)?(" + "|".join(sorted(_MONTH_NUMBERS, key=len, reverse=True)) + r")\b\.?"
_ORDINAL = r"(\d{1,2})(?:st|nd|rd|th)?"
_YEAR = r"(?:,?\s+(\d{4}))?"
#: A date written in words: "12 October", "Oct 12, 2026", "12th of October 2026",
#: "20 בנובמבר 2026".
_DAY_MONTH = re.compile(rf"\b{_ORDINAL}\s+(?:of\s+)?{_MONTH}{_YEAR}\b", re.IGNORECASE)
_MONTH_DAY = re.compile(rf"\b{_MONTH}\s+{_ORDINAL}\b{_YEAR}", re.IGNORECASE)

#: A unit of time straight after a number, joined by a hyphen, a maqaf or one
#: space - "60-day", "52 weeks", "20 ימי" - captured as its key letter (d, w, m,
#: y). English and Hebrew, the languages a thesis is written in (D51). A Hebrew
#: plural may carry the article: "20 הימים האחרונים" is "the last 20 days".
_WINDOW_UNITS = {
    "d": r"(?:trading[- ])?days?|sessions?|יום|ה?ימים|ימי",
    "w": r"weeks?|שבוע|ה?שבועות",
    "m": r"months?|חודש|ה?חודשים",
    "y": r"years?|שנה|ה?שנים",
}
_WINDOW_AFTER = {
    unit: re.compile(rf"(?:-|\u05be| )(?:{words})(?![a-z])")
    for unit, words in _WINDOW_UNITS.items()
}
#: A key naming a window: "5d", "60d", "52w", "change_20d".
_WINDOW_KEY = re.compile(r"(?:^|_)(\d{1,3})([dwmy])$")
#: A Hebrew prefix standing before a number's hyphen: one to three of the
#: letters that join a word ("ב-", "כ-", "ול-", "שב-"), with no letter before
#: them. Only that hyphen is a prefix's when a window is read. A whole word's
#: is not ("ירידה-20"), and an English one joins a qualifier ("sub-20").
_HEBREW_PREFIX = re.compile(r"(?<![א-ת])[משהוכלב]{1,3}$")
#: The most text `_HEBREW_PREFIX` reads: three letters and the one before them.
_HEBREW_PREFIX_REACH = 4


def is_ratio_key(key: str) -> bool:
    """Whether evidence under `key` is a ratio that prose writes as a percentage.

    `key` is the dotted path `sourced_values` builds, so a mapping nested under a
    ratio key (`thresholds_pct.high`) is a ratio too. Public because the prompt
    shows the model ratios as percentages by the same rule, and the two must not
    disagree about which figures are ratios.

    The markers match anywhere in the key, so a whole percent must never sit under
    one: name its key `..._percent` (`min_cash_percent_of_capital` holds "25"), or
    "25%" is refused because the check offers 2500%.
    """
    return any(marker in key for marker in _RATIO_MARKERS)


def _to_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool):  # bool is an int; a flag is not a figure
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int | float):
        return Decimal(str(value))
    return None


def _forms_for(
    key: str, value: Decimal, currency: str | None, percent: bool = False
) -> set[Decimal]:
    """Every value a writer could legitimately render this evidence entry as.

    A minor-unit figure's major form depends on its currency: 15000 JPY is
    written "15,000", and accepting "150.00" as well would let the validator
    approve a figure understated a hundredfold. With no currency declared the
    exponent is 2, the common case.

    The raw minor figure is *not* a form. Accepting it approved "fell to 4016
    from a high of 4750" for a $40.16 price - a hundredfold overstatement that
    read as sourced because the digits were in the evidence. For a currency
    with no minor unit (JPY) the two forms coincide, so nothing is lost there.
    """
    is_ratio = is_ratio_key(key)
    if key.endswith(_MINOR_SUFFIX):
        forms = {value.scaleb(-minor_unit_exponent(currency or ""))}
    elif is_ratio and percent:
        # A ratio written with "%" is its hundredfold: 0.03 is "3%". Its bare
        # digits with a percent sign ("0.03%") state a figure a hundred times
        # too small, and were accepted because the digits were in the evidence.
        forms = set()
    else:
        forms = {value}
    if is_ratio:
        forms.add(value * 100)
    # A writer may drop the sign: "fell 8.5%" rather than "changed by -8.5%".
    return {form for base in list(forms) for form in (base, -base)}


def sourced_values(
    evidence: Mapping[str, object],
    _key: str = "",
    _currency: str | None = None,
    *,
    percent: bool = False,
) -> set[Decimal]:
    """Collect every figure the evidence supports, in each renderable form.

    Walks nested structures, because evidence carries lists of contributing
    positions and nested threshold blocks. Strings are mined for the numbers
    inside them so that a quoted headline or an ISO date does not read as
    invention.

    A mapping's `currency` applies to the minor-unit figures inside it, nested
    ones included, until a nested mapping declares its own.

    A mapping nested directly under a key passes that key's meaning down: the
    values of `thresholds_pct: {"high": 0.25}` are ratios, so "the 25% high
    threshold" is sourced. Measured 2026-10-07: 34 of 38 rejected narrations
    quoted a threshold, true and refused, because `high` names no ratio. A
    mapping inside a list starts afresh - a list of positions is not itself a
    ratio, whatever it is called.

    `percent` asks for the values a figure followed by "%" may take: a ratio's
    hundredfold, never its bare digits.
    """
    found: set[Decimal] = set()

    if isinstance(evidence, Mapping):
        declared = evidence.get("currency")
        if isinstance(declared, str) and declared:
            _currency = declared
        for key, value in evidence.items():
            child = f"{_key}.{key}" if _key else str(key)
            found |= sourced_values(value, child, _currency, percent=percent)  # type: ignore[arg-type]
        return found

    if isinstance(evidence, str):
        # A string that is entirely one number is a number: this project
        # transports exact decimals as strings precisely so they do not round
        # through a float, so a portfolio weight arrives as "0.7000" and prose
        # will write it as 70%. Reading it as prose would strip the key's
        # meaning and leave a correct template failing its own check.
        whole = _parse(evidence.strip())
        if whole is not None:
            return _forms_for(_key, whole, _currency, percent)

        # A date sources no figure: on the 23rd an invented "23%" read as sourced,
        # and a timestamp's clock whitelists most small integers. The text's own
        # dates are matched as dates instead (`_as_checked`).
        undated = _DATE.sub(" ", evidence)
        for match in _NUMBER_PATTERN.finditer(undated):
            number = _parse(match.group())
            if number is None:
                continue
            found |= {number, -number}
            scale = scale_after(undated, match.start(), match.end())
            if scale is not None:
                found |= {number.scaleb(scale), -number.scaleb(scale)}
        return found

    if isinstance(evidence, Iterable) and not isinstance(evidence, str | bytes):
        for item in evidence:
            # A mapping in a list names its own fields: "positions" is not a ratio.
            key = "" if isinstance(item, Mapping) else _key
            found |= sourced_values(item, key, _currency, percent=percent)  # type: ignore[arg-type]
        return found

    number = _to_decimal(evidence)
    if number is not None:
        found |= _forms_for(_key, number, _currency, percent)
    return found


def scale_after(text: str, start: int, end: int) -> int | None:
    """The power of ten a scale after the number at `start:end` multiplies it by, or None."""
    word = _SCALE_WORD.match(text, end)
    if word is not None:
        return _SCALES[word.group(1).lower()]
    letter = _SCALE_LETTER.match(text, end)
    if letter is not None and start > 0 and text[start - 1] in _CURRENCY_SIGNS:
        return _SCALE_LETTERS[letter.group(1).lower()]
    return None


def _parse(token: str) -> Decimal | None:
    try:
        return Decimal(token.replace(",", ""))
    except InvalidOperation:
        return None


def _supported(written: Decimal, places: int, sourced: set[Decimal]) -> bool:
    """Does any sourced value round to `written` at the precision it was written?

    Implemented as a half-unit tolerance at the written precision rather than by
    quantizing, because quantize applies banker's rounding: "8%" would then be
    accepted for 8.5 while "9%" was refused, which is an arbitrary distinction to
    impose on a writer. A half unit accepts either, and still refuses $118.40 for
    $118.45 - the tolerance there is half a cent.

    Rounding to a coarser figure is a legitimate way to describe a number.
    Changing it is not.
    """
    tolerance = Decimal(5).scaleb(-places - 1)  # half of the last written digit
    return any(abs(candidate - written) <= tolerance for candidate in sourced)


def named_windows(evidence: object) -> set[tuple[int, str]]:
    """The windows the evidence's keys name, as (length, unit): `{"60d": ...}` is (60, "d")."""
    found: set[tuple[int, str]] = set()
    if isinstance(evidence, Mapping):
        for key, value in evidence.items():
            match = _WINDOW_KEY.search(str(key))
            if match:
                found.add((int(match.group(1)), match.group(2)))
            found |= named_windows(value)
    elif isinstance(evidence, Iterable) and not isinstance(evidence, str | bytes):
        for item in evidence:
            found |= named_windows(item)
    return found


def _after_hebrew_prefix(text: str, start: int) -> bool:
    """Whether the hyphen at `start` follows a Hebrew prefix: "ב-20", "in 20"."""
    before = text[max(0, start - _HEBREW_PREFIX_REACH) : start]
    return _HEBREW_PREFIX.search(before) is not None


def _is_named_window(
    token: str, text: str, start: int, end: int, windows: set[tuple[int, str]]
) -> bool:
    """A window's length - "60-day", "ב-20 ימים" - that a key in the evidence names.

    The length is a whole number with no sign. Hebrew joins a preposition to a
    number with a hyphen, which `_NUMBER_PATTERN` reads as a minus, so that one
    hyphen is dropped first; a minus the writer wrote still names no window,
    and neither does a hyphen after a whole word.
    Measured on production 2026-11-20: "ב-20 ימים" was refused in 8 of an agent's
    18 scans though the history tool's `20d` named it (D416).
    """
    if token.startswith("-") and _after_hebrew_prefix(text, start):
        token = token[1:]
    if not token.isdigit():
        return False
    return any(
        (int(token), unit) in windows and pattern.match(text, end) is not None
        for unit, pattern in _WINDOW_AFTER.items()
    )


def _as_written(token: str, text: str, start: int) -> str:
    """The figure as its writer meant it. A hyphen glued to a word is the word's, not a
    minus: Hebrew joins a prefix to a number with one ("ב-39.69", "in 39.69"), and an agent
    sent back "-39.69" is corrected for a figure it never wrote. Matching is unaffected, as
    a sign is optional there."""
    if token.startswith("-") and start > 0 and text[start - 1].isalpha():
        return token[1:]
    return token


def _strings(value: object) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, Iterable) and not isinstance(value, bytes):
        for item in value:
            yield from _strings(item)


def stated_dates(evidence: object) -> set[str]:
    """The days the evidence states, as "YYYY-MM-DD"."""
    return {match.group(1) for s in _strings(evidence) for match in _DATE.finditer(s)}


def stated_times(evidence: object) -> set[tuple[int, int, int]]:
    """The times of day the evidence's timestamps state, as (hour, minute, second)."""
    return {
        (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))
        for s in _strings(evidence)
        for m in _STAMPED_CLOCK.finditer(s)
    }


def _stated_time(times: set[tuple[int, int, int]], m: re.Match[str]) -> bool:
    hour, minute, second = int(m.group(1)), int(m.group(2)), m.group(3)
    return any(
        (hour, minute) == (h, mi) and (second is None or int(second) == sec) for h, mi, sec in times
    )


def _stated(dates: set[str], month: str, day: str, year: str | None) -> bool:
    wanted = f"-{_MONTH_NUMBERS[month.lower()]:02d}-{int(day):02d}"
    return any(
        stated.endswith(wanted) and (year is None or stated.startswith(year)) for stated in dates
    )


def _as_checked(text: str, dates: set[str], times: set[tuple[int, int, int]]) -> str:
    """The text as the check reads it: dashes as "-", and a date the evidence states
    removed whole, written as digits or in words, and so is a time of day it states.
    The text shown is the writer's own.

    Measured 2026-11-03: a true Block quote was refused because the model wrote
    "2026-10-24 בשעה 13:15:00+00:00", the date apart from its time, and the 13 of
    the time was read as a figure (llm_calls 589, D379). A time the evidence does
    not state stays in and is checked, like a date.

    Measured 2026-10-26 over 445 Flash-Lite narrations: 34 of the 41 refused were
    true and quoted a timestamp ("2026-10-23T20:00:00+00:00"), refused for its 20
    and 00. A date whose day the evidence does not state stays in, and its digits
    are checked - so a wrong month in words ("20 בנובמבר" for 20 October, llm_calls
    476) is refused rather than passed on its day's digits (D323).
    """
    checked = _DATE.sub(
        lambda m: " " if m.group(1) in dates else m.group(0), text.translate(_DASHES)
    )
    checked = _DAY_MONTH.sub(
        lambda m: " " if _stated(dates, m.group(2), m.group(1), m.group(3)) else m.group(0),
        checked,
    )
    checked = _MONTH_DAY.sub(
        lambda m: " " if _stated(dates, m.group(1), m.group(2), m.group(3)) else m.group(0),
        checked,
    )
    return _CLOCK.sub(lambda m: " " if _stated_time(times, m) else m.group(0), checked)


def _figures(text: str, evidence: Mapping[str, object]) -> list[tuple[str, bool]]:
    """Each figure in `text`, as written, with whether the evidence supports it.
    A window's length a key names is not a figure, so it is left out, and so is a
    date the evidence states."""
    text = _as_checked(text, stated_dates(evidence), stated_times(evidence))
    sourced = sourced_values(evidence)
    as_percent = sourced_values(evidence, percent=True)
    windows = named_windows(evidence)
    figures: list[tuple[str, bool]] = []

    for match in _NUMBER_PATTERN.finditer(text):
        token = match.group()
        written = _parse(token)
        if written is None:
            continue
        places = -written.as_tuple().exponent if written.as_tuple().exponent < 0 else 0
        if _is_named_window(token, text, match.start(), match.end(), windows):
            continue
        scale = scale_after(text, match.start(), match.end())
        if scale is not None:
            # Checked as the sum it names, at the precision it was written:
            # "$47.9 billion" is 47,900,000,000 give or take 50,000,000.
            supported = _supported(written.scaleb(scale), places - scale, sourced)
        else:
            is_percent = _PERCENT_AFTER.match(text, match.end()) is not None
            supported = _supported(written, places, as_percent if is_percent else sourced)
        figures.append((_as_written(token, text, match.start()), supported))

    return figures


def unsourced_figures(text: str, evidence: Mapping[str, object]) -> list[str]:
    """Figures in `text` that the evidence does not support, in order of appearance."""
    return [figure for figure, supported in _figures(text, evidence) if not supported]


def quotes_any(text: str, evidence: Mapping[str, object]) -> bool:
    """Whether `text` quotes at least one figure of `evidence`, as the check reads figures."""
    return any(supported for _figure, supported in _figures(text, evidence))


def is_supported(text: str, evidence: Mapping[str, object]) -> bool:
    """True when every figure in `text` traces back to the evidence."""
    offenders = unsourced_figures(text, evidence)
    if offenders:
        log.warning("narration.unsourced_figures", figures=offenders, text=text[:200])
    return not offenders
