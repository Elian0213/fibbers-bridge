"""Pure bank logic: normalise transactions, categorise them, cut pay periods.

Nothing here imports Home Assistant or does I/O, so it is unit-tested directly.

The output matches the Fibbers finance contract (docs/finance.md in
fibbers-home-assistant):

* `sensor.bank_<category>_periode` — amount spent this pay period, with
  `transactions: [{date, amount, shop}]`
* `sensor.spaarrekening` — `last_withdrawal`, `months`, `today_in`, `today_out`
* `sensor.bank_extra_inkomen` — running total of income that isn't salary
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
import hashlib
import re
from typing import Any

from .merchants import SAVINGS_RE, parse_time, savings_key, savings_number

# The Fibbers finance categories, in display order. `overig` is the fallback.
CATEGORIES: tuple[str, ...] = (
    "wonen",
    "vaste_lasten",
    "boodschappen",
    "eten_buiten",
    "kleding",
    "winkelen",
    "uitjes",
    "vervoer",
    "eenmalig",
    "overig",
)
FALLBACK_CATEGORY = "overig"

# Default rules, one line per category: `category: keyword, keyword, …`.
# A keyword matches the counterparty name or the description, case-insensitive,
# on word boundaries (so "ns" matches "NS Groep" but not "Hornbach"). A keyword
# ending in `*` matches words starting with it ("ns*" matches "NSDorpstad"). These are
# Dutch merchants because Fibbers started in the Netherlands; everyone edits
# them in the integration's options.
DEFAULT_RULES = """\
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
    keyword: str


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


def _haystack(tx: dict[str, Any]) -> str:
    # Terminal prefixes glue the name on with a "*" (BCK*SHOP); read it as a space.
    return f"{tx.get('shop') or ''} {tx.get('text') or ''}".lower().replace("*", " ")


def parse_rules(text: str) -> tuple[list[Rule], list[str]]:
    """Parse `category: kw, kw` lines into (ordered rules, categories).

    Categories keep the order they appear in. A category with no keywords still
    exists (it can be filled by hand or by MCC codes). `overig` is always there.
    """
    rules: list[Rule] = []
    categories: list[str] = []
    for lineno, raw in enumerate((text or "").splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if ":" not in line:
            raise RulesError(f"line {lineno}: expected 'category: keyword, keyword'")
        name, _, rest = line.partition(":")
        category = slug(name)
        if not category:
            raise RulesError(f"line {lineno}: empty category name")
        if category not in categories:
            categories.append(category)
        for keyword in parse_keywords(rest):
            rules.append(Rule(category, _keyword_pattern(keyword), keyword))
    if FALLBACK_CATEGORY not in categories:
        categories.append(FALLBACK_CATEGORY)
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


def categorize(tx: dict[str, Any], rules: list[Rule], categories: Iterable[str]) -> str:
    """First matching keyword wins; then the MCC code; then `overig`."""
    haystack = _haystack(tx)
    for rule in rules:
        if rule.pattern.search(haystack):
            return rule.category
    mcc = MCC_CATEGORIES.get(str(tx.get("mcc") or ""))
    if mcc and mcc in categories:
        return mcc
    return FALLBACK_CATEGORY


def matches_any(tx: dict[str, Any], keywords: list[str]) -> bool:
    haystack = _haystack(tx)
    return any(_keyword_pattern(k).search(haystack) for k in keywords)


# --- pay period ------------------------------------------------------------------


def _payday_in(year: int, month: int, day: int) -> date:
    """Payday in a month; a day past the month's end falls on its last day."""
    year += (month - 1) // 12
    month = (month - 1) % 12 + 1
    return date(year, month, min(day, monthrange(year, month)[1]))


def pay_period(today: date, payday: int = 25) -> tuple[date, date]:
    """(first day, next payday) of the pay period `today` falls in.

    Mirrors `payPeriod()` in Fibbers' src/cards/money/period.ts, so the bridge
    and the cards always agree on what "this period" is.
    """
    payday = max(1, min(31, int(payday)))
    start = _payday_in(today.year, today.month, payday)
    if start > today:
        start = _payday_in(today.year, today.month - 1, payday)
    end = _payday_in(start.year, start.month + 1, payday)
    return start, end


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


def _iban(identification: Any) -> str | None:
    if isinstance(identification, dict):
        iban = identification.get("iban")
        if isinstance(iban, str) and iban:
            return iban.replace(" ", "").upper()
    return None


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
        shop, iban = _party(raw, "creditor"), _iban(raw.get("creditor_account"))
    else:
        shop, iban = _party(raw, "debtor"), _iban(raw.get("debtor_account"))
    info = raw.get("remittance_information") or []
    if isinstance(info, str):
        info = [info]
    text = " ".join(str(i) for i in info if i).strip()
    if not shop:
        # Card payments at some banks only carry the merchant in the description.
        shop = text[:60]
    tx = {
        "d": day[:10],
        "a": round(amount, 2),
        "shop": shop[:80],
        "text": text[:200],
        "iban": iban,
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


def merge(
    existing: dict[str, dict[str, Any]], raws: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Add fetched transactions to the stored ones, de-duplicated by key.

    Two genuinely identical transactions without bank ids in one fetch (two
    coffees, same price, same day) keep both: the second gets a `#2` suffix.
    """
    merged = dict(existing)
    seen_in_batch: dict[str, int] = {}
    for raw in raws:
        if raw.get("status") == "CNCL" and (ref := _entry_reference(raw)):
            merged.pop(f"id:{ref}", None)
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
        merged[key] = tx
    return merged


def cancelled(existing: dict[str, dict[str, Any]], raws: list[dict[str, Any]]) -> set[str]:
    """Keys of stored transactions this read reports as cancelled."""
    return {
        key
        for raw in raws
        if raw.get("status") == "CNCL"
        and (ref := _entry_reference(raw))
        and (key := f"id:{ref}") in existing
    }


def prune(transactions: dict[str, dict[str, Any]], keep_from: date) -> dict[str, dict[str, Any]]:
    cutoff = keep_from.isoformat()
    return {k: t for k, t in transactions.items() if t["d"] >= cutoff}


# --- views for the sensors -----------------------------------------------------------


@dataclass(slots=True)
class Classified:
    """Every transaction of the current accounts, with what it means."""

    key: str
    tx: dict[str, Any]
    kind: str  # "spend" | "refund" | "own" | "savings" | "salary" | "extra_income"
    category: str | None


def classify(
    transactions: dict[str, dict[str, Any]],
    *,
    rules: list[Rule],
    categories: list[str],
    own_ibans: set[str],
    salary_keywords: list[str],
    savings_ibans: frozenset[str] = frozenset(),
    savings_keys: frozenset[str] = frozenset(),
    savings_pattern: re.Pattern[str] = SAVINGS_RE,
) -> list[Classified]:
    """Tell spending, refunds, own transfers, salary and extra income apart.

    Transfers to or from the savings account of the goal (`savings_ibans` for a
    linked one, `savings_keys` for one only known from transfers) are `savings`;
    other own accounts, including any savings account a transfer names (found
    with `savings_pattern`), are `own`. Neither is spending or income.
    """
    out: list[Classified] = []
    for key, tx in transactions.items():
        iban = tx.get("iban")
        number = savings_number(tx, savings_pattern)
        if (iban and iban in savings_ibans) or (number and savings_key(number) in savings_keys):
            out.append(Classified(key, tx, "savings", None))
            continue
        if (iban and iban in own_ibans) or number:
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
    return out


def category_totals(
    classified: list[Classified], categories: list[str], start: date, end: date
) -> dict[str, dict[str, Any]]:
    """Per category: spent in [start, end) and the transactions behind it."""
    lo, hi = start.isoformat(), end.isoformat()
    result: dict[str, dict[str, Any]] = {c: {"total": 0.0, "transactions": []} for c in categories}
    for item in sorted(classified, key=lambda c: (c.tx["d"], c.key)):
        if item.kind not in ("spend", "refund") or not lo <= item.tx["d"] < hi:
            continue
        bucket = result.setdefault(item.category or FALLBACK_CATEGORY, {"total": 0.0, "transactions": []})
        amount = -item.tx["a"]  # spending positive, refunds negative
        bucket["total"] += amount
        bucket["transactions"].append(
            {"date": item.tx["d"], "amount": round(amount, 2), "shop": item.tx["shop"]}
        )
    for bucket in result.values():
        bucket["total"] = round(bucket["total"], 2)
    return result


def savings_summary(
    transactions: dict[str, dict[str, Any]], today: date, months: int = 12
) -> dict[str, Any]:
    """`sensor.spaarrekening` attributes from the savings account's transactions."""
    first_month = _payday_in(today.year, today.month - (months - 1), 1)
    buckets: dict[str, dict[str, float]] = {}
    for i in range(months):
        m = _payday_in(first_month.year, first_month.month + i, 1)
        buckets[m.strftime("%Y-%m")] = {"in": 0.0, "out": 0.0}
    last_withdrawal: str | None = None
    today_in = today_out = 0.0
    iso_today = today.isoformat()
    for tx in transactions.values():
        month = tx["d"][:7]
        if tx["a"] < 0:
            if last_withdrawal is None or tx["d"] > last_withdrawal:
                last_withdrawal = tx["d"]
            if month in buckets:
                buckets[month]["out"] += -tx["a"]
            if tx["d"] == iso_today:
                today_out += -tx["a"]
        else:
            if month in buckets:
                buckets[month]["in"] += tx["a"]
            if tx["d"] == iso_today:
                today_in += tx["a"]
    return {
        "last_withdrawal": last_withdrawal,
        "months": [
            {"month": m, "in": round(v["in"], 2), "out": round(v["out"], 2)}
            for m, v in buckets.items()
        ],
        "today_in": round(today_in, 2),
        "today_out": round(today_out, 2),
    }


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
            return float(amount["amount"]), str(amount.get("currency") or "EUR")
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
