# Changelog

All notable changes to this project are documented here. This project adheres to
[Semantic Versioning](https://semver.org/).

## [0.13.0] — 2026-12-22

The day budget explains itself: one sum from what comes in to the amount per day.
Fibbers 2.7.0 shows it under "Why this amount?". No action is needed from 0.12.0.

### Added

- **Day budget** — `calculation`: the budget as one sum, from what comes in this
  period to the amount per day, each line with what is done and what is still
  expected. It adds up to `period_flow.free`. `fixed_costs_due` says which bills are
  the `rent`.

### Fixed

- **Fixed costs** — a bill paid at a changed amount no longer counts as ordinary
  spending too, in the day budget, usual spending and `bank_periods`.

## [0.12.0] — 2026-12-22

Every number worked out again from the raw payments: the what-ifs follow the day
budget, a bill taken from several accounts is found, and the day budget says when it
is far below usual. Fibbers 2.6.0 shows that on the Today card.

No action is needed from 0.11.0. The default keywords of an existing household are
corrected on the first start.

### Added

- **Usual spending** — `usual_per_day`, `lasts_until` and `below_usual` on the day
  budget, and a `budget_below_usual` warning in money health when the budget is
  under 60% of what a day usually costs. Payments larger than an average week, and
  the category *Eenmalig*, count as one-offs and are left out.
- **Spending table** — the total row has its own option, *flag the total from*
  (15%), and `threshold.total_pct`. Categories keep theirs (25%).

### Fixed

- **What if** — `bank_budget`'s `base_at_goal` left out income still to come this
  period, and counted all income of a payday on the goal date as savings. It now
  comes from the day budget's own incomes, fixed costs and savings: spending
  exactly the day budget ends on the goal.
- **Default categories** — a brand's keyword no longer catches other names that
  start with it: Ziggo Dome, Disneyland, Disney On Ice and the Gemeentemuseum are
  outings, a Disney Store is shopping, and `essent` and `zara` only match the whole
  word. An existing household gets these corrections on its first start; keywords
  you changed yourself stay as they are.
- **Fixed costs** — a bill the same company takes from several accounts is found,
  once per account. One that moves to another account stays one fixed cost, and a
  cost added by hand replaces the ones found in its payments.
- **Fixed costs** — one that wasn't paid for months is overdue once, not once per
  missed month, in the day budget and in what-ifs.

## [0.11.0] — 2026-12-22

The day budget, money health and the savings plan checked against a real month:
the budget no longer drops when income arrives, bills are judged by date, and the
plan adds up to the goal. Fibbers 2.5.0 needs this version.

No migration is needed from 0.10.0. This isn't the withdrawn 0.11 pre-release: from
a 0.11, 0.12 or 0.13 pre-release, pick 0.11.0 under *Redownload* in HACS.

### Added

- **Day budget** — `period_flow` (the bills, savings and free money until the
  period ends) and `next_period` (a normal pay period, line by line), for the
  money-flow and period-math cards.
- **`spending_table`** — an `income` row: salary and extra income per column.
- **Last week** — `last_week.left` and `last_week.days_compared` on the day budget,
  and `days_compared` in the `last_week_under` / `last_week_over` params. Only the
  days that had a budget are compared, so a text can say when that isn't the whole
  week. `spent` stays the whole week's spending. `last_week.days_kept` says how many
  of the compared days had a budget that was shown on the day.

- **Savings plan** — `needed_this_period` on the savings sensor and in `bank_budget`,
  and the advice `save_this_period` (`amount`, `date`): the money the day budget
  already keeps aside.

### Changed

- **`spending_table`** — a cell is flagged against the average of the row's
  other complete columns, so one heavy month no longer raises its own usual and
  hides itself. `average` is unchanged.

### Fixed

- **Savings plan** — `needed_per_payday` left out that this period saves too, so the
  plan asked for more than was missing. `needed_this_period` plus `paydays_left`
  times `needed_per_payday` is now what's missing; the next period's budget
  follows.
- **Day budget** — an income no longer lowers the budget of the days after it.
  Every stretch between two incomes had its own budget, so a small allowance late
  in the period left the days after it with less than the days before. The
  period's money is now spread evenly, without spending an income before it's in
  or money a later bill needs. `explanation_params.date` is the income that raises
  the budget, else the period's end.
- **Money health** — last week's signal and advice only compare days whose budget was
  shown at the time. A budget rebuilt afterwards changes with the rules, so a week
  could turn from under to over without a payment.
- **Money health** — `fixed_costs_open` and `cover_fixed_costs` count the income
  that comes in before a bill is due. They only show when the current accounts
  would drop below zero on a due date, and the advice's `amount` is that shortfall.
- **Allowances** found by themselves are expected for the bank's *Expected amount*
  option, by default the last payment, instead of always the median of the last
  six: a new monthly amount counts from its first payment. A back payment, by its
  description, doesn't become the amount to expect.
- **`bank_transactions`** — without `entry_id`, a joint account linked through two
  banks returned each payment twice. Every `id` now comes back once, and `limit`,
  `before` and `has_more` count it once.
- **A joint account linked through two banks** no longer makes one salary two expected
  incomes when both people's keywords match it: it goes to the longest keyword,
  then to the person without a salary on their own account, then to the first bank.
- **Extra income** on such an account counts at one bank, the one added first. What
  was counted twice before stays in the totals; only new payments change.
- **Actions** — `bank_budget`, `bank_set_savings_account` and `bank_add_rule` offered
  a *Bank* field in Developer Tools that they refuse. It's gone.
- **Day budget** — the days after today no longer also get what today leaves
  unspent. Today's `left` plus the budgets until the period ends now add up to
  `period_flow.free`; spending beyond today's budget still comes off the days after,
  and what today leaves reaches them in tomorrow's plan.

## [0.10.0] — 2026-12-21

The finance household: pay periods from the salary, a Household entry with lists
in the Home Assistant UI, a day budget, money health, savings and a goal, and the
queries and transactions the Fibbers finance cards read. Builds on 0.9.0.

The 0.11, 0.12 and 0.13 pre-releases are withdrawn, and so is the earlier 0.10.0.
There is no upgrade path from them or from 0.9.0: remove the bank entries (and
a Household entry, if there is one) and add the banks again; history comes back
from the bank's first read. HACS doesn't offer 0.10.0 as an update to 0.12 or
0.13: pick it under *Redownload*.

### Added

- **Household entry.** Exactly one, added by the first bank. It owns the
  household options (goal amount and date, savings account of the goal, main
  earner, holiday country, savings on a date, tight threshold, joint and savings
  account names, savings account pattern, spending-table thresholds) and the
  household sensors.
- **Lists as subentries.** Categories (name, icon, keywords, order), amount rules
  (exact amounts or a range), store brands, own accounts elsewhere (by name or
  IBAN), savings account names and fixed-cost corrections (rename, leave out,
  add), each a list with add, edit and delete. A new household gets the default
  categories, named in Home Assistant's language, and the Dutch supermarket
  brands.
- **Matching.** Amount rules first, then the longest matching keyword wins,
  whatever the order; `*` at the end matches the start of a word; the MCC code
  when no keyword matches; else `overig`. New default categories `betaalverzoek`,
  `bezorgd`, `drogist_apotheek` and `bankkosten`.
- **Pay periods from the salary.** The household's period runs from the main
  earner's salary to the day before the next one; only a payment of at least 60%
  of the typical salary, 20 days or more after the last, opens one. The next
  payday is predicted from the payday, weekend/holiday shift, holiday country and
  December options; the payday helper overrides it.
- **Income per person.** Each bank is one person, with salary keywords, payday
  rules, the expected amount and an optional allowance. Belastingdienst
  allowances (zorgtoeslag, huurtoeslag, …) are found without configuring them.
- **Fixed costs** found in the transactions, with one schedule per period:
  `paid`, `open` or `late`, a changed amount still counts as paid.
- **`sensor.household_day_budget`**: what's left to spend today until the next
  income, with tomorrow, the week from tomorrow, this week, last week against the
  budgets that applied, the period, the incomes, the fixed costs
  (`fixed_costs_due`, `fixed_costs_summary`) and an explanation key.
- **`sensor.household_money_health`**: `good`, `almost` or `attention`, with
  signals and advice as keys with params.
- **`sensor.household_savings`**: the savings, twelve months of history, the goal
  and the pace to it (`avg_per_payday`, `projected_at_goal_date`, `shortfall`).
- **Category sensors on the household**: `sensor.bank_<category>_periode` per
  category, over every bank, for the household's period.
- **Per bank**: `sensor.bank_next_payday`, a `…_reads_today` diagnostic per
  account, and `recent_transactions` (the newest 25) on each balance sensor.
- **Transactions for cards.** One item shape (`id`, `counterparty`, `title`,
  `note`, `category`, `category_label`, `category_source`, `kind`,
  `transfer_account`, `account`) for `recent_transactions`,
  `fibbers_bridge/transactions` (any logged-in user, paged) and
  `bank_transactions` (paged with `before`, `has_more`).
- **Queries**: `bank_query` (sum over a range, filtered, grouped by up to two
  dimensions, `sign`, `fill`, `month_basis`), `bank_periods` (with a
  like-for-like comparison), `bank_day_budget`, `bank_savings`, `bank_budget`
  (goal what-ifs), `bank_accounts`, and the websocket commands
  `fibbers_bridge/spending_table`, `categories` and `savings_accounts` for any
  logged-in user.
- **Writes**: `bank_set_category` / `fibbers_bridge/set_category` (one
  transaction's category, kept across re-syncs), `bank_rename_savings_account` /
  `fibbers_bridge/rename_savings_account`, `bank_set_savings_account`,
  `bank_add_rule`.
- **`bank_refresh` results** per bank: `read`, `skipped_hourly_limit` (with
  `retry_in_min`), `refused` or `error`, with today's reads; also over the
  websocket.
- **Refunds and reimbursements.** Money back is a refund only from a counterparty
  paid in the last 120 days, or the same amount within 7 days; otherwise a
  `reimbursement`, kept out of the spending.
- **Own accounts.** Transfers between every account of every bank, own accounts
  elsewhere and savings accounts that only transfers name are internal.
- **The transaction database** `fibbers_bridge.db` (SQLite) in the configuration
  directory, shared by every bank: history isn't pruned, and each day's budget
  and every hand-set category are kept.
- **Privacy masking** everywhere the frontend reads: IBANs to country and last 4,
  savings numbers masked, card numbers, terminal ids and references dropped.
- **Translated errors and labels.** Every action error is a translated
  `ServiceValidationError`; category and allowance labels are backend
  translations (`selector.category`, `selector.allowance`). Dutch translations.

### Changed

- Bank options are two pages: *Bank and sync* (read interval, payday helper) and
  *Person, accounts and income* (name, account roles, salary, payday, allowance).
  Category rules, own IBANs, the savings account and the holiday country moved
  to the Household entry; the 0.9.0 values aren't carried over.
- Household settings and lists apply without a reload and without a bank read;
  only adding or removing a category reloads the Household entry.
- `sensor.spaarrekening` is replaced by `sensor.household_savings`.
- Transactions move from `.storage` into the database; the `.storage` file keeps
  read stamps, balances and the extra-income tally.
- `bank_transactions` returns the transaction items instead of raw rows.
- Diagnostics add how the household and the pay period were worked out (counts
  and flags only).
- `manifest.json` requires `holidays`.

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
