# Changelog

All notable changes to this project are documented here. This project adheres to
[Semantic Versioning](https://semver.org/).

## [0.18.0] — 2026-12-29

An amount of your own for each payday, and whether the bank waits for a new approval. The database
gets one table; 0.17.0 still opens it.

### Added

- `bank_set_payday_amount` and `fibbers_bridge/set_payday_amount`: how much goes to savings on one
  of the paydays to come, 0 too. The paydays without an amount share what is left of the goal. On
  that payday it becomes the amount of the new pay period. Who may set *Save this period* may set it.
- On `sensor.household_savings`: `next_payday_amount`, `share_per_payday`, `plan_end`, `plan_short`
  and `unplaced`, and `chosen` and `short` in the paydays of `plan`. `needed_per_payday` is still the
  even share, as if nothing was chosen.
- `bank_preview` with `save` and `payday`: what an amount on that payday does to the others.
- `needs_approval` on the *Last sync* sensor: the bank refused the connection, or access ends within
  a week. Not when the application key is refused, as approving doesn't help then.

### Changed

- `next_period.to_savings` and the advice *save on payday* have the amount of the next payday.
- `moves` has no moves of 0.

## [0.17.0] — 2026-12-26

What was really saved per pay period, next to the plan. The database doesn't change.

### Added

- `outlook.habits` on `sensor.household_savings`: the net amount saved in the last eight complete
  pay periods and the running one, their average, how many made what the plan needs and the payday
  the goal is reached on at that average. `outlook.six_months` stays; it counts calendar months.

## [0.16.2] — 2026-12-25

Budgets and averages no longer depend on which bank is read first or on a restart. The database
doesn't change.

### Changed

- Needs Home Assistant 2026.10 or newer, the version it's tested with. Before, HACS also offered it
  for older ones.

### Fixed

- **A day's budget no longer depends on which bank is read first.** It's fixed once every bank was
  read after 12:00, and doesn't wait for one that can't be read. A restart later that day doesn't
  change it any more either. Budgets of the days before stay as they are.
- An average, an amount per day or a day budget could be a cent different after a start.
- Of two payments to the same company on one day, the one closest to the amount of a fixed cost
  pays it. Before, that could be the other one after a start.
- A cancelled payment on an account that two banks link goes at both, also from their extra income.
  Before, the bank that was read second kept it.

### Added

- The README says how to remove it, and `quality_scale.yaml` where it stands on Home Assistant's
  quality scale.

## [0.16.1] — 2026-12-24

Expense claims an employer pays back no longer change the pay period. The database doesn't change,
and what came in in all stays the same.

### Fixed

- **A pay period starts only with the regular salary**, however many expense claims or other small
  payments come from the same employer. The typical salary is now the median of the largest payment
  of each month. The next payday, the expected amount and each bank's own period go by the same days.
- A new employer that pays less than 60% of the salary before starts a period from the first month.
- A payment that says it's an expense claim is `extra` income, not `salary`. It then also counts in
  the bank's *extra income* sensor, for claims since the bank was added.
- `detail` of a monthly allowance from the tax office is "Voorschot zorgtoeslag jan. 2031", without
  the number, the name and the web address.

A pay period that started on a wrong day moves to the right one after the update. The day budgets
kept since the running period started are then worked out again.

## [0.16.0] — 2026-12-24

What came in, went out and was moved in a pay period, and more about each payment. The database
doesn't change, and no number that was there does.

### Added

- **`fibbers_bridge/money_flow`**: every payment of a pay period in one of three flows, with totals
  that are the numbers of `spending_table`. A move between two accounts is one row, not two. See
  [the command](docs/API.md#fibbers_bridgemoney_flow).
- **`detail`, `method` and `income`** on every transaction: what the bank says about it without
  the noise, how it was paid, and whether income is a salary, an allowance or something else.
- `savings.after` in `spending_table`: what was in savings at the end of each column.
- `came_in` in `spending_table`: the income plus what was paid back, with its usual amount.

### Changed

- A salary or an allowance that was booked the day it was made keeps its `time`.
- `note` is only what was written with a payment request, also when the bank puts its labels
  around it.

## [0.15.1] — 2026-12-24

Fixed costs of two people at the same company. The day budget only changes where a payment paid
the wrong person's cost; budgets kept of past days stay.

### Fixed

- **A payment pays its own person's cost first**, whatever the costs are called. What is left over
  can pay one that is still open, from any account: the closest amount first, then the closest day.
- **An open fixed cost with an owner stays on the owner's account**, also when it's late, until
  another account really paid it. `moves` could ask for its amount on somebody else's account.

## [0.15.0] — 2026-12-24

A savings account can be set aside for the rent or for all fixed costs. The database doesn't
change, and without the setting every number stays the same.

### Added

- **Set aside for**, with the name of a savings account: what is in it pays those costs, so they
  don't come off the day budget a second time. See
  [set aside for fixed costs](docs/BANKING.md#set-aside-for-fixed-costs).
- `bank_set_aside` and its websocket twin `set_aside`, and `set_aside_for` in `savings_accounts`.
- A line `set_aside` in `calculation`, and `set_aside` per row of `fixed_costs_due`.
- `from` in `moves`: a move back from that account, the day before the cost.

## [0.14.0] — 2026-12-23

What to move next, and one amount a day to keep to. The database doesn't change. 0.12.0 and
0.13.0 are skipped: those numbers were used before.

### Added

- **`outlook.keep_to`** on `sensor.household_savings`: one amount to spend a day that agrees
  with today's budget, and where the savings end with it.
- **`moves`** on `sensor.household_savings`: what to move next, to savings and to an account
  that can't pay its fixed costs until payday. See [the attribute](docs/API.md#savings).

## [0.11.0] — 2026-12-23

What past days spent, one by one, next to the plan of their pay period.

### Added

- **`fibbers_bridge/days`**: up to 31 days with what each spent, on which categories, and
  whether it stayed within the plan. For one day also its payments. See
  [the command](docs/API.md#fibbers_bridgedays).
- The plan per day of each pay period is kept, from this one on.

### Changed

- `within` in `insights.days` is null when the plan is 0: there was nothing to keep to.

### Removed

- What only older cards used: `account_questions` and `answer_account_question`, also as
  actions. `questions` and `answer_question` have them. Cards 2.5.0 go with this version.

## [0.10.1] — 2026-12-23

Yesterday counts once the bank has booked it, and what is paid but not booked yet is known
from the balance. The first three days after the update it says nothing. The database doesn't change.

### Fixed

- **A day was called complete too early.** Any read after midnight did, while banks book card
  payments in the morning. Now it takes a read at 12:00 or later, or a payment booked today
  and made before. Until then yesterday is in no plan, pace or streak and `yesterday` is null.
  See [when a day is complete](docs/BANKING.md#when-a-day-is-complete).
- A balance of 0 for one read no longer empties the day budget: it takes a second read.
- An account two banks link goes by the bank that read it last.
- The budget kept for a day changes until yesterday is complete, also after a restart.

### Added

- **`unbooked`** on `sensor.household_day_budget`: what left the balance and isn't listed yet.
  It counts as spent, and no longer disappears into `opening`. `calculation` has a line for it.
  See [paid, not booked yet](docs/BANKING.md#paid-not-booked-yet).
- `new_payments` on a bank's *last sync* sensor: how many the last read brought.
- Diagnostics have the type of each balance.

### Changed

- **The bank is read around 09:00, 13:00 and 20:00**, not every 8 hours after the last read. An
  interval set by hand stays, without reads before 08:00.
- Never more than 4 reads a day: a fifth `bank_refresh` is `refused`.

## [0.10.0] — 2026-12-22

Payments count on the day they were made, not the day the bank booked them. The first
start reads the stored descriptions again for that; no bank is read for it, and the day
budgets of this pay period are worked out once more.

### Changed

- **`date` of a payment is the day it was made**, `time` the time on that day, and `booked`
  the booking date. Days, months, categories, lists and questions go by it; the pay
  period, incomes, fixed costs and balances stay with the booking. See
  [which date](docs/API.md#which-date).
- **Payday stays on a weekend day or holiday** when one of the employer's last six salaries
  came on one. A choice in the bank's options wins. The form used to store its default
  *the working day before* as if you had chosen it: choose it again if you did.
- `insights.watch` has the open questions as an extra last line.
- `own_account` questions also ask about money from a household member's account at another
  bank and about a wallet that gets money more than five times; `total` is what moved, net.

### Added

- `reported_until` and `yesterday` on `sensor.household_day_budget`, and `expected` on every
  income.
- `balance_source` on `sensor.household_savings`: read from the bank, or worked out from
  transfers.
- Diagnostics count the pending payments and name their fields, without values.

### Fixed

- A bank read no longer keeps Home Assistant busy for seconds: only what changed is worked
  out again, and past days one at a time.
- The time of a payment is only shown when it belongs to the payment's own date, and is
  also found in `Datum: … Tijd: …`.
- A description keeps its date when a reference starts with one.
- A shop the bank only gives as its payment provider (`C&M`) is shown by the name in the
  description.

## [0.9.1] — 2026-12-22

The sums stay; what some numbers are compared with changes.

### Changed

- **`insights` compares with the plan**, not with the usual day: `plan` is what a day could
  cost when the period started, next to what the days since payday did cost. `days` and
  `streak` only look at those days. `good` has `less_per_day`, `streak` and `saved_month`
  (`saved` is gone), `watch` has `taken`, and `month_more` compares the same days of earlier
  months, without fixed costs.
- **`spending_table`: `average` is one usual month**, over the last twelve complete ones,
  whatever columns are asked, and the flags compare with it.
- **`left` is the change of the current accounts**, with the `lines` it is made of.
  Interest on the savings and purchases paid from them are no longer in it.
- `lasts_until` is the last day with money, not the day after; null when today can't be
  covered.
- The `done` entry of the savings plan is what was put in, with `taken_out` next to it.
- Shops without a category are only asked about from 25 in three months, ten questions
  at most.

### Fixed

- Budgets kept with another pay period, income, account role or fixed cost are thrown away
  and rebuilt, also after a restart. The budget a day started with is kept, not its last one.

### Added

- `questions` and `answer_question` (`bank_questions`, `bank_answer_question`): is this
  someone's salary, is this account yours, is this a one-off, which category is this shop.
  `income_check` on the day budget says a salary waits for an answer.
- `outlook` on `sensor.household_savings`: where the savings end at the pace of the
  spending, and the most a day can cost.
- `times_out` per month of savings; `reimbursed` and `other_pots` in `spending_table`.
- `bank_budget` takes up to 200 amounts `per_day`.

## [0.9.0] — 2026-12-22

Your bank and your household's money, for the four finance pages of Fibbers. Import
your accounts, and the bridge works out what can be spent, what is saved and where it
went. The guide is [docs/BANKING.md](docs/BANKING.md), the contract
[docs/API.md](docs/API.md).

### Added

- **Bank import through [Enable Banking](https://enablebanking.com)** (PSD2,
  read-only, free for your own accounts in restricted mode). *Add integration →
  Fibbers Bridge → Bank*: upload the application's `.pem` key, pick the bank and
  approve there. Reads stay inside PSD2's four a day. A week before the consent ends,
  a Repairs entry asks to renew it.
- **Household entry**, added by the first bank: the goal, the main earner, and lists
  for categories, amount rules, brands, own accounts, savings accounts and fixed
  costs, each with add, edit and delete.
- **Pay periods from the salary**, with the next payday predicted from the payday,
  weekends, holidays and December. Income is per person; Dutch allowances are found
  without configuring them.
- **Fixed costs** found in the transactions, with one schedule per period: `paid`,
  `open` or `late`. Bills that belong together have a `group`: `rent` or `bank_fees`.
- **`sensor.household_day_budget`**: what is left today, the days ahead, this week and
  the last, what a day usually costs, and `calculation`: the budget as one sum, from
  what comes in to the amount per day. `insights` says how it is going.
- **`sensor.household_savings`**: the savings per month, the pace to the goal, and
  `plan`: every move up to the goal date.
- **`sensor.household_money_health`**: `good`, `almost` or `attention`, with signals
  and advice as keys with params.
- **Choose what to save this period** — `number.household_save_this_period` replaces
  the calculated amount everywhere, until the next pay period or
  `button.household_use_the_calculated_amount`.
- **`bank_preview`** — what spending an amount today, or saving one this period, does
  to the days until payday. Any user; nothing changes.
- **Payments for cards** — `transactions` (one account, any user) and
  `bank_transactions` (every account, admin), paged, with a search and filters.
  `line` returns the payments behind a line of the calculation.
- **`spending_table`** — spending per category per month or pay period, with what came
  in, was saved and is left, and flags for above and below usual.
- **Queries and writes** — `bank_query`, `bank_periods`, `bank_budget`,
  `bank_savings`, `bank_day_budget`, `bank_accounts`, `bank_refresh`,
  `bank_set_category`, `bank_add_rule`, `bank_rename_savings_account`,
  `bank_set_savings_account`.
- **Account questions** — `account_questions` lists accounts that look like your own
  savings but count as spending; `answer_account_question` answers one.
- **Dutch translations** of the bank and household, and translated errors.

### Changed

- The code is one package per area: `appletv`, `philips`, `probe`, `bank`,
  `household` and `finance`.
- `manifest.json` requires `holidays` and depends on `file_upload`.

### Security

- The bank key must be an unencrypted RSA key of 2048–4096 bits. Only the key is
  stored, never logged, shown or in diagnostics.
- The bank's redirect must be HTTPS and carries Home Assistant's signed OAuth state
  plus a per-flow nonce.
- Account numbers are masked everywhere the frontend reads, and never in a log, an
  error or a question. Transactions stay out of the recorder. Removing the bank
  deletes its data and closes the consent.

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
