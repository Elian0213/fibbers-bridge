# Moving finance from Home Assistant packages to the bridge

Fibbers Bridge 0.11 does in the integration what used to take YAML packages,
template sensors and an iframe in your Home Assistant configuration. This page
lists those pieces, what replaces each, and whether the new version covers it
fully.

These files live in **your** Home Assistant configuration, not in this repository.
The bridge never changes or deletes them. The names below are the ones the Fibbers
finance setup used, and the descriptions say what such a file typically holds;
check yours against them before you remove anything.

## The safe order

1. **Install the new versions.** Fibbers Bridge 0.11 and Fibbers 2.5, then restart.
   Leave every package, helper and automation in place. Set up what the new
   sensors need: on each bank's *Person, accounts and income* page the name, the
   account roles and the salary; on the *Household* page of the bank you added
   first the goal, the main earner and, without a linked savings account, the
   savings on a date.
2. **Compare for a few days.** Put the new cards next to the old ones. The day
   budget, the savings balance and the months should agree with what you're used
   to, give or take the differences named below. Fix the options until they do.
3. **Then remove the old pieces yourself**, one at a time, in the order below.
   Restart or reload YAML after each, and check that nothing on your dashboards
   shows *Entity not available*.

Repairs shows *Fibbers Bridge sensors were replaced* while the old wallet and
savings sensors are still registered; it goes away once you've removed them.

## Item by item

### `packages/fibbers_geld.yaml` (money per period)

Per-period health insurance, allowance and savings, and a computed savings
balance.

- **Health insurance per period** → found as a fixed cost (any insurer paid every
  month), with its day, amount and whether it's paid this period, in
  `sensor.household_day_budget`'s `fixed_costs`. Rename or add it on the
  *Household* page's *Fixed costs* when it isn't found.
- **Allowance per period** → the allowance rule on the *Person* page: its last
  and next date and amount are in `incomes`, and it counts in the day budget after
  it arrives.
- **Savings per period** → `bank_periods` (`savings_net` per period) and
  `sensor.household_savings`'s `months` (`in`, `out`, `net` per month).
- **Computed savings balance** → `sensor.household_savings`.

**Covered.** One difference: the package worked per calendar month, the bridge per
salary period; `months` is per calendar month for the chart.

### `packages/fibbers_week.yaml` (the week)

The last 10 days and spending per weekday.

- **Last 10 days** → `bank_query` with `range: {days: 10}` and `group_by: [day]`,
  or `last_week` on the day budget for Monday to Sunday against the budget.
- **Spending per weekday** → **not covered.** `bank_query` groups by day, week,
  month and period, not by weekday. Keep this part, or sum `group_by: [day]` per
  weekday in a template of your own.

**Partially covered:** everything but the per-weekday totals.

### `packages/fibbers_status.yaml` (the status)

Live income status and savings per month.

- **Live income status** (has the salary come in, when is the next) →
  `sensor.household_day_budget`'s `incomes` (each person's last and next date and
  amount, and `late`), `next_income`, and the `income_late` signal on
  `sensor.household_money_health`. Per bank, `sensor.bank_next_payday` stays.
- **Savings per month** → `sensor.household_savings`'s `months`.

**Covered.**

### `www/fibbers/sparen.html` (the savings chart in an iframe)

→ the Fibbers *savings history* card (`fibbers-savings-history`), a native chart
of `sensor.household_savings`'s `months`, with net or in and out. No iframe, no file
under `www/`.

**Covered.** Remove the iframe card from the dashboard first, then the file.

### The savings automation and its helper

An automation that copied the computed savings balance into an `input_number`
helper, so the old goal could read it.

→ With a linked savings account, nothing replaces it: `sensor.household_savings`
is that account's balance. Without one, set *Savings on a date* and *That date* on
the *Household* page once, to the helper's value on that day; from then on the
bridge adds the transfers to and from savings itself. The option *Savings balance
helper* is gone.

**Covered.** Remove the automation first, then the helper.

### `fibbers_inzicht.yaml` (insights)

Template sensors that compared spending with the plan and suggested what to
change.

- **How it's going** → `sensor.household_money_health`: `good`, `almost` or
  `attention`, with the signals behind it.
- **What to change** → its `advice`: keep to a daily amount, save on payday, cover
  the fixed costs, leave savings alone.
- **Plan comparisons** (spending against the budgets of a plan helper) → **not
  covered.** Plans and budget helpers are gone; the day budget replaces them.

**Partially covered:** the advice and the verdict, not the comparison with a plan.

### `finance.yaml` (the Fibbers finance package)

The helpers and template sensors behind the Fibbers finance page: the category
budgets per plan, the plan selector, totals per category group, and the period
from the payday helper.

- **Category totals** → still `sensor.bank_<category>_periode` from the bridge;
  unchanged.
- **The period** → per bank `sensor.bank_next_payday`, for the household the day
  budget's `period`.
- **Plans and budget helpers** (`input_select.financieel_plan`,
  `input_number.budget_*`) → **not covered**; the day budget spreads what's
  actually there instead of a plan.
- **Group totals** (fixed against variable) → `bank_periods` (`fixed` and
  `variable` per period).

**Partially covered.** Keep `finance.yaml` while you still use the plan cards or
the category budgets; remove it once your dashboard only uses the new cards.

## Sensors and options that changed name

| Before | After |
| --- | --- |
| `sensor.bank_wallet_today`, `sensor.bank_wallet_week` | `sensor.household_day_budget` (`today`, `week_from_tomorrow`) |
| `sensor.spaarrekening`, `sensor.bank_savings_goal` | `sensor.household_savings` |
| Option *Other own IBANs* (`own_ibans`) | `extra_own_ibans`, for the whole household; moved over by itself |
| Option *Salary keywords* (`salary_keywords`) | `income_match`, on the *Person* page; moved over by itself |
| Options *Household income*, *Fixed categories*, *Budget plan*, *Budget helpers* | gone: income and fixed costs are found in the transactions |
| Option *Savings balance helper* | *Savings on a date* and *That date* on the *Household* page |
| `bank_budget`'s `plan`, `mode`, `wallet_today`, `wallet_week` | gone; `bank_day_budget` for the day budget |
