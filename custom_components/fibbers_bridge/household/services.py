"""The household's actions: queries over every bank's stored transactions, and
the few writes (a category by hand, a keyword, a savings account's name)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv, entity_registry as er

from ..actions import ONLY, OPTIONAL, Service, ws_twin
from ..const import (
    BANK_HISTORY_DAYS,
    BANK_MAX_PERIODS,
    DOMAIN,
    OPT_INCOME_MATCH,
    OPT_SAVINGS_ACCOUNT,
    SUB_CATEGORY,
    SUB_OWN_ACCOUNT,
    SUB_SAVINGS_ACCOUNT,
)
from ..finance import money_flow, query, savings, table, transactions as txview
from ..finance.classify import DEFAULT_SALARY_KEYWORDS
from ..finance.kinds import KINDS
from ..finance.periods import comparison, periods_table
from ..finance.questions import MAX_QUESTIONS, Question
from ..finance.rules import DEFAULT_CATEGORIES, ONE_OFF_CATEGORY, slug
from ..finance.set_aside import PURPOSES
from .config import PURPOSE, UNNAMED, set_aside_data, set_aside_problem
from .coordinator import HouseholdData
from .data import (
    account_names,
    async_finance,
    async_rebuild_home,
    config,
    default_savings_name,
    loaded_banks,
    loaded_household,
    savings_accounts,
)
from .number import SAVE_THIS_PERIOD

DAY_BUDGET_AHEAD_DAYS = 62
MAX_DAYS = 31  # `days` gives at once

_STRINGS = vol.All(cv.ensure_list, [cv.string])
_PERIODS = vol.All(vol.Coerce(int), vol.Range(min=1, max=BANK_MAX_PERIODS))
_MONEY = vol.All(vol.Coerce(float), vol.Range(min=0, max=100_000_000))
_RANGE = vol.Any(
    {vol.Required("period"): vol.All(vol.Coerce(int), vol.Range(min=1 - BANK_MAX_PERIODS, max=0))},
    {vol.Required("days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=BANK_HISTORY_DAYS))},
    {vol.Required("months"): _PERIODS},
    {vol.Required("start"): cv.date, vol.Optional("end"): cv.date},
)
_QUERY_FIELDS = {
    vol.Optional("entry_id"): cv.string,
    vol.Optional("range"): _RANGE,
    vol.Optional("kinds"): vol.All(cv.ensure_list, [vol.In(KINDS)]),
    vol.Optional("categories"): _STRINGS,
    vol.Optional("exclude_categories"): _STRINGS,
    vol.Optional("accounts"): _STRINGS,
    vol.Optional("search"): cv.string,
    vol.Optional("group_by", default=list): vol.All(
        cv.ensure_list, [vol.In(query.DIMENSIONS)], vol.Length(max=query.MAX_GROUP_BY), vol.Unique()
    ),
    vol.Optional("order", default="total"): vol.In(query.ORDERS),
    vol.Optional("month_basis", default="paid"): vol.In(query.MONTH_BASES),
    vol.Optional("sign", default="flow"): vol.In(query.SIGNS),
    vol.Optional("fill", default=False): cv.boolean,
    vol.Optional("limit"): vol.All(vol.Coerce(int), vol.Range(min=1, max=1000)),
}
_BUDGET_FIELDS = {
    vol.Optional("goal_amount"): _MONEY,
    vol.Optional("goal_date"): cv.date,
    vol.Optional("per_day"): vol.All(cv.ensure_list, [_MONEY], vol.Length(max=200)),
}
_PREVIEW_FIELDS = {
    vol.Exclusive("spend", "amount"): _MONEY,
    vol.Exclusive("save", "amount"): _MONEY,
    vol.Optional("payday"): cv.date,
}
_PAYDAY_AMOUNT_FIELDS = {
    vol.Required("date"): cv.date,
    vol.Optional("amount"): vol.Any(None, vol.All(_MONEY, vol.Range(max=1_000_000))),
}
_PERIODS_FIELDS = {vol.Optional("entry_id"): cv.string, vol.Optional("count", default=6): _PERIODS}
_DAY_BUDGET_FIELDS = {vol.Optional("date"): cv.date}
_DAYS_FIELDS = {vol.Required("start"): cv.date, vol.Required("end"): cv.date}
_SAVINGS_FIELDS = {vol.Optional("months", default=12): _PERIODS}
_SET_SAVINGS_FIELDS = {vol.Required("account"): cv.string}
_ADD_RULE_FIELDS = {vol.Required("category"): cv.string, vol.Required("keyword"): cv.string}
_TABLE_FIELDS = {
    vol.Exclusive("months", "columns"): _PERIODS,
    vol.Exclusive("periods", "columns"): _PERIODS,
    vol.Optional("month_basis", default="paid"): vol.In(query.MONTH_BASES),
}
_FLOW_FIELDS = {
    vol.Required("flow"): vol.In((*money_flow.FLOWS, "all")),
    vol.Optional("period", default=0): vol.All(
        vol.Coerce(int), vol.Range(min=1 - BANK_MAX_PERIODS, max=0)
    ),
    vol.Optional("limit", default=50): vol.All(vol.Coerce(int), vol.Range(min=1, max=500)),
    vol.Optional("before"): cv.string,
    vol.Optional("search"): cv.string,
}
_RENAME_FIELDS = {
    vol.Required("account"): cv.string,
    vol.Optional("name"): vol.Any(None, cv.string),
}
_SET_ASIDE_FIELDS = {
    vol.Required("account"): cv.string,
    vol.Optional(PURPOSE): vol.Any(None, vol.In(PURPOSES)),
    vol.Optional("balance"): _MONEY,
    vol.Optional("date"): cv.date,
}
_ANSWER_QUESTION_FIELDS = {vol.Required("question"): cv.string, vol.Required("yes"): cv.boolean}
_SET_CATEGORY_FIELDS = {
    vol.Required("transaction_id"): cv.string,
    vol.Optional("category"): vol.Any(None, cv.string),
}


def _invalid(key: str, **placeholders: Any) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=key, translation_placeholders=placeholders
    )


async def _query(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Sum transactions by up to two dimensions over the household's periods; with
    entry_id only that bank's accounts."""
    banks = loaded_banks(hass, data.get("entry_id"))
    home = loaded_household(hass).data
    accounts = {k: a for bank in banks for k, a in bank.query_accounts.items()}
    pairs = [(account, item) for account, item in home.pairs if account in accounts]
    rules = query.QueryRules(home.today, config(hass).brands, accounts, home.due_months)
    try:
        return query.run(pairs, data, home.bounds, rules)
    except query.QueryError as err:
        raise _invalid("bad_query", error=str(err)) from err


async def _budget(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """The household's period and savings goal, for another goal too, with what-ifs."""
    household = loaded_household(hass)
    if (goal_date := data.get("goal_date")) is not None and goal_date <= household.data.today:
        raise _invalid("goal_date_past")
    return household.budget(data.get("goal_amount"), goal_date, data.get("per_day") or [])


async def _preview(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """This pay period before and after spending an amount today, or still saving
    one, without changing anything."""
    day = data.pop("payday", None)
    if len(data) != 1 or (day is not None and "save" not in data):
        raise _invalid("spend_or_save")
    if day is not None:
        household = loaded_household(hass)
        _check_payday(household.data, day)
        return household.preview_payday(day, data["save"])
    result = loaded_household(hass).preview(spend=data.get("spend"), save=data.get("save"))
    if result is None:
        raise _invalid("no_goal")
    return result


def _check_payday(home: HouseholdData, day: date) -> None:
    if home.standing is None:
        raise _invalid("no_goal")
    if day.isoformat() not in [one["date"] for one in home.savings["paydays_remaining"]]:
        raise _invalid("no_payday", date=day.isoformat())


async def _check_number(hass: HomeAssistant, context: Context) -> None:
    """Who may set the amount of this period may set that of a payday."""
    if context.user_id is None:
        return
    user = await hass.auth.async_get_user(context.user_id)
    number = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"household_{SAVE_THIS_PERIOD}"
    )
    if user is None or not user.permissions.check_entity(number or "", POLICY_CONTROL):
        raise Unauthorized(context=context, entity_id=number, permission=POLICY_CONTROL)


async def _set_payday_amount(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Save another amount on one payday; without one it's calculated again."""
    await _check_number(hass, context)
    household = loaded_household(hass)
    day, amount = data["date"], data.get("amount")
    if amount is not None:
        _check_payday(household.data, day)
    await household.async_choose_payday(day, amount)
    return {"date": day.isoformat(), "amount": amount}


async def _periods(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Per household period: income, fixed costs, variable spending and savings;
    with entry_id only that bank's accounts."""
    accounts = {k for bank in loaded_banks(hass, data.get("entry_id")) for k in bank.query_accounts}
    home = loaded_household(hass).data
    items = [item for account, item in home.pairs if account in accounts]
    rows = periods_table(
        items, home.bounds[-data["count"] :], lambda item: item.key in home.fixed_paid, home.flows
    )
    return {
        "periods": rows,
        "comparison": comparison(items, home.bounds, lambda item: item.key in home.fixed_paid),
    }


async def _day_budget(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """The day budget's attributes as that date sees them (default today)."""
    household = loaded_household(hass)
    home = household.data
    day = data.get("date") or home.today
    if (
        not home.today - timedelta(days=BANK_HISTORY_DAYS)
        <= day
        <= home.today + timedelta(days=DAY_BUDGET_AHEAD_DAYS)
    ):
        raise _invalid(
            "date_out_of_range", back=str(BANK_HISTORY_DAYS), ahead=str(DAY_BUDGET_AHEAD_DAYS)
        )
    return household.day_budget_on(day)


async def _days(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """What each day of a range that is over, or today, spent. One day also has its payments, as
    `transactions` gives them: those that count and the fixed costs."""
    household = loaded_household(hass)
    start, end = data["start"], data["end"]
    if end < start:
        raise _invalid("end_before_start")
    if (end - start).days >= MAX_DAYS:
        raise _invalid("too_many_days", days=str(MAX_DAYS))
    if end > household.data.today:
        raise _invalid("days_after_today")
    found = household.days(start, end)
    keys, fixed = found.pop("keys"), found.pop("fixed")
    if start == end:
        rows = {
            row["id"]: row for bank in loaded_banks(hass) for row in bank.transactions(start, end)
        }
        for name, asked in (("payments", keys), ("fixed_costs", fixed)):
            shown = [rows[one] for key in asked if (one := txview.item_id(key)) in rows]
            found[name] = sorted(shown, key=txview.sort_key, reverse=True)
    return found


async def _savings(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Savings per month, and the withdrawals with what each was probably for."""
    household = loaded_household(hass)
    home = household.data
    months = savings.months(home.flows, home.savings["balance"] or 0.0, home.today, data["months"])
    since = date.fromisoformat(f"{months[0]['month']}-01")
    return {
        "balance": home.savings["balance"],
        "months": months,
        "withdrawals": savings.withdrawals(home.flows, household.spending(), since),
    }


async def _spending_table(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Spending per category per month (default 6) or pay period, zero-filled,
    with totals, the usual month or period, flags and what is left."""
    household = loaded_household(hass)
    home = household.data
    by_month = "periods" not in data
    columns = (
        table.month_columns(home.today, data.get("months", 6))
        if by_month
        else table.period_columns(home.bounds, data["periods"])
    )
    due = by_month and data["month_basis"] == "due"
    result = household.spending_table(home, columns, by_month=by_month, due=due)
    return {
        "basis": "month" if by_month else "period",
        "month_basis": data["month_basis"],
        **result,
    }


async def _money_flow(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """What came in, went out or was moved in a pay period, newest first, a page at a time,
    with the totals of the whole period."""
    household = loaded_household(hass)
    home = household.data
    try:
        start, end = query.resolve_range({"period": data["period"]}, home.bounds, home.today)
    except query.QueryError as err:
        raise _invalid("bad_query", error=str(err)) from err
    entries = household.money_flow(start, end)
    shown = [entry for entry in entries if data["flow"] in ("all", entry.flow)]
    names = account_names(hass)
    known = {
        row["id"]: row for bank in loaded_banks(hass) for row in bank.transactions(None, home.today)
    }
    items = {
        item.key: known.get(txview.item_id(item.key))
        or txview.to_item(account, item, names, home.currency)
        for entry in shown
        for part in (entry, *entry.more)
        for account, item in part.listed
    }
    asked = {
        key: question
        for question in home.questions
        if question.kind == "category"
        for key in question.keys
    }
    rows = txview.newest_first(money_flow.row(entry, items, names, asked) for entry in shown)
    try:
        page, more = txview.page(
            txview.select(rows, search=data.get("search")), data["limit"], data.get("before")
        )
    except KeyError as err:
        raise _invalid("no_transaction", id=data["before"]) from err
    return {
        "since": start.isoformat(),
        "totals": money_flow.totals(entries),
        "transactions": page,
        "has_more": more,
    }


async def _set_savings_account(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    """Pick the goal's savings account."""
    entry = loaded_household(hass).config_entry
    if not any(data["account"] in bank.savings_choices() for bank in loaded_banks(hass)):
        raise _invalid("no_account", account=data["account"])
    aside = config(hass).set_aside
    if aside is not None and aside.account == data["account"]:
        raise _invalid("goal_set_aside")
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, OPT_SAVINGS_ACCOUNT: data["account"]}
    )


async def _add_rule(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    """Add a keyword to a category."""
    entry = loaded_household(hass).config_entry
    key, keyword = slug(data["category"]), " ".join(data["keyword"].lower().split())
    subentry = next(
        (
            s
            for s in entry.subentries.values()
            if s.subentry_type == SUB_CATEGORY and s.data.get("key") == key
        ),
        None,
    )
    if subentry is None:
        raise _invalid("no_category", category=key)
    keywords = list(subentry.data.get("keywords") or ())
    if keyword and keyword not in keywords:
        hass.config_entries.async_update_subentry(
            entry, subentry, data={**subentry.data, "keywords": [*keywords, keyword]}
        )


async def _rename_savings_account(
    hass: HomeAssistant, data: dict[str, Any], context: Context
) -> Any:
    """Name a savings account; an empty name goes back to the default."""
    known, existing = _savings_account(hass, data["account"])
    name = (data.get("name") or "").strip()
    kept = {
        k: v
        for k, v in (existing.data if existing else {}).items()
        if k not in ("account", UNNAMED)
    }
    _keep_savings_account(hass, known, existing, name, kept)
    return {"account": data["account"], "name": name or None}


def _savings_account(
    hass: HomeAssistant, account: str
) -> tuple[dict[str, Any], ConfigSubentry | None]:
    """The savings account with this id, and the subentry that is about it."""
    known = next((a for a in savings_accounts(hass) if a["id"] == account), None)
    if known is None:
        raise _invalid("no_account", account=account)
    entries = loaded_household(hass).config_entry.subentries.values()
    of_type = (s for s in entries if s.subentry_type == SUB_SAVINGS_ACCOUNT)
    return known, next((s for s in of_type if s.data.get("account") == account), None)


def _keep_savings_account(
    hass: HomeAssistant,
    known: dict[str, Any],
    existing: ConfigSubentry | None,
    name: str,
    aside: dict[str, Any],
) -> None:
    """One subentry has both its name and what it's set aside for; it goes when it has neither."""
    entry = loaded_household(hass).config_entry
    if not name and not aside:
        if existing is not None:
            hass.config_entries.async_remove_subentry(entry, existing.subentry_id)
        return
    data = {"account": known["id"], **aside, **({} if name else {UNNAMED: True})}
    title = name or default_savings_name(hass, known["id"])
    if existing is not None:
        hass.config_entries.async_update_subentry(entry, existing, title=title, data=data)
    else:
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=data, subentry_type=SUB_SAVINGS_ACCOUNT, title=title, unique_id=None
            ),
        )


async def _set_aside(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Set a savings account aside for the rent or all fixed costs; without a purpose it's a
    savings account like any other again."""
    known, existing = _savings_account(hass, data["account"])
    purpose, balance, day = data.get(PURPOSE), data.get("balance"), data.get("date")
    if purpose:
        entry = loaded_household(hass).config_entry
        if problem := set_aside_problem(entry, known["id"], balance, day, linked=known["linked"]):
            raise _invalid(problem)
    aside = set_aside_data(purpose, balance, day, linked=known["linked"])
    name = existing.title if existing is not None and not existing.data.get(UNNAMED) else ""
    _keep_savings_account(hass, known, existing, name, aside)
    return {
        "account": known["id"],
        PURPOSE: purpose,
        "balance": aside.get("balance"),
        "date": aside.get("date"),
    }


async def _set_category(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Set one transaction's category by its id; without one the rules decide
    again. Survives a re-sync and wins over the rules."""
    key = next(
        (k for bank in loaded_banks(hass) if (k := bank.keys_by_id.get(data["transaction_id"]))),
        None,
    )
    if key is None:
        raise _invalid("no_transaction", id=data["transaction_id"])
    category = slug(data.get("category") or "") or None
    if category is not None and category not in config(hass).rules.keys:
        raise _invalid("no_category", category=category)
    await _override(hass, key, category)
    return {"id": data["transaction_id"], "category": category}


async def _override(hass: HomeAssistant, key: str, category: str | None) -> None:
    shared = await async_finance(hass)
    await shared.db.async_set_override(key, category)
    if category is None:
        shared.overrides.pop(key, None)
    else:
        shared.overrides[key] = category
    async_rebuild_home(hass)


async def _savings_list(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return {"accounts": savings_accounts(hass)}


def open_question(hass: HomeAssistant, question_id: str) -> Question:
    """An open question by its id."""
    found = next((q for q in loaded_household(hass).data.questions if q.id == question_id), None)
    if found is None:
        raise _invalid("no_question", id=question_id)
    return found


async def _questions(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """What only the household knows, the first ten."""
    return {
        "questions": [
            question.as_dict() for question in loaded_household(hass).data.questions[:MAX_QUESTIONS]
        ]
    }


async def _answer(hass: HomeAssistant, question: Question, yes: bool) -> None:
    """Yes adds the salary's keyword, the own account or the one-off category; no is
    remembered. A shop's category isn't a yes or no."""
    household = loaded_household(hass)
    if question.kind == "category":
        raise _invalid("not_yes_or_no", id=question.id)
    if not yes:
        await household.async_decline(question.id)
    elif question.kind == "salary":
        _add_salary_keyword(hass, question)
    elif question.kind == "one_off":
        for key in question.keys:
            await _override(hass, key, ONE_OFF_CATEGORY)
    else:
        data: dict[str, Any] = {"match": [question.iban or question.keyword]}
        if question.whole_name:
            data["whole_name"] = True
        hass.config_entries.async_add_subentry(
            household.config_entry,
            ConfigSubentry(
                data=data,
                subentry_type=SUB_OWN_ACCOUNT,
                title=question.title or question.name,
                unique_id=None,
            ),
        )


def _add_salary_keyword(hass: HomeAssistant, question: Question) -> None:
    """In the options of that person's bank, which then reloads."""
    entry = hass.config_entries.async_get_known_entry(question.entry_id)
    known = entry.options.get(OPT_INCOME_MATCH, DEFAULT_SALARY_KEYWORDS).strip().rstrip(",")
    keywords = f"{known}, {question.keyword}" if known else question.keyword
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, OPT_INCOME_MATCH: keywords}
    )


async def _answer_question(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    question = open_question(hass, data["question"])
    await _answer(hass, question, data["yes"])
    return {"question": question.id, "yes": data["yes"]}


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/categories"})
@callback
def _ws_categories(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The household's categories in their order, with label and icon."""
    connection.send_result(
        msg["id"],
        {
            "categories": [
                {
                    "key": c.key,
                    "label": c.label,
                    "icon": c.icon,
                    "order": n,
                    "builtin": c.key in DEFAULT_CATEGORIES,
                }
                for n, c in enumerate(config(hass).rules.categories)
            ]
        },
    )


SERVICES = (
    Service("bank_query", _query, _QUERY_FIELDS, ONLY, admin=True),
    Service("bank_budget", _budget, _BUDGET_FIELDS, ONLY, admin=True),
    Service("bank_preview", _preview, _PREVIEW_FIELDS, ONLY),
    Service("bank_set_payday_amount", _set_payday_amount, _PAYDAY_AMOUNT_FIELDS, OPTIONAL),
    Service("bank_periods", _periods, _PERIODS_FIELDS, ONLY, admin=True),
    Service("bank_day_budget", _day_budget, _DAY_BUDGET_FIELDS, ONLY, admin=True),
    Service("bank_savings", _savings, _SAVINGS_FIELDS, ONLY, admin=True),
    Service("bank_set_savings_account", _set_savings_account, _SET_SAVINGS_FIELDS, admin=True),
    Service("bank_add_rule", _add_rule, _ADD_RULE_FIELDS, admin=True),
    Service("bank_set_category", _set_category, _SET_CATEGORY_FIELDS, OPTIONAL, admin=True),
    Service(
        "bank_rename_savings_account", _rename_savings_account, _RENAME_FIELDS, OPTIONAL, admin=True
    ),
    Service("bank_set_aside", _set_aside, _SET_ASIDE_FIELDS, OPTIONAL, admin=True),
    Service("bank_questions", _questions, {}, ONLY, admin=True),
    Service(
        "bank_answer_question", _answer_question, _ANSWER_QUESTION_FIELDS, OPTIONAL, admin=True
    ),
)
WS_COMMANDS = (
    ws_twin("bank_query", _QUERY_FIELDS, _query, admin=True),
    ws_twin("bank_budget", _BUDGET_FIELDS, _budget, admin=True),
    ws_twin("bank_preview", _PREVIEW_FIELDS, _preview),
    ws_twin("set_payday_amount", _PAYDAY_AMOUNT_FIELDS, _set_payday_amount),
    ws_twin("bank_periods", _PERIODS_FIELDS, _periods, admin=True),
    ws_twin("bank_day_budget", _DAY_BUDGET_FIELDS, _day_budget, admin=True),
    ws_twin("days", _DAYS_FIELDS, _days),
    ws_twin("bank_savings", _SAVINGS_FIELDS, _savings, admin=True),
    ws_twin("spending_table", _TABLE_FIELDS, _spending_table),
    ws_twin("money_flow", _FLOW_FIELDS, _money_flow),
    ws_twin("savings_accounts", {}, _savings_list),
    ws_twin("set_category", _SET_CATEGORY_FIELDS, _set_category, admin=True),
    ws_twin("rename_savings_account", _RENAME_FIELDS, _rename_savings_account, admin=True),
    ws_twin("set_aside", _SET_ASIDE_FIELDS, _set_aside, admin=True),
    ws_twin("questions", {}, _questions, admin=True),
    ws_twin("answer_question", _ANSWER_QUESTION_FIELDS, _answer_question, admin=True),
    _ws_categories,
)
