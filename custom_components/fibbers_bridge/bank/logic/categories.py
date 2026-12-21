"""Categories as the cards show them: key, label, icon and order.

The keys and their order come from the rules; built-in keys have a label in
English and Dutch and an icon, and the *Categories* option (`key = Label,
mdi:icon` per line) overrides either for any key. No Home Assistant imports;
unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import re
from typing import Any

LANGUAGES = ("en", "nl")
DEFAULT_ICON = "mdi:tag-outline"

# key: (icon, English, Dutch)
BUILTIN: dict[str, tuple[str, str, str]] = {
    "wonen": ("mdi:home-outline", "Housing", "Wonen"),
    "vaste_lasten": ("mdi:file-document-outline", "Bills", "Vaste lasten"),
    "boodschappen": ("mdi:cart-outline", "Groceries", "Boodschappen"),
    "eten_buiten": ("mdi:silverware-fork-knife", "Eating out", "Eten buiten"),
    "bezorgd": ("mdi:moped-outline", "Ordering in", "Bezorgd eten"),
    "kleding": ("mdi:tshirt-crew-outline", "Clothing", "Kleding"),
    "winkelen": ("mdi:shopping-outline", "Shopping", "Winkelen"),
    "drogist_apotheek": ("mdi:pill", "Pharmacy & drugstore", "Drogist en apotheek"),
    "uitjes": ("mdi:ticket-outline", "Going out", "Uitjes"),
    "vervoer": ("mdi:car-outline", "Transport", "Vervoer"),
    "betaalverzoek": ("mdi:account-cash-outline", "Payment requests", "Betaalverzoeken"),
    "bankkosten": ("mdi:bank-outline", "Bank fees & interest", "Bankkosten en rente"),
    "eenmalig": ("mdi:star-outline", "One-off", "Eenmalig"),
    "overig": ("mdi:dots-horizontal-circle-outline", "Other", "Overig"),
}

_ICON_RE = re.compile(r"^mdi:[a-z0-9-]+$")
_KEY_RE = re.compile(r"[^a-z0-9_]+")


class CategoriesError(ValueError):
    """A *Categories* line that can't be read; the message names the line."""


@dataclass(slots=True, frozen=True)
class Look:
    label: str | None = None
    icon: str | None = None


def holiday_language(lang: str, supported: tuple[str, ...]) -> str | None:
    """The holidays package's language for ours (`en` → `en_US`), if it has one."""
    return next((s for s in supported if s.split("_")[0].lower() == lang), None)


def language(code: str | None) -> str:
    """`nl-BE` → `nl`; anything we don't have → `en`."""
    short = (code or "").split("-")[0].split("_")[0].lower()
    return short if short in LANGUAGES else "en"


def parse(text: str) -> dict[str, Look]:
    """`key = Label, mdi:icon` lines; either part may be left out (`key = , mdi:x`)."""
    out: dict[str, Look] = {}
    for number, raw in enumerate((text or "").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        key, eq, rest = line.partition("=")
        key = _KEY_RE.sub("_", key.strip().lower()).strip("_")
        if not eq or not key:
            raise CategoriesError(f"line {number}: expected `key = Label, mdi:icon`")
        label, _, icon = (p.strip() for p in rest.partition(","))
        if label.startswith("mdi:") and not icon:
            label, icon = "", label
        if icon and not _ICON_RE.match(icon):
            raise CategoriesError(f"line {number}: an icon looks like mdi:name")
        out[key] = Look(label or None, icon or None)
    return out


def label(key: str, lang: str = "en", looks: Mapping[str, Look] | None = None) -> str:
    if (look := (looks or {}).get(key)) and look.label:
        return look.label
    if (builtin := BUILTIN.get(key)) is not None:
        return builtin[2] if language(lang) == "nl" else builtin[1]
    return key.replace("_", " ").capitalize()


def icon(key: str, looks: Mapping[str, Look] | None = None) -> str:
    if (look := (looks or {}).get(key)) and look.icon:
        return look.icon
    return BUILTIN[key][0] if key in BUILTIN else DEFAULT_ICON


def describe(keys: Iterable[str], lang: str = "en", looks: Mapping[str, Look] | None = None) -> list[dict[str, Any]]:
    """Every category of the rules, in their order."""
    return [
        {
            "key": key,
            "label": label(key, lang, looks),
            "icon": icon(key, looks),
            "order": order,
            "builtin": key in BUILTIN,
        }
        for order, key in enumerate(keys)
    ]
