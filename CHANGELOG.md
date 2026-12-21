# Changelog

All notable changes to this project are documented here. This project adheres to
[Semantic Versioning](https://semver.org/).

## [0.13.0] — 2026-12-21

Fixes from a day of real use. No entity id, unique id, attribute name, service or
websocket command was renamed or removed; behaviour changes are marked
*Changed*, and options that moved are marked *Migration*.

### A. Privacy

- **Masking everywhere the frontend reads.** Transaction descriptions in
  `recent_transactions`, `fibbers_bridge/transactions`, `bank_transactions` and the
  category sensors mask every IBAN to country and last 4 and drop card numbers,
  terminal ids and transaction references. *Changed:* `bank_transactions` used to
  return the raw `shop` and `description`.
- **Clean names.** Transaction items get `title` (at most 40 characters) and
  `note` (a payment request's text), and `counterparty` is always filled: the
  shop without processor prefix, city, country code or terminal tail, the person
  behind a payment request, or an own account's configured name. *Changed:* a
  transfer's `counterparty` is now the own account's name (`Savings Y`) rather
  than the raw name the bank gave.

### B. The household numbers

- **One pay period.** The household period (the main earner's salary to the day
  before the next) drives the day budget, `bank_periods`, `bank_query {period}`,
  savings per period, and now also every entry's category sensors and the
  default range of `bank_transactions`. Only a payment of at least 60% of the
  typical salary, 20 days or more after the last, opens a period. *Changed:* a
  bonus, advance or holiday pay no longer starts a short period, and a second
  earner's category sensors no longer run on their own salary.
- **One fixed-cost list.** The day budget, money health and the new
  `fixed_costs_due` / `fixed_costs_summary` attributes read one schedule of the
  period's expected payments. *Changed:* "N fixed costs still to pay" no longer
  counts bills already paid, and `fixed_costs[].status` follows the same list
  (a cost due twice in a long period stays `open` until the second payment).
  `cover_fixed_costs` advice adds `to_keep`.
- **Overdue bills.** A fixed cost more than 3 days past its day without a
  payment is `late`, with `days_late`. Before that, a debit of the same
  counterparty up to 20 days off with an amount up to 30% different counts as
  paid (`amount_changed: true`).
- **Last week's budget.** A day with no money left (budget 0) has no budget:
  it's never "over". `last_week` adds `spent_budgeted`, `days_without_budget`,
  `spent_without_budget` and `days[].no_money`; `budget`, `days_over` and the
  `last_week_over` / `last_week_under` signal all count only the days that had a
  budget. *Changed:* "over on 7 days" before payday no longer happens.
- **Fair comparisons.** `bank_periods` adds `to_date` to every finished period
  (its first N days, as many as the running period has had) and `comparison`
  (current, `previous_to_date`, `previous_full`, `difference`), so "less than the
  previous period" compares the same number of days.
- **Month of a recurring bill.** Fixed-cost payments get `due_month`, the month
  they were for, and `bank_query` takes `month_basis: paid|due` (default `paid`)
  to group by it.

### C. Categories

- **Rules belong to the household.** Category rules, store brands, other own
  IBANs and the savings-account pattern are kept once
  (`.storage/fibbers_bridge.household`) and edited on the new *Categories &
  rules* page of the bank you added first. Saving them re-sorts every bank
  without a reload. *Migration:* on first start the bank entries' values are
  taken over: rules merged, the first bank's brands and pattern, every bank's
  own IBANs. The old per-bank options stay but are no longer read, and the
  *Bank* page no longer shows them. `bank_add_rule` now edits the household's
  rules instead of every entry's options, so it no longer reloads.
- **Categories as data.** New websocket command `fibbers_bridge/categories`:
  every category's `key`, `label`, `icon`, `order` and `builtin`. Built-in
  keys have English and Dutch labels and icons; the new *Category labels and
  icons* option (`key = Label, mdi:icon`) overrides them. *Changed:*
  `category_label` on transactions follows that label and Home Assistant's
  language.
- **Amount-aware rules and groups.** `keyword @12.50|13.00` (exact amounts) and
  `keyword @10-15` (a range) match on the absolute amount and are tried before
  keyword-only rules; `[fuel]`, `[public_transport]`, `[pharmacy]` and
  `[supermarket]` stand for a class of shops, and `[name]: kw, kw` lines add or
  define groups. Keyword-only rules behave as before. `bank_add_rule` and the
  options check accept the new syntax.
- **Better defaults.** Prefix keywords catch glued store numbers and plurals;
  new default categories `betaalverzoek` (payment requests, first), `bezorgd`
  (ordering in, apart from `eten_buiten`), `drogist_apotheek` and `bankkosten`
  (fees and interest); OVpay tap payments under `vervoer`. City and regional
  companies (local water companies, housing corporations, city transit) and an
  ING-only fee line left the defaults. *Migration:* rules equal to the old
  defaults become the new ones; edited rules get the four new categories
  appended once. Each new category adds its `sensor.bank_<category>_periode`.
- **One transaction's category.** New service `bank_set_category` and websocket
  command `fibbers_bridge/set_category` set or clear the category of one
  transaction by its id. Stored by transaction key (survives a re-sync) and wins
  over the rules; items show `category_source: rule|override`.
- **Refunds and reimbursements.** Money in that matches a category is a refund
  only when it comes from a counterparty paid in the last 120 days, or reverses
  a payment of the same amount within 7 days. Otherwise it's the new kind
  `reimbursement`: category kept, but left out of the spending totals by
  default. *Changed:* a friend paying their share no longer makes a category go
  down or negative; transaction items can have `kind: "reimbursement"`.
- **External own accounts.** *Other own accounts by name* on the *Categories &
  rules* page: wallets and other banks, by name or IBAN. Money to and from them
  is an own transfer, not spending, and spending made from them is then
  invisible to the bridge.

### D. Queries for the dashboard

- **`fibbers_bridge/spending_table`.** A new websocket command with `{months |
  periods, month_basis}`. It returns one row per category with a value for every
  month or period (zero-filled), a total and an average over complete columns,
  per-cell `above` / `below` / `normal` flags against the row average, a total
  row and a savings row (`in`, `out`, net). The running month is `partial` and
  never flagged. The thresholds (25% and 10) are options.
- **Savings sign and gaps.** `bank_query` takes `sign: flow|saved` (`saved`:
  deposits into savings positive) and `fill: true` (zero rows for every day,
  week, month or period without transactions). The defaults keep today's
  output.
- **Savings accounts.** The default savings pattern accepts any own savings
  account (`Spaarrekening`, `Oranje Spaarrekening`, `Savings account`, with or
  without a letter). The new `fibbers_bridge/savings_accounts` command lists
  them (name, masked number, linked), and `bank_rename_savings_account` /
  `fibbers_bridge/rename_savings_account` renames one everywhere.
  *Migration:* a stored copy of the old default pattern becomes the new one.
- **`bank_transactions` paging.** The defaults are documented (current period;
  with only `limit`, the newest of all history), `before` (a date or an id)
  pages back, every row has `id`, `counterparty`, `title` and `note`, and the
  result has `has_more`.

### E. Robustness and text

- **Reload race.** A bank service or websocket command that arrives while a
  bank entry reloads (after an options change) waits up to 30 seconds for it
  instead of failing with "No bank is set up".
- **Language.** A *Language* option (auto: Home Assistant's, English or Dutch)
  sets holiday names (from the holidays package, where the country has that
  language), built-in category labels and allowance labels (`incomes[].label`,
  new). The contract lists every explanation, note, signal and advice key with
  its params. *Changed:* in an English Home Assistant, holiday names in
  `note_params` / `explanation_params` are now English.
- **`bank_refresh` says what happened.** Per entry: `read`,
  `skipped_hourly_limit` (with `retry_in_min`), `refused` (rate limit, consent,
  key) or `error`, with each account's reads today. It's also the websocket
  command `fibbers_bridge/bank_refresh`. A new diagnostic sensor per account,
  `…_reads_today`, counts today's reads. *Changed:* an entry read less than an
  hour ago is reported as skipped instead of raising an error.

## [0.12.2] — 2026-12-21

### Added

- *Joint account name* and *Savings account name* on the *Household* options page:
  what transactions, transfers and allowances call the joint account (default
  `Joint`) and a savings account before its letter (default `Savings`).

### Changed

- The code is split into a package per area (`bank/`, `philips/`, `appletv/`,
  `probe/`), with the bank's pure logic in `bank/logic/`. No behaviour changes:
  entity ids, services and websocket commands stay the same.

## [0.12.1] — 2026-12-21

### Added

- **Zorgtoeslag and other allowances, found by themselves.** Monthly payments
  from the Belastingdienst into a personal or the joint account (zorgtoeslag,
  huurtoeslag, kinderopvangtoeslag, kindgebonden budget, voorlopige teruggaaf) are
  in `household_day_budget.incomes` as `kind: "allowance"`, with the same fields as
  a salary plus `name`. The day budget counts on them like a configured
  allowance. One that stopped or a yearly refund isn't picked up, and a payment an
  *Allowance keywords* rule already matches isn't counted twice.

## [0.12.0] — 2026-12-21

The data the new Fibbers cards read: transactions per account, how the savings
projection is worked out, and the week budget. Includes 0.11.0, which wasn't
released on its own. Shapes and examples:
[docs/frontend-contract.md](docs/frontend-contract.md).

### Added

- **Transactions per account**: each balance sensor has `recent_transactions`
  (the newest 25), and `fibbers_bridge/transactions` pages through the rest by
  date or id, for any logged-in user. Each is `expense`, `income` or `transfer`;
  a transfer between own accounts names the other side (`transfer_account`: the
  person, `Joint`, `Savings X`). IBANs and savings numbers are masked.
- **Savings**: `avg_per_payday` (the net of the last six complete months, divided
  by six), `paydays_remaining`, `total_in`, `total_out`, `withdrawn_this_month` and
  `first_deposit_date` on `sensor.household_savings`.
- **Day budget**: `this_week` (Monday to Sunday, with what's spent so far), and
  `budget_source` per day. The explanation adds `over_budget`, `carried_over`,
  `holiday` and `tight`.
- The `bank_*_periode` transactions add `kind` and `account`.
- The Repairs warning for the removed wallet sensors removes them on **Submit**.

### Changed

- `last_week.budget` is filled from the start: days without a kept budget are
  rebuilt from the transactions up to that day. Money health uses it, so
  `last_week_under` / `last_week_over` show up right away.
- `projected_at_goal_date` is worked out from the average rounded to the cent, so
  it can move by a few cents.

## [0.11.0] — 2026-12-20

Two partners' banks as one household: a day budget, money health and savings
history, worked out from a local transaction database. Pairs with Fibbers 2.5.

### Breaking

- **BREAKING:** `sensor.bank_wallet_today` and `sensor.bank_wallet_week` are gone.
  Use `sensor.household_day_budget` (`today`, `tomorrow`, `week_from_tomorrow`).
- **BREAKING:** `sensor.spaarrekening` and `sensor.bank_savings_goal` are gone. Use
  `sensor.household_savings`.
- **BREAKING:** plan mode is gone: the *Budget plan* and *Budget helpers* options
  and `bank_budget`'s `plan` field. The day budget spreads what's on the accounts
  instead.
- **BREAKING:** `bank_budget` no longer returns `mode`, `wallet_today` and
  `wallet_week`; it returns the household's `period`, `goal` and `what_if`. The
  day budget is `bank_day_budget`.
- **BREAKING:** `bank_query` and `bank_periods` use the household's periods (from
  the main earner's salary), and `bank_periods` counts the detected fixed costs as
  `fixed`, not the *Fixed categories*.
- The old sensors stay registered, unavailable, with a Repairs warning naming
  their replacements until you remove them. See [docs/MIGRATION.md](docs/MIGRATION.md).

### Added

- **The household.** Every linked account of every bank entry, plus each entry's
  other own IBANs, is the household's own: transfers between partners, to the
  joint account the other one linked, or to savings are internal on both sides.
  Each account is a personal current account, the joint account or a savings
  account, set on a new *Person, accounts and income* page with the person's
  name. The bank entry added first hosts the household; removing it hands over to
  the next.
- **Income per person**: the salary from keywords and the payday rule, the days
  between two salaries, the last or the median amount, and an optional allowance
  on its own day. The household's pay period starts on the main earner's salary.
- **Fixed costs** found in the transactions (three debits 26–35 days apart for
  about the same amount), with whose account paid them, the day they fall due and
  whether they're paid this period. The *Household* page corrects them.
- **`sensor.household_day_budget`**: what's left to spend today. The current
  accounts' money, less the fixed costs due before the next income, spread over
  the days until it; each income in the period after that; what today leaves moves
  on. With tomorrow, the seven days from tomorrow with a note per day, last week
  against the budgets that applied, the period, the next income, an explanation
  key, the incomes and the fixed costs.
- **`sensor.household_money_health`**: `good`, `almost` or `attention`, with
  signals and two or three pieces of advice as keys with parameters.
- **`sensor.household_savings`**: the linked savings accounts' balance, or a
  balance on a date plus the transfers since; twelve months of in, out, net and
  balance; the goal, what each payday must add, where the pace ends and the
  shortfall.
- **`bank_day_budget`** (the day budget for another date) and **`bank_savings`**
  (months and withdrawals with what each was probably for), with websocket twins.
- **The transaction database** `fibbers_bridge.db` in the configuration directory
  (SQLite), shared by every bank entry. History isn't pruned any more, and each
  day's budget is kept for last week's view.
- `bank_accounts` gives each account's `role` and `person`.
- Dutch translations.

### Changed

- Options: the payday, salary and allowance options move to the *Person* page;
  the goal moves to the new *Household* page (on the bank added first), with the
  main earner, fixed-cost corrections, savings on a date and the tight threshold.
- Anyone's salary or allowance is kind `salary` on every bank; an allowance no
  longer counts as extra income.
- Transactions move out of `.storage/fibbers_bridge.bank.<entry>` into the
  database once, on the first start, without a bank read. The `.storage` file
  keeps read stamps, balances and the extra-income tally.
- Config entries move to minor version 2.
- Diagnostics show how the household was worked out (counts and flags), redact
  the new options, and leave the database out.
- The five-minute re-derivation is gone; midnight, a sync and the payday helper
  still re-derive.

### Removed

| Removed | Replaced by |
| --- | --- |
| `sensor.bank_wallet_today`, `sensor.bank_wallet_week` | `sensor.household_day_budget` |
| `sensor.spaarrekening`, `sensor.bank_savings_goal` | `sensor.household_savings` |
| `bank_budget` fields `plan`, `mode`, `wallet_today`, `wallet_week` | `bank_day_budget`; `bank_budget`'s `goal` and `what_if` |
| Option `own_ibans` | `extra_own_ibans`, household-wide (migrated) |
| Option `salary_keywords` | `income_match` (migrated) |
| Option `household_income` | the incomes found per person |
| Option `fixed_categories` | the fixed costs found, with the *Fixed costs* corrections |
| Option `savings_balance_entity` | `savings_anchor_amount` and `savings_anchor_date` |
| Options `plan_entity`, `budget_pattern` | the day budget |
| The *Savings goal* options page | the *Household* page |
| Pruning transactions older than 400 days | the database keeps them |

## [0.10.0] — 2026-12-20

Pay periods from the salary, a savings goal with daily and weekly wallets, and a
query API the finance cards call with the parameters they need. Pairs with
Fibbers 2.4.0.

### Added

- **Salary-based pay period**: a period starts on the day the salary is booked,
  and the next payday is predicted from the options *payday*, *payday on a weekend
  or holiday* (`previous` / `next` / `none`), *public holidays of* (any country the
  [holidays](https://pypi.org/project/holidays/) package knows) and an optional
  December day and Friday rule. A date in the payday helper overrides it.
  `sensor.bank_next_payday` shows it, with `late` when the salary is overdue.
- **Savings goal and wallets**: a *Savings goal* options page (amount, date,
  household income, fixed categories, plan helpers). `sensor.bank_wallet_today`
  and `sensor.bank_wallet_week` say what's left to spend, spread over the days to
  the goal date or, without a goal, the plan's budget to the next payday.
  `sensor.bank_savings_goal` has the balance, what's needed per payday and where
  the current pace ends. Formulas: [docs/BANKING.md](docs/BANKING.md#goal-and-wallets).
- **`bank_query`**: sums transactions over a range (`period`, `days`, `months` or
  dates), filtered by kind, category, account and text, grouped by up to two of
  day, week, month, period, category, shop, store, account and kind.
- **`bank_budget`** (the wallets and the goal, for another goal or plan too, with
  what-ifs per daily amount) and **`bank_periods`** (income, fixed and variable
  spending, savings and categories for up to 13 salary periods).
- **`bank_accounts`**, **`bank_set_savings_account`** and **`bank_add_rule`**: the
  accounts with the goal's savings account, choosing it, and adding a keyword to a
  category. Own savings accounts that transfers name count even when they aren't
  linked; the *savings account pattern* option finds them.
- Websocket twins for `bank_transactions`, `bank_query`, `bank_budget`,
  `bank_periods` and `bank_accounts`. Every bank service and command is admin only.
- `bank_transactions` gains `account` and `limit`, and returns the time, the
  cleaned name and the account (`···1234`) of each transaction.
- **Store brands** option (`needle: Brand` lines) for grouping by store.

### Behaviour worth knowing

- Transfers to and from the goal's savings account are kind `savings`: neither
  spending nor income.
- Keywords match around `&` with or without spaces, a keyword ending in `*` is a
  prefix, and `BCK*SHOP` reads as `BCK SHOP`. More Dutch default keywords.
- The wallets are recalculated every 5 minutes, at midnight and when the payday
  or plan helper changes, without a bank read. On and after the goal date no days
  are left and the daily budget is 0.
- Without a household income option, the goal uses the average income of the
  last 6 complete periods.
- The options keep an unlinked savings account selectable after its transfers
  have aged out of the history.
- December paydays follow the other months unless *payday in December* or
  *December weekday* is set. For an employer that pays on the Friday on or before
  19 December: `december_day: 19`, `december_weekday: friday`.

### Changed

- Diagnostics add flags for the pay period and the wallets (from salary, late,
  override, periods seen, wallet mode, has goal) and redact the goal amount and
  household income.
- `manifest.json` requires `holidays>=0.60`.

## [0.9.0] — 2026-12-20

Your bank on the Fibbers finance page. Pairs with Fibbers' `packages/finance.yaml`.

### Added

- **Bank import through [Enable Banking](https://enablebanking.com)** (PSD2,
  read-only, free for your own accounts in restricted mode). *Add integration →
  Fibbers Bridge → Bank*: upload the application's `.pem` key, pick the bank,
  approve there. Guide: [docs/BANKING.md](docs/BANKING.md).
- **The Fibbers finance sensors**: `sensor.bank_<category>_periode` (with
  `transactions`), `sensor.spaarrekening`, `sensor.bank_extra_inkomen`, a booked
  balance per account, and *Last sync* / *Bank access ends* diagnostics.
- **Options**: savings account, payday helper, read interval (default 8 h),
  `category: keywords` rules (Dutch defaults, MCC fallback), salary keywords, own
  IBANs at other banks. Changing them re-sorts the cache without a bank read.
- **Consent renewal**: a week before the bank consent ends, a Repairs entry and a
  re-authentication; history, settings and entity ids are kept. A consent the bank
  drops early starts the same, with the last values left on screen.
- **`bank_refresh`** (read now, at most once an hour) and **`bank_transactions`**
  (every stored transaction with its `kind` and `category`). Both admin only.

### Behaviour worth knowing

- Transactions are matched on `entry_reference`, never `transaction_id` (which
  Enable Banking may change between reads), so re-reads and re-authorisations
  don't count anything twice. Cancelled bookings are dropped.
- Reads stay inside PSD2's 4-a-day budget: transactions are cached in `.storage`,
  the next read is due an interval after the last one (also across restarts), a
  failed first read retries hourly, and a rate-limited read stops for that round.
  An account that fails for a while catches up from its own last good read.
- A refused key or application is a Repairs entry, not a re-authentication that
  can't fix it.

### Security

- The key must be an unencrypted RSA key of 2048–4096 bits. Only the key itself is
  stored (PKCS8), never logged, shown or in diagnostics; it signs one-hour JWTs.
- The bank redirect must be HTTPS and carries Home Assistant's signed OAuth state
  plus a per-flow nonce. Error text from the bank never reaches a dialog as-is.
- Account holder names and addresses aren't stored, entity ids hash IBANs,
  transaction lists stay out of the recorder, and diagnostics redact the key,
  session, application id and every account identifier. Removing the bank deletes
  its data and closes the consent.

### Changed

- `manifest.json` depends on `file_upload` (for the key upload).

## [0.8.1] — 2026-12-20

The 0.8.0 follow-ups and a cleanup pass: less code, fewer requests to the TV, and a
few bugs it shook out.

### Fixed

- **Services exist without a config entry.** They register in `async_setup`, not on
  the first entry to load; Home Assistant stop cancels the touch lanes' watchdogs.
- **Settings lists on a `{"nodes": [...]}` tree came back `read_failed`** — two tree
  walkers disagreed on the root; there is one now. Every `current` read is sent in
  chunks of 10, not only sweeps.
- **`probe_promote` from the Fibbers probe card promoted nothing** — the card records
  keys as `remote.send_command` service calls, which promotion and the export now read.
- **`probe_fire` with `kind: http` leaked a raw `JointSpaceError`.** `JointSpaceError`
  is a `HomeAssistantError` now.
- **A failed settings refresh emptied the cached tree**, and a TV that dropped off the
  network was never re-pinned from the settings path.
- `probe_fire` checks the notebook before sending anything; the journal loads once
  under concurrent first calls; `probe_subscribe` answers `not_found` for an unknown
  notebook; a running stale-touch release is cancelled with its lane.
- The TV probe no longer sends a Titan OS 403 off to re-pair (Titan answers 403 for
  paths it doesn't implement).
- Adding the bridge twice said "This TV is already set up."

### Changed

- The probe asks its endpoints concurrently: a sleeping TV costs one timeout, not
  eight. The LED count and a refused strings endpoint are remembered per TV; macro
  files are parsed again only when they change; the core `philips_js` remote is found
  through its config entry instead of a scan of every entity.
- One handler per service drives both the service and its websocket twin (registration
  table, one websocket error path, one subscriber fan-out).
- Docs: ARCHITECTURE and API match the code (`tv_settings_get` / `_set` websocket
  commands, `probe_annotate`'s `entry_id`, `ambilight_probe`'s `mode`).

### Removed

- Shims for pyatv and ha-philipsjs versions below the manifest minimums, the manual
  JointSpace URL fallback, the unused `single_instance_allowed` string, and
  `examples/notebooks` (nothing loaded it; its findings are in `docs/TITANOS.md`).

## [0.8.0] — 2026-12-20

Apple TV swipes that go the way you swiped, Siri Remote buttons for the app on
screen, and a security pass over the Philips/probe side.

### Added

- **`atv_key`** (service + `fibbers_bridge/atv_key` websocket) — press a Siri Remote
  button over Companion HID: `play_pause`, `select`, `menu`, `home`, the arrows,
  volume, channel, `screensaver`, `guide`, `control_center`; navigation keys take
  `single` / `double` / `hold`. It acts on the foreground app, where
  `media_player.media_play_pause` goes to the "now playing" one (#1).

### Fixed

- **Left→right swipes were ignored or read in reverse** (#1). pyatv's `touch.swipe`
  sends its first hold with no gap after the press and overshoots the end point on
  its last step, so the release dragged the finger back (pyatv #2914). The bridge
  now streams the swipe itself: press, a hold every 16 ms on the start–end line,
  release at the end. The start-position finding from #1 is in `docs/API.md`.
- **`probe_promote` could write outside its folder** — a name like
  `../../configuration` overwrote `configuration.yaml`. Names are now
  `a-z 0-9 _ -` and the path is checked.
- **`probe_promote` dropped the fired keys** — a promoted macro was just the Home
  anchor.
- **Probe writes are admin only** — `probe_fire`, `probe_promote`,
  `probe_notebook_delete`, `tv_settings_sweep` and the `probe_fire` /
  `probe_annotate` websocket commands; a fired `service` stimulus runs as the caller.
- **Bad input is a validation error, not a traceback** — malformed key steps, a
  non-numeric macro argument, a probe stimulus missing fields.
- **Long-running calls are bounded** — sweeps read at most 2000 ids in 0–100000;
  key waits are 0–10000 ms, `repeat` at most 100, a sequence at most 500 presses.
- **Key sequences to one TV no longer interleave** — one sequence per TV at a time.
- **Philips HTTP clients are closed** on unload and after pairing.
- **Diagnostics redact the TV's serial and device ids**, as core `philips_js` does.
- `atv_click` runs in the device's touch lane with a timeout.

### Changed

- The Apple TV device lookup reads `DeviceEntry.config_entry_id` (HA 2026.10
  deprecates `config_entries`, gone in 2027.10).

## [0.7.0] — 2026-10-11

Apple TV touch you can lean on: every phase in order, nothing left pressed.
Pairs with Fibbers 2.1.0.

### Fixed

- **Apple TV touch is sequenced per device.** Press/hold/release reach pyatv in
  arrival order, overlapping swipes no longer interleave, a `hold` queued behind a
  slow call is coalesced with newer ones, every call is time-boxed, and a touch that
  fails mid-gesture (or goes quiet for 5 s) is released instead of left pressed.
- **The touch feature gate checked names pyatv doesn't have** (`TouchAction`,
  `TouchClick`), so it never ran; it now checks `Action` / `Click` and only refuses
  what pyatv reports as unsupported or unavailable.

### Removed

- The pre-2024.6 `hass.data["apple_tv"]` fallback (the bridge requires HA 2025.1),
  the unused `PROBE_KINDS` constant, and the never-honoured `hold_ms` key-step field.

### Changed

- `manifest.json` `iot_class` is `local_polling` (Ambilight polls the TV), and the
  `pyatv` / `ha-philipsjs` requirements are minimums so they follow Home Assistant
  core (hassfest now rejects pinning a package core ships).
- Docs: `atv_touch` (not repeated swipes) is the recommended scrub stream.

## [0.6.0] — 2026-09-13

Key sequences that actually replay, and a journal so finding out what a device
does isn't thrown away when the chat scrolls.

### Added

- **`tv_send_keys`** — send a whole key sequence server-side with exact timing
  (one call, no per-key round trip), returning per-key status. A step is a key
  name or `{key, repeat, settle_ms, delay_ms}`; `anchor: home` prepends
  Back×3 → Home so a sequence starts from a known screen; `select: {direction,
  index, length, margin}` addresses list item *N* by saturate-then-step, with no
  feedback required.
- **`tv_macro` / `tv_macro_list`** — named, per-model macros from
  `macros/<os_type>/<model-glob>.yaml`, overridable at
  `config/fibbers_bridge/macros/`. Args are range-checked before a single key is
  sent. Ships an (unverified) `picture_style` for the 43PUS76xx.
- **The probe journal** — `probe_fire` sends a stimulus *and* records it in one
  action, so an observation is never lost; `probe_annotate` / `probe_note` add
  what a human saw; `probe_export` renders a notebook as markdown; `probe_promote`
  turns a run of entries into a macro (collapsing repeats, prepending the anchor).
  Notebooks persist via HA's Store; a websocket (`probe_subscribe`) streams entries
  live. Seeded with the current Titan OS findings at
  `examples/notebooks/philips-titanos-keys.json`.

### Notes

- Every macro/probe response says what was **sent**, never what the TV now **is** —
  Titan OS reports no state (see `docs/TITANOS.md`).

## [0.5.1] — 2026-09-13

### Fixed

- **Settings reads returned nothing.** `read_current` parsed `response["nodes"]`,
  but `menuitems/settings/current` replies under `values`, each wrapped in `value`
  with a capitalised `Nodeid` / `Controllable` / `Available` (confirmed against
  `ha-philipsjs`'s TypedDicts). So every node read empty and the card greyed out
  all its controls — nothing to do with the missing LED strip. Parsing now matches
  the real shape and recovers `data` when a firmware puts it beside `value`.
- **Writes used the wrong case.** The update envelope sent `nodeid`; the TV wants
  `Nodeid`. Fixed, so a write lands the moment a node reports `Controllable: true`.

### Added

- **`tv_settings_sweep`** — a diagnostic that reads a range of node ids and reports
  the ones that answer, to find nodes the structure tree omits (e.g. picture
  settings). The capability probe now also covers the `current` POST, so a dead
  read path can't ship unnoticed again.

### Changed

- `tv_settings_list` marks a control the read never returned as `read_failed`,
  distinct from the TV reporting it `available: false`.

## [0.5.0] — 2026-09-13

### Added

- **TV settings, exposed to cards.** `tv_settings_list` reads a paired Philips
  TV's settings tree and current values as one list a card can render — Ambilight
  brightness, saturation, styles, wall colour, ambisleep — with `tv_settings_get`
  and `tv_settings_set` alongside (services and websocket commands). Structure and
  values come from two endpoints and are merged; labels/ranges from the tree,
  values/availability from the read.
- **Direct JointSpace calls** (`jointspace.py`): the library gates every
  `menuitems`/`ambilight` call on a feature list Titan OS doesn't publish, and
  folds errors into `None`. These go through the client's authenticated session
  and keep the real status code.
- **`docs/TITANOS.md`.** What a Titan OS set actually serves — the 22-node tree,
  the empty `picture` branch (so **Ambilight only, no picture profiles**), 403
  meaning "not implemented", and the read/write shape mismatches.

### Notes

- `tv_settings_set` returns `changed`: the TV answers OK to writes it silently
  ignores, so a caller confirms by read-back, not by the call succeeding.
- Ambilight settings are fully populated even with no LED strip attached
  (`topology` 0) — the settings act on nothing until a strip is connected.

## [0.3.1] — 2026-09-13

### Fixed

- **A real settings tree no longer reads as a stub.** `tv_probe_settings` capped
  body parsing at 4 KB — a limit meant to keep a JPEG out of a service response,
  but one that also swallowed the payload the probe exists to find. On a
  43PUS7608/12 the settings tree is ~8 KB, so the endpoint reported `200` with
  zero nodes and the summary called it a stub. Parsing is now decided by content
  type rather than size (JSON up to 1 MB; non-JSON never parsed), and oversized
  bodies are mined for node ids *first*, then dropped from the response with
  `json_omitted: true`.
- **`advertised` and `os_type` no longer report `null`.** They were read from the
  client's own `system`, which the bridge never populates — it doesn't call
  `getSystem()`. Both now come from the blob stored at pairing, which is where
  `featuring.jsonfeatures` actually lives. `AmbilightSource` keeps that blob.

## [0.3.0] — 2026-09-13

### Added

- **`fibbers_bridge.tv_probe_settings`.** A read-only capability probe: asks a
  paired Philips TV what its JointSpace API really serves, ignoring what it
  advertises in `jsonfeatures`. Returns the HTTP status of each endpoint, so
  *not implemented* (404), *refused* (401/403) and *present but unadvertised*
  (200) stay distinguishable — `getReq` flattens all three to `None`, which is
  right in the sync loop and useless in a diagnostic. Where the settings tree
  exists, it also reports the addressable node ids, which is what
  `menuitems/settings/update` needs to set brightness or a picture profile.

  Motivation: Titan OS sets (`os_type: "Linux"`) advertise a far thinner API than
  the Android ones — on a 43PUS7608/12 the list is `recordings`, `textentry`,
  `inputkey`, `pointer`, `activities`, `alexa`, with no `menuitems` and no
  `ambilight`. Philips has previous form for serving unadvertised endpoints, so
  the absence of a flag is worth testing rather than trusting.

## [0.2.1] — 2026-09-13

### Fixed

- **Green CI at the tag.** The 0.2.0 pairing-flow test constructed
  `haphilipsjs.PairingFailure` without its required `data` argument, so the test
  job failed on the 0.2.0 ref. The config flow itself was correct — no runtime
  change — but the test is fixed so the released ref is green. Safe to skip if
  0.2.0 is working for you.

## [0.2.0] — 2026-09-13

A second capability: **Philips Ambilight → RGB light mirroring**. The TV already
computes a colour, per frame, from whatever is on screen — a games console, any
HDMI input, not just media with metadata. The bridge reads those colours off the
local JointSpace API and relays them to a light, so a Tuya (or any RGB) strip
tracks the screen live. Home Assistant's core `philips_js` integration
deliberately won't surface these values ("would overload the event bus"), which
is exactly the gap the bridge exists to fill.

### Added

- **Philips Ambilight TV source (config flow + PIN pairing).** Add one from
  Settings → Devices & Services → Fibbers Bridge → *Philips Ambilight TV*: enter
  the IP, confirm the PIN the TV shows, done. Pairing follows the same
  digest-auth JointSpace handshake as core's `philips_js` (via `ha-philipsjs`);
  credentials are stored in the config entry. Works on Titan OS sets (JointSpace
  v6).
- **`fibbers_bridge.ambilight_start` / `ambilight_stop`.** Start or stop mirroring
  a source TV's Ambilight colour onto an RGB light, with configurable update rate
  (1–20 Hz) and colour source (`processed` / `measured`). Relays via
  `light.turn_on`, so it works with any colour-capable light, Tuya included.
- **`fibbers_bridge.ambilight_probe`.** One-shot read returning the current
  colour, raw payload and LED topology as a service response — confirm pairing
  and see live values without wiring up a light first.
- **`fibbers_bridge/ambilight_subscribe` + `/ambilight_sources` websocket
  commands.** A live colour stream (off the event bus) for custom cards, plus a
  picker of paired TVs. The current snapshot is replayed on subscribe.
- **Ambilight colour sensor + diagnostics.** Each paired TV exposes a low-rate
  sensor (last colour as hex, RGB + health as attributes) for Developer Tools and
  automations, and a redacted diagnostics dump for troubleshooting.

### Changed

- The bridge now supports multiple config entries (the base services entry plus
  one per Philips TV), so `single_config_entry` is dropped; a duplicate base
  entry is still prevented by unique-id.

### Developer experience

- Colour averaging, dead-band and rate-clamp are pure, unit-tested helpers;
  packet flooding of the bulb is avoided by skipping sub-perceptible changes.
  Gated debug logging traces every poll/relay tick.

## [0.1.2] — 2026-09-12

### Added

- **Test suite + CI guard for `_resolve_atv`.** A `pytest-homeassistant-custom-component`
  harness (`tests/`) exercises both Apple TV resolution paths — the HA 2024.6+
  `entry.runtime_data` path and the legacy `hass.data["apple_tv"]` fallback — plus the
  domain filter and the "not set up" / "no connected Apple TV" / unknown-device error
  cases. A new `tests` job in the Validate workflow runs it on every push, so the
  regression that broke 0.1.0 (core moving the manager off `hass.data`) is now caught by
  CI instead of by users. No runtime behaviour change.

## [0.1.1] — 2026-09-12

### Fixed

- **Apple TV resolution on Home Assistant 2024.6+.** `_resolve_atv()` only read the
  live pyatv connection from `hass.data["apple_tv"][entry_id]`, but core's `apple_tv`
  integration moved the `AppleTVManager` onto the config entry's `runtime_data` in
  2024.6. On any newer core `hass.data["apple_tv"]` is empty, so every service call
  (`atv_swipe`/`atv_touch`/`atv_click`) failed with *"The Apple TV integration is not
  set up in Home Assistant"* even when it was. We now read `entry.runtime_data` first
  and fall back to the legacy `hass.data` path, so both old and new cores work.

## [0.1.0] — 2026-09-12

The first release: a generic backend, with Apple TV native touch as the first
capability.

### Added

- **Apple TV native touch.** Reusable services `fibbers_bridge.atv_swipe`,
  `fibbers_bridge.atv_touch` and `fibbers_bridge.atv_click`, plus low-latency
  websocket commands `fibbers_bridge/atv_swipe` and `fibbers_bridge/atv_touch`,
  driving the Apple TV's real touch surface over pyatv's Companion protocol
  (`atv.touch.*`, coordinates 0–1000). This reaches capabilities Home Assistant
  doesn't expose — e.g. a continuous timeline scrub in apps like Netflix that
  report no position, which `media_player.media_seek` can't do.
- **Generic, documented contract.** Any card or automation can call the services
  (`tap_action: call-service`) or the websocket commands (custom cards); the API
  is additive-only so it stays stable. See `docs/API.md`.
- **Graceful degradation.** The live Apple TV connection is borrowed from the core
  `apple_tv` integration and every access is guarded + feature-detected, so a
  missing device, un-paired Companion session, or Home Assistant internal change
  surfaces as a clear error instead of a crash.
