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
    r"\b(?:machtiging|incassant|mandate|creditor) ?id\b|\bsepa (?:incasso|direct debit)\b",
    re.IGNORECASE,
)
TRANSFER_RE = re.compile(r"\bsepa (?:overboeking|credit transfer)\b", re.IGNORECASE)
# "Betaling van <name> <account>", in front of what the sender wrote.
SENT_BY_RE = re.compile(
    r"^\s*(?:betaling van|payment from)\s.*?\b[A-Z]{2}\.\.\w{4}\b\s*", re.IGNORECASE
)

# In front of a number of the sender's own, without a colon as often as with one. The label
# goes when its number does.
_NUMBER_OF = (
    r"(?:relatie|polis|factuur|klant|contract|order|bestel|debiteur(?:en)?|dossier|lid(?:maatschaps?)?)(?:nummer|nr)|"
    r"betalingskenmerk|(?:customer|client|policy|invoice|contract|order|membership|reference) (?:number|no|nr)"
)
NUMBER_LABEL_RE = re.compile(
    rf"(?:[-–—]\s+)?\b(?:{_NUMBER_OF})\b\.?\s*:?\s*(?P<number>\S+)(?:\s+[-–—](?=\s))?",
    re.IGNORECASE,
)

# Between the two days of a period.
UNTIL = frozenset({"-", "–", "—", "t/m", "tot", "until", "to"})

# Words that say nothing on their own, as in "Naar <account>".
SMALL_WORDS = frozenset({"naar", "van", "voor", "aan", "door", "from", "to", "for", "by", "with"})

# What an employer pays back, unless the text also says it's the salary.
CLAIM_WORDS = ("declaratie*", "onkosten*", "expense claim*")
SALARY_WORDS = ("salaris*", "loon", "salary", "wage*", "payroll")

# How the tax office writes a monthly allowance, all in capitals: "MAAND JAN. NR.<number>
# VOORSCHOT ZORGTOESLAG 2031 (<name>) MEER INFO OP …".
MONTHLY_ALLOWANCE_RE = re.compile(
    r"\bMAAND (?P<month>[A-Z]{3,9}\.?) (?:NR\.? ?(?:\S*\d\S* )?)?(?P<what>[A-Z][A-Z ]*?) (?P<year>\d{4})\b"
)
