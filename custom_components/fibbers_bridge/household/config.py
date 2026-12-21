"""The household entry's settings, read once per change into plain values."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
import logging
from typing import Any

from homeassistant.util import dt as dt_util

from ..const import (
    DEFAULT_HOLIDAY_COUNTRY,
    DEFAULT_JOINT_NAME,
    DEFAULT_SAVINGS_NAME,
    DEFAULT_TIGHT_THRESHOLD,
    NO_SAVINGS_ACCOUNT,
    OPT_FIXED_COSTS,
    OPT_GOAL_AMOUNT,
    OPT_GOAL_DATE,
    OPT_HOLIDAY_COUNTRY,
    OPT_JOINT_NAME,
    OPT_MAIN_EARNER,
    OPT_SAVINGS_ACCOUNT,
    OPT_SAVINGS_ANCHOR_AMOUNT,
    OPT_SAVINGS_ANCHOR_DATE,
    OPT_SAVINGS_NAME,
    OPT_TIGHT_THRESHOLD,
)
from ..finance import fixed_costs, savings

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class HouseholdConfig:
    goal_amount: float = 0.0
    goal_date: date | None = None
    main_earner: str | None = None
    savings_account: str | None = None  # the goal's account: a linked key or an unlinked id
    holiday_country: str = DEFAULT_HOLIDAY_COUNTRY
    tight_threshold: float = DEFAULT_TIGHT_THRESHOLD
    joint_name: str = DEFAULT_JOINT_NAME
    savings_prefix: str = DEFAULT_SAVINGS_NAME
    anchor: savings.Anchor | None = None
    fixed_edits: fixed_costs.Edits = field(default_factory=fixed_costs.Edits)

    def goal(self, today: date, amount: float | None = None, when: date | None = None) -> savings.Goal | None:
        amount = self.goal_amount if amount is None else amount
        when = when or self.goal_date
        return savings.Goal(amount, when) if amount > 0 and when is not None and when > today else None


def _date(value: Any) -> date | None:
    return dt_util.parse_date(str(value or ""))


def from_options(options: Mapping[str, Any], country: str | None = None) -> HouseholdConfig:
    try:
        edits = fixed_costs.parse_edits(options.get(OPT_FIXED_COSTS, ""))
    except fixed_costs.EditsError as err:
        _LOGGER.warning("Fixed-cost edits ignored: %s", err)
        edits = fixed_costs.Edits()
    anchor_day = _date(options.get(OPT_SAVINGS_ANCHOR_DATE))
    account = options.get(OPT_SAVINGS_ACCOUNT)
    return HouseholdConfig(
        goal_amount=float(options.get(OPT_GOAL_AMOUNT) or 0),
        goal_date=_date(options.get(OPT_GOAL_DATE)),
        main_earner=options.get(OPT_MAIN_EARNER) or None,
        savings_account=None if account in (None, "", NO_SAVINGS_ACCOUNT) else str(account),
        holiday_country=str(options.get(OPT_HOLIDAY_COUNTRY) or country or DEFAULT_HOLIDAY_COUNTRY),
        tight_threshold=float(options.get(OPT_TIGHT_THRESHOLD, DEFAULT_TIGHT_THRESHOLD)),
        joint_name=str(options.get(OPT_JOINT_NAME) or DEFAULT_JOINT_NAME),
        savings_prefix=str(options.get(OPT_SAVINGS_NAME) or DEFAULT_SAVINGS_NAME),
        anchor=None
        if anchor_day is None
        else savings.Anchor(float(options.get(OPT_SAVINGS_ANCHOR_AMOUNT) or 0), anchor_day),
        fixed_edits=edits,
    )
