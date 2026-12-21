# Bank import (Enable Banking)

Fibbers Bridge can read your bank's balances and transactions and turn them into
the sensors the [Fibbers finance cards](https://github.com/Elian0213/fibbers-home-assistant/blob/main/docs/finance.md)
read. It goes through [Enable Banking](https://enablebanking.com), a PSD2
aggregator whose restricted mode reads accounts you link yourself, free. The
consent covers balances and transactions only; nothing here can move money.
Transactions are stored and categorised in your Home Assistant.

## What you get

| Entity | What it is |
| --- | --- |
| `sensor.bank_<category>_periode` | Spent in that category this pay period, refunds subtracted. Attribute `transactions: [{date, amount, shop}]`, plus `period_start` / `period_end`. One per category in your rules (default: `betaalverzoek`, `wonen`, `vaste_lasten`, `boodschappen`, `bezorgd`, `eten_buiten`, `drogist_apotheek`, `kleding`, `winkelen`, `uitjes`, `vervoer`, `bankkosten`, `eenmalig`, `overig`). |
| `sensor.bank_extra_inkomen` | Running total of income that isn't a salary, an allowance, a refund or a transfer between your own accounts, counted from the day you connected the bank. |
| `sensor.<bank>_<account>_balance` | Booked balance per account (the available one if the bank gives no booked balance). |
| `sensor.bank_next_payday` | This bank's salary-based pay period. See [the pay period](#the-pay-period). |
| *Last sync* / *Bank access ends* | Diagnostic timestamps; *Last sync* has a `last_error` attribute. |
| `sensor.household_day_budget` | What the household can spend today, with tomorrow, the week ahead and last week. See [the day budget](#the-day-budget). |
| `sensor.household_money_health` | `good`, `almost` or `attention`, with the signals behind it and advice. See [money health](#money-health). |
| `sensor.household_savings` | The household's savings, twelve months of history and the pace to the goal. See [savings](#savings-and-the-goal). |

The three `household` sensors are on a device called *Household*, added by the
bank you set up first; with two banks (two partners) there's one set for both.
Breakdowns and history (per store, per day, per period) are [queries](#queries),
not sensors.

The category sensors and `sensor.bank_extra_inkomen` are exactly the
[Fibbers sensor contract](https://github.com/Elian0213/fibbers-home-assistant/blob/main/docs/finance.md#sensor-contract);
the Fibbers day budget, money health and savings cards read the household sensors.

## Setup

### 1. Create an Enable Banking application

1. Sign up at [enablebanking.com](https://enablebanking.com/sign-in/) and open the
   [Control Panel → API applications](https://enablebanking.com/cp/applications).
2. Add a new application:
   - **Environment:** *Production* (use *Sandbox* first if you want to try the
     flow with a mock bank).
   - **Private key:** keep the default, *generate in the browser*. Your browser
     downloads a `.pem` file named after the application ID. **Keep it safe:**
     it's the only credential, and Enable Banking can't recover it.
   - **Allowed redirect URLs:** `https://my.home-assistant.io/redirect/oauth`
   - **Privacy / Terms URLs and data protection e-mail:** required for
     production apps, but not checked in restricted mode. Any page of yours works.
3. Click **Activate by linking accounts**, choose your country and bank, and
   approve at your bank. This whitelists your own accounts and makes the
   application active (restricted mode). Only accounts linked here can be read.

### 2. Make sure My Home Assistant knows your instance

The bank sends you back to `my.home-assistant.io`, which forwards you to your own
Home Assistant. If you haven't used it before, open
[my.home-assistant.io](https://my.home-assistant.io/) once and enter the address
you use to reach Home Assistant (for example `http://homeassistant.local:8123`).
It's stored in your browser only.

> Prefer not to use My Home Assistant? Register
> `https://<your-ha-address>/auth/external/callback` as the redirect URL instead
> and enter the same address in the setup form. It has to be HTTPS: the bank puts a
> one-time code in that URL.

### 3. Add the bank in Home Assistant

1. Install Fibbers Bridge (see the [README](../README.md#install)) and restart.
2. **Settings → Devices & services → Add integration → Fibbers Bridge → Bank**.
3. Enter the **application ID** and upload the **`.pem` file**. The form checks the
   key, that it belongs to the application, and that the redirect URL is allowed.
4. Pick your **country** and **bank**. A new tab opens at your bank: approve
   access there. When the bank sends you back, the tab closes and the bank is
   added.

### 4. Tune it (optional)

**Settings → Devices & services → Fibbers Bridge → your bank → Configure** has
three pages, and on the bank you added first two more for the whole household.
Changing options re-sorts the stored transactions right away, without reading
the bank again.

*Bank and sync*

| Option | Default | |
| --- | --- | --- |
| Savings account | the first savings (SVGS) account | An own savings account that only shows up in transfers (or a linked one). Transfers to and from it are saving, not spending. See [the savings account pattern](#savings-accounts-that-arent-linked). |
| Payday helper | `input_datetime.salarisdag` | A date here overrides this bank's predicted next payday. Before a salary is seen, its day of the month starts the period. An `input_number` (1–31) or date sensor works too. |
| Public holidays of | Home Assistant's country, else NL | Which holidays move a payday. |
| Read the bank every | 8 h | 6–24 h. See [rate limits](#rate-limits). |

*Person, accounts and income*

| Option | Default | |
| --- | --- | --- |
| Name | the bank's name | Who this login belongs to, as cards show it. |
| A role per account | savings for SVGS accounts, else personal | *Personal current account*, *Joint account* or *Savings account*. See [the household](#the-household). |
| Salary keywords | `salaris, loon, salary, wage, payroll` | Incoming payments with these words are this person's salary. Use the employer's name when salaries land in a joint account. |
| Payday | 25 | Day of the month the salary is due. |
| Payday on a weekend or holiday | the working day before | Or the working day after, or the day itself. |
| Payday in December | 0 (the same day) | For example 19. |
| December weekday | any day | *Friday*: the Friday on or before the December day. |
| Days between two salaries | 12 | A payment this soon after the salary (holiday pay, a correction) belongs to it. |
| Expected salary | the last one | Or the median of the last six. |
| Allowance keywords / day / for | — / 20 / this person | A regular allowance (a benefit, a pension): its own day, never moved off a weekend. |

*Household* (only on the bank you added first)

| Option | Default | |
| --- | --- | --- |
| Savings goal / Goal date | — | The savings you want on that date. 0 turns the goal off. |
| Main earner | the largest salary | Whose salary starts the household's pay period. |
| Fixed costs | — | Corrections to the fixed costs found. See [fixed costs](#fixed-costs). |
| Savings on a date / That date | — | Only without a linked savings account: its balance on a date. |
| Tight below | 10 | A day budget under this is marked *tight*. |
| Joint account name | Joint | What transactions and incomes call the joint account (`transfer_account`, `account`, an allowance's `person`). |
| Savings account name | Savings | Put before a savings account's letter: `Savings X`. |

*Categories & rules* (only on the bank you added first; kept once for every bank)

| Option | Default | |
| --- | --- | --- |
| Category rules | Dutch merchants | See below. |
| Other own IBANs | — | Your accounts at banks that aren't linked, so transfers to them aren't spending. |
| Other own accounts by name | — | Wallets and accounts elsewhere you move money to and from (a payment wallet you top up, a second bank), by name or IBAN. Money to and from them is an own transfer (`kind: own`), not spending. **Spending made from those accounts is then invisible**: the bridge only sees the top-up leave, so link that bank if you want its spending counted. |
| Category labels and icons | built-in labels in Home Assistant's language | `key = Label, mdi:icon` per line, for the cards (`fibbers_bridge/categories`). |
| Language | auto | Holiday names, category and allowance labels: Home Assistant's language, English or Dutch. |
| Spending table: flag from / and at least | 25 % / 10 | A cell of `fibbers_bridge/spending_table` further than both from its row's average is flagged `above` or `below`. |
| Store brands | Dutch supermarkets | `needle: Brand` lines, for [queries](#queries) grouped by store. |
| Savings account pattern | ING's *Oranje Spaarrekening* | Finds own savings accounts in transfers. |

These live in `.storage/fibbers_bridge.household`, not in a bank's options, so
every bank uses the same rules and saving them reloads nothing (a category that
appears or goes reloads the banks once, to add or drop its sensor). Until 0.12
each bank had its own copy on its *Bank* page: 0.13 takes them over on its first
start. The rules are merged (the first bank's lines first, then any category or
keyword another bank had on top), the first bank's store brands and savings
pattern are kept, and every bank's own IBANs are combined. The old per-bank
values stay in the options but aren't read any more. `bank_add_rule` edits the
household's rules.

## Category rules

One line per category, `category: keyword, keyword, …`:

```text
boodschappen: albert heijn, jumbo, lidl, aldi, plus, picnic
eten_buiten: thuisbezorgd, uber eats, mcdonald, restaurant
vervoer: ns, shell, q-park, uber
huisdieren: dierenarts, pets place      # a category of your own
overig:
```

- A keyword matches the counterparty's name or the payment description, in any
  case, as a whole word: `ns` matches "NS Groep" but not "Hornbach".
- Lines are tried top to bottom; the **first match wins**. Put specific keywords
  (`uber eats`) above general ones (`uber`).
- **Amounts.** `keyword @12.50|13.00` matches only those amounts, `keyword @10-15`
  amounts from 10 to 15 (both on the amount without its sign). A rule with
  amounts is tried before every rule without, so `example shop @12.50` can send a
  regular 12.50 at a shop to `hobby` while the rest of that shop's payments go
  to its own line. A rule without `@` works as before.
- **Groups.** `[fuel]` stands for a whole class of shops: `hobby: [fuel] @40-80`.
  Built in are `[fuel]`, `[public_transport]`, `[pharmacy]` and `[supermarket]`.
  A line `[fuel]: example station` adds to a group, or defines a new one:
  `[club]: example club, example sports`. Group lines aren't categories.
- **The defaults** use national chains and generic words only, no local shops.
  Most keywords are prefixes (`jumbo*`), so a glued store number (`JUMBO1234`) or
  a plural (`restaurants`) still matches. There are lines for payment requests
  (`betaalverzoek`: Tikkie, bunq.me; first, so a Tikkie for a dinner stays a
  payment request), ordering in (`bezorgd`) apart from eating out, pharmacies and
  drugstores (`drogist_apotheek`), bank fees and interest (`bankkosten`), and
  public-transport tap payments (`ovpay`) under `vervoer`. Rules you never
  edited switch to the new defaults in 0.13; edited rules get the four new lines
  appended once, below your own lines (so yours still win, and you can delete
  them).
- No keyword matched? The card's merchant category code (MCC) decides when the
  bank provides one (groceries, restaurants, fuel…), otherwise it's `overig`.
- Each line becomes a `sensor.bank_<category>_periode`. A new category also needs
  its helpers in the Fibbers package: copy an existing one.
- Money coming back that matches a category is a **refund**, subtracted from
  that category, only when it comes from a counterparty paid in the last 120
  days or is the same amount as a payment in the last 7 days. Otherwise it's a
  **reimbursement** (a friend paying their share): it keeps the category for
  reporting but isn't subtracted from the spending.
- Other incoming money is extra income unless it matches anyone's salary or
  allowance keywords or comes from one of the household's own IBANs. A salary
  without *salaris*/*loon* in the description, or Tikkie repayments, count as
  extra income until you add a keyword for them (salary keywords on the *Person*
  page, or a category line for refunds).

To see how transactions were sorted, call `fibbers_bridge.bank_transactions` in
**Developer tools → Actions** (it returns each transaction's `category` and
`kind`).

## The household

Each bank entry is one login, usually one partner. Together they're the
household:

- **Own accounts.** Every account linked in any bank entry, plus each entry's
  *Other own IBANs*, is the household's own. A transfer from one partner to the
  other, to the joint account the other one linked, or to savings is internal on
  both sides: never spending, never income. A joint account both partners link is
  stored once.
- **Roles.** Each account is a *personal current account* (whose: that entry's
  *Name*), the *joint account* or a *savings account*. Savings accounts default to
  savings, everything else to personal; set it per account on the *Person* page.
- **Host.** The bank entry added first holds the household's options and its three
  sensors. Remove or disable it and the next one takes over.

### The pay period

The household has one pay period: from the main earner's salary to the day
before their next one. Everything that works per period uses it: the day budget,
the category sensors of every bank entry, `bank_periods`, `bank_query {period: n}`,
the default range of `bank_transactions`, and the savings per period. A second
earner's salary is income inside the period, not a boundary.

Only the regular salary opens a period: a payment of at least 60% of the typical
salary (the median of the last 12), at least 20 days (or the *days between two
salaries*, when larger) after the last one. A bonus, holiday pay or an advance
stays income inside the period; of two salary-like payments within those days,
the one nearer the typical amount counts. Before any salary is seen, the period
runs from the payday number to the day before the next one.

`sensor.bank_next_payday` stays the entry's own salary: each person's next
payday. Its `period_start` is the entry's own too.

The next payday is predicted from the payday options:

1. Day `payday_day` of the month (the last day in a shorter month). In December
   `december_day` instead, when set.
2. With `december_weekday: friday`, December moves back to the Friday on or before
   that day.
3. A weekend day or a public holiday of `holiday_country` moves it to the working
   day before (`payday_shift: previous`), the one after (`next`), or not at all
   (`none`). Holidays come from the [holidays](https://pypi.org/project/holidays/)
   package.

Example: an employer that pays on the 25th, the working day before when that's a
weekend or holiday, and in December on the Friday on or before the 19th:
`payday_day: 25`, `payday_shift: previous`, `december_day: 19`,
`december_weekday: friday`.

`sensor.bank_next_payday` is per bank, from that bank's own salary. A date in the
payday helper overrides it when it is at least 12 days after the last salary and
not in the past. A salary that's later than predicted keeps the period open, with
`late: true`.

**The household's period** starts on the main earner's salary and ends the day
before their next one. The day budget, `bank_query`'s periods and `bank_periods`
use it.

### Income per person

Every bank entry has a salary rule (its keywords and payday options) and,
optionally, an allowance. For each, the bridge finds the payments, the last date
and amount, and the next expected date and amount (the last one or the median of
the last six). An income whose expected day passed without it is *late*. Salaries
and allowances are kind `salary` in the transactions, for any bank of the
household.

Allowances nobody configured are found by themselves: monthly payments from the
Belastingdienst into a personal or the joint current account (zorgtoeslag,
huurtoeslag, kinderopvangtoeslag, kindgebonden budget, voorlopige teruggaaf; any
other is `toeslag`). One allowance per account owner and kind, with `person` the
partner or the *Joint account name* for the joint account. It needs at least two payments
20 to 45 days apart, the last one within two months, so a yearly tax refund or a
toeslag that stopped doesn't count. It's expected on the median day it came on
(a weekend or holiday moves it to the working day before), at the median of the
last six amounts. Payments an *Allowance keywords* rule already matches aren't
found twice. Like a configured allowance, it counts as income the day budget
expects.

### Fixed costs

A counterparty (its IBAN, else its cleaned name) is a fixed cost when its last
three debits are 26–35 days apart, within 10 % (at least 2) of each other, and the
last is at most 45 days old. It falls due on the day of the month it was last paid,
for the median amount. For the pay period the household makes one list of every
expected payment: `paid` when one of its debits came within 10 days of the
expected day. Failing that, a debit of the same counterparty up to 20 days off,
for an amount up to 30% different (a price change), pays it too. Otherwise it's
`open`, and `late` once the expected day is more than 3 days past. A payment
expected just before the period belongs to it while unpaid. The day budget, `fixed_costs_summary` and money health all read
that list.
The weekly supermarket isn't one; rent, insurance and subscriptions are.

The *Fixed costs* option corrects what's found, one line each:

```text
- Streaming service          # leave it out
Landlord = Rent              # show it under another name
+ Gym, 5, 30, Person A       # add one: name, day, amount, optionally whose
```

An added cost counts as paid by debits whose counterparty contains its name.
Spending on a fixed cost is *fixed* in `bank_periods`; everything else is variable.

### The day budget

`sensor.household_day_budget` is what's left to spend today. It's worked out from
the balances of the personal and joint current accounts, never the savings:

```text
money now     = current accounts + variable spending today
until income  = (money now − fixed costs due before the next income) / days until it
after income  = (income − fixed costs due before the following one
                 − savings still needed this period) / days until the following one
next period   = (expected income − a month of fixed costs − savings per payday) / its days
```

The next income is whichever comes first: either partner's salary or an
allowance. Savings still needed this period comes off the first income in the
period (or the money now, when no other income comes before the period ends).
From tomorrow on, today's leftover is spread over the days left, so money not
spent today moves forward and an overspend comes off the following days.

Each forecast day gets a note for the cards: `income_expected` (with `person`) when
an income is due, `tight` below the *Tight below* option, `holiday` (with `name`)
on a public holiday, else `normal`.

The explanation says how today's budget is worked out, the first that applies:

| `explanation_key` | When | `explanation_params` |
| --- | --- | --- |
| `no_income_known` | no salary seen yet | — |
| `over_budget` | spent today is more than today's budget | base + `over`, `per_day_from_tomorrow` |
| `carried_over` | yesterday's leftover (+) or overspend (−) moves the budget per day by at least a tenth | base + `amount`, `per_day_change` |
| `holiday` | today is a public holiday | base + `name` |
| `tight` | today's budget is below *Tight below* | base + `threshold` |
| `until_income` | the normal case: the money lasts until the next income | base (with `person`) |
| `until_period_end` | the normal case without an income before the period ends | base |

The base params are `per_day` (today's budget), `days` (days the money has to
last, today included), `date` (the next income, or the period's last day) and,
with an income, `person`.

| Attribute | |
| --- | --- |
| `today` | `{date, budget, spent, left}`; `left` is the state |
| `tomorrow` | `{date, budget, note_key, note_params}` |
| `week_from_tomorrow` | `{start, end, total, days: [{date, budget, note_key, note_params}]}`, seven days |
| `this_week` | `{start, end, total, spent, left, days_over, days: [{date, budget, note_key, note_params, spent, budget_source}]}`, Monday to Sunday of this week; `spent` is null for days still ahead |
| `last_week` | `{start, end, spent, budget, avg_per_day, days_over, days: [{date, spent, budget, budget_source}]}`, Monday to Sunday of the week before, against the budget each day had |
| `period` | `{start, end, day_index, days_total}` |
| `next_income` | `{date, person, amount}` or null |
| `explanation_key`, `explanation_params` | how today's budget is worked out |
| `currency` | the accounts' currency |
| `incomes` | `[{person, kind, last_date, last_amount, next_date, amount, late, name}]`; `kind` is `salary` or `allowance`, `name` the detected allowance (`zorgtoeslag`) or null |
| `fixed_costs` | `[{name, owner, day, amount, status}]`; `owner` is null for the joint account |

Each day's budget is kept in the database, so last week compares spending with
the budget that applied then. A day of this week or last week without a kept
budget (before the database existed, or while Home Assistant was down) is
rebuilt: the same sum as on that day, from the transactions up to its end and
the balances rolled back to then, with today's options. `budget_source` says
which: `kept`, `reconstructed`, or `plan` for today and later.

**When the money runs out.** A day the period has no money left for gets a budget
of 0 and has no budget: it isn't "over", and its spending shows apart in
`last_week.spent_without_budget`. `last_week.budget`, `days_over` and the
money-health week signal only look at the days that had a budget.

### Money health

`sensor.household_money_health` is `attention` with any bad signal, `almost` with
any warning, else `good`. `signals` are `{level, key, params}` with level `ok`,
`warn` or `bad`:

| Key | Params | Level |
| --- | --- | --- |
| `last_week_under` / `last_week_over` | `amount` / `amount`, `days` | ok / warn, bad when over by more than a quarter of the budget |
| `today_over` | `amount` | warn |
| `savings_on_track` / `savings_behind` | — / `shortfall` | ok / warn, bad when short by more than a quarter of the goal |
| `fixed_costs_covered` / `fixed_costs_open` | `amount` / `amount`, `count` | ok / bad when the current accounts can't pay the fixed costs still due |
| `income_late` | `person`, `days` | warn, bad after a week |

`advice` is two or three `{key, params}`, the largest amount at stake first:
`cover_fixed_costs` (`amount`), `max_per_day` (`amount`, `date`),
`save_on_payday` (`amount`, `date`) and `stop_savings_withdrawals` (`amount`).
Keys and params only: the cards word them in your language.

### Savings and the goal

`sensor.household_savings` is the balance of the linked savings accounts. Without
one, it's the *Savings on a date* option plus the transfers to and from savings
after that date.

| Attribute | |
| --- | --- |
| `goal`, `goal_date`, `progress_pct` | the goal from the *Household* page |
| `needed_per_payday`, `paydays_left` | what each of the main earner's paydays until the goal date must add |
| `projected_at_goal_date`, `shortfall` | where the average month of the last six ends on the goal date, and how far that is from the goal |
| `avg_per_payday` | what the projection adds per payday (below) |
| `paydays_remaining` | `[{date, person}]`, the paydays `paydays_left` counts |
| `total_in`, `total_out` | everything that went into and out of savings, as far as the history reaches |
| `withdrawn_this_month`, `first_deposit_date` | out of savings this calendar month; the first deposit seen |
| `last_withdrawal` | the last day money left savings |
| `months` | `[{month, in, out, net, balance}]`, twelve, oldest first |

`avg_per_payday` is the net (in − out) of the last six complete calendar months,
divided by six, to the cent. Months before the first deposit count as zero and
the current month doesn't count, so it's a month's average applied per payday:

```text
avg_per_payday         = (net of the last six complete months) / 6
projected_at_goal_date = state + paydays_left × avg_per_payday
shortfall              = max(0, goal − projected_at_goal_date)
needed_per_payday      = max(0, goal − state) / paydays_left
```

### Savings accounts that aren't linked

The *Savings account* option can name an own savings account that isn't linked
(ING's *Oranje Spaarrekening A1234567* in a description). The *Savings account
pattern* finds those: a regular expression, matched in any case against the
counterparty and the description, whose capture groups are the account number.
The default (0.13) is `(?:oranje\s+)?(?:spaarrekening|savings account)\s+([a-z])?\s?(\d{5,10})\b`:
any savings account written as *Spaarrekening*, *Oranje Spaarrekening* or
*Savings account* with a number of 5 to 10 digits (an optional letter in front).
A stored copy of the old ING-only default is replaced by it.
`fibbers_bridge/savings_accounts` lists them all, and `bank_rename_savings_account`
gives one a name. Transfers to it
are kind `savings`; transfers to other own accounts are kind `own`.

## Queries

Breakdowns and history are websocket commands and services that cards call with
the parameters they need. All are admin only and read the stored transactions,
never the bank. Full reference: [API.md](API.md#bank-enable-banking).

`bank_query` sums transactions over a range, filtered and grouped by up to two
dimensions. Spending counts positive and refunds negative; income keeps its sign.

```yaml
# Groceries per supermarket this pay period
action: fibbers_bridge.bank_query
data:
  categories: [boodschappen]
  group_by: [store]
```

```json
{
  "range": {"start": "2026-12-18", "end": "2026-12-20"},
  "total": 180.0,
  "count": 3,
  "rows": [
    {"key": {"store": "Jumbo"}, "total": 100.0, "count": 1},
    {"key": {"store": "Albert Heijn"}, "total": 50.0, "count": 1},
    {"key": {"store": "Lidl"}, "total": 30.0, "count": 1}
  ]
}
```

More examples:

| Question | Data |
| --- | --- |
| Spending per day this period | `group_by: [day]`, `order: key` |
| Top 10 shops last period | `range: {period: -1}`, `group_by: [shop]`, `limit: 10` |
| Per category per month, last 13 months | `range: {months: 13}`, `group_by: [month, category]`, `order: key` |
| Not yet categorised, last 7 days | `range: {days: 7}`, `categories: [overig]`, `group_by: [shop]` |
| Income per period | `range: {months: 6}`, `kinds: [salary, extra_income]`, `group_by: [period]` |

`bank_day_budget` returns the day budget's attributes as another date sees it:
earlier days with the budget they had, later ones as forecast.

```yaml
action: fibbers_bridge.bank_day_budget
data:
  date: "2026-12-24"
```

`bank_savings` returns the savings per month and every withdrawal with what it was
probably for: the largest spending in the three days after it. That guess stays
out of entity state.

```yaml
action: fibbers_bridge.bank_savings
data:
  months: 6
```

`bank_budget` returns the household's period and the goal, optionally for another
goal amount or date, with what-ifs: where the savings end on the goal date when the
household spends that much a day from today.

```yaml
action: fibbers_bridge.bank_budget
data:
  per_day: [30, 45, 60]
```

`bank_periods` returns income, fixed costs, variable spending, savings and
categories per household period (default the last 6, up to 13).

Store brands for `group_by: store` are the *Store brands* option, one
`needle: Brand` per line. A needle matches whole words of the counterparty name;
the first matching line wins. Names without a brand fall back to the cleaned
shop name (`BCK*Bakkerij Jansen fil 3615` becomes `Bakkerij Jansen`).

## How it behaves

- **Syncing.** The first read asks for up to 400 days of history (most banks give
  90 days to 2 years). Later reads re-check the last 7 days, which also catches
  late bookings. Only *booked* transactions are used; pending ones would be
  counted twice once they book. A booking the bank later cancels is dropped.
- **No double counting.** Transactions are matched on the bank's
  `entry_reference`, which stays the same across reads and re-authorisations
  (`transaction_id` doesn't), or on their content when the bank gives none.
- **Balances** are the booked balance, not the "available" one that includes an
  overdraft limit.
- **Restarts don't cost bank reads.** Transactions are kept in
  [the database](#the-database), the read stamps and balances in a private
  `.storage/fibbers_bridge.bank.<entry>` file. After a restart the sensors come
  back from them, and the next read is due an interval after the *last* one, not
  after the restart.
- **When the bank is down** the sensors keep their last values, and *Last sync*
  shows the error in its `last_error` attribute. Your finance page doesn't go
  blank. A failed read counts as a read: the next try waits for the interval too.
- **New day, new pay period.** At midnight and whenever the payday helper
  changes, the sensors are recalculated from the stored data. No bank read is
  needed.

### The database

Every bank entry shares one SQLite file, `fibbers_bridge.db` in your Home
Assistant configuration directory (next to `configuration.yaml`). It holds:

- the booked transactions of every linked account, as the bank gave them
  (date, amount, counterparty name and IBAN, description, card category, time),
  keyed by account and transaction so re-reads add nothing twice;
- the day budget of every day, for last week's comparison.

It exists so history grows without rewriting a file on every read, and so the
history, week and month views are quick queries on your own machine instead of bank
reads. Nothing is pruned. Home Assistant backups include it. Removing a bank
deletes the transactions of its accounts (those another bank entry also links
stay). Updating from 0.10 moves the transactions out of the old `.storage` file
once, on the first start, without reading the bank.

### Renewing access

Banks allow access for 90–180 days at a time (PSD2); the setup asks for the
bank's maximum. *Bank access ends* shows the date.

- **A week before**, **Settings → Repairs** shows *Bank access for … ends on …* and
  the bank's entry asks to re-authenticate. Click **Reconfigure**, approve at the
  bank, done. History, settings and entity ids stay; the old session is closed.
- **If the bank stops accepting it early** (you revoked it in the bank's app, or
  the bank reset it) the same re-authentication starts. The sensors keep their
  last values until you've done it.
- **If Enable Banking refuses the key itself** (the application was deleted or
  its key replaced), a new consent can't help. Repairs shows *Enable Banking
  refuses the key*: fix the application, then remove the bank and add it again.

### Rate limits

PSD2 lets banks refuse more than **4 automatic reads a day** per account. The
default 8-hour interval uses 3, which leaves one for
`fibbers_bridge.bank_refresh`. That service is admin only and refuses a read
within an hour of the last one. When a bank does say "limit reached", the bridge
stops reading for that round, keeps the last values and tries again at the next
interval.

## Security & privacy

- **The private key** is read once from the upload, which Home Assistant then
  deletes. It has to be an unencrypted RSA key of 2048–4096 bits; only the key
  itself is stored (re-encoded as PKCS8, without whatever else the file held), in
  the config entry like every integration's credentials. It's never shown in the
  UI, logged or included in diagnostics, and only signs one-hour tokens for
  `api.enablebanking.com`. Your Home Assistant backups contain it, so keep them as
  safe as the `.pem` file.
- **The redirect** has to be HTTPS. It carries Home Assistant's own signed `state`
  plus a random value tied to the setup dialog, so a callback only completes the
  flow that started it. Error text from the bank is never shown as-is.
- **Who can see what.** Every bank service and websocket command is admin only. The
  category sensors' `transactions` attribute (date, amount, shop) is in Home
  Assistant's state like any attribute, so every user of your Home Assistant can
  read it. It's kept out of the recorder, so the history database holds no copy of
  your statements; balances do get long-term statistics.
- **Stored data** stays in Home Assistant. Account holder names and addresses that
  banks return aren't kept; the stored transactions do hold counterparty names and
  IBANs, because categorising needs them. Entity ids use a hash, never an IBAN.
  The household sensors' attributes hold names you chose (persons), fixed-cost
  names and amounts; like the category sensors, every user of your Home Assistant
  can read them, and they're kept out of the recorder.
- **Diagnostics** contain counts, dates, flags (how the pay period and the
  household were worked out) and the last error message only: no key, session,
  application id, IBANs, names, amounts, goal, fixed costs or shop names, and
  nothing from the database. The error message is the bank's or Enable Banking's
  own text; glance at it before attaching to an issue.
- **Logs** never contain IBANs, balances or descriptions.
- **Removing the bank** deletes the stored transactions and closes the Enable
  Banking session, which revokes the consent at your bank where the bank allows it.
  You can also revoke access at any time in your bank's app.

## Troubleshooting

| Message | Fix |
| --- | --- |
| *That isn't a usable private key* | Upload the original unencrypted `.pem` from the Control Panel. A certificate (`.crt`) or a password-protected key won't work. |
| *Didn't accept this application ID with this key* | The ID and key belong to different applications, or the app was deleted. |
| *This redirect URL isn't in the application's allowed redirect URLs* | Edit the application in the Control Panel and add the URL shown, exactly. |
| *Use the My Home Assistant redirect (the default), or …* | The redirect must be My Home Assistant or your own `https://…/auth/external/callback`. |
| `bank_refresh`: *read less than an hour ago* | Wait the minutes it names; see [rate limits](#rate-limits). |
| *Last sync* `last_error`: *Stopped after 50 pages* | The bank returned more history than one read takes. Recent transactions are complete; the oldest history of that first read stays missing. |
| *The bank returned none of this entry's accounts* (re-authorising) | You approved with a different login. Re-authorise with the original one, or add the other login as a new bank. |
| *The application isn't active yet* | Use **Activate by linking accounts** in the Control Panel. |
| *The bank returned no accounts* | Restricted mode only returns accounts you linked in the Control Panel. Link them there, then add the bank again. |
| Browser lands on a My Home Assistant page | Set your instance address at my.home-assistant.io (step 2). |
| Two banks | Each bank is its own entry with its own balance sensors, and together they're one household with one day budget, money health and savings. The category sensors use fixed names, so the second bank's get a `_2` suffix. |
| *Fibbers Bridge sensors were replaced* (Repairs) | The wallet and savings sensors of 0.10 are gone. Change what uses them (see [MIGRATION.md](MIGRATION.md)), then remove them under *Entities*. |
| The day budget is very high before the next income | It spreads what's on the current accounts until the next income. Move money you don't mean to spend to savings, or set the account to *Savings account*. |
| An existing `sensor.bank_*_periode` | If you had your own import under these names, remove it first. Otherwise the bridge's sensors get a `_2` suffix. |
