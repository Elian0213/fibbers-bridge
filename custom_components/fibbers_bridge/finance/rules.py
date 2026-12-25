"""Which category a payment belongs to: categories with their keywords, and rules
that also look at the amount.

A keyword matches the counterparty name or the description, case-insensitive, on
word boundaries ("ns" matches "NS Groep", not "Hornbach"); a trailing `*` matches
the start of a word ("jumbo*" matches "JUMBO1234"), and `&` matches with or
without spaces. Amount rules go first; then the longest matching keyword wins, so
"uber eats" beats "uber" whatever the order. No Home Assistant imports.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
import re
from typing import Any

FALLBACK_CATEGORY = "overig"
ONE_OFF_CATEGORY = "eenmalig"
HOUSING_CATEGORY = "wonen"
BANK_FEES_CATEGORY = "bankkosten"
DEFAULT_ICON = "mdi:tag-outline"

# The default categories and their keywords: national chains and generic words.
DEFAULT_CATEGORIES: dict[str, tuple[str, ...]] = {
    "betaalverzoek": ("tikkie", "betaalverzoek*", "bunq.me", "payment request*"),
    "wonen": (
        "huur",
        "hypotheek*",
        "vve",
        "woonstichting*",
        "woningstichting*",
        "woningcorporatie*",
        "servicekosten",
    ),
    "vaste_lasten": (
        "vattenfall*",
        "eneco*",
        "essent",
        "greenchoice*",
        "vandebron*",
        "budget energie",
        "energiedirect*",
        "oxxio*",
        "ziggo*",
        "kpn*",
        "odido*",
        "t-mobile",
        "vodafone*",
        "simyo*",
        "lebara*",
        "youfone*",
        "netflix*",
        "spotify*",
        "disney*",
        "videoland*",
        "hbo",
        "apple.com/bill",
        "google one",
        "zilveren kruis",
        "cz",
        "vgz",
        "menzis*",
        "ditzo*",
        "ohra*",
        "interpolis*",
        "centraal beheer",
        "fbto*",
        "univé",
        "unive",
        "anwb*",
        "drinkwater*",
        "waterbedrijf*",
        "waterschap*",
        "gemeente*",
        "belastingen",
        "duo",
        "dienst uitvoering onderwijs",
        "het cak",
        "infomedics*",
    ),
    "boodschappen": (
        "albert heijn*",
        "ah to go",
        "jumbo*",
        "lidl*",
        "aldi*",
        "plus",
        "dirk",
        "dekamarkt*",
        "nettorama*",
        "coop",
        "spar",
        "vomar*",
        "hoogvliet*",
        "picnic*",
        "ekoplaza*",
        "crisp",
        "poiesz*",
        "jan linders",
        "makro*",
        "sligro*",
        "flink",
        "kaufland*",
        "supermarkt*",
    ),
    "bezorgd": (
        "thuisbezorgd*",
        "takeaway*",
        "uber eats",
        "deliveroo*",
        "just eat",
        "domino*",
        "new york pizza",
    ),
    "eten_buiten": (
        "mcdonald*",
        "burger king",
        "kfc",
        "starbucks*",
        "subway*",
        "febo*",
        "restaurant*",
        "eetcafe*",
        "café",
        "cafe",
        "brasserie*",
        "pizzeria*",
        "sushi*",
        "lunchroom*",
        "bakkerij*",
        "catering*",
        "snackbar*",
        "cafetaria*",
    ),
    "drogist_apotheek": (
        "kruidvat*",
        "etos*",
        "trekpleister*",
        "da drogist",
        "holland & barrett",
        "apotheek*",
        "pharmacy",
        "drogist*",
    ),
    "kleding": (
        "zara",
        "h&m",
        "primark*",
        "c&a",
        "uniqlo*",
        "zalando*",
        "about you",
        "we fashion",
        "jack & jones",
        "scotch & soda",
        "shoeby*",
        "nike*",
        "adidas*",
        "vans",
        "van haren",
        "omoda*",
        "the sting",
    ),
    "winkelen": (
        "bol.com",
        "amazon*",
        "coolblue*",
        "mediamarkt*",
        "action",
        "hema",
        "ikea*",
        "blokker*",
        "gamma*",
        "praxis*",
        "karwei*",
        "hornbach*",
        "wehkamp*",
        "aliexpress*",
        "temu",
        "shein*",
        "kwantum*",
        "xenos*",
        "flying tiger",
        "intertoys*",
        "bruna*",
        "ako",
        "bouwmarkt*",
        "intratuin*",
        "rituals*",
        "disney store*",
    ),
    "uitjes": (
        "pathe*",
        "pathé",
        "vue",
        "kinepolis*",
        "efteling*",
        "walibi*",
        "ticketmaster*",
        "eventim*",
        "paylogic*",
        "ticketswap*",
        "see tickets",
        "museum*",
        "dierentuin*",
        "bowling*",
        "escape room*",
        "ziggo dome*",
        "ziggodome*",
        "disneyland*",
        "disney on ice",
        "gemeentemuseum*",
    ),
    "vervoer": (
        "ns",
        "ns*",
        "ns groep",
        "ov-chipkaart",
        "ovpay",
        "ov-pay",
        "translink*",
        "arriva*",
        "connexxion*",
        "qbuzz*",
        "keolis*",
        "shell*",
        "bp",
        "esso*",
        "tango",
        "tinq*",
        "texaco*",
        "totalenergies*",
        "avia",
        "gulf",
        "q-park*",
        "parkmobile*",
        "yellowbrick*",
        "easypark*",
        "parkeren*",
        "swapfiets*",
        "uber",
        "bolt",
        "felyx*",
        "greenwheels*",
        "mywheels*",
        "snappcar*",
    ),
    "bankkosten": (
        "bankkosten",
        "betaalpakket*",
        "kosten rekening",
        "kosten betaalrekening",
        "debetrente",
        "rente",
        "bank fee*",
        "account fee*",
        "interest",
    ),
    "eenmalig": (),
    "overig": (),
}

# Corrections to the default keywords, for households that already have them: a
# brand's keyword also caught other names that start with it.
ADDED_KEYWORDS: dict[str, tuple[str, ...]] = {
    "uitjes": ("ziggo dome*", "ziggodome*", "disneyland*", "disney on ice", "gemeentemuseum*"),
    "winkelen": ("disney store*",),
}
NOW_WHOLE_WORDS = {"essent*": "essent", "zara*": "zara"}

DEFAULT_ICONS: dict[str, str] = {
    "betaalverzoek": "mdi:account-cash-outline",
    "wonen": "mdi:home-outline",
    "vaste_lasten": "mdi:file-document-outline",
    "boodschappen": "mdi:cart-outline",
    "bezorgd": "mdi:moped-outline",
    "eten_buiten": "mdi:silverware-fork-knife",
    "drogist_apotheek": "mdi:pill",
    "kleding": "mdi:tshirt-crew-outline",
    "winkelen": "mdi:shopping-outline",
    "uitjes": "mdi:ticket-outline",
    "vervoer": "mdi:car-outline",
    "bankkosten": "mdi:bank-outline",
    "eenmalig": "mdi:star-outline",
    "overig": "mdi:dots-horizontal-circle-outline",
}

# Card-network merchant category codes, used when no keyword matched.
MCC_CATEGORIES: dict[str, str] = {
    **dict.fromkeys(("5411", "5422", "5441", "5451", "5462", "5499"), "boodschappen"),
    **dict.fromkeys(("5811", "5812", "5813", "5814"), "eten_buiten"),
    **dict.fromkeys(
        ("5611", "5621", "5631", "5641", "5651", "5655", "5661", "5681", "5691", "5699"), "kleding"
    ),
    **dict.fromkeys(
        ("4111", "4112", "4121", "4131", "4784", "5172", "5541", "5542", "5552", "7523"), "vervoer"
    ),
    **dict.fromkeys(("7832", "7841", "7922", "7929", "7991", "7996", "7998", "7999"), "uitjes"),
    **dict.fromkeys(("4814", "4899", "4900"), "vaste_lasten"),
    **dict.fromkeys(
        ("5200", "5211", "5251", "5311", "5331", "5712", "5732", "5942", "5945", "5999"), "winkelen"
    ),
    **dict.fromkeys(("5122", "5912"), "drogist_apotheek"),
}

_SLUG_RE = re.compile(r"[^a-z0-9_]+")


def slug(text: str) -> str:
    return _SLUG_RE.sub("_", text.strip().lower()).strip("_")


def _body(keyword: str) -> str:
    """The pattern from the start of a word on; empty for a keyword without a word."""
    prefix = keyword.endswith("*")
    keyword = keyword.rstrip("*").strip().lower()
    if not keyword:
        return ""
    body = r"\s*&\s*".join(re.escape(part.strip()) for part in keyword.split("&"))
    return body + (r"[a-z0-9]*" if prefix else r"(?![a-z0-9])")


@lru_cache(maxsize=512)
def _any_of(keywords: tuple[str, ...]) -> re.Pattern[str]:
    """One pattern that finds any of them."""
    bodies = [body for keyword in keywords if (body := _body(keyword))]
    return re.compile(rf"(?<![a-z0-9])(?:{'|'.join(bodies)})" if bodies else r"(?!)")


@lru_cache(maxsize=4096)
def keyword_pattern(keyword: str) -> re.Pattern[str]:
    return _any_of((keyword,))


def haystack(tx: Mapping[str, Any]) -> str:
    # Terminal prefixes glue the name on with a "*" (BCK*SHOP); read it as a space.
    return f"{tx.get('shop') or ''} {tx.get('text') or ''}".lower().replace("*", " ")


def longest_match(tx: Mapping[str, Any], keywords: Iterable[str]) -> int:
    """The length of the longest keyword that matches; 0 when none does."""
    text = haystack(tx)
    return max((len(k.rstrip("*")) for k in keywords if keyword_pattern(k).search(text)), default=0)


def matches_any(tx: Mapping[str, Any], keywords: Iterable[str]) -> bool:
    return _any_of(tuple(keywords)).search(haystack(tx)) is not None


@dataclass(slots=True, frozen=True)
class Category:
    key: str
    label: str
    icon: str = DEFAULT_ICON
    keywords: tuple[str, ...] = ()
    order: int = 0


@dataclass(slots=True, frozen=True)
class AmountRule:
    """Payments that match a keyword and an amount go to `category`."""

    category: str
    keywords: tuple[str, ...]
    amounts: tuple[float, ...] = ()  # exact absolute amounts
    low: float | None = None  # or an absolute amount range, both ends included
    high: float | None = None

    def matches(self, text: str, amount: float) -> bool:
        if not any(keyword_pattern(k).search(text) for k in self.keywords):
            return False
        size = round(abs(amount), 2)
        if self.amounts:
            return size in self.amounts
        return self.low is not None and self.high is not None and self.low <= size <= self.high


@dataclass(slots=True, frozen=True)
class Rules:
    categories: tuple[Category, ...] = ()
    amount_rules: tuple[AmountRule, ...] = ()
    _patterns: tuple[tuple[re.Pattern[str], str], ...] = field(default=(), compare=False)
    _any: re.Pattern[str] = field(default=_any_of(()), compare=False)  # whether one matches at all

    @classmethod
    def build(
        cls, categories: Iterable[Category], amount_rules: Iterable[AmountRule] = ()
    ) -> Rules:
        ordered = tuple(sorted(categories, key=lambda c: (c.order, c.key)))
        if FALLBACK_CATEGORY not in {c.key for c in ordered}:
            ordered += (
                Category(
                    FALLBACK_CATEGORY,
                    "Overig",
                    DEFAULT_ICONS[FALLBACK_CATEGORY],
                    order=len(ordered),
                ),
            )
        # The longest keyword wins, and of two as long the first: in that order the first that
        # matches is the one.
        patterns = sorted(
            ((k, c.key) for c in ordered for k in c.keywords),
            key=lambda one: -len(one[0].rstrip("*")),
        )
        return cls(
            ordered,
            tuple(amount_rules),
            tuple((keyword_pattern(k), key) for k, key in patterns),
            _any_of(tuple(k for k, _ in patterns)),
        )

    @property
    def keys(self) -> list[str]:
        return [c.key for c in self.categories]

    def category(self, key: str) -> Category | None:
        return next((c for c in self.categories if c.key == key), None)

    def label(self, key: str) -> str:
        """As the household has it; one it took out of the rules by its key."""
        found = self.category(key)
        return found.label if found else key.replace("_", " ").capitalize()

    def categorize(self, tx: Mapping[str, Any]) -> str:
        """Amount rules first, then the longest keyword, then the MCC code, else `overig`."""
        text = haystack(tx)
        amount = float(tx.get("a") or 0.0)
        for rule in self.amount_rules:
            if rule.matches(text, amount):
                return rule.category
        if self._any.search(text):
            return next(key for pattern, key in self._patterns if pattern.search(text))
        mcc = MCC_CATEGORIES.get(str(tx.get("mcc") or ""))
        return mcc if mcc and mcc in self.keys else FALLBACK_CATEGORY


def default_rules(labels: Mapping[str, str] | None = None) -> Rules:
    return Rules.build(
        Category(
            key,
            (labels or {}).get(key, key.replace("_", " ").capitalize()),
            DEFAULT_ICONS.get(key, DEFAULT_ICON),
            keywords,
            order,
        )
        for order, (key, keywords) in enumerate(DEFAULT_CATEGORIES.items())
    )


def split(text: str) -> tuple[str, ...]:
    """A typed list: one per line or comma separated."""
    return tuple(k.strip().lower() for k in re.split(r"[,\n]", text or "") if k.strip())
