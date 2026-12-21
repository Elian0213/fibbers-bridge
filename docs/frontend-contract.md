# Frontend contract (bank)

What the Fibbers cards can read from the bridge: attributes on the bank and
household sensors, and the `fibbers_bridge/transactions` websocket command.
Everything here is added on top of 0.11.0; no entity id, attribute name or
service was renamed or removed. Sections marked (0.13) are new in 0.13, and the
behaviour changes are listed in the [changelog](../CHANGELOG.md). Amounts are numbers in the account's currency, dates
`YYYY-MM-DD`, account numbers always masked (`NL..1234`, `X ···· 2222`). Every
name, number and id in the examples is made up.

- [Transactions](#transactions): `recent_transactions` on each balance sensor, `fibbers_bridge/transactions`
- [Savings](#savings): `sensor.household_savings`
- [Day budget](#day-budget): `sensor.household_day_budget`
- [Category sensors](#category-sensors): `sensor.bank_<category>_periode`
- [Removed sensors](#removed-sensors)
- [Replacing template sensors](#replacing-template-sensors)

## Transactions

### The item

One shape everywhere:

```json
{
  "id": "3f9c2a71d04be815",
  "date": "2026-11-27",
  "time": "14:32",
  "amount": -1200.0,
  "currency": "EUR",
  "description": "Naar Oranje spaarrekening X ···· 2222",
  "counterparty": "Savings X",
  "title": "Savings X",
  "note": null,
  "category": null,
  "category_label": null,
  "kind": "transfer",
  "transfer_account": "Savings X",
  "pending": false,
  "account": "Joint"
}
```

| Field | |
| --- | --- |
| `id` | stable per transaction (16 hex characters), for paging and keys |
| `date`, `time` | booking date; `time` is `HH:MM` when the bank gives one, else null |
| `amount` | signed: negative is money out |
| `currency` | the account's |
| `description` | the bank's description with every IBAN masked to country and last 4 (`NL..4300`), savings numbers masked (`X ···· 2222`), and card numbers, terminal ids and transaction references (`Term:`, `Transactie:`, `Kenmerk:`, `Machtiging ID:`, long digit runs) removed. The same masking applies to `bank_transactions` (`shop`, `name`, `description`) and the category sensors' `transactions[].shop`. The raw text stays in the local database only. |
| `counterparty` | always filled. An own account: its configured name (`Joint`, `Person A`, `Savings X`). A payment request (Tikkie, bunq, …): the person who sent it (`Alex`). Otherwise the shop without payment-processor prefix, city, country code or card/terminal/date tail (`SumUp *Example Shop   SOMETOWN NL` → `Example Shop`); `?` when the bank gives nothing usable |
| `title` | `counterparty` cut to at most 40 characters (ending in `…`), for list rows |
| `note` | a payment request's own text (`hobby`), masked like `description`; null otherwise |
| `category`, `category_label` | for `expense` only: the slug the `sensor.bank_<category>_periode` sensors use (`boodschappen`, `eten_buiten`, `winkelen`, `vervoer`, `vaste_lasten`, `overig`, …) and its label (`Eten buiten`); null otherwise |
| `category_source` | for `expense`: `rule` (the rules or the MCC code decided) or `override` (set by hand with `fibbers_bridge/set_category`); null otherwise |
| `kind` | `expense`, `income`, `transfer` or `reimbursement` (0.13) |
| `transfer_account` | for `transfer`: the own account on the other side, by its display name: the joint account's name, a person's name, or a savings account as its name plus the letter of its number (`"Savings X"`); null when it's an own account the bridge can't name (an extra own IBAN) |
| `pending` | always `false`: only booked transactions are kept |
| `account` | the account it's on, named the same way |

**Kinds.** `transfer`: between the household's own accounts, across both bank
entries (Person A → Joint, Joint → Savings X, Savings X → Joint, Joint → Person A,
round-ups to Savings Y, Savings Z → Joint). Transfers are never spending or
income. `income`: the salary (each entry's *Salary keywords*), allowances and
other money in. `expense`: spending, and refunds (positive `amount`, still
`expense`, with the category): money back from a counterparty that was paid in
the last 120 days, or the same amount back within 7 days of a payment.
`reimbursement` (0.13): other money in whose text matches a category, such as a
friend paying their share of a dinner. It has `category` (for reporting) but is
**not** taken off that category's spending: the category sensors, `bank_periods`,
the day budget and `bank_query`'s default kinds leave it out. Ask `bank_query`
for `kinds: ["reimbursement"]` to see them (positive amounts).

### `recent_transactions` attribute

On every balance sensor (for example `sensor.bank_a_current_account_0001_balance`,
`sensor.bank_a_partner_account_0002_balance`,
`sensor.bank_a_joint_account_0003_balance`, and the `_2` ones of a second entry).
The newest 25 items, newest first, `description` cut at 100 characters.
`account_type` stays. Not recorded in history.

```json
{
  "account_type": "CACC",
  "recent_transactions": [
    {"id": "9a1e44c0b2d37f60", "date": "2026-11-29", "time": null, "amount": -37.45, "currency": "EUR",
     "description": "", "counterparty": "Supermarket", "title": "Supermarket", "note": null,
     "category": "boodschappen",
     "category_label": "Boodschappen", "kind": "expense", "transfer_account": null,
     "pending": false, "account": "Joint"},
    {"id": "3f9c2a71d04be815", "date": "2026-11-27", "time": null, "amount": -1200.0, "currency": "EUR",
     "description": "Naar Oranje spaarrekening X ···· 2222", "counterparty": "Savings X",
     "title": "Savings X", "note": null, "category": null, "category_label": null, "kind": "transfer",
     "transfer_account": "Savings X", "pending": false, "account": "Joint"},
    {"id": "c07d5e2a91f84b36", "date": "2026-11-27", "time": null, "amount": 1200.0, "currency": "EUR",
     "description": "To joint", "counterparty": "Person A", "title": "Person A", "note": null,
     "category": null, "category_label": null,
     "kind": "transfer", "transfer_account": "Person A", "pending": false, "account": "Joint"}
  ]
}
```

### `fibbers_bridge/transactions`

One balance sensor's transactions, a page at a time, newest first ("Show older
transactions"). Any logged-in user may call it.

| Param | | |
| --- | --- | --- |
| `entity_id` | required | a bridge balance sensor |
| `limit` | optional, default 50 | 1 to 500 |
| `before` | optional | a date (`2026-11-01`: everything before that day) or an item `id` (everything after that item in this order) |
| `kind` | optional | `expense`, `income` or `transfer` |

```js
const page = await hass.callWS({
  type: "fibbers_bridge/transactions",
  entity_id: "sensor.bank_a_joint_account_0003_balance",
  limit: 50,
});
// → { transactions: [item, …], has_more: true }
const older = await hass.callWS({
  type: "fibbers_bridge/transactions",
  entity_id: "sensor.bank_a_joint_account_0003_balance",
  before: page.transactions.at(-1).id,
});
```

`has_more` is true when there are older items than the ones returned. Errors:
`not_found` for an entity that isn't a bridge balance sensor or a `before` id
that isn't there, `invalid_format` for a `limit` out of range, and
`fibbers_bridge_error` before the bank's first read. History reaches as far
back as the bank gave (up to 400 days on the first read).

## Savings

`sensor.household_savings`: state is the savings balance. Existing attributes:
`goal`, `goal_date`, `progress_pct`, `needed_per_payday`, `paydays_left`,
`projected_at_goal_date`, `shortfall`, `last_withdrawal`,
`months: [{month, in, out, net, balance}]`. Added:

| Attribute | |
| --- | --- |
| `avg_per_payday` | what the projection adds per payday |
| `paydays_remaining` | `[{date, person}]`, the paydays `paydays_left` counts (the main earner's, from the next one up to and including the goal date) |
| `total_in`, `total_out` | everything into and out of savings, as far as the history reaches |
| `withdrawn_this_month` | out of savings this calendar month |
| `first_deposit_date` | the first deposit seen, or null |

`avg_per_payday` is the **net (in − out) of the last six complete calendar
months, divided by six**, to the cent. Months before the first deposit count as
zero and the current month doesn't count. It's a month's average, applied once
per payday. These hold to the cent:

```text
projected_at_goal_date = state + paydays_left × avg_per_payday
shortfall              = max(0, goal − projected_at_goal_date)
needed_per_payday      = max(0, goal − state) / paydays_left
```

```json
{
  "goal": 25000, "goal_date": "2027-05-25", "progress_pct": 49.6,
  "needed_per_payday": 2520.0, "paydays_left": 5,
  "projected_at_goal_date": 18983.35, "shortfall": 6016.65,
  "avg_per_payday": 1316.67,
  "paydays_remaining": [
    {"date": "2027-01-25", "person": "Person A"}, {"date": "2027-02-25", "person": "Person A"},
    {"date": "2027-03-25", "person": "Person A"}, {"date": "2027-04-23", "person": "Person A"},
    {"date": "2027-05-25", "person": "Person A"}
  ],
  "total_in": 14650.0, "total_out": 2250.0, "withdrawn_this_month": 150.0,
  "first_deposit_date": "2026-02-25", "last_withdrawal": "2026-12-04",
  "months": [{"month": "2026-12", "in": 1300.0, "out": 150.0, "net": 1150.0, "balance": 12400.0}]
}
```

## Day budget

`sensor.household_day_budget`: state is what's left to spend today
(`today.left`). Existing attributes: `today`, `tomorrow`, `week_from_tomorrow`,
`last_week`, `period`, `next_income`, `explanation_key`, `explanation_params`,
`currency`, `incomes`, `fixed_costs`. Added in 0.13: `fixed_costs_due`,
`fixed_costs_summary`.

### `this_week` (added)

Monday to Sunday of the current week. Days before today have the budget that
applied then, today and later the plan's. `spent` is what went out per day up to
today (null for days ahead). `left = total − spent`.

```json
{
  "start": "2026-11-30", "end": "2026-12-06",
  "total": 118.6, "spent": 41.2, "left": 77.4, "days_over": 1,
  "days": [
    {"date": "2026-11-30", "budget": 18.4, "spent": 23.9, "note_key": "normal", "note_params": {}, "budget_source": "kept"},
    {"date": "2026-12-01", "budget": 16.1, "spent": 17.3, "note_key": "normal", "note_params": {}, "budget_source": "plan"},
    {"date": "2026-12-03", "budget": 16.1, "spent": null, "note_key": "income_expected", "note_params": {"person": "Person B"}, "budget_source": "plan"},
    {"date": "2026-12-05", "budget": 19.3, "spent": null, "note_key": "holiday", "note_params": {"name": "Sinterklaas"}, "budget_source": "plan"}
  ]
}
```

(`days` always has seven entries; shortened here.)

`week_from_tomorrow` is the seven days from tomorrow with budgets only, nothing
spent subtracted. `this_week` is the calendar week, so `this_week.total` and
`week_from_tomorrow.total` differ by design.

### `last_week` budgets (filled)

`last_week.budget` and `last_week.days[].budget` are filled now: the budget kept
on that day, or, for days before anything was kept (or while Home Assistant was
off), the same sum rebuilt from the transactions up to the end of that day and
the balances rolled back to then. `days[].budget_source` is `kept` or
`reconstructed`. A rebuilt day uses today's options (goal, fixed-cost edits).

```json
{
  "start": "2026-11-23", "end": "2026-11-29",
  "spent": 162.4, "budget": 131.6, "avg_per_day": 23.2, "days_over": 3,
  "spent_budgeted": 140.0, "days_without_budget": 1, "spent_without_budget": 22.4,
  "days": [
    {"date": "2026-11-23", "spent": 31.8, "budget": 17.9, "budget_source": "reconstructed", "no_money": false},
    {"date": "2026-11-28", "spent": 22.4, "budget": 0.0, "budget_source": "kept", "no_money": true},
    {"date": "2026-11-29", "spent": 9.5, "budget": 19.2, "budget_source": "kept", "no_money": false}
  ]
}
```

**Days without money (0.13).** When the period has no money left (after the
fixed costs and the savings still to make), a day's budget is `0` and
`no_money` is true. Such a day has **no budget**: it's never counted in
`days_over`, and what was spent on it is reported as `spent_without_budget`.

- `budget` is the sum of the days that had a budget (above 0).
- `spent_budgeted` is the spending on those days.
- `days_over` counts only those days.
- `days_without_budget` counts the days at 0 plus the days with no budget known.
- The money-health signal `last_week_over` / `last_week_under` compares
  `spent_budgeted` with `budget`, so the three always agree. There is no signal
  when no day had a budget.
- `spent` stays everything spent that week.
- `this_week.days_over` follows the same rule.

### Explanation keys

`explanation_key` / `explanation_params` say how today's budget is worked out.
The first that applies wins:

| Key | When | Params |
| --- | --- | --- |
| `no_income_known` | no salary seen yet | `{}` |
| `over_budget` | spent today is more than today's budget | base + `over`, `per_day_from_tomorrow` |
| `carried_over` | yesterday's leftover (+) or overspend (−) moves the budget per day by at least a tenth of it | base + `amount`, `per_day_change` |
| `holiday` | today is a public holiday | base + `name` |
| `tight` | today's budget is below the *Tight below* option | base + `threshold` |
| `until_income` | normal: the money lasts until the next income | base (with `person`) |
| `until_period_end` | normal, without an income before the period ends | base |

Base params: `per_day` (today's budget), `days` (days the money has to last,
today included), `date` (the next income's day, else the period's last day) and,
with an income, `person`.

```json
{"explanation_key": "until_income",
 "explanation_params": {"per_day": 16.1, "days": 2, "date": "2026-12-03", "person": "Person B"}}
{"explanation_key": "over_budget",
 "explanation_params": {"per_day": 16.1, "days": 2, "date": "2026-12-03", "person": "Person B",
                        "over": 4.75, "per_day_from_tomorrow": 11.35}}
{"explanation_key": "carried_over",
 "explanation_params": {"per_day": 14.2, "days": 4, "date": "2026-12-03", "person": "Person B",
                        "amount": -7.6, "per_day_change": -1.9}}
```

### Every key and its params (0.13)

The bridge sends keys and parameters, never sentences: the card owns the text
and its language. The params a card may need to translate (holiday `name`,
category labels, allowance `label`) follow the household's *Language* option:
*auto* (Home Assistant's language, the default), `en` or `nl`. Holiday names
come from the [holidays](https://pypi.org/project/holidays/) package in that
language when the country has it, else in the country's own.

**`explanation_key`** (`sensor.household_day_budget`, base params `per_day`,
`days`, `date`, and `person` with an income):

| Key | Extra params |
| --- | --- |
| `no_income_known` | none (no base params either) |
| `over_budget` | `over`, `per_day_from_tomorrow` |
| `carried_over` | `amount`, `per_day_change` |
| `holiday` | `name` |
| `tight` | `threshold` |
| `until_income` | none (`person` in the base) |
| `until_period_end` | none |

**`note_key`** (each day in `tomorrow`, `week_from_tomorrow.days`,
`this_week.days`):

| Key | Params |
| --- | --- |
| `income_expected` | `person` |
| `tight` | none |
| `holiday` | `name` |
| `normal` | none |

**Money-health signals** (`sensor.household_money_health` attribute `signals`,
each `{level, key, params}`; level `ok`, `warn` or `bad`):

| Key | Params |
| --- | --- |
| `last_week_under` | `amount` |
| `last_week_over` | `amount`, `days` |
| `today_over` | `amount` |
| `savings_on_track` | none |
| `savings_behind` | `shortfall` |
| `fixed_costs_covered` | `amount` (`fixed_costs_summary.to_keep`) |
| `fixed_costs_open` | `amount` (`to_keep`), `count` |
| `income_late` | `person`, `days` |

**Money-health advice** (attribute `advice`, each `{key, params}`):

| Key | Params |
| --- | --- |
| `cover_fixed_costs` | `amount` (what's short), `to_keep` |
| `max_per_day` | `amount`, `date` |
| `save_on_payday` | `amount`, `date` |
| `stop_savings_withdrawals` | `amount` |

### `incomes` (added: detected allowances)

Each salary and allowance, with the same fields. Recurring Belastingdienst
payments (zorgtoeslag, huurtoeslag, …) are found without configuring them:
`kind: "allowance"`, `name` says which (the Dutch key, null for salaries and
configured allowances), `label` (0.13) is that name in the household's language
(`Healthcare allowance` / `Zorgtoeslag`), `person` is the partner or the joint account's name. An
allowance's day shows up as `income_expected` in the notes and can be the
`next_income`.

```json
[
  {"person": "Person A", "kind": "salary", "last_date": "2026-11-25", "last_amount": 2600.0,
   "next_date": "2026-12-18", "amount": 2600.0, "late": false, "name": null},
  {"person": "Person B", "kind": "salary", "last_date": "2026-11-03", "last_amount": 1900.0,
   "next_date": "2026-12-03", "amount": 1900.0, "late": false, "name": null},
  {"person": "Joint", "kind": "allowance", "last_date": "2026-11-19", "last_amount": 98.0,
   "next_date": "2026-12-18", "amount": 98.0, "late": false, "name": "zorgtoeslag"}
]
```

### Fixed costs: one list (0.13)

`fixed_costs_due`, `fixed_costs_summary` and the money-health numbers all come
from one schedule: every expected payment of every fixed cost in the current
pay period. A bill that was expected just before the period counts when it is
still unpaid, or when it was paid inside the period. Use `fixed_costs_summary`
for "N still to pay (amount)" and "keep X aside"; don't add up `fixed_costs`
yourself.

```json
{
  "fixed_costs_due": [
    {"name": "Phone Company", "owner": "Person A", "due_date": "2026-12-19", "amount": 25.0,
     "status": "paid", "paid_on": "2026-12-19", "days_late": 0, "amount_changed": false},
    {"name": "Example Shop", "owner": null, "due_date": "2027-01-02", "amount": 10.0,
     "status": "open", "paid_on": null, "days_late": 0, "amount_changed": false}
  ],
  "fixed_costs_summary": {
    "paid": {"count": 1, "total": 25.0},
    "open": {"count": 1, "total": 10.0},
    "late": {"count": 0, "total": 0.0},
    "to_keep": 10.0
  }
}
```

- `fixed_costs` keeps one row per cost (`name`, `owner`, `day`, `amount`,
  `status`). It adds `due_date` and `paid_on` (from its first unpaid payment this
  period, else its last paid one) and `last_paid`. Its `status` now comes from
  the same schedule. A cost due twice in a long period is `open` while the second
  payment is still to come.
- `status` is `paid`, `open` or `late`. `late` means the expected day is more
  than 3 days past without a payment, and `days_late` counts the days since it.
  Before a payment is called late, a debit of the same counterparty up to 20 days
  from the expected day, for an amount up to 30% off, pays it; then
  `amount_changed` is true and `amount` is what was paid. `fixed_costs` rows
  carry `days_late` too.
- `due_month` (`YYYY-MM`) is the month a payment was for: the month of the
  expected day nearest to it. Rent due on the 1st and paid on the 30th belongs to
  the next month. `fixed_costs` rows carry `due_month` for `last_paid`.
  `bank_query` with `month_basis: "due"` groups each fixed-cost payment under
  that month; the default `paid` uses the booking date.
- `to_keep` is what isn't paid yet: open plus late. The money-health signal
  `fixed_costs_open` / `fixed_costs_covered` uses the same number as `amount`,
  and its `count` is the open plus late payments. The advice `cover_fixed_costs`
  has `amount` (what the current accounts are short) and `to_keep` (the same
  `to_keep`).
- The day budget sets aside exactly these unpaid payments.

Per-day notes (`note_key` in `tomorrow`, `week_from_tomorrow.days`,
`this_week.days`) are unchanged: `income_expected` (`person`), `tight`,
`holiday` (`name`), `normal`.

## Periods: comparing like with like (0.13)

`bank_periods` (service and `fibbers_bridge/bank_periods`, admin) keeps its
`periods` rows and adds:

- `to_date` on every row except the running one: the same spending figures for
  that period's first N days, N being the days the running period has had.
- `comparison`: the running period so far against the previous one, over as
  many days (`previous_to_date`) and in full (`previous_full`). `difference` is
  current minus `previous_to_date`, so negative means less. It is null with
  fewer than two periods.

For "X less than the previous period", use `comparison.difference.variable`
(or `.total`), and show `previous_full` only as context.

```json
{
  "periods": [
    {"start": "2026-11-25", "end": "2026-12-17", "days": 23, "income": 3000.0, "fixed": 1455.0,
     "variable": 640.0, "per_day": 27.83, "savings_net": 200.0, "categories": {"hobby": 40.0},
     "to_date": {"days": 3, "end": "2026-11-27", "fixed": 0.0, "variable": 70.0, "total": 70.0,
                 "categories": {"hobby": 30.0}}},
    {"start": "2026-12-18", "end": "2026-12-20", "days": 3, "income": 3000.0, "fixed": 25.0,
     "variable": 25.0, "per_day": 8.33, "savings_net": 100.0, "categories": {"hobby": 15.0}}
  ],
  "comparison": {
    "days": 3,
    "current": {"start": "2026-12-18", "end": "2026-12-20", "fixed": 25.0, "variable": 25.0,
                "total": 50.0, "categories": {"hobby": 15.0}},
    "previous_to_date": {"start": "2026-11-25", "end": "2026-11-27", "fixed": 0.0, "variable": 70.0,
                         "total": 70.0, "categories": {"hobby": 30.0}},
    "previous_full": {"start": "2026-11-25", "end": "2026-12-17", "fixed": 1455.0, "variable": 640.0,
                      "total": 2095.0, "categories": {"hobby": 40.0}},
    "difference": {"variable": -45.0, "total": -20.0, "categories": {"hobby": -15.0}}
  }
}
```

## Spending table (0.13)

`fibbers_bridge/spending_table` (websocket, any logged-in user): spending per
category per month or per pay period, ready to render as a table. It replaces a
template sensor that polled `bank_query`.

| Param | | |
| --- | --- | --- |
| `months` | default 6, 1–13 | the last N calendar months, the running one last |
| `periods` | 1–13, instead of `months` | the last N household pay periods |
| `month_basis` | `paid` (default) or `due` | with `due`, a fixed cost's payment counts in the month it was for (months only) |

```js
const t = await hass.callWS({ type: "fibbers_bridge/spending_table", months: 4 });
```

```json
{
  "basis": "month", "month_basis": "paid",
  "columns": [
    {"key": "2026-09", "start": "2026-09-01", "end": "2026-09-30", "partial": false},
    {"key": "2026-10", "start": "2026-10-01", "end": "2026-10-31", "partial": false},
    {"key": "2026-11", "start": "2026-11-01", "end": "2026-11-30", "partial": false},
    {"key": "2026-12", "start": "2026-12-01", "end": "2026-12-20", "partial": true}
  ],
  "rows": [
    {"category": "hobby", "label": "Hobby", "icon": "mdi:palette",
     "values": [10.0, 10.0, 40.0, 5.0], "flags": ["normal", "normal", "above", null],
     "total": 60.0, "total_with_partial": 65.0, "average": 20.0}
  ],
  "total": {"values": [10.0, 10.0, 40.0, 5.0], "flags": ["normal", "normal", "above", null],
            "total": 60.0, "total_with_partial": 65.0, "average": 20.0},
  "savings": {"values": [100.0, 300.0, -50.0, 0.0], "in": [100.0, 300.0, 0.0, 0.0],
              "out": [0.0, 0.0, 50.0, 0.0], "flags": ["normal", "above", "below", null],
              "total": 350.0, "total_with_partial": 350.0, "average": 116.67},
  "threshold": {"pct": 25.0, "min": 10.0}
}
```

- **Rows.** There is one row per category in the rules' order, plus any
  category that only an override uses. Every column has a value, zero when
  nothing was spent. Spending counts positive and refunds negative;
  reimbursements and own or savings transfers are left out.
- **Totals.** `total` and `average` cover the complete columns only;
  `total_with_partial` includes the running one.
- **Flags.** A cell is `above` or `below` when it's further from the row's
  average than both `threshold.pct` percent of the average and `threshold.min`.
  Otherwise it's `normal`. The partial column is always `null`. Both
  thresholds are options on *Categories & rules* (25% and 10 by default).
- **Savings.** The savings row is net into savings (positive means saved), with
  `in` and `out` per column.

## Savings per month from `bank_query` (0.13)

`bank_query` (admin) takes `sign` and `fill`:

```js
await hass.callWS({
  type: "fibbers_bridge/bank_query",
  range: { months: 6 }, kinds: ["savings"], group_by: ["month"], order: "key",
  sign: "saved", fill: true,
});
// rows: [{key: {month: "2026-07"}, total: 100.0, count: 1}, {key: {month: "2026-08"}, total: 0, count: 0}, …]
```

- `sign: "saved"` makes a deposit into savings positive. The default `flow`
  keeps the booked sign, so a deposit is negative.
- `fill: true` gives every day, week, month or period of the range a row, even
  when there was nothing (total 0, count 0).

## `bank_transactions` (0.13)

The admin service and websocket twin keep their shape and add:
- `id` on every row (the same id as the transaction items),
- `counterparty`, `title` and `note` (as on the items),
- `before` (a date or an id) to page back, and `has_more` in the result.

Without `limit` and `start_date` it returns the current pay period; with only
`limit`, the newest rows of all history (at most 2000 a page). `shop`, `name` and
`description` are masked like everywhere else.

```js
const first = await hass.callWS({ type: "fibbers_bridge/bank_transactions", limit: 100 });
const next = await hass.callWS({ type: "fibbers_bridge/bank_transactions", limit: 100,
                                 before: first.transactions.at(-1).id });
// → { transactions: [...], has_more: false }
```

## Savings accounts (0.13)

`fibbers_bridge/savings_accounts` (websocket, any logged-in user) lists every own
savings account: the linked ones and those that only transfers name (any
`Spaarrekening 12345678`, `Oranje Spaarrekening X11112222` or `Savings account
B1234567`). Numbers are always masked.

```js
const { accounts } = await hass.callWS({ type: "fibbers_bridge/savings_accounts" });
// [{ id: "cp:4f1c0a9e2b7d6e33", name: "Savings X", number: "X ···· 2222", linked: false, renamed: false },
//  { id: "hash-savings", name: "Savings account ···0004", number: "NL..0004", linked: true, renamed: false }]
await hass.callWS({ type: "fibbers_bridge/rename_savings_account", account: "cp:4f1c0a9e2b7d6e33", name: "Holiday" });
// → { account: "cp:4f1c0a9e2b7d6e33", name: "Holiday" }; without name (or empty) back to "Savings X"
```

The new name shows up everywhere a savings account is named:
`transfer_account`, `counterparty` and `account` on transactions. It's also the
`bank_rename_savings_account` service.

## `bank_refresh` results and reads today (0.13)

```js
const { results } = await hass.callWS({ type: "fibbers_bridge/bank_refresh" });   // admin
// [{ entry_id: "…", title: "Bank A", status: "skipped_hourly_limit", retry_in_min: 30,
//    message: "Bank A was read less than an hour ago …", reads_today: { "Current account ···0001": 2 } }]
```

`status` is one of:
- `read`: `message` is a warning for a partial read, or null.
- `skipped_hourly_limit`: the entry was read less than an hour ago; `retry_in_min` says how long to wait.
- `refused`: the bank or Enable Banking said no (rate limit, consent or key).
- `error`: anything else.

Every account also has a diagnostic sensor (`…_reads_today`) counting today's
reads. Banks allow about 4 a day per account, and the counter resets at
midnight.

## Setting one transaction's category (0.13)

Rules can't fix a one-off. `fibbers_bridge/set_category` (websocket, any
logged-in user) and the `bank_set_category` service set the category of one
transaction by its item `id`. The override is stored in the local database by
the transaction's key, so it survives a re-sync, and it wins over the rules.
Money out becomes spending in that category, money in a refund to it. Leave
`category` out (or null or empty) to clear it.

```js
await hass.callWS({ type: "fibbers_bridge/set_category", transaction_id: "3f9c2a71d04be815", category: "hobby" });
// → { id: "3f9c2a71d04be815", category: "hobby" }
await hass.callWS({ type: "fibbers_bridge/set_category", transaction_id: "3f9c2a71d04be815" });
// → { id: "3f9c2a71d04be815", category: null }   (the rules decide again)
```

An unknown id or a category that isn't in the rules fails with
`fibbers_bridge_error`. The transaction shows `category_source: "override"`.

## Categories (0.13)

`fibbers_bridge/categories` (any logged-in user) lists the household's
categories in the order of the rules, with a label and an icon. Build menus,
legends and pickers from it; don't hard-code the list.

```js
const { language, categories } = await hass.callWS({ type: "fibbers_bridge/categories" });
// language: "en" | "nl" (Home Assistant's language)
// categories: [
//   { key: "hobby", label: "Hobby", icon: "mdi:palette", order: 0, builtin: false },
//   { key: "boodschappen", label: "Groceries", icon: "mdi:cart-outline", order: 1, builtin: true },
//   { key: "overig", label: "Other", icon: "mdi:dots-horizontal-circle-outline", order: 2, builtin: true }
// ]
```

- `key` is what `category` holds on transactions and in
  `sensor.bank_<key>_periode`.
- Built-in keys have a label in Home Assistant's language (English or Dutch)
  and an icon.
- The *Category labels and icons* option (`key = Label, mdi:icon` per line)
  overrides either part for any key. A key of your own without a line gets its
  key as label (`my_thing` → `My thing`) and `mdi:tag-outline`.
- `category_label` on transaction items uses the same label. *Changed:* it used
  to be the key capitalised (`Boodschappen`); in an English Home Assistant it's
  now `Groceries`.

## Category sensors

`sensor.bank_<category>_periode` (and `_2`): `transactions` keeps
`{date, amount, shop}` (spending positive, refunds negative) and adds `kind`
(always `"expense"`) and `account` (the account's name as above).
`period_start` / `period_end` are the household's pay period (the main earner's
salary to the day before the next), the same as `sensor.household_day_budget`'s
`period`, on every bank entry:

```json
{"date": "2026-11-29", "amount": 37.45, "shop": "Supermarket 0042", "kind": "expense", "account": "Joint"}
```

## Removed sensors

`sensor.bank_wallet_today`, `sensor.bank_wallet_week`, `sensor.bank_savings_goal`
(and `_2`) were removed in 0.11.0. They stay in the entity registry, unavailable,
with a Repairs warning, until they're removed. The repair now has a **Submit**
that removes them. Use `sensor.household_day_budget` and
`sensor.household_savings` instead.

## Replacing template sensors

Template sensors that worked out a daily or weekly wallet or a savings balance
in YAML can read the household sensors instead. Keep each template's own
`unique_id`, so its entity id and the dashboards stay the same:

```yaml
template:
  - sensor:
      - name: Wallet today
        unique_id: <your wallet-today unique_id>
        unit_of_measurement: "€"
        availability: "{{ has_value('sensor.household_day_budget') }}"
        state: "{{ states('sensor.household_day_budget') | float(0) }}"
        attributes:
          budget: "{{ (state_attr('sensor.household_day_budget', 'today') or {}).get('budget') }}"
          spent: "{{ (state_attr('sensor.household_day_budget', 'today') or {}).get('spent') }}"
          next_salary: >
            {% set p = state_attr('sensor.household_day_budget', 'period') %}
            {{ (strptime(p.end, '%Y-%m-%d').date() + timedelta(days=1)).isoformat() if p else none }}
          days_to_salary: >
            {% set p = state_attr('sensor.household_day_budget', 'period') %}
            {{ (strptime(p.end, '%Y-%m-%d').date() - now().date()).days + 1 if p else none }}

      - name: Wallet week
        unique_id: <your wallet-week unique_id>
        unit_of_measurement: "€"
        availability: "{{ state_attr('sensor.household_day_budget', 'this_week') is not none }}"
        state: "{{ state_attr('sensor.household_day_budget', 'this_week').total }}"
        attributes:
          spent: "{{ (state_attr('sensor.household_day_budget', 'this_week') or {}).get('spent') }}"
          left: "{{ (state_attr('sensor.household_day_budget', 'this_week') or {}).get('left') }}"
          start: "{{ (state_attr('sensor.household_day_budget', 'this_week') or {}).get('start') }}"
          end: "{{ (state_attr('sensor.household_day_budget', 'this_week') or {}).get('end') }}"

      - name: Savings
        unique_id: <your savings unique_id>
        unit_of_measurement: "€"
        availability: "{{ has_value('sensor.household_savings') }}"
        state: "{{ states('sensor.household_savings') | float(0) }}"
```

A flat wallet template (what's left divided by the days to the next salary,
times seven for a week) comes out higher than the bridge's: the bridge spreads
the money only until the next income of either partner, takes off the fixed
costs that fall due first, and starts again from each income. Use `this_week`
for the calendar week.
