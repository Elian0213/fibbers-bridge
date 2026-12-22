"""What the frontend may see of a transaction's text: account numbers masked, card
numbers, terminal ids and references gone. The store keeps the raw text.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

import re

from .merchants import SAVINGS_RE, masked_number

_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b", re.IGNORECASE)
# A field that starts with a date and time keeps those: they say when it was.
_FIELD_RE = re.compile(
    r"\b(?:pasvolgnr|pas(?:nr)?|kaart(?:nr)?|card(?: no)?|term(?:inal)?(?: id)?|transactie|"
    r"kenmerk|ref(?:erence)?|end-to-end id|machtiging id|incassant id|mandate id|"
    r"creditor id|trx|auth(?:orisation)? code)\b[.:]?\s*"
    r"(?:(?P<moment>\d{2}[-/.]\d{2}[-/.]\d{4}\s+\d{2}[:.]\d{2}(?:[:.]\d{2})?)(?![A-Z0-9])"
    r"(?:\s+(?=[A-Z0-9/\-.]*\d)[A-Z0-9][A-Z0-9/\-.]{5,})?"
    r"|(?=[A-Z0-9/\-.]*\d)[A-Z0-9][A-Z0-9/\-.]*)",
    re.IGNORECASE,
)
_CARD_RE = re.compile(r"\b\d{4,6}[ *xX]*[*xX]{4,}[ *xX]*\d{0,4}\b|[*xX]{4,}\s?\d{4}\b")
_LONG_NUMBER_RE = re.compile(r"(?<![\d.,:-])\d{8,}(?![\d.,:-])")
_MASKED_RE = re.compile(r"\b[A-Z]{2}\.\.\w{4}\b|(?:\b[A-Z] )?····\s?\w{4}\b", re.IGNORECASE)
_SPACES_RE = re.compile(r"\s{2,}")


def mask_iban(number: str) -> str:
    compact = number.replace(" ", "").upper()
    return f"{compact[:2]}..{compact[-4:]}"


def mask(text: str, pattern: re.Pattern[str] = SAVINGS_RE) -> str:
    """Every IBAN as `NL..1234`, every savings number as `S ···· 5678`."""

    def savings(match: re.Match[str]) -> str:
        spans = [match.span(i) for i in range(1, pattern.groups + 1) if match.start(i) >= 0]
        if not spans:
            return match.group(0)
        number = "".join(g for g in match.groups() if g).upper()
        start, end = spans[0][0] - match.start(), spans[-1][1] - match.start()
        whole = match.group(0)
        return whole[:start] + masked_number(number) + whole[end:]

    text = pattern.sub(savings, text or "")
    return _IBAN_RE.sub(_iban, text)


def _iban(match: re.Match[str]) -> str:
    compact = match.group(0).replace(" ", "")
    if not 15 <= len(compact) <= 34 or sum(c.isdigit() for c in compact) < 8:
        return match.group(0)
    return mask_iban(compact)


def redact(text: str | None, pattern: re.Pattern[str] = SAVINGS_RE) -> str:
    """`mask`, then card numbers, terminal ids and references dropped."""
    text = mask(text or "", pattern)
    text = _CARD_RE.sub("", text)
    text = _FIELD_RE.sub(lambda match: match["moment"] or "", text)
    text = _LONG_NUMBER_RE.sub("", text)
    return _SPACES_RE.sub(" ", text).strip(" ,;")


def without_numbers(text: str | None) -> str:
    """`redact`, with what it masked gone too: for a name to show on its own."""
    return _SPACES_RE.sub(" ", _MASKED_RE.sub("", redact(text))).strip(" ,;")
