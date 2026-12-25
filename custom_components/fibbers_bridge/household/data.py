"""What the bank entries and the household entry share while they're loaded.

One transaction database, the bank coordinators, the household coordinator and
the household as the bank entries make it up. The database opens with the first
of these entries and closes with the last.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util.hass_dict import HassKey

from ..bank.store import FILENAME, TransactionStore
from ..const import CONF_ACCOUNTS, CONF_ASPSP, CONF_KIND, DOMAIN, KIND_BANK, KIND_HOUSEHOLD
from ..finance.household import Household, account_key, build
from ..finance.merchants import masked_number
from ..finance.payday import Period
from ..finance.redact import mask_iban
from ..finance.transactions import Names, names, savings_name
from .config import HouseholdConfig

if TYPE_CHECKING:
    from ..bank.coordinator import BankCoordinator
    from .coordinator import HouseholdCoordinator


def _no_holiday(_: date) -> str | None:
    return None


@dataclass(slots=True)
class FinanceData:
    db: TransactionStore
    banks: dict[str, BankCoordinator] = field(default_factory=dict)  # by entry id
    household: HouseholdCoordinator | None = None
    home: Household = field(default_factory=Household)
    config: HouseholdConfig | None = None  # None: no household entry yet, the defaults apply
    period: Period | None = None  # the household's pay period, once worked out
    holiday: Callable[[date], str | None] = _no_holiday  # the household country's holiday names
    overrides: dict[str, str] = field(
        default_factory=dict
    )  # transaction key → category set by hand
    unsub_stop: CALLBACK_TYPE | None = None
    fixed: date | None = None  # the last day whose budget doesn't change any more
    holds: int = 0  # who asked the household to wait, see `one_update`
    waiting: bool = False  # and whether something changed meanwhile


FINANCE: HassKey[FinanceData] = HassKey(f"{DOMAIN}_finance")


def finance(hass: HomeAssistant) -> FinanceData | None:
    return hass.data.get(FINANCE)


async def async_finance(hass: HomeAssistant) -> FinanceData:
    """The shared state; the first caller opens the database."""
    if (data := hass.data.get(FINANCE)) is not None:
        return data
    data = hass.data[FINANCE] = FinanceData(TransactionStore(hass.config.path(FILENAME)))

    async def on_stop(_: Event) -> None:
        data.unsub_stop = None
        await _async_close(hass, data)

    data.unsub_stop = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_stop)
    await data.db.async_open()
    data.overrides = await data.db.async_overrides()
    return data


async def async_release(hass: HomeAssistant) -> None:
    """An entry let go; the last one closes the database."""
    if (data := hass.data.get(FINANCE)) is None or data.banks or data.household is not None:
        return
    if data.unsub_stop is not None:
        data.unsub_stop()
    await _async_close(hass, data)


async def _async_close(hass: HomeAssistant, data: FinanceData) -> None:
    if hass.data.get(FINANCE) is data:
        hass.data.pop(FINANCE)
        await data.db.async_close()


def entries_of(hass: HomeAssistant, kind: str) -> list[ConfigEntry]:
    """This integration's entries of one kind, oldest first."""
    return sorted(
        (e for e in hass.config_entries.async_entries(DOMAIN) if e.data.get(CONF_KIND) == kind),
        key=lambda e: (e.created_at, e.entry_id),
    )


def bank_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    return entries_of(hass, KIND_BANK)


def counting_bank(hass: HomeAssistant, account: str) -> str | None:
    """The entry that counts an account several banks link: the oldest one that has
    it. Goes by the config entries, so it doesn't depend on which loads first."""
    return next(
        (
            entry.entry_id
            for entry in bank_entries(hass)
            if entry.disabled_by is None
            and account in {account_key(a) for a in entry.data.get(CONF_ACCOUNTS) or []}
        ),
        None,
    )


def household_entry(hass: HomeAssistant) -> ConfigEntry | None:
    return next(iter(entries_of(hass, KIND_HOUSEHOLD)), None)


@callback
def async_banks_changed(hass: HomeAssistant) -> None:
    """A bank entry synced or re-derived: the household works itself out again."""
    if (data := hass.data.get(FINANCE)) is None or data.household is None:
        return
    if data.holds:
        data.waiting = True
        return
    data.household.async_banks_changed()


@contextmanager
def one_update(hass: HomeAssistant) -> Iterator[None]:
    """While several banks change, the household waits and works itself out once."""
    if (data := hass.data.get(FINANCE)) is None:
        yield
        return
    data.holds += 1
    try:
        yield
    finally:
        data.holds -= 1
        if data.waiting and not data.holds:
            data.waiting = False
            async_banks_changed(hass)


async def async_household_up_to_date(hass: HomeAssistant) -> None:
    if (data := hass.data.get(FINANCE)) is not None and data.household is not None:
        await data.household.async_up_to_date()


@callback
def async_rederive(hass: HomeAssistant) -> None:
    """Every bank works its numbers out again, from what is stored."""
    if (data := hass.data.get(FINANCE)) is not None:
        with one_update(hass):
            for bank in list(data.banks.values()):
                bank.rederive()


@callback
def async_rebuild_home(hass: HomeAssistant) -> None:
    """Bank entries or the household's settings changed: rebuild the household
    and let every bank sort its transactions again."""
    if (data := hass.data.get(FINANCE)) is None:
        return
    config = data.config or HouseholdConfig()
    banks = sorted(
        data.banks.values(), key=lambda c: (c.config_entry.created_at, c.config_entry.entry_id)
    )
    data.home = build(
        (bank.member for bank in banks),
        config.joint_name,
        config.savings_prefix,
        config.own_ibans,
        config.savings_account,
        config.set_aside.account if config.set_aside else None,
    )
    async_rederive(hass)


def config(hass: HomeAssistant) -> HouseholdConfig:
    """The household entry's settings; the defaults while there is none."""
    data = hass.data.get(FINANCE)
    return data.config if data is not None and data.config is not None else HouseholdConfig()


def account_names(hass: HomeAssistant) -> Names:
    """How transactions name the household's accounts and categories."""
    data = hass.data.get(FINANCE)
    settings = config(hass)
    banks = list(data.banks.values()) if data else []
    return names(
        data.home if data else Household(),
        settings.savings_pattern,
        settings.labels(),
        settings.savings_names,
        (str(bank.config_entry.data.get(CONF_ASPSP) or "") for bank in banks),
        (
            word
            for bank in banks
            for rule in bank.income_rules
            if rule.kind == "allowance"
            for word in rule.keywords
        ),
    )


def loaded_banks(hass: HomeAssistant, entry_id: str | None = None) -> list[BankCoordinator]:
    """Loaded bank coordinators, or the one for `entry_id`."""
    found = [
        entry.runtime_data
        for entry in bank_entries(hass)
        if entry.state is ConfigEntryState.LOADED and entry_id in (None, entry.entry_id)
    ]
    if not found:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_bank")
    return found


def loaded_household(hass: HomeAssistant) -> HouseholdCoordinator:
    """The household coordinator, once it has worked something out."""
    data = hass.data.get(FINANCE)
    if data is None or data.household is None or data.household.data is None:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_household")
    return data.household


def _set_aside_for(settings: HouseholdConfig, account: str) -> str | None:
    found = settings.set_aside
    return found.purpose if found is not None and found.account == account else None


def default_savings_name(hass: HomeAssistant, account: str) -> str:
    """What a savings account is called without a name of its own."""
    data = hass.data.get(FINANCE)
    home = data.home if data else Household()
    if (linked := home.account(account)) is not None:
        return linked.label
    numbers = (
        bank.savings_numbers().get(account) for bank in (data.banks.values() if data else ())
    )
    number = next((one for one in numbers if one), None)
    return savings_name(number, home.savings_name) if number else home.savings_name


def savings_accounts(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Every own savings account: linked ones, and those only transfers name.
    Numbers are masked."""
    data = hass.data.get(FINANCE)
    if data is None:
        return []
    home, settings = data.home, config(hass)
    known = settings.savings_names
    out: list[dict[str, Any]] = [
        {
            "id": a.key,
            "name": known.get(a.key) or a.label,
            "number": mask_iban(a.iban) if a.iban else None,
            "linked": True,
            "renamed": a.key in known,
            "set_aside_for": _set_aside_for(settings, a.key),
        }
        for a in home.accounts
        if a.role == "savings"
    ]
    seen: dict[str, str] = {}
    for bank in data.banks.values():
        for key, number in bank.savings_numbers().items():
            seen.setdefault(key, number)
    out += [
        {
            "id": key,
            "name": known.get(key) or savings_name(number, home.savings_name),
            "number": masked_number(number),
            "linked": False,
            "renamed": key in known,
            "set_aside_for": _set_aside_for(settings, key),
        }
        for key, number in sorted(seen.items(), key=lambda kv: kv[1])
    ]
    return out
