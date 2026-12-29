# Bank and household (Enable Banking)

Fibbers Bridge reads your bank's balances and transactions and turns them into
the sensors the [Fibbers finance cards](https://github.com/Elian0213/fibbers-home-assistant/blob/main/docs/finance.md)
read. It goes through [Enable Banking](https://enablebanking.com), a PSD2
aggregator whose restricted mode reads accounts you link yourself, free. The
consent covers balances and transactions only; nothing here can move money.
Transactions are stored and categorised in your Home Assistant.

Every sensor attribute, service and websocket command, with fields and results,
is in [API.md](API.md). This page is how to set it up and how it works.

## Two kinds of entry

- **Bank**: one Enable Banking login, so one person. Its sensors are the
  balance of each account, extra income, this person's next payday, and the
  diagnostics *Last sync*, *Bank access ends* and *reads today* per account.
- **Household**: exactly one. The first bank adds it by itself (it's also in the
  *Add integration* menu if you removed it). It holds what the banks share: the
  goal and the money settings (its options), the lists of categories, amount
  rules, store brands, own accounts elsewhere, savings account names and
  fixed-cost corrections (its subentries), and the household sensors:

| Entity | |
| --- | --- |
| `sensor.household_day_budget` | What's left to spend today. See [the day budget](#the-day-budget). |
| `sensor.household_money_health` | `good`, `almost` or `attention`. See [money health](#money-health). |
| `sensor.household_savings` | The savings and the pace to the goal. See [savings](#savings-and-the-goal). |
| `sensor.bank_<category>_periode` | Spent in that category this pay period, over every bank, refunds subtracted. One per category. |

Two partners at two banks are two bank entries and one household: transfers
between all their accounts are internal, and there's one day budget for both.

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
   added. The first bank also adds the *Household* entry, with the default
   categories (named in Home Assistant's language) and store brands.
5. A partner at another bank, or a second login at the same bank: add another
   **Bank**. It joins the same household.

## Bank options

**Settings → Devices & services → Fibbers Bridge → the bank → Configure** has two
pages. Saving reloads that bank entry; it doesn't read the bank.

*Bank and sync*

| Option | Default | |
| --- | --- | --- |
| Payday helper | `input_datetime.salarisdag` | A date here that is at least 12 days after the last salary and not in the past overrides this bank's predicted next payday. Before a salary is seen, its day of the month starts the period. An `input_number` (1–31) or a date sensor works too. |
| Read the bank every | 8 h | 6–24 h. See [rate limits](#rate-limits). |

*Person, accounts and income*

| Option | Default | |
| --- | --- | --- |
| Name | the bank's name | Who this login belongs to, as cards show it. |
| A role per account | savings for SVGS accounts, else personal | *Personal current account*, *Joint account* or *Savings account*. |
| Salary keywords | `salaris, loon, salary, wage, payroll` | Incoming payments with these words are this person's salary. Use the employer's name when the salary lands in the joint account. |
| Payday | 25 | Day of the month the salary is due. |
| Payday on a weekend or holiday | what the last salaries did | The day itself once one of the employer's last six salaries came on a weekend day or holiday, else the working day before. Choose the working day before, the one after or the day itself to decide that yourself. |
| Payday in December | 0 (the same day) | For example 19. |
| December weekday | any day | *Friday*: the Friday on or before the December day. |
| Days between two salaries | 12 | A payment this soon after the salary (holiday pay, a correction) belongs to it. |
| Expected amount | the last one | Or the median of the last six. For the salary and this person's allowances. |
| Allowance keywords / day / for | — / 20 / this person | A regular allowance (a benefit, a pension): its own day, never moved off a weekend. |

An employer that pays on the 25th, the working day before a weekend or holiday,
and in December on the Friday on or before the 19th: *Payday* 25, *Payday on a
weekend or holiday* the working day before, *Payday in December* 19, *December
weekday* Friday.

## Household options

**Settings → Devices & services → Fibbers Bridge → Household → Configure**, one
page. Saving applies right away: every bank sorts its transactions again and the
household recomputes, without a reload and without a bank read.

| Option | Default | |
| --- | --- | --- |
| Savings goal / Goal date | — | The savings you want on that date. 0 turns the goal off. |
| Savings account of the goal | the first savings (SVGS) account | Transfers to and from it are saving (kind `savings`), never spending or income. A linked account, or one that only shows up in transfers. |
| Main earner | the largest salary | Whose salary starts the household's pay period. |
| Public holidays of | Home Assistant's country, else NL | Which holidays move a payday and show in the day budget. Holiday names follow Home Assistant's language where the [holidays](https://pypi.org/project/holidays/) package has it. |
| Savings on a date / That date | — | Only without a linked savings account: its balance on a date. |
| Tight below | 10 | A day budget under this is marked *tight*. |
| Joint account name | Joint | What transactions and incomes call the joint account. |
| Savings account name | Savings | Put before a savings account's letter: `Savings X`. |
| Savings account pattern | see [savings accounts](#savings-accounts-that-arent-linked) | Finds own savings accounts in transfers. |
| Spending table: flag a category from / and at least | 25 % / 10 | A cell of the spending table further than both from the average of its row's other months is flagged. |
| Spending table: flag the total from | 15 % | The same for a month's total, which varies less than one category. |

## Household lists

The lists are subentries of the Household entry: **Settings → Devices &
services → Fibbers Bridge → Household** shows each list, with **Add** and, per
item, **Reconfigure** and **Delete**. A change applies right away, like the
options. Adding or deleting a category also adds or drops its
`sensor.bank_<category>_periode`, which reloads the Household entry once.

### Category

| Field | |
| --- | --- |
| Name | The label cards show; also gives the key (`Hobby` → `hobby`), which stays when you rename it. |
| Icon | An `mdi:` icon. |
| Keywords | Words in the counterparty or the description. See [how matching works](#how-matching-works). |
| Order | Display order, and the tie-break between keywords of the same length. |

Example: *Hobby*, `mdi:palette`, keywords `example shop`, `craft*`, order 25.

A new household gets these categories, with keywords for national chains and
generic words (no local shops): `betaalverzoek` (payment requests: Tikkie,
bunq.me), `wonen`, `vaste_lasten`, `boodschappen`, `bezorgd` (ordering in),
`eten_buiten`, `drogist_apotheek`, `kleding`, `winkelen`, `uitjes`, `vervoer`,
`bankkosten`, `eenmalig` and `overig`. Edit or delete any of them. `overig` is
always there: it's where everything nothing else matched goes.

### Amount rule

| Field | |
| --- | --- |
| Category | Where matching payments go. |
| Keywords | As for a category. |
| Exact amounts | Payments of exactly these amounts (without sign). |
| From / To | Or a range, both ends included. |

Example: *Hobby*, keyword `example shop`, exact amount `12.50`: the monthly
12.50 at Example Shop goes to Hobby, while its other payments follow the
keywords.

### Store brand

| Field | |
| --- | --- |
| Brand | The name queries group by. |
| Words in the shop name | Whole words of the counterparty name. |

Example: *Example Market*, words `example market`, `exmkt`. Used by queries and
the cards grouped by store; the first matching brand wins. A name without a
brand falls back to the cleaned shop name (`BCK*Example Bakery fil 3615` →
`Example Bakery`). A new household gets the Dutch supermarket brands.

### Own account elsewhere

| Field | |
| --- | --- |
| Name | How you call it. |
| Names or IBANs | Counterparty names or IBANs that are this account. |

Example: *Wallet*, `example wallet`, `NL00TEST0000000009`. Money to and from it
is an own transfer (`kind: own`), not spending or income. **Spending made from
that account is invisible**: the bridge only sees the top-up leave. Link that
bank if you want its spending counted.

The bridge asks about accounts it isn't sure of:

- ones that got money in at least three different months under a name with a word like
  *savings*, *spaar* or *pot*, without a category of their own;
- money from someone with a household member's full name, at an account that isn't linked.
  The bridge reads those names from the transfers between your linked accounts each time,
  and stores them nowhere apart from the payments;
- a wallet (Revolut, Wise, …) that got money more than five times without a category.

Yes adds the account here, by IBAN or else by name, and makes everything to and from it a
transfer, also in the past. No is remembered. It's one of the [questions](#questions).

### Savings account

| Field | |
| --- | --- |
| Savings account | One of the household's savings accounts, linked or found in transfers. |
| Name | What transactions call it (`transfer_account`, `counterparty`, `account`). |
| Set aside for | Nothing, the rent, or all fixed costs. See [set aside for fixed costs](#set-aside-for-fixed-costs). |
| Balance on a date / That date | Only when it's set aside and not linked: what was in it at the end of that day. |

Example: the account shown as *Savings X* becomes *Holiday*. Delete the item to
go back to the default name. Cards do the same through
`bank_rename_savings_account` and `bank_set_aside`.

### Fixed cost correction

| Field | |
| --- | --- |
| Name | The name to show. |
| Found as | The name it was found under, or for one you add the counterparty it is paid to; empty: the same as *Name*. |
| Leave out | Drop it from the fixed costs. |
| Day of the month / Amount | Both: a fixed cost of its own. |
| Whose | Optional, for one you add. |

Examples:

- *Example Streaming*, *Leave out* on: no longer a fixed cost.
- *Phone*, found as *Example Telecom*: shown as Phone.
- *Gym*, found as *Example Sports*, day 5, amount 30.00, whose Person A: added.
  Debits whose counterparty contains `example sports` pay it, or `gym` when there
  are none.
- *Landlord*, day 2, amount 600.00, twice: rent paid in two halves.

## How matching works

Each transaction of a current account is, in this order:

1. **savings**: to or from the savings account of the goal;
2. **own**: to or from another own account: any account a bank entry links, any
   savings account a transfer names, or an *own account elsewhere*;
3. **spend**: any other money out, with a category;
4. **salary**: money in that matches anyone's salary or allowance keywords;
5. **refund** or **reimbursement**: other money in that matches a category;
6. **extra_income**: the rest.

The category of a payment:

1. **Amount rules** first: the first whose keyword and amount match.
2. Then the **longest matching keyword** of any category, whatever the order:
   `uber eats` (ordering in) beats `uber` (transport). Between keywords of the
   same length, the category with the lower *Order* wins.
3. No keyword? The card's merchant category code (MCC), when the bank gives one
   and that category exists (groceries, restaurants, fuel…).
4. Otherwise `overig`.

A keyword matches the counterparty name or the description, in any case, as a
whole word: `ns` matches "NS Groep" but not "Hornbach". A trailing `*` matches
the start of a word: `jumbo*` matches `JUMBO1234` and `restaurant*` matches
`restaurants`. `&` matches with or without spaces, and `BCK*SHOP` reads as
`BCK SHOP`.

Money back that matches a category is a **refund**, subtracted from that
category, only when it comes from a counterparty paid in the last 120 days or is
the same amount as a payment in the last 7 days. Otherwise it's a
**reimbursement** (a friend paying their share): it keeps the category for
reporting but isn't taken off the spending.

A one-off a rule can't fix: set that transaction's category by hand with
`bank_set_category` (or a card that calls it). It's kept in the database, wins
over the rules and survives a re-sync.

A shop the bank only gives as its payment provider (`C&M`, `CCV`) is shown with the name in
the description, or else with the first part of it. With a name after the prefix nothing
changes, and keywords always see what the bank wrote.

To see how transactions were sorted, call `fibbers_bridge.bank_transactions` in
**Developer tools → Actions**: each row has `kind`, `category` and
`category_source`.

## Questions

Some things only the household knows. The bridge asks them, at most ten at a time, and
remembers a no:

- **Is this someone's salary?** An income of about the salary's size, within a week of the
  expected payday, that no keyword finds: another employer, or another name. Yes adds
  the payer to that person's salary keywords. Until it's answered the pay period and the
  day budget aren't certain.
- **Is this account yours?** See [own account elsewhere](#own-account-elsewhere).
- **Is this a one-off?** A payment of at least 200 that is five times what the shop
  normally gets. Yes puts it in *Eenmalig*, so it leaves the usual day and the averages.
- **Which category is this shop?** Only shops that got 25 or more in the last three
  months; the rest stays in `overig`.

Cards ask them through `fibbers_bridge/questions`; `bank_questions` and
`bank_answer_question` do the same from an action.

## The pay period

The household has one pay period: from the main earner's salary to the day
before their next one. Everything that works per period uses it: the day budget,
the category sensors, `bank_periods`, `bank_query {period: n}`, the default range
of `bank_transactions`, and savings per period. A second earner's salary is
income inside the period, not a boundary.

Only the regular salary opens a period: a payment of at least 60% of the typical
salary, at least 20 days (or the *days between two salaries*, when larger) after the
last one. The typical salary is the median of the largest payment of each of twelve
months, so what else an employer pays in a month never changes it. A bonus, holiday
pay, an advance or an expense claim stays income inside the period; of two salary-like
payments within those days, the one nearer the typical amount counts.

Each employer has a typical salary of its own: a new one that pays less counts from the
first month, once that is at least a third of the salary before it. An employer that pays
less than another one in most of the same months is a side job, and opens no period.

A payment that a salary keyword finds and whose text says it's a claim (*declaratie*,
*onkosten*, *expense claim*) is extra income, unless the text also has a word for salary:
"Salaris maart incl. onkostenvergoeding" is the salary.

Before any salary is seen, the period
runs from the main earner's payday number to the day before the next one.

The next payday is predicted from the person's payday options:

1. Day *Payday* of the month (the last day in a shorter month); in December
   *Payday in December*, when set.
2. With *December weekday* Friday, December moves back to the Friday on or before
   that day.
3. A weekend day or a public holiday moves it to the working day before, the one
   after, or not at all. Unless you chose, the last six salaries of the same employer
   decide: once one arrived on such a day, payday stays where it is. What is saved on
   payday moves with it.

`sensor.bank_next_payday` is per bank, from that person's own salary. The payday
helper overrides it. A salary that's later than predicted keeps the period open,
with `late: true`.

### Income per person

Every bank has a salary rule (its keywords and payday options) and, optionally,
an allowance. For each, the bridge finds the payments, the last date and amount,
and the next expected date and amount (the last one or the median of the last
six). An income whose expected day passed without it is *late*.

A payment counts for one person. On a joint account that two banks link, one that
both persons' keywords match goes to the longest keyword, then to the person who
has no salary on an account of their own, then to the first bank. When both
salaries come in there, use the employers' names. Extra income on such an account
counts at the bank that was added first.

Allowances nobody configured are found by themselves: monthly payments from the
Belastingdienst into a personal or the joint current account (zorgtoeslag,
huurtoeslag, kinderopvangtoeslag, kindgebonden budget, voorlopige teruggaaf; any
other is `toeslag`). One per account owner and kind, with `person` the partner
or the *Joint account name*. It needs at least two payments 20 to 45 days apart,
the last within two months, so a yearly tax refund or a stopped allowance doesn't
count. It's expected on the median day it came on (a weekend or holiday moves it
to the working day before), for the *Expected amount* of the bank the account came
with: the last one or the median of the last six. Payments an *Allowance keywords*
rule already matches aren't found twice.

A back payment never becomes the expected amount of an allowance: one with
*nabetaling*, *definitieve*, *herberekening* or *correctie* in its description.
Next to a regular payment it's left out; instead of one it counts as that month's
payment, and the amount before it stays the expected one.

### The day a payment counts on

Banks book a card payment a day or more after it was made. The bridge keeps both dates.
Spending, months, categories, lists and questions go by the day it was made; the pay
period, incomes, fixed costs and balances by the booking. The day comes from the bank's
own field, or from a date with a time in the description (`21-12-2030 14:32`,
`Datum: 21-12-2030 Tijd: 14:32`) at most seven days before the booking. A direct debit is
on the day it's booked. The full list: [API.md](API.md#which-date).

So today is never complete: what you pay by card shows up the day after, on the day you
paid it. The budgets, the plan and the days since payday follow by themselves.

## Fixed costs

A counterparty (its IBAN, else its cleaned name) is a fixed cost when its last
three debits are 26–35 days apart, within 10 % (at least 2) of each other, and the
last is at most 45 days old. It falls due on the day of the month it was last
paid, for the median amount. The weekly supermarket isn't one; rent, insurance
and subscriptions are.

A company that takes money from several accounts has a fixed cost per account, each
with its own day and owner. When a bill moves to another account it stays the same
fixed cost: a first payment from an account, a month after another account's last
one and for about the same amount, continues that one. A cost you add yourself is
paid from any account, and replaces the ones found in its payments.

For the pay period the household makes one list of every expected payment:

- `paid` when a debit came within 10 days of the expected day. Failing that, a
  debit of the same counterparty up to 20 days off, for an amount up to 30%
  different (a price change), pays it too, with `amount_changed`.
- `late` once the expected day is more than 3 days past without a payment.
- `open` otherwise.

When two people have a cost at the same company, a payment pays its own person's cost first. What
is left over can pay one that is still open, from any account, but from somebody with a cost of
their own there only for an amount up to 30% different. When several fit, the one for the same month
goes first, then the closest amount, then the closest day; what a cost is called never matters. An
open cost stays on its owner's account, however late it is, until another account really paid it.

A payment expected just before the period belongs to it while unpaid. A cost that
wasn't paid for months is overdue once, for its newest payment. The day
budget, money health and the `fixed_costs_due` / `fixed_costs_summary`
attributes all read that list. Spending on a fixed cost is `fixed` in
`bank_periods`; the rest is variable. Correct what's found with
[fixed cost corrections](#fixed-cost-correction).

## The day budget

`sensor.household_day_budget` is what's left to spend today. It's worked out from
the balances of the personal and joint current accounts, never the savings:

```text
money now    = current accounts + variable spending today
this period  = (money now + income still to come − fixed costs still due
                − savings still needed) / days left
next period  = (expected income − a month of fixed costs − savings per payday) / its days
```

Income still to come is either partner's salary or an allowance. It isn't spent
before it's in: when the money now, less the fixed costs due before an income,
is too little for the even amount, the days until that income share what there
is and the days after it get more. So an income never lowers the budget, and
money a later bill needs stays aside. Savings still needed this period come off
the first income in the period, or the money now when none is coming.
From tomorrow on, today's leftover is spread over the days left, so money not
spent today moves forward and an overspend comes off the following days.

The sensor's `calculation` shows the same as one sum: what comes in this period
(salaries, allowances, other income and what was already on the accounts), what goes
out (rent, fixed costs, savings, spending until yesterday), what remains, and the
days it has to last. Each line says what is done and what is still expected, and
every payment is in one line: a paid bill under the bills, never under the spending.

What was *already on the accounts* isn't stored anywhere. It's today's balance less
every payment since the period started, so a payment the bank already took off the
balance but doesn't list yet is in that line until it shows. A payment made before the
period and booked in it lowers that line: the money was spent when the period started.

Each day gets a note (`income_expected`, `tight`, `holiday` or `normal`) and today
an explanation (`until_income`, `over_budget`, `carried_over`, …), as keys with
params that the cards put into words. The keys: [API.md](API.md#keys-and-params).

The budget each day starts with is kept in the database, so last week compares
spending with the budget that applied then. It's fixed once every bank was read after
12:00, so just after 13:00, whichever bank is read first; choosing another amount to save
later that day doesn't change it. A bank that can't be read isn't waited for: one whose
login has expired, or whose last read of the day failed. A
day of this week or last week without a kept budget (before the database existed, or
while Home Assistant was down) is rebuilt: the same sum, from the transactions up to
its end and the balances without the payments made after it, with today's settings.

When the pay period, an income rule, an account's role, the account set aside or a fixed cost correction
changes, the budgets kept since the period started came from something that is no
longer true. They are thrown away and rebuilt, also when it changed while Home
Assistant was off.

**The plan.** `insights.plan` holds the days since payday against what a day could cost
when the period started: what is left at the start of today plus what was spent before
it, over all days of the period. Spending doesn't move it; a bill or income that turns
out different does.

**Usual spending.** `usual_per_day` is what a day cost over the last four full pay
periods, without fixed costs and without one-offs, so a sofa doesn't make every day
look expensive. A one-off is a single payment (or refund) larger than a whole
average week of that spending, or anything in the category *Eenmalig*. With fewer
than two full periods it isn't known. `lasts_until` is the last day the free money
covers at that pace.

**When the money runs out**, a day gets a budget of 0 and has no budget: it isn't
"over", and its spending shows apart. Last week's budget and days over only look at
the days that had a budget, and the money-health week signal only at days whose
budget was kept: nobody could keep to one rebuilt afterwards.

## Set aside for fixed costs

Money for the fixed costs can be kept on a savings account, and moved back just before they are due.
Set that account aside, for the rent or for all fixed costs, and the bridge knows it's meant for them.

- **It covers what isn't paid yet** of those costs in this pay period, the earliest first, up to
  its balance. The day budget takes off those costs less what is covered, each on its own day. With 845
  of rent due and 845 in it, moving that money there doesn't change what is left to spend.
- **Until its day the money isn't on the current accounts**, so it can't be spent on the days before an
  income either.
- **More in it than those costs isn't free to spend**, also when it's meant for the next pay period.
- **It's no part of the savings goal.** A linked account leaves the savings balance, its months and
  its plan. Transfers to and from it are own transfers, never saving or spending.
- **One account**, and not the goal's.
- Its balance is the bank's when it's linked. Else it's *Balance on a date* with the transfers since.
- Setting it works out the day budgets of this pay period again.

A transfer shows on one side first. Listed on one side, it's counted once and at the right place. Not
listed yet, it's only known from the balances (see [paid, not booked yet](#paid-not-booked-yet)), and
recognised by its amount: exactly those costs together, one of them, or all that was in it. Another
amount is in doubt, and the budget is the lower one until it's booked. An amount that can also be the
cost itself being paid gives no move back until then. When a linked account is empty its first
balance of 0 is believed for this.

## Money health

`sensor.household_money_health` is `attention` with any bad signal, `almost` with
any warning, else `good`.

| Signal | Level |
| --- | --- |
| Last week under / over its budget | ok / warn, bad when over by more than a quarter |
| Today over | warn |
| Savings on track / behind the goal | ok / warn, bad when short by more than a quarter of the goal |
| Fixed costs covered / open | ok / bad when a fixed cost comes before the money for it |
| Today's budget under 60% of usual spending | warn |
| An income late | warn, bad after a week |

Whether the fixed costs are covered goes by date: what the current accounts hold,
each income on its day and each fixed cost on its due date (a late one today). Only
when that drops below zero is there a shortfall, and it's the amount to cover.

Advice is two or three items, the largest amount at stake first: cover the fixed
costs, keep to a daily amount until a date, save this period, save on payday, stop
taking money out of savings.

## Savings and the goal

`sensor.household_savings` is the balance of the linked savings accounts. Without
one, it's *Savings on a date* plus the transfers to and from savings after that
date (`balance_source: transfers`). Interest isn't a transfer, so it is missing until you
set the balance again.

With a goal it shows the progress, what each of the main earner's paydays until
the goal date must add, and where the pace of the last six months ends:

```text
avg_per_payday         = (net in − out of the last six complete months) / 6
projected_at_goal_date = savings + paydays_left × avg_per_payday
shortfall              = max(0, goal − projected_at_goal_date)
needed_this_period     = what was missing when the period began / (paydays_left + 1),
                         less what this period saved already (at least 0)
needed_per_payday      = (max(0, goal − savings) − needed_this_period) / paydays_left
```

Months before the first deposit count as zero and the current month doesn't
count. It also keeps twelve months of in, out, net and balance.

`outlook` asks the same of the spending: where the savings end on the goal date when a
day keeps costing what it did since payday, and what a day can cost at most to still
make the goal. The goal is on track when that pace makes it, almost when it's at most
half above that amount, else behind.

Its `habits` ask what was really saved per pay period:

```text
saved       = in − out of one pay period, as in the spending table
per_payday  = the average of the last eight complete pay periods
made        = the periods with saved ≥ needed_per_payday, in whole euros
```

`avg_per_payday` above counts calendar months, `habits` pay periods. With a salary on the 24th
the saving for November can be done in October: in the average of the six months that is
October's, in `habits` it belongs to the period that began on the 24th. The running period isn't
in the average, as it isn't over, and only counts for `made` once it made it. Months before the
first deposit count as zero in `avg_per_payday`; pay periods before it aren't in `habits`.

### Another amount this period

`number.household_save_this_period` is what this period still saves. Set it to save
more or less, or 0 for nothing. The day budget, the plan's later paydays, what-ifs
and advice then use your amount; the plan still ends on the goal, unless you save more than is missing. It's what you
*still want to move*: a transfer to savings comes off it, a withdrawal goes on top.
`button.household_use_the_calculated_amount` goes back, and so does the next pay period, unless
its payday has an amount of its own.

You can choose more than the current accounts can miss. Money health then says so with
a bad signal and the amount that is short. The most you can save is what the accounts
hold after the bills of this period, each income counted from the day it arrives.

### An amount for each payday

`bank_set_payday_amount` sets what goes to savings on one of the paydays to come. The others share
what is left:

```text
share_per_payday = (max(0, goal − savings) − needed_this_period − the amounts chosen)
                   / the paydays without one
```

- All of them chosen and too low: the plan ends below the goal and `plan_short` says how much.
  Too high: the others add 0 and the plan ends above it.
- More than a period can miss: the amount stays, that period's day budget is 0 and `short` says how
  much it is over.
- A payday can move: with a weekend, or a salary that comes early. The amount goes to the nearest
  payday within 14 days, and every payday has one at most. One that finds none, or falls after the
  goal date, is kept and listed in `unplaced`, and counts again once it can.
- On the payday it's the amount of the new pay period, as if you chose it there.

### Savings accounts that aren't linked

An own savings account that only shows up in transfers (*Oranje Spaarrekening
X11112222* in a description) is found by the *Savings account pattern*: a
regular expression, matched in any case against the counterparty and the
description, whose capture groups are the account number. The default,
`(?:oranje\s+)?(?:spaarrekening|savings account)\s+([a-z])?\s?(\d{5,10})\b`,
finds any account written as *Spaarrekening*, *Oranje Spaarrekening* or *Savings
account* with 5 to 10 digits (an optional letter in front). Such an account is
named after its letter (`Savings X`) until you give it a
[name](#savings-account). Transfers to it are kind `savings` when it's the
savings account of the goal, else `own`.

## Queries

Breakdowns and history are services and websocket commands that cards call with
the parameters they need. They read the stored transactions, never the bank.
Fields and results: [API.md](API.md#bank-and-household).

| | |
| --- | --- |
| `bank_query` | Sum transactions over a range, filtered and grouped by up to two of day, week, month, period, category, shop, store, account, kind |
| `fibbers_bridge/spending_table` | Spending per category per month or pay period, with totals, the usual month, flags, and what is left on the current accounts |
| `bank_periods` | Income, fixed costs, variable spending and savings per pay period, and this period against the previous one over as many days |
| `bank_day_budget` | The day budget as another date sees it |
| `bank_savings` | Savings per month, and withdrawals with what they were probably for |
| `bank_budget` | The period and the goal, for another goal too, with what-ifs |
| `bank_transactions`, `fibbers_bridge/transactions` | Stored transactions, a page at a time |
| `bank_accounts`, `fibbers_bridge/savings_accounts` | Accounts with balances and roles; every savings account |

```yaml
# Groceries per store this pay period
action: fibbers_bridge.bank_query
data:
  categories: [boodschappen]
  group_by: [store]
```

| Question | Data |
| --- | --- |
| Spending per day this period | `group_by: [day]`, `order: key` |
| Top 10 shops last period | `range: {period: -1}`, `group_by: [shop]`, `limit: 10` |
| Per category per month, last 13 months | `range: {months: 13}`, `group_by: [month, category]`, `order: key` |
| Not yet categorised, last 7 days | `range: {days: 7}`, `categories: [overig]`, `group_by: [shop]` |
| Income per period | `range: {months: 6}`, `kinds: [salary, extra_income]`, `group_by: [period]` |

## How it behaves

- **Syncing.** The first read asks for up to 400 days of history (most banks give
  90 days to 2 years). Later reads re-check the last 7 days, which also catches
  late bookings. Only *booked* transactions are used; pending ones would be
  counted twice once they book. Diagnostics say how many pending ones the last read had
  and which fields they have, never what is in them. A booking the bank later cancels is
  dropped.
- **No double counting.** Transactions are matched on the bank's
  `entry_reference`, which stays the same across reads and re-authorisations
  (`transaction_id` doesn't), or on their content when the bank gives none. A
  joint account two banks link is stored once.
- **Balances** are the booked balance, not the "available" one that includes an
  overdraft limit.
- **Restarts don't cost bank reads.** Transactions are kept in
  [the database](#the-database), the read stamps and balances in a private
  `.storage/fibbers_bridge.bank.<entry>` file. After a restart the sensors come
  back from them, and the next read is due an interval after the *last* one.
- **When the bank is down** the sensors keep their last values, and *Last sync*
  shows the error in its `last_error` attribute. A failed read counts as a read:
  the next try waits for the interval too.
- **New day, new pay period.** At midnight and whenever the payday helper
  changes, everything is recalculated from the stored data, without a bank read.

### The database

Every bank shares one SQLite file, `fibbers_bridge.db` in your Home Assistant
configuration directory. It holds:

- the booked transactions of every linked account (booking date, the day and time it was
  made, amount, counterparty name and IBAN, description, card category), keyed by account
  and transaction;
- the categories you set by hand;
- the day budget of every day, for last week's comparison;
- the amount you chose to save this period, and the questions you answered with no.

Nothing is pruned. Home Assistant backups include it. Removing a bank deletes
the transactions of its accounts (those another bank also links stay).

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

PSD2 lets banks refuse more than **4 automatic reads a day** per account, so the bridge
never does more. By default it reads around **09:00, 13:00 and 20:00** (each bank a few
minutes later, always the same), which leaves one for `fibbers_bridge.bank_refresh`.
That service is admin only and skips a bank read less than an hour ago. It doesn't move
the planned times; a planned read within an hour after it is skipped. After a restart the
bank is only read when a planned read was missed.

With another *Read the bank every* than 8 hours, the next read is that long after the last
one, but never between 00:00 and 08:00.

Each account's *reads today* diagnostic sensor counts the day's reads. When a bank does
say "limit reached", the bridge stops reading for that round, keeps the last
values and tries again at the next interval.

### When a day is complete

Banks book card payments the next morning, some not before noon. Until then yesterday is
unknown: it isn't in the plan, the pace or the streak. A bank has all of yesterday when
all its current accounts were read today, and

- that was at 12:00 or later, or
- a read brought a payment that was booked today and made before today, and nothing of
  yesterday is still [waiting to be booked](#paid-not-booked-yet).

The household follows the bank that is furthest behind. *Last sync* also moves when a read
brought nothing: its `new_payments` says how many came.

### Paid, not booked yet

Some banks take a card payment off the balance at once and list it a day later. For those the
bridge knows what is spent before the payment is there: an account's balance minus all its
listed payments is always the same number, except for what isn't listed yet.

- **It finds that number itself**, from the reads of the last 14 days. Each payment that comes
  in corrects the reads after it was made; when more than half of them agree, on at least
  three days that are over, the number is known. So the first three days there is nothing.
- **Which day it counts on.** What the first read of the day finds gone, when that is before
  12:00, was mostly spent the evening before: it counts as yesterday's. What a later read
  finds is today's. When the first read is at 12:00 or later, or a day was missed, it has no
  day; it only lowers what is left for all days together.
- **Once it's booked** the payment's own date replaces that. The money was off the balance
  already, so what is free to spend stays the same.
- **Not counted as spending:** a transfer to an own account that is in on the other side, and
  a bill or savings expected about now of exactly the same amount.
- **A balance of 0** is only believed when the next read says it too; until then the one
  before it stays.
- **In doubt it says nothing**, and everything works without it: after a balance of 0 or an
  incomplete read, when money came in during that read or is in the balance and not listed
  yet, or when something isn't booked after seven days.

Payments the bank does list as pending only help to recognise a bill; they never add to it.
Diagnostics show the type of each balance and whether this is known, without amounts.

## Security & privacy

- **The private key** is read once from the upload, which Home Assistant then
  deletes. It has to be an unencrypted RSA key of 2048–4096 bits; only the key
  itself is stored (re-encoded as PKCS8), in the config entry like every
  integration's credentials. It's never shown in the UI, logged or included in
  diagnostics, and only signs one-hour tokens for `api.enablebanking.com`. Your
  Home Assistant backups contain it, so keep them as safe as the `.pem` file.
- **The redirect** has to be HTTPS. It carries Home Assistant's own signed `state`
  plus a random value tied to the setup dialog, so a callback only completes the
  flow that started it. Error text from the bank is never shown as-is.
- **Masking.** Everything the frontend reads (transaction items, the category
  sensors' transactions, `bank_transactions`) masks every IBAN to country and
  last 4 (`NL..1234`) and savings numbers to their letter and last 4, and drops
  card numbers, terminal ids and transaction references. The raw text stays in
  the database only.
- **Who can see what.** Writes and most queries are admin only. Any logged-in
  user can call `fibbers_bridge/transactions`, `categories`, `spending_table`,
  `savings_accounts` and `bank_preview`, set the amount to save this period and on each payday, and read every sensor's attributes (recent transactions,
  category transactions, fixed costs, incomes and the names you chose), like any
  entity in Home Assistant. List attributes are kept out of the recorder, so the
  history database holds no copy of your statements; balances do get long-term
  statistics.
- **Stored data** stays in Home Assistant. Account holder names and addresses that
  banks return aren't kept; the stored transactions do hold counterparty names and
  IBANs, because categorising needs them. Entity ids use a hash, never an IBAN.
- **Diagnostics** contain counts, dates, flags (how the pay period and the
  household were worked out), the names of the fields of pending payments and the last error message only: no key, session,
  application id, IBANs, names, amounts, goal or shop names, and nothing from the
  database. The error message is the bank's or Enable Banking's own text; glance
  at it before attaching to an issue.
- **Logs** never contain IBANs, balances or descriptions.
- **Removing the bank** deletes its stored transactions and closes the Enable
  Banking session, which revokes the consent at your bank where the bank allows
  it. You can also revoke access at any time in your bank's app.

## Troubleshooting

| Message | Fix |
| --- | --- |
| *That isn't a usable private key* | Upload the original unencrypted `.pem` from the Control Panel. A certificate (`.crt`) or a password-protected key won't work. |
| *Didn't accept this application ID with this key* | The ID and key belong to different applications, or the app was deleted. |
| *This redirect URL isn't in the application's allowed redirect URLs* | Edit the application in the Control Panel and add the URL shown, exactly. |
| *Use the My Home Assistant redirect (the default), or …* | The redirect must be My Home Assistant or your own `https://…/auth/external/callback`. |
| `bank_refresh` says `skipped_hourly_limit` | Wait `retry_in_min` minutes; see [rate limits](#rate-limits). |
| *Last sync* `last_error`: *Stopped after 50 pages* | The bank returned more history than one read takes. Recent transactions are complete; the oldest history of that first read stays missing. |
| *The bank returned none of this entry's accounts* (re-authorising) | You approved with a different login. Re-authorise with the original one, or add the other login as a new bank. |
| *The application isn't active yet* | Use **Activate by linking accounts** in the Control Panel. |
| *The bank returned no accounts* | Restricted mode only returns accounts you linked in the Control Panel. Link them there, then add the bank again. |
| Browser lands on a My Home Assistant page | Set your instance address at my.home-assistant.io (step 2). |
| *The Fibbers Bridge household isn't set up or has nothing yet* | Add **Household** from the *Add integration* menu, or wait for the first bank read. |
| A payment lands in the wrong category | Add a keyword to the right category (a longer one wins), or an amount rule; for a one-off, `bank_set_category`. |
| A salary counts as extra income | Add the employer's name or a word from the description to *Salary keywords* on the person's page. |
| The day budget is very high before the next income | It spreads what's on the current accounts until the next income. Move money you don't mean to spend to savings, or set the account's role to *Savings account*. |
| An existing `sensor.bank_*_periode` | If you had your own sensors under these names, remove them first. Otherwise the bridge's get a `_2` suffix. |
| `sensor.bank_next_payday_2`, `sensor.bank_extra_inkomen_2` | Expected: the second bank's per-person sensors. |
