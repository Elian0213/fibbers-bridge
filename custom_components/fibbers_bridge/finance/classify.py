"""Pure bank logic: normalise transactions, categorise and classify them.

The category totals feed `sensor.bank_<category>_periode` (spent this pay period,
with `transactions: [{date, amount, shop}]`).

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass
from datetime import date, timedelta
import hashlib
import re
from typing import Any

from .kinds import DEFAULT_CURRENCY, SPEND_KINDS, money
from .merchants import SAVINGS_RE, clean_name, parse_time, savings_key, savings_number
from .redact import redact

# The Fibbers finance categories, in display order. `overig` is the fallback.
CATEGORIES: tuple[str, ...] = (
    "betaalverzoek",
    "wonen",
    "vaste_lasten",
    "boodschappen",
    "bezorgd",
    "eten_buiten",
    "drogist_apotheek",
    "kleding",
    "winkelen",
    "uitjes",
    "vervoer",
    "bankkosten",
    "eenmalig",
    "overig",
)
FALLBACK_CATEGORY = "overig"

# Default rules, one line per category: `category: keyword, keyword, …`.
# A keyword matches the counterparty name or the description, case-insensitive,
# on word boundaries (so "ns" matches "NS Groep" but not "Hornbach"). A keyword
# ending in `*` matches words starting with it ("ns*" matches "NSDorpstad"), which
# also catches a glued store number or a plural. Only national chains and generic
# words: no local shops. Payment requests come first, so a Tikkie for a dinner
# stays a payment request. Everyone edits them in the options.
DEFAULT_RULES = """\
betaalverzoek: tikkie, betaalverzoek*, bunq.me, payment request*
wonen: huur, hypotheek*, vve, woonstichting*, woningstichting*, woningcorporatie*, servicekosten
vaste_lasten: vattenfall*, eneco*, essent*, greenchoice*, vandebron*, budget energie, energiedirect*, oxxio*, ziggo*, kpn*, odido*, t-mobile, vodafone*, simyo*, lebara*, youfone*, netflix*, spotify*, disney*, videoland*, hbo, apple.com/bill, google one, zilveren kruis, cz, vgz, menzis*, ditzo*, ohra*, interpolis*, centraal beheer, fbto*, univé, unive, anwb*, drinkwater*, waterbedrijf*, waterschap*, gemeente*, belastingen, duo, dienst uitvoering onderwijs, het cak, infomedics*
boodschappen: albert heijn*, ah to go, jumbo*, lidl*, aldi*, plus, dirk, dekamarkt*, nettorama*, coop, spar, vomar*, hoogvliet*, picnic*, ekoplaza*, crisp, poiesz*, jan linders, makro*, sligro*, flink, kaufland*, supermarkt*
bezorgd: thuisbezorgd*, takeaway*, uber eats, deliveroo*, just eat, domino*, new york pizza
eten_buiten: mcdonald*, burger king, kfc, starbucks*, subway*, febo*, restaurant*, eetcafe*, café, cafe, brasserie*, pizzeria*, sushi*, lunchroom*, bakkerij*, catering*, snackbar*, cafetaria*
drogist_apotheek: kruidvat*, etos*, trekpleister*, da drogist, holland & barrett, apotheek*, pharmacy, drogist*
kleding: zara*, h&m, primark*, c&a, uniqlo*, zalando*, about you, we fashion, jack & jones, scotch & soda, shoeby*, nike*, adidas*, vans, van haren, omoda*, the sting
winkelen: bol.com, amazon*, coolblue*, mediamarkt*, action, hema, ikea*, blokker*, gamma*, praxis*, karwei*, hornbach*, wehkamp*, aliexpress*, temu, shein*, kwantum*, xenos*, flying tiger, intertoys*, bruna*, ako, bouwmarkt*, intratuin*, rituals*
uitjes: pathe*, pathé, vue, kinepolis*, efteling*, walibi*, ticketmaster*, eventim*, paylogic*, ticketswap*, see tickets, museum*, dierentuin*, bowling*, escape room*
vervoer: ns, ns*, ns groep, ov-chipkaart, ovpay, ov-pay, translink*, arriva*, connexxion*, qbuzz*, keolis*, shell*, bp, esso*, tango, tinq*, texaco*, totalenergies*, avia, gulf, q-park*, parkmobile*, yellowbrick*, easypark*, parkeren*, swapfiets*, uber, bolt, felyx*, greenwheels*, mywheels*, snappcar*
bankkosten: bankkosten, betaalpakket*, kosten rekening, kosten betaalrekening, debetrente, rente, bank fee*, account fee*, interest
eenmalig:
overig:
"""
# Categories added to the defaults in 0.13, appended to rules people had edited.
NEW_IN_V2 = ("betaalverzoek", "bezorgd", "drogist_apotheek", "bankkosten")

# The defaults until 0.12: stored rules equal to these become the new defaults.
RULES_V1 = """\
wonen: huur, hypotheek, vve, woonstichting, woningstichting, ymere, eigen haard, de alliantie, vestia, portaal, mitros
vaste_lasten: vattenfall, eneco, essent, greenchoice, vandebron, budget energie, energiedirect, oxxio, ziggo, kpn, odido, t-mobile, vodafone, simyo, lebara, youfone, netflix, spotify, disney, videoland, hbo, apple.com/bill, google one, zilveren kruis, cz, vgz, menzis, ditzo, ohra, interpolis, centraal beheer, fbto, univé, unive, anwb, waternet, vitens, evides, dunea, brabant water, pwn, oasen, waterschap, gemeente, duo, dienst uitvoering onderwijs, het cak, infomedics, kosten ing
boodschappen: albert heijn, ah to go, jumbo, lidl, aldi, plus, dirk, dekamarkt, nettorama, coop, spar, vomar, hoogvliet, picnic, ekoplaza, crisp, poiesz, jan linders, boni, makro, sligro, flink, getir, kaufland
eten_buiten: thuisbezorgd, takeaway, uber eats, deliveroo, mcdonald, mcdonalds, burger king, kfc, domino, new york pizza, starbucks, subway, febo, restaurant, eetcafe, café, cafe, brasserie, pizzeria, sushi, lunchroom, bakkerij, catering
kleding: zara, h&m, primark, c&a, uniqlo, zalando, about you, we fashion, jack & jones, scotch & soda, shoeby, nike, adidas, vans, schuurman schoenen, van haren, omoda, the sting
winkelen: bol.com, amazon, coolblue, mediamarkt, action, hema, ikea, blokker, kruidvat, etos, trekpleister, gamma, praxis, karwei, hornbach, wehkamp, aliexpress, temu, shein, kwantum, xenos, flying tiger, intertoys, bruna, ako, bouwmarkt, intratuin, mms online, rituals, galeria
uitjes: pathe, pathé, vue, kinepolis, efteling, walibi, ticketmaster, eventim, paylogic, ticketswap, see tickets, museum, dierentuin, artis, blijdorp, bowling, escape room
vervoer: ns, ns*, ns groep, ov-chipkaart, translink, gvb, ret, htm, arriva, connexxion, qbuzz, keolis, ebs, shell, bp, esso, tango, tinq, texaco, totalenergies, avia, gulf, q-park, parkmobile, yellowbrick, easypark, swapfiets, uber, bolt, felyx, greenwheels, mywheels, snappcar
eenmalig:
overig:
"""

# Card-network merchant category codes, used when no keyword matched.
MCC_CATEGORIES: dict[str, str] = {
    **dict.fromkeys(("5411", "5422", "5441", "5451", "5462", "5499"), "boodschappen"),
    **dict.fromkeys(("5811", "5812", "5813", "5814"), "eten_buiten"),
    **dict.fromkeys(
        ("5611", "5621", "5631", "5641", "5651", "5655", "5661", "5681", "5691", "5699"),
        "kleding",
    ),
    **dict.fromkeys(
        ("4111", "4112", "4121", "4131", "4784", "5172", "5541", "5542", "5552", "7523"),
        "vervoer",
    ),
    **dict.fromkeys(("7832", "7841", "7922", "7929", "7991", "7996", "7998", "7999"), "uitjes"),
    **dict.fromkeys(("4814", "4899", "4900"), "vaste_lasten"),
    **dict.fromkeys(("5200", "5211", "5251", "5311", "5331", "5712", "5732", "5942", "5945", "5999"), "winkelen"),
    **dict.fromkeys(("5122", "5912"), "drogist_apotheek"),
}

# Words in an incoming payment's description that mark it as salary.
DEFAULT_SALARY_KEYWORDS = "salaris, loon, salary, wage, payroll"

_SLUG_RE = re.compile(r"[^a-z0-9_]+")


def slug(text: str) -> str:
    """`Eten buiten` → `eten_buiten`; the form used in entity ids."""
    return _SLUG_RE.sub("_", text.strip().lower()).strip("_")


# --- rules -----------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class Rule:
    category: str
    pattern: re.Pattern[str]
    keyword: str  # as written: `lidl`, `parking @2.50|3.00`, `[fuel] @40-80`
    amounts: tuple[float, ...] = ()  # exact absolute amounts
    low: float | None = None  # an absolute amount range, both ends included
    high: float | None = None

    @property
    def by_amount(self) -> bool:
        return bool(self.amounts) or self.low is not None

    def matches(self, haystack: str, amount: float) -> bool:
        if not self.pattern.search(haystack):
            return False
        size = money(abs(amount))
        if self.amounts:
            return size in self.amounts
        if self.low is not None and self.high is not None:
            return self.low <= size <= self.high
        return True


# Shops of one kind, for `[group]` in a rule; a `[name]: kw, kw` line in the
# rules adds to them or defines new ones.
DEFAULT_GROUPS: dict[str, tuple[str, ...]] = {
    "fuel": ("shell", "bp", "esso", "tango", "tinq", "texaco", "totalenergies", "avia", "gulf", "argos"),
    "public_transport": ("ns", "ns groep", "ov-chipkaart", "ovpay", "translink", "arriva", "connexxion", "qbuzz", "keolis"),
    "pharmacy": ("apotheek", "pharmacy", "kruidvat", "etos", "trekpleister", "da drogist", "holland & barrett"),
    "supermarket": ("albert heijn", "jumbo", "lidl", "aldi", "plus", "dirk", "coop", "spar", "picnic", "vomar", "hoogvliet"),
}
_GROUP_RE = re.compile(r"^\[([a-z0-9_ ]+)\]$")
_AMOUNT_RE = re.compile(r"^\d+(?:\.\d{1,2})?$")


class RulesError(ValueError):
    """The rules text could not be parsed; the message names the line."""


def parse_keywords(text: str) -> list[str]:
    return [k.strip().lower() for k in re.split(r"[,\n]", text or "") if k.strip()]


def _keyword_pattern(keyword: str) -> re.Pattern[str]:
    """Word-ish boundaries that also work around "&", "." and "/" in names.

    `&` matches with or without spaces around it ("h&m" finds "H & M"), and a
    trailing `*` makes the keyword a prefix.
    """
    prefix = keyword.endswith("*")
    keyword = keyword.rstrip("*").strip()
    if not keyword:
        return re.compile(r"(?!)")
    body = r"\s*&\s*".join(re.escape(part.strip()) for part in keyword.split("&"))
    tail = r"[a-z0-9]*" if prefix else r"(?![a-z0-9])"
    return re.compile(r"(?<![a-z0-9])" + body + tail)


def _haystack(tx: Mapping[str, Any]) -> str:
    # Terminal prefixes glue the name on with a "*" (BCK*SHOP); read it as a space.
    return f"{tx.get('shop') or ''} {tx.get('text') or ''}".lower().replace("*", " ")


def _amounts(spec: str, lineno: int) -> tuple[tuple[float, ...], float | None, float | None]:
    """`12.50|13.00` (exact) or `10-15` (a range)."""
    if "-" in spec:
        low, _, high = (p.strip() for p in spec.partition("-"))
        if not (_AMOUNT_RE.match(low) and _AMOUNT_RE.match(high)) or float(low) > float(high):
            raise RulesError(f"line {lineno}: an amount range looks like @10-15")
        return (), float(low), float(high)
    parts = [p.strip() for p in spec.split("|")]
    if not parts or not all(_AMOUNT_RE.match(p) for p in parts):
        raise RulesError(f"line {lineno}: amounts look like @12.50 or @12.50|13.00")
    return tuple(money(float(p)) for p in parts), None, None


def _group_pattern(keywords: Iterable[str]) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{_keyword_pattern(k).pattern})" for k in keywords) or r"(?!)")


def _rule(category: str, token: str, groups: Mapping[str, tuple[str, ...]], lineno: int) -> Rule:
    """One keyword of a line: `kw`, `kw @12.50|13.00`, `kw @10-15`, `[group] @…`."""
    word, at, spec = (p.strip() for p in token.partition("@"))
    amounts, low, high = _amounts(spec, lineno) if at else ((), None, None)
    if not word:
        raise RulesError(f"line {lineno}: a keyword before @")
    if match := _GROUP_RE.match(word):
        name = slug(match[1])
        if name not in groups:
            raise RulesError(f"line {lineno}: no group [{name}]")
        pattern = _group_pattern(groups[name])
    else:
        pattern = _keyword_pattern(word)
    return Rule(category, pattern, token, amounts, low, high)


def parse_rules(text: str) -> tuple[list[Rule], list[str]]:
    """Parse `category: kw, kw` lines into (ordered rules, categories).

    Categories keep the order they appear in. A category with no keywords still
    exists (it can be filled by hand or by MCC codes). `overig` is always there.
    A keyword may take amounts (`parking @2.50|3.00`, `parking @2-5`, on the
    absolute amount) and may be a `[group]` of shops; `[group]: kw, kw` lines
    define or extend groups. Rules with amounts are tried before the others.
    """
    groups = dict(DEFAULT_GROUPS)
    lines: list[tuple[int, str, str]] = []
    for lineno, raw in enumerate((text or "").splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if ":" not in line:
            raise RulesError(f"line {lineno}: expected 'category: keyword, keyword'")
        name, _, rest = line.partition(":")
        if match := _GROUP_RE.match(name.strip().lower()):
            group = slug(match[1])
            groups[group] = (*groups.get(group, ()), *parse_keywords(rest))
            continue
        lines.append((lineno, name, rest))
    rules: list[Rule] = []
    categories: list[str] = []
    for lineno, name, rest in lines:
        category = slug(name)
        if not category:
            raise RulesError(f"line {lineno}: empty category name")
        if category not in categories:
            categories.append(category)
        rules += [_rule(category, keyword, groups, lineno) for keyword in parse_keywords(rest)]
    if FALLBACK_CATEGORY not in categories:
        categories.append(FALLBACK_CATEGORY)
    rules.sort(key=lambda r: not r.by_amount)  # stable: the order within each kind stays
    return rules, categories


def add_keyword(text: str, category: str, keyword: str) -> str:
    """The rules text with `keyword` added to `category`'s line (or a new line)."""
    keyword = " ".join(keyword.lower().split())
    if not keyword or any(ch in keyword for ch in ",:#"):
        raise RulesError("a keyword can't be empty or contain , : or #")
    category = slug(category)
    rules, categories = parse_rules(text)
    if category not in categories:
        raise RulesError(f"no category {category!r} in the rules")
    _rule(category, keyword, {**DEFAULT_GROUPS, **_groups(text)}, 1)  # raises on a bad @ or [group]
    if any(r.category == category and r.keyword == keyword for r in rules):
        return text
    lines = (text or "").splitlines()
    for i, raw in enumerate(lines):
        body, hash_, comment = raw.partition("#")
        name, colon, rest = body.partition(":")
        if colon and slug(name) == category:
            joined = f"{rest.rstrip()}, {keyword}" if rest.strip() else f" {keyword}"
            lines[i] = f"{name}:{joined}" + (f" {hash_}{comment}" if hash_ else "")
            return "\n".join(lines) + "\n"
    return "\n".join([*lines, f"{category}: {keyword}"]) + "\n"


def upgrade_rules(text: str) -> str:
    """Rules from before 0.13: the old defaults become the new ones; edited rules
    get the categories new in 0.13 appended (after the person's own lines, so
    those still win)."""
    if text.strip() == RULES_V1.strip():
        return DEFAULT_RULES
    _, have = parse_rules(text)
    new_rules, _ = parse_rules(DEFAULT_RULES)
    extra = [
        f"{category}: " + ", ".join(r.keyword for r in new_rules if r.category == category)
        for category in NEW_IN_V2
        if category not in have
    ]
    return text if not extra else text.rstrip("\n") + "\n" + "\n".join(extra) + "\n"


def merge_rules(base: str, other: str) -> str:
    """`base` with the categories and keywords of `other` it doesn't have yet."""
    rules, categories = parse_rules(other)
    _, have = parse_rules(base)
    text = base
    for category in categories:
        if category not in have and category != FALLBACK_CATEGORY:
            text = text.rstrip("\n") + f"\n{category}:\n"
            have.append(category)
    for rule in rules:
        text = add_keyword(text, rule.category, rule.keyword)
    return text


def _groups(text: str) -> dict[str, tuple[str, ...]]:
    found: dict[str, tuple[str, ...]] = {}
    for raw in (text or "").splitlines():
        name, colon, rest = raw.split("#", 1)[0].partition(":")
        if colon and (match := _GROUP_RE.match(name.strip().lower())):
            found[slug(match[1])] = (*found.get(slug(match[1]), ()), *parse_keywords(rest))
    return found


def categorize(tx: dict[str, Any], rules: list[Rule], categories: Iterable[str]) -> str:
    """First matching rule wins (those with amounts first); then the MCC code;
    then `overig`."""
    haystack = _haystack(tx)
    amount = float(tx.get("a") or 0.0)
    for rule in rules:
        if rule.matches(haystack, amount):
            return rule.category
    mcc = MCC_CATEGORIES.get(str(tx.get("mcc") or ""))
    if mcc and mcc in categories:
        return mcc
    return FALLBACK_CATEGORY


def matches_any(tx: Mapping[str, Any], keywords: list[str]) -> bool:
    haystack = _haystack(tx)
    return any(_keyword_pattern(k).search(haystack) for k in keywords)


# --- transactions ------------------------------------------------------------------


def _signed_amount(raw: dict[str, Any]) -> float | None:
    """Negative for money out. The indicator decides; without one, the bank's own sign."""
    try:
        value = float((raw.get("transaction_amount") or {})["amount"])
    except (KeyError, TypeError, ValueError):
        return None
    indicator = raw.get("credit_debit_indicator")
    if indicator == "DBIT":
        return -abs(value)
    if indicator == "CRDT":
        return abs(value)
    return value


def iban(value: Any) -> str | None:
    """`nl00 test 0000 0000 01` → `NL00TEST0000000001`; None for anything else."""
    if isinstance(value, str) and (compact := value.replace(" ", "").upper()):
        return compact
    return None


def _iban(identification: Any) -> str | None:
    return iban(identification.get("iban")) if isinstance(identification, dict) else None


def _party(raw: dict[str, Any], key: str) -> str:
    party = raw.get(key)
    if isinstance(party, dict) and isinstance(party.get("name"), str):
        return party["name"].strip()
    return ""


def normalize(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Enable Banking transaction → the compact form we store.

    Keys: `d` booking date (ISO), `a` signed amount (negative = money out),
    `shop` counterparty name, `text` description, `iban` counterparty IBAN,
    `mcc` merchant category code, and `t` the time (`HH:MM`) when the bank gives
    one. Only booked transactions are kept: pending ones
    reappear later as booked with another id and would be counted twice.
    """
    status = raw.get("status")
    if status not in (None, "BOOK"):
        return None
    amount = _signed_amount(raw)
    day = raw.get("booking_date") or raw.get("value_date") or raw.get("transaction_date")
    if amount is None or not isinstance(day, str) or len(day) < 10:
        return None
    if amount < 0:
        shop, counter_iban = _party(raw, "creditor"), _iban(raw.get("creditor_account"))
    else:
        shop, counter_iban = _party(raw, "debtor"), _iban(raw.get("debtor_account"))
    info = raw.get("remittance_information") or []
    if isinstance(info, str):
        info = [info]
    text = " ".join(str(i) for i in info if i).strip()
    if not shop:
        # Card payments at some banks only carry the merchant in the description.
        shop = text[:60]
    tx = {
        "d": day[:10],
        "a": money(amount),
        "shop": shop[:80],
        "text": text[:200],
        "iban": counter_iban,
        "mcc": raw.get("merchant_category_code"),
    }
    if time := parse_time(text, raw):
        tx["t"] = time
    return tx


def _entry_reference(raw: dict[str, Any]) -> str | None:
    value = raw.get("entry_reference")
    return value if isinstance(value, str) and value else None


def transaction_key(raw: dict[str, Any], tx: dict[str, Any]) -> str:
    """`entry_reference` (stable per account), else a content hash.

    Not `transaction_id`: Enable Banking says it may change between reads.
    """
    if ref := _entry_reference(raw):
        return f"id:{ref}"
    digest = hashlib.sha256(
        "|".join(str(tx.get(k)) for k in ("d", "a", "shop", "text", "iban")).encode()
    ).hexdigest()[:24]
    return f"h:{digest}"


def read_batch(raws: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """One read of an account → (transactions by key, keys it reports as cancelled).

    The keys are stable across reads, so storing a batch over what's stored adds
    nothing twice. Two genuinely identical transactions without bank ids in one
    read (two coffees, same price, same day) keep both: the second gets `#2`.
    """
    rows: dict[str, dict[str, Any]] = {}
    cancelled: set[str] = set()
    seen_in_batch: dict[str, int] = {}
    for raw in raws:
        if raw.get("status") == "CNCL" and (ref := _entry_reference(raw)):
            cancelled.add(f"id:{ref}")
            continue
        tx = normalize(raw)
        if tx is None:
            continue
        key = transaction_key(raw, tx)
        if key.startswith("h:"):
            n = seen_in_batch.get(key, 0) + 1
            seen_in_batch[key] = n
            if n > 1:
                key = f"{key}#{n}"
        rows[key] = tx
    for key in cancelled:
        rows.pop(key, None)
    return rows, cancelled


# --- views for the sensors -----------------------------------------------------------


@dataclass(slots=True)
class Classified:
    """Every transaction of the current accounts, with what it means."""

    key: str
    tx: dict[str, Any]
    kind: str  # "spend" | "refund" | "reimbursement" | "own" | "savings" | "salary" | "extra_income"
    category: str | None
    source: str = "rule"  # or "override": the category was set by hand


REFUND_DAYS = 120  # a refund comes from a counterparty paid within this many days
REVERSAL_DAYS = 7  # or reverses a payment of the same amount this recently


def _counterparty(tx: Mapping[str, Any]) -> str:
    return tx.get("iban") or clean_name(tx.get("shop")).lower()


def _refunds_or_reimbursements(items: list[Classified]) -> list[Classified]:
    paid: dict[str, list[date]] = {}
    amounts: dict[float, list[date]] = {}
    for item in items:
        if item.kind == "spend":
            day = date.fromisoformat(item.tx["d"])
            paid.setdefault(_counterparty(item.tx), []).append(day)
            amounts.setdefault(money(-item.tx["a"]), []).append(day)
    out = []
    for item in items:
        if item.kind != "refund":
            out.append(item)
            continue
        day = date.fromisoformat(item.tx["d"])
        same_party = any(0 <= (day - d).days <= REFUND_DAYS for d in paid.get(_counterparty(item.tx), ()))
        reversal = any(0 <= (day - d).days <= REVERSAL_DAYS for d in amounts.get(money(item.tx["a"]), ()))
        out.append(item if same_party or reversal else Classified(item.key, item.tx, "reimbursement", item.category))
    return out


def override(item: Classified, category: str) -> Classified:
    """A category set by hand wins over the rules: money out is spending in it,
    money in a refund to it."""
    return Classified(item.key, item.tx, "spend" if item.tx["a"] < 0 else "refund", category, "override")


def classify(
    transactions: dict[str, dict[str, Any]],
    *,
    rules: list[Rule],
    categories: list[str],
    own_ibans: Set[str],
    salary_keywords: list[str],
    savings_ibans: frozenset[str] = frozenset(),
    savings_keys: frozenset[str] = frozenset(),
    savings_pattern: re.Pattern[str] = SAVINGS_RE,
    own_names: Iterable[str] = (),
) -> list[Classified]:
    """Tell spending, refunds, own transfers, salary and extra income apart.
    `own_names` are counterparties that are the household's own (a wallet,
    another bank) by name: money to and from them is `own`, never spending.

    Money in that matches a category is a `refund` only when it comes from a
    counterparty that was paid before (within `REFUND_DAYS`) or reverses a
    payment of the same amount (within `REVERSAL_DAYS`); otherwise it's a
    `reimbursement`: a friend paying their share keeps the category for reporting
    but isn't taken off the spending.

    Transfers to or from the savings account of the goal (`savings_ibans` for a
    linked one, `savings_keys` for one only known from transfers) are `savings`;
    other own accounts, including any savings account a transfer names (found
    with `savings_pattern`), are `own`. Neither is spending or income.
    """
    out: list[Classified] = []
    names = list(own_names)
    for key, tx in transactions.items():
        counter = tx.get("iban")
        number = savings_number(tx, savings_pattern)
        if (counter and counter in savings_ibans) or (number and savings_key(number) in savings_keys):
            out.append(Classified(key, tx, "savings", None))
            continue
        if (counter and counter in own_ibans) or number or (names and matches_any(tx, names)):
            out.append(Classified(key, tx, "own", None))
            continue
        if tx["a"] < 0:
            out.append(Classified(key, tx, "spend", categorize(tx, rules, categories)))
            continue
        if matches_any(tx, salary_keywords):
            out.append(Classified(key, tx, "salary", None))
            continue
        category = categorize(tx, rules, categories)
        if category != FALLBACK_CATEGORY:
            # Money back from a shop we'd count as spending: a refund.
            out.append(Classified(key, tx, "refund", category))
        else:
            out.append(Classified(key, tx, "extra_income", None))
    return _refunds_or_reimbursements(out)


def category_totals(
    classified: list[Classified],
    categories: list[str],
    start: date,
    end: date,
    accounts: Mapping[str, str | None] | None = None,
) -> dict[str, dict[str, Any]]:
    """Per category: spent in [start, end) and the transactions behind it;
    `accounts` names the account of each transaction key."""
    lo, hi = start.isoformat(), end.isoformat()
    result: dict[str, dict[str, Any]] = {c: {"total": 0.0, "transactions": []} for c in categories}
    for item in sorted(classified, key=lambda c: (c.tx["d"], c.key)):
        if item.kind not in SPEND_KINDS or not lo <= item.tx["d"] < hi:
            continue
        bucket = result.setdefault(item.category or FALLBACK_CATEGORY, {"total": 0.0, "transactions": []})
        amount = -item.tx["a"]  # spending positive, refunds negative
        bucket["total"] += amount
        bucket["transactions"].append(
            {
                "date": item.tx["d"],
                "amount": money(amount),
                "shop": redact(item.tx["shop"]),
                "kind": "expense",
                "account": (accounts or {}).get(item.key),
            }
        )
    for bucket in result.values():
        bucket["total"] = money(bucket["total"])
    return result


def pick_balance(balances: list[dict[str, Any]]) -> tuple[float, str] | None:
    """Booked before available (available can include the overdraft), current first."""
    order = ("ITBD", "CLBD", "XPCD", "ITAV", "CLAV", "OPBD", "OPAV", "INFO", "OTHR")
    ranked = sorted(
        balances,
        key=lambda b: order.index(b.get("balance_type")) if b.get("balance_type") in order else 99,
    )
    for balance in ranked:
        amount = balance.get("balance_amount") or {}
        try:
            return float(amount["amount"]), str(amount.get("currency") or DEFAULT_CURRENCY)
        except (KeyError, TypeError, ValueError):
            continue
    return None


def fetch_window(today: date, last_sync: date | None, history_days: int) -> tuple[date, bool]:
    """(date_from, longest) for the next transactions fetch.

    The first fetch asks for as much history as the bank gives (up to
    `history_days`); later ones only re-read the last week, which also catches
    transactions a bank books a few days late.
    """
    if last_sync is None:
        return today - timedelta(days=history_days), True
    return min(last_sync, today) - timedelta(days=7), False
