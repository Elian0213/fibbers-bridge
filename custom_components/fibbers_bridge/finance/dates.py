"""The day a payment was made. A bank books a card payment a day or more later, after a
weekend three; the real date and time are in a field of the bank or in the description.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import date
import re
from typing import Any

from .labels import DIRECT_DEBIT_RE

BOOKED_WITHIN_DAYS = 7  # a date in the text further before the booking is about something else

# "21-12-2030 14:32", "Datum: 21-12-2030 Tijd: 14:32". Without a time next to it a date
# is an invoice's or a period's, and "12.50 EUR" is no time.
_WRITTEN_RE = re.compile(
    r"(?P<label>\b(?:datum(?:/tijd)?|date(?:/time)?)\s*:\s*)?"
    r"(?<![\d./-])(?P<day>\d{2})[-/.](?P<month>\d{2})[-/.](?P<year>\d{4})"
    r"(?:\s+|\s*,?\s*(?:tijd|time)\s*:\s*)"
    r"(?P<time>(?:[01]\d|2[0-3])[:.][0-5]\d)(?!\d)(?!\s*(?:eur\b|€))",
    re.IGNORECASE,
)
_VALUE_DATE_RE = re.compile(r"(?:valutadatum|value date)\s*:?\s*$", re.IGNORECASE)
_FIELD_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}))?")
_FIELDS = ("transaction_datetime", "transaction_date")

Moment = tuple[date, str | None]  # the day, and its time (`HH:MM`) when that is known


def made_on(tx: Mapping[str, Any]) -> str:
    """The day it was made (ISO): the booking date when nothing says otherwise."""
    return tx.get("made") or tx["d"]


def as_booked(tx: Mapping[str, Any]) -> dict[str, Any]:
    """Without the day and time it was made, so it goes by its booking date."""
    return {key: value for key, value in tx.items() if key not in ("made", "t")}


def made_day(tx: Mapping[str, Any]) -> date:
    return date.fromisoformat(made_on(tx))


def _day(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _written(text: str, booked: date) -> Iterator[Moment]:
    """The dates in the text that can be this payment's, the labelled ones first."""
    found = sorted(_WRITTEN_RE.finditer(text), key=lambda match: match["label"] is None)
    for match in found:
        day = _day(f"{match['year']}-{match['month']}-{match['day']}")
        if day is None or _VALUE_DATE_RE.search(text[: match.start()]):
            continue
        if 0 <= (booked - day).days <= BOOKED_WITHIN_DAYS:
            yield day, match["time"].replace(".", ":")


def _given(raw: Mapping[str, Any], booked: date) -> Moment | None:
    """What the bank says itself, unless that is only the booking date again."""
    for field in _FIELDS:
        match = _FIELD_RE.match(value) if isinstance(value := raw.get(field), str) else None
        if match is None or (day := _day(match[1])) is None:
            continue
        time = match[2] if match[2] != "00:00" else None
        if day < booked or (day == booked and time):
            return day, time
    return None


def find_made(text: str, booked: str, raw: Mapping[str, Any] | None = None) -> Moment | None:
    """When a payment booked on `booked` was made, or None when nothing says so. A time
    only ever goes with the date it stands next to."""
    booked_day = _day(booked)
    # The bank takes a direct debit on the day it books it; a date in its text is the biller's.
    if booked_day is None or DIRECT_DEBIT_RE.search(text):
        return None
    written = next(_written(text, booked_day), None)
    given = _given(raw or {}, booked_day)
    if given is None:
        return written
    same_day = written is not None and written[0] == given[0]
    return written if same_day and given[1] is None else given
