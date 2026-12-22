"""Counterparty names: clean them, group supermarkets, find savings accounts.

Store brands and the savings-account pattern are options; the defaults here are
Dutch. No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from functools import lru_cache
import hashlib
import re
from typing import Any

# Payment-terminal and PSP prefixes in front of the merchant name.
_PREFIX_RE = re.compile(r"^(bck|ccv|sumup|zettle|sns|ideal)[ _]+")
_LEADING_NUMBER_RE = re.compile(r"^[0-9]+ ")
_PAYMENT_REQUEST_RE = re.compile(
    r" via (tikkie|bunq|rabo betaalverzoek|stichting mollie payments|mollie)\b.*$"
)
_TERMINAL_RE = re.compile(r" +(fil ?)?[0-9].*$")
_LEGAL_FORM_RE = re.compile(r" +b\.? ?v\.?$")
_SPACES_RE = re.compile(r"\s+")


@lru_cache(maxsize=8192)
def clean_name(name: str | None) -> str:
    """`BCK*Bakkerij Jansen fil 3615` → `Bakkerij Jansen`.

    Drops terminal prefixes (BCK*, CCV*, SumUp, Zettle_), a leading store number,
    trailing terminal and card numbers, and a B.V.; folds a payment request paid
    through Tikkie, bunq and the like into `<name> (betaalverzoek)`.
    """
    text = _SPACES_RE.sub(" ", (name or "").lower().replace("*", " ")).strip()
    text = _LEADING_NUMBER_RE.sub("", text)
    text = _PREFIX_RE.sub("", text)
    request = bool(_PAYMENT_REQUEST_RE.search(text))
    text = _PAYMENT_REQUEST_RE.sub("", text)
    text = _TERMINAL_RE.sub("", text)
    text = _LEGAL_FORM_RE.sub("", text).strip()
    if not text:
        return "?"
    text = text.title()
    return f"{text} (betaalverzoek)" if request else text


_STAR_PREFIX_RE = re.compile(r"^\s*(?:paypal|pp|sq|sumup|zettle|bck|ccv|google|apple\.com/bill)\s*\*\s*", re.I)
_PSP_RE = re.compile(
    r"^(?:bck|ccv|sumup|izettle|zettle|sns|ideal|pay\.nl|mollie|stripe|adyen|buckaroo|"
    r"multisafepay|worldline|ccv pay|cm\.com)\b[ _:*-]*",
    re.I,
)
_COLUMNS_RE = re.compile(r"\s{2,}|,")
_COUNTRY_RE = re.compile(
    r"\s+(?:nl|nld|be|bel|de|deu|fr|fra|gb|gbr|uk|es|esp|it|ita|lu|lux|at|aut|ie|irl|dk|dnk|se|swe|us|usa)$",
    re.I,
)
_LEGAL_RE = re.compile(r"\s+(?:b\.? ?v\.?|n\.? ?v\.?|v\.? ?o\.? ?f\.?|gmbh|ltd\.?|inc\.?|s\.?a\.?r\.?l\.?|sa)$", re.I)
_REQUEST_SHOP_RE = re.compile(
    r"^(.+?)\s+via\s+(?:tikkie|bunq|rabo betaalverzoek|stichting mollie payments|mollie)\b", re.I
)
_REQUEST_APP_RE = re.compile(r"^(?:aab\s+inz\s+)?(?:tikkie|bunq betaalverzoek|betaalverzoek)\b", re.I)
_REQUEST_NOISE_RE = re.compile(r"^(?:tikkie id\b.*|van\s.*|[A-Z]{2}\.\.\d{4}|\d+)$", re.I)
TITLE_CAP = 40


def merchant(name: str | None) -> str:
    """The shop as a person would name it: `SumUp *Example Shop  CITY NL` → `Example Shop`.

    Drops payment-processor prefixes, the city column after a run of spaces or a
    comma, a country code, terminal, card and date tails and a legal form.
    """
    text = _STAR_PREFIX_RE.sub("", name or "")
    text = _COLUMNS_RE.split(text.strip(), 1)[0]
    text = _SPACES_RE.sub(" ", text.replace("*", " ")).strip()
    text = _LEADING_NUMBER_RE.sub("", text)
    text = _PSP_RE.sub("", text)
    text = _PAYMENT_REQUEST_RE.sub("", text.lower())
    text = _TERMINAL_RE.sub("", text)
    text = _COUNTRY_RE.sub("", text)
    text = _LEGAL_RE.sub("", text).strip(" -.")
    return text.title() if text else ""


# --- a shop the bank only gives as its payment provider --------------------------------

_PROVIDER = (
    r"(?:c ?& ?m|bck|ccv(?: pay)?|sumup|i?zettle|sns|ideal|pay\.nl|mollie|stripe|adyen|buckaroo|"
    r"multisafepay|worldline|cm\.com)"
)
_ONLY_PROVIDER_RE = re.compile(rf"\s*{_PROVIDER}(?![^\W\d_])[\W\d_]*", re.I)
_AFTER_PROVIDER_RE = re.compile(rf"(?<!\w){_PROVIDER}[ *_:-]+(?=\w)", re.I)
# What comes after a label with a number, up to the next word, is no name.
FIELD = (
    r"\b(?:pasvolgnr|pas(?:nr)?|kaart(?:nr)?|card(?: no)?|term(?:inal)?(?: id)?|transactie|"
    r"kenmerk|ref(?:erence)?|end-to-end id|machtiging id|incassant id|mandate id|"
    r"creditor id|trx|auth(?:orisation)? code)\b[.:]?\s*"
)
_NUMBERED_RE = re.compile(rf"{FIELD}(?=[A-Z0-9/\-.]*\d)[A-Z0-9][A-Z0-9/\-.]*", re.I)
_MOMENT_RE = re.compile(r"\b\d{2}[-/.]\d{2}[-/.]\d{4}\b(?:\s+\d{2}[:.]\d{2}(?:[:.]\d{2})?\b)?")
_LABEL_RE = re.compile(
    r"\b(?:naam|name|omschrijving|description|iban|kenmerk|(?:valuta)?datum(?:/tijd)?|tijd|"
    r"pasvolgnr|transactie|term)\s*:\s*", re.I
)
_NAMED_RE = re.compile(r"\b(?:naam|name)\s*:\s*", re.I)
_ACCOUNT_RE = re.compile(r"\b[A-Z]{2}\d{2} ?[A-Z]{4}(?: ?\d){6,14}\b", re.I)
_PHONE_PAY_RE = re.compile(r"^(?:apple|google) pay$", re.I)


def _parts(text: str) -> list[str]:
    """The pieces of a description with words in them, without numbered fields and accounts."""
    for noise in (_NUMBERED_RE, _MOMENT_RE, _LABEL_RE, _ACCOUNT_RE):
        text = noise.sub("  ", text)
    parts = [part.strip() for part in _COLUMNS_RE.split(text)]
    return [part for part in parts if any(c.isalpha() for c in part)]


def shop_name(tx: Mapping[str, Any]) -> str:
    """The shop as the bank gives it. When that is only a payment provider's prefix, the
    name in the description, or else the first piece of it. A prefix with a name after it
    stays: people wrote rules for those."""
    shop, text = tx.get("shop") or "", tx.get("text") or ""
    if not _ONLY_PROVIDER_RE.fullmatch(shop):
        return shop
    for before_name in (_NAMED_RE, _AFTER_PROVIDER_RE):
        if (match := before_name.search(text)) and (found := _parts(text[match.end() :])):
            return found[0]
    parts = _parts(text)
    return next((part for part in parts if not _PHONE_PAY_RE.match(part)), parts[0] if parts else shop)


def payment_request(shop: str | None, text: str | None) -> tuple[str, str | None] | None:
    """(person, request text) of a payment request paid through Tikkie, bunq and
    the like, or None."""
    if match := _REQUEST_SHOP_RE.match((shop or "").strip()):
        return match[1].strip(), (text or "").strip() or None
    if not _REQUEST_APP_RE.match((shop or "").strip()):
        return None
    parts = [p.strip() for p in (text or "").split(",")]
    parts = [p for p in parts if p and not _REQUEST_NOISE_RE.match(p)]
    if len(parts) >= 2:
        return parts[-1], parts[0]
    return (parts[0], None) if parts else ("?", None)


_TITLES = frozenset({"hr", "dhr", "heer", "mw", "mevr", "mevrouw", "mr", "mrs", "ms"})


def person_key(name: str | None) -> str:
    """A person's name to compare: banks differ in order, capitals, dots and titles."""
    words = re.findall(r"[^\W\d_]+", (name or "").lower())
    return " ".join(sorted(word for word in words if word not in _TITLES))


def title(name: str, cap: int = TITLE_CAP) -> str:
    return name if len(name) <= cap else name[: cap - 1].rstrip() + "…"


# --- store brands ----------------------------------------------------------------

# `needle: Brand` lines. A needle matches whole words of the lower-cased
# counterparty name ("plus" doesn't match "Plusminus"; a store number right after
# it does). The first matching line wins.
DEFAULT_STORE_BRANDS = """\
albert heijn: Albert Heijn
ah to go: Albert Heijn
jumbo: Jumbo
lidl: Lidl
aldi: Aldi
nettorama: Nettorama
plus: Plus
dirk: Dirk
dekamarkt: DekaMarkt
vomar: Vomar
spar: Spar
coop: Coop
hoogvliet: Hoogvliet
picnic: Picnic
kaufland: Kaufland
ekoplaza: Ekoplaza
poiesz: Poiesz
jan linders: Jan Linders
crisp: Crisp
flink: Flink
"""

Brands = tuple[tuple[re.Pattern[str], str], ...]


class BrandsError(ValueError):
    """A store-brand line that isn't `needle: Brand`."""


def _needle(needle: str) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z0-9])" + re.escape(_SPACES_RE.sub(" ", needle.strip().lower())) + r"(?![a-z])")


def brands(pairs: Iterable[tuple[str, str]]) -> Brands:
    """(needle, brand) pairs; the first matching needle wins."""
    return tuple((_needle(needle), brand) for needle, brand in pairs if needle.strip() and brand.strip())


def parse_brands(text: str) -> Brands:
    """`needle: Brand` lines → (pattern, brand); blank lines and `#` comments skipped."""
    out = []
    for number, raw in enumerate((text or "").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        needle, colon, brand = line.partition(":")
        needle, brand = _SPACES_RE.sub(" ", needle.strip().lower()), brand.strip()
        if not colon or not needle or not brand:
            raise BrandsError(f"line {number}: expected `needle: Brand`")
        out.append((_needle(needle), brand))
    return tuple(out)


STORE_BRANDS = parse_brands(DEFAULT_STORE_BRANDS)


def store_brand(name: str | None, brands: Brands = STORE_BRANDS) -> str:
    """The supermarket brand of a counterparty, else its cleaned name."""
    low = _SPACES_RE.sub(" ", (name or "").lower().replace("*", " "))
    for pattern, brand in brands:
        if pattern.search(low):
            return brand
    return clean_name(name)


# --- own savings accounts that aren't linked ------------------------------------

# "Oranje Spaarrekening A12345678", "Spaarrekening 12345678", "Savings account
# B1234567" as counterparty or in the description. The capture groups together
# are the account number, the text before them its name.
DEFAULT_SAVINGS_PATTERN = r"(?:oranje\s+)?(?:spaarrekening|savings account)\s+([a-z])?\s?(\d{5,10})\b"
SAVINGS_PREFIX = "cp:"


def compile_savings_pattern(text: str) -> re.Pattern[str]:
    """Case-insensitive; raises re.error, or ValueError without a capture group."""
    pattern = re.compile(text, re.IGNORECASE)
    if pattern.groups < 1:
        raise ValueError("the pattern needs a capture group for the account number")
    return pattern


SAVINGS_RE = compile_savings_pattern(DEFAULT_SAVINGS_PATTERN)


def _savings_match(tx: dict[str, Any], pattern: re.Pattern[str]) -> re.Match[str] | None:
    return pattern.search(f"{tx.get('shop') or ''} {tx.get('text') or ''}")


def _number(match: re.Match[str]) -> str:
    return "".join(g for g in match.groups() if g).upper()


def savings_number(tx: dict[str, Any], pattern: re.Pattern[str] = SAVINGS_RE) -> str | None:
    """The savings account number a transfer names (`A12345678`), if any."""
    match = _savings_match(tx, pattern)
    return (_number(match) or None) if match else None


def savings_key(number: str) -> str:
    """Stable option value for an unlinked savings account; not the number itself."""
    return SAVINGS_PREFIX + hashlib.sha256(number.upper().encode()).hexdigest()[:16]


def masked_number(number: str) -> str:
    """`A ···· 5678`: a letter prefix, if any, and the last 4 characters."""
    prefix = f"{number[0]} " if number[:1].isalpha() else ""
    return f"{prefix}···· {number[-4:]}"


def savings_accounts(
    transactions: list[dict[str, Any]], pattern: re.Pattern[str] = SAVINGS_RE
) -> dict[str, tuple[str, str]]:
    """{option value: (name, masked number)} for every own savings account the
    transfers name, sorted by name and number."""
    found: dict[str, tuple[str, str]] = {}
    for tx in transactions:
        match = _savings_match(tx, pattern)
        if match is None or not (number := _number(match)):
            continue
        first = min(s for i in range(1, pattern.groups + 1) if (s := match.start(i)) >= 0)
        name = match.string[match.start() : first].strip().title() or "Savings"
        found.setdefault(savings_key(number), (name, masked_number(number)))
    return dict(sorted(found.items(), key=lambda item: item[1]))


def savings_numbers(
    transactions: list[dict[str, Any]], pattern: re.Pattern[str] = SAVINGS_RE
) -> dict[str, str]:
    """{option value: account number} of the savings accounts the transfers name.
    The number stays inside the bridge; only its masked form is shown."""
    found: dict[str, str] = {}
    for tx in transactions:
        if (number := savings_number(tx, pattern)) is not None:
            found.setdefault(savings_key(number), number)
    return found


def savings_candidates(
    transactions: list[dict[str, Any]], pattern: re.Pattern[str] = SAVINGS_RE
) -> dict[str, str]:
    """{option value: label}, e.g. `Oranje Spaarrekening A ···· 5678`."""
    return {
        key: f"{name} {number}"
        for key, (name, number) in savings_accounts(transactions, pattern).items()
    }
