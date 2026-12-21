"""What the household sets once, not per bank entry: the category rules, the store
brands, own accounts at other banks and the savings-account pattern.

Kept in `.storage/fibbers_bridge.household`. The first load takes them over from
the bank entries' options (rules merged, the oldest entry's brands and pattern,
every entry's own IBANs); those options then stay unused.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import logging
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.storage import Store

from ..const import (
    CONF_KIND,
    DOMAIN,
    KIND_BANK,
    OPT_EXTRA_OWN_IBANS,
    OPT_RULES,
    OPT_SAVINGS_PATTERN,
    OPT_STORE_BRANDS,
)
from ..finance import categories, classify, merchants

_LOGGER = logging.getLogger(__name__)

SETTINGS = "settings"  # hass.data[DOMAIN] key
STORAGE_KEY = f"{DOMAIN}.household"
STORAGE_VERSION = 1

RULES = "rules"
STORE_BRANDS = "store_brands"
OWN_IBANS = "own_ibans"
SAVINGS_PATTERN = "savings_pattern"
CATEGORIES = "categories"  # `key = Label, mdi:icon` lines
OWN_COUNTERPARTIES = "own_counterparties"  # wallets and other banks: names or IBANs
SAVINGS_NAMES = "savings_names"  # {savings account id: name}
LANGUAGE = "language"  # auto (Home Assistant's), en or nl
LANGUAGES = ("auto", "en", "nl")
CATEGORIES_CHANGE = "categories_set"  # reported to listeners when the set of categories changes
TABLE_PCT = "table_threshold_pct"  # spending table: a cell this far from its row's average is flagged
TABLE_MIN = "table_threshold_min"  # and at least this much
RULES_VERSION = "rules_version"  # 2: the 0.13 default categories were offered

DEFAULTS: dict[str, Any] = {
    RULES: classify.DEFAULT_RULES,
    STORE_BRANDS: merchants.DEFAULT_STORE_BRANDS,
    OWN_IBANS: "",
    SAVINGS_PATTERN: merchants.DEFAULT_SAVINGS_PATTERN,
    CATEGORIES: "",
    OWN_COUNTERPARTIES: "",
    SAVINGS_NAMES: {},
    LANGUAGE: "auto",
    TABLE_PCT: 25.0,
    TABLE_MIN: 10.0,
    RULES_VERSION: 2,
}


def errors(values: dict[str, Any]) -> dict[str, str]:
    """Field errors for the texts a person edits."""
    found: dict[str, str] = {}
    if RULES in values:
        try:
            classify.parse_rules(values[RULES])
        except classify.RulesError as err:
            found[RULES] = "invalid_rules"
            _LOGGER.debug("Invalid rules: %s", err)
    if STORE_BRANDS in values:
        try:
            merchants.parse_brands(values[STORE_BRANDS])
        except merchants.BrandsError:
            found[STORE_BRANDS] = "invalid_store_brands"
    if SAVINGS_PATTERN in values:
        try:
            merchants.compile_savings_pattern(values[SAVINGS_PATTERN])
        except (re.error, ValueError):
            found[SAVINGS_PATTERN] = "invalid_savings_pattern"
    if CATEGORIES in values:
        try:
            categories.parse(values[CATEGORIES])
        except categories.CategoriesError:
            found[CATEGORIES] = "invalid_categories"
    return found


def from_entries(entries: Iterable[ConfigEntry]) -> dict[str, Any]:
    """The settings the bank entries had, oldest entry first."""
    ordered = sorted(
        (e for e in entries if e.data.get(CONF_KIND) == KIND_BANK),
        key=lambda e: (e.created_at, e.entry_id),
    )
    out = dict(DEFAULTS)
    if not ordered:
        return out
    first = ordered[0].options
    rules = first.get(OPT_RULES) or classify.DEFAULT_RULES
    for entry in ordered[1:]:
        try:
            rules = classify.merge_rules(rules, entry.options.get(OPT_RULES) or classify.DEFAULT_RULES)
        except classify.RulesError as err:
            _LOGGER.warning("Rules of %s not taken over: %s", entry.title, err)
    out[RULES] = rules
    out[STORE_BRANDS] = first.get(OPT_STORE_BRANDS) or merchants.DEFAULT_STORE_BRANDS
    out[SAVINGS_PATTERN] = first.get(OPT_SAVINGS_PATTERN) or merchants.DEFAULT_SAVINGS_PATTERN
    ibans: list[str] = []
    for entry in ordered:
        for text in classify.parse_keywords(str(entry.options.get(OPT_EXTRA_OWN_IBANS) or "")):
            if text.upper() not in (i.upper() for i in ibans):
                ibans.append(text.upper())
    out[OWN_IBANS] = "\n".join(ibans)
    return out


_IBAN_RE = re.compile(r"^[A-Z]{2}\d{2}[A-Z0-9]{8,30}$")


def _is_iban(text: str) -> bool:
    return bool(_IBAN_RE.match(text.replace(" ", "").upper()))


class Settings:
    """The household's settings, parsed, with listeners for changes."""

    def __init__(self, hass: HomeAssistant, data: dict[str, Any] | None = None) -> None:
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._listeners: list[Callable[[set[str]], None]] = []
        self.data: dict[str, Any] = {**DEFAULTS, **(data or {})}
        self.loaded = False
        self._parse()

    async def async_load(self, entries: Iterable[ConfigEntry]) -> None:
        stored = await self._store.async_load()
        if stored is None:
            stored = {**from_entries(entries), RULES_VERSION: 1}
        if stored.get(RULES_VERSION, 1) < 2:
            try:
                stored[RULES] = classify.upgrade_rules(stored.get(RULES) or classify.DEFAULT_RULES)
            except classify.RulesError as err:
                _LOGGER.warning("Rules not upgraded: %s", err)
            if stored.get(SAVINGS_PATTERN) == merchants.SAVINGS_PATTERN_V1:
                stored[SAVINGS_PATTERN] = merchants.DEFAULT_SAVINGS_PATTERN
            stored[RULES_VERSION] = 2
            await self._store.async_save(stored)
        self.data = {**DEFAULTS, **stored}
        self.loaded = True
        self._parse()

    def _parse(self) -> None:
        # Edits go through `errors` first; a broken value from elsewhere falls back.
        try:
            self.rules, self.categories = classify.parse_rules(self.data[RULES])
        except classify.RulesError as err:
            _LOGGER.warning("Category rules ignored: %s", err)
            self.rules, self.categories = classify.parse_rules(classify.DEFAULT_RULES)
        try:
            self.brands = merchants.parse_brands(self.data[STORE_BRANDS])
        except merchants.BrandsError as err:
            _LOGGER.warning("Store brands ignored: %s", err)
            self.brands = merchants.STORE_BRANDS
        try:
            self.savings_pattern = merchants.compile_savings_pattern(self.data[SAVINGS_PATTERN])
        except (re.error, ValueError) as err:
            _LOGGER.warning("Savings account pattern ignored: %s", err)
            self.savings_pattern = merchants.SAVINGS_RE
        try:
            self.looks = categories.parse(self.data[CATEGORIES])
        except categories.CategoriesError as err:
            _LOGGER.warning("Category labels ignored: %s", err)
            self.looks = {}

    @property
    def language(self) -> str:
        """`en` or `nl`: the *Language* option, else Home Assistant's language."""
        chosen = str(self.data.get(LANGUAGE) or "auto")
        return categories.language(self._hass.config.language if chosen == "auto" else chosen)

    def own_names(self) -> list[str]:
        """The own counterparties given by name (IBANs count as own IBANs)."""
        return [k for k in classify.parse_keywords(self.data[OWN_COUNTERPARTIES]) if not _is_iban(k)]

    def own_ibans(self) -> str:
        """Other own IBANs, those among the own counterparties included."""
        found = [k.upper() for k in classify.parse_keywords(self.data[OWN_COUNTERPARTIES]) if _is_iban(k)]
        return "\n".join([str(self.data[OWN_IBANS]), *found])

    def savings_names(self) -> dict[str, str]:
        return {str(k): str(v) for k, v in dict(self.data[SAVINGS_NAMES] or {}).items() if v}

    def labels(self) -> dict[str, str]:
        return {key: categories.label(key, self.language, self.looks) for key in self.categories}

    def describe(self) -> list[dict[str, Any]]:
        """Every category with its label, icon and order, for the cards."""
        return categories.describe(self.categories, self.language, self.looks)

    async def async_update(self, changes: dict[str, Any]) -> None:
        """Save `changes` and tell the listeners which keys changed."""
        changed = {k for k, v in changes.items() if self.data.get(k) != v}
        if not changed:
            return
        before = list(self.categories)
        self.data = {**self.data, **changes}
        self._parse()
        if self.categories != before:
            changed.add(CATEGORIES_CHANGE)
        await self._store.async_save(self.data)
        for listener in list(self._listeners):
            listener(changed)

    @callback
    def async_listen(self, listener: Callable[[set[str]], None]) -> CALLBACK_TYPE:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)


def settings(hass: HomeAssistant) -> Settings:
    """The loaded settings; the defaults before any bank entry loaded them."""
    domain = hass.data.setdefault(DOMAIN, {})
    if (found := domain.get(SETTINGS)) is None:
        found = domain[SETTINGS] = Settings(hass)
    return found


async def async_load_settings(hass: HomeAssistant) -> Settings:
    """Once per run, before the first bank entry builds its coordinator."""
    found = settings(hass)
    if not found.loaded:
        await found.async_load(hass.config_entries.async_entries(DOMAIN))
    return found
