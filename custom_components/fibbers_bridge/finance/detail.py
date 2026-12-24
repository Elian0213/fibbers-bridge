"""What the bank says about a payment, short: `method`, how it was paid when the bank says
so, and `detail`, its text without the name, account numbers, dates and references.

A card payment is told from the bank's own text, which has a country, a masked card number
or a phone wallet in it. Only the answer leaves this module. No Home Assistant imports;
unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from functools import lru_cache
import re
from typing import Any

from .dates import made_on
from .labels import (
    ABOUT_RE,
    DIRECT_DEBIT_RE,
    LABEL_RE,
    NAME_RE,
    SENT_BY_RE,
    SMALL_WORDS,
    TRANSFER_RE,
)
from .merchants import SAVINGS_RE, payment_request
from .redact import MASKED_RE, redact

DETAIL_CAP = 80
WORD_LETTERS = 4  # what is left has a word this long, or a date
REFERENCE_DIGITS = 5  # a number this long is a reference

_COUNTRY_RE = re.compile(
    r"\b(?:NLD|BEL|DEU|LUX|FRA|GBR|IRL|ESP|PRT|ITA|AUT|CHE|DNK|SWE|POL|CZE|HUN|HRV|GRC|TUR|USA)\b"
)
_CARD_NUMBER_RE = re.compile(r"\d\*{2,}|\*{2,}\s?\d{2}|\b[xX]{4,}\s?\d{4}\b")
_WALLET_RE = re.compile(r"\b(?:apple|google) pay\b", re.IGNORECASE)

_MONTH = (
    r"(?:jan(?:uari|uary)?|feb(?:ruari|ruary)?|mrt|maart|mar(?:ch)?|apr(?:il)?|mei|may|jun[ie]?|jul[iy]?|"
    r"aug(?:ustus|ust)?|sep(?:tember)?|o[kc]t(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_DAY = r"\d{1,2}[-/.]\d{1,2}[-/.]\d{4}|\d{4}-\d{2}-\d{2}"
_DATE_RE = re.compile(rf"\b(?:{_DAY}|\d{{1,2}} {_MONTH}|{_MONTH} \d{{4}})\b", re.IGNORECASE)
_ONLY_DAY_RE = re.compile(_DAY)
_MOMENT_RE = re.compile(rf"\b(?:{_DAY})[ T]+\d{{2}}[:.]\d{{2}}(?:[:.]\d{{2}})?\b")
_AMOUNT_RE = re.compile(r"\d{1,3}(?:[.,]?\d{3})*[.,]\d{2}")
_DASHES = frozenset("-–—")
_LEGAL_FORM = r"(?:\s+(?:b\.? ?v|n\.? ?v|ltd|inc|gmbh)\b\.?)?"
_EDGES = " ,;:-–—"


def is_card_payment(tx: Mapping[str, Any]) -> bool:
    text = tx.get("text") or ""
    return not NAME_RE.search(text) and bool(
        tx.get("mcc") or _COUNTRY_RE.search(text) or _CARD_NUMBER_RE.search(text) or _WALLET_RE.search(text)
    )


def method(tx: Mapping[str, Any]) -> str | None:
    """`request`, `card`, `debit` or `transfer` when the bank says so."""
    if payment_request(tx.get("shop"), tx.get("text")):
        return "request"
    if is_card_payment(tx):
        return "card"
    text = tx.get("text") or ""
    if DIRECT_DEBIT_RE.search(text):
        return "debit"
    return "transfer" if TRANSFER_RE.search(text) else None


@lru_cache(maxsize=2048)
def _name_re(name: str) -> re.Pattern[str]:
    """The name as whole words, with a legal form after it."""
    return re.compile(rf"(?<!\S){re.escape(name)}{_LEGAL_FORM}(?=[,;:.]*(?:\s|$))", re.IGNORECASE)


def _written(day: str) -> set[str]:
    """An ISO date the ways a bank writes it."""
    return {day, *(f"{date.fromisoformat(day):{form}}" for form in ("%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y"))}


def _cut(text: str) -> str:
    """At most `DETAIL_CAP` characters, cut at a word."""
    if len(text) <= DETAIL_CAP:
        return text
    start = text[:DETAIL_CAP]
    return start.rsplit(" ", 1)[0].rstrip(_EDGES) + "…" if " " in start else start[:-1] + "…"


def _is_reference(word: str) -> bool:
    """Letters and digits mixed, or a long number; not a date or an amount."""
    word = word.strip(".,;:()€")
    if _ONLY_DAY_RE.fullmatch(word) or _AMOUNT_RE.fullmatch(word):
        return False
    digits = sum(c.isdigit() for c in word)
    return digits >= REFERENCE_DIGITS or (digits > 0 and any(c.isalpha() for c in word))


def _without_references(text: str) -> str:
    """Those words gone, with the dash after or before them."""
    words = text.split()
    gone = {i for i, word in enumerate(words) if _is_reference(word)}
    gone |= {i for i, word in enumerate(words) if word in _DASHES and gone & {i - 1, i + 1}}
    return " ".join(word for i, word in enumerate(words) if i not in gone)


def _says_something(text: str) -> bool:
    if _DATE_RE.search(text):
        return True
    stripped = (word.strip(".,;:!?()'\"“”‘’") for word in text.split())
    words = (word for word in stripped if word.lower() not in SMALL_WORDS)
    # A web address is no word: it has a dot in it.
    parts = (re.split(r"[-/&'’]", word) for word in words)
    return any(all(p.isalpha() or not p for p in word) and max(map(len, word)) >= WORD_LETTERS for word in parts)


def detail(
    tx: Mapping[str, Any],
    how: str | None,
    name: str,
    note: str | None,
    banks: Iterable[str] = (),
    pattern: re.Pattern[str] = SAVINGS_RE,
) -> str | None:
    """Of a payment request its `note`. Else the text behind the bank's label for it, or a text
    without labels, without what is shown already: the `name`, the bank and the day. `how` is
    the payment's `method`."""
    if how == "request":
        return _cut(note) if note and note != name and any(c.isalpha() for c in note) else None
    if how == "card":
        return None
    text = redact(tx.get("text"), pattern)
    if about := ABOUT_RE.search(text):
        text = text[about.end() :]
    if following := LABEL_RE.search(text):
        text = text[: following.start()]
    text = MASKED_RE.sub(" ", SENT_BY_RE.sub("", text))
    names = [name, *banks]
    shop = tx.get("shop") or ""
    if not (tx.get("text") or "").startswith(shop):  # else the bank gave no name, and it's the text itself
        names.append(redact(shop, pattern))
    for gone in sorted(filter(None, names), key=len, reverse=True):
        text = _name_re(gone).sub(" ", text)
    text = _MOMENT_RE.sub(" ", text)
    if not about:
        days = _written(tx["d"]) | _written(made_on(tx))
        text = " ".join(word for word in text.split() if word not in days)
    text = _without_references(text).strip(_EDGES)
    return _cut(text) if _says_something(text) else None
