"""The words banks put in front of the parts of a payment's text. They differ per bank, so
they are all here, with the small words that are no text of their own.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

import re

_NAME = r"naam|name"
_ABOUT = r"omschrijving|description"
_OTHERS = (
    r"iban|kenmerk|(?:valuta)?datum(?:/tijd)?|date(?:/time)?|value date|tijd|time|pasvolgnr|transactie|term|"
    r"machtiging id|incassant id|mandate id|creditor id"
)

NAME_RE = re.compile(rf"\b(?:{_NAME})\s*:\s*", re.IGNORECASE)
ABOUT_RE = re.compile(rf"\b(?:{_ABOUT})\s*:\s*", re.IGNORECASE)
LABEL_RE = re.compile(rf"\b(?:{_NAME}|{_ABOUT}|{_OTHERS})\s*:\s*", re.IGNORECASE)

DIRECT_DEBIT_RE = re.compile(
    r"\b(?:machtiging|incassant|mandate|creditor) ?id\b|\bsepa (?:incasso|direct debit)\b", re.IGNORECASE
)
TRANSFER_RE = re.compile(r"\bsepa (?:overboeking|credit transfer)\b", re.IGNORECASE)
# "Betaling van <name> <account>", in front of what the sender wrote.
SENT_BY_RE = re.compile(r"^\s*(?:betaling van|payment from)\s.*?\b[A-Z]{2}\.\.\w{4}\b\s*", re.IGNORECASE)

# Words that say nothing on their own, as in "Naar <account>".
SMALL_WORDS = frozenset({"naar", "van", "voor", "aan", "door", "from", "to", "for", "by", "with"})
