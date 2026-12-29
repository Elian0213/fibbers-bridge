# API contract

This is the stable, public surface of Fibbers Bridge. **It only grows** — names and
existing fields don't change without a deprecation window; new options are added as
*optional* fields; new capabilities get new services/commands. Cards can rely on it.

Coordinates are **0–1000 on both axes** (normalised to the Apple TV touch surface,
0,0 = top-left), matching pyatv's Companion touch API.

---

## Services (automations + `tap_action: call-service`)

### `fibbers_bridge.atv_swipe`
Swipe across the touch surface.

| Field | Type | Req | Default | Range |
| --- | --- | --- | --- | --- |
| `device_id` | string | ✓ | — | an `apple_tv` device |
| `start_x`, `start_y` | int | ✓ | — | 0–1000 |
| `end_x`, `end_y` | int | ✓ | — | 0–1000 |
| `duration_ms` | int | | 500 | 1–10000 |

The bridge streams the swipe itself (press, a hold every 16 ms on the straight line
from start to end, release at the end) instead of calling pyatv's `touch.swipe`. pyatv
sends its first hold with no gap after the press, and its last step can overshoot the
end point, so the release drags the finger back the other way (pyatv #2914).

tvOS also cares where a swipe starts. On an Apple TV 4K (tvOS 27), right→left swipes
from 900 to 100 work every time. Left→right swipes are reliable when they start well
in from the left edge and finish at the right one: 400→1000 at 200 ms works even
back-to-back. 100→900 can be ignored, and repeating 200→1000 can be read in reverse
([#1](https://github.com/Elian0213/fibbers-bridge/issues/1)).

### `fibbers_bridge.atv_touch`
One touch phase at a point — chain `press` → (`hold`…) → `release` for a custom gesture.

| Field | Type | Req | Values |
| --- | --- | --- | --- |
| `device_id` | string | ✓ | an `apple_tv` device |
| `x`, `y` | int | ✓ | 0–1000 |
| `mode` | enum | ✓ | `press` \| `hold` \| `release` |

### `fibbers_bridge.atv_click`
Click the surface (a select).

| Field | Type | Req | Default | Values |
| --- | --- | --- | --- | --- |
| `device_id` | string | ✓ | — | an `apple_tv` device |
| `action` | enum | | `single` | `single` \| `double` \| `hold` |

### `fibbers_bridge.atv_key`
Press a Siri Remote button over Companion HID. It goes to the app in the
**foreground**. `media_player.media_play_pause` uses pyatv's MRP remote, which acts on
the "now playing" app, so from the home screen it can start Apple Music instead of
pausing what is on screen.

| Field | Type | Req | Default | Values |
| --- | --- | --- | --- | --- |
| `device_id` | string | ✓ | — | an `apple_tv` device |
| `key` | enum | ✓ | — | `play_pause` \| `select` \| `menu` \| `home` \| `up` \| `down` \| `left` \| `right` \| `volume_up` \| `volume_down` \| `channel_up` \| `channel_down` \| `screensaver` \| `guide` \| `control_center` |
| `action` | enum | | `single` | `single` \| `double` \| `hold`; only for `up` `down` `left` `right` `select` `menu` `home` |

Fails with a clear error when the Apple TV has no Companion connection.

---

## Websocket commands (custom cards, low-latency)

Same names with a `/`, same fields plus the standard `id`. Use these when you stream
input (e.g. a touchpad drag) — they reuse the frontend's open socket.

- `fibbers_bridge/atv_swipe` — fields as `atv_swipe` above
- `fibbers_bridge/atv_touch` — fields as `atv_touch` above
- `fibbers_bridge/atv_key` — fields as `atv_key` above

```js
const res = await hass.connection.sendMessagePromise({
  type: "fibbers_bridge/atv_swipe",
  device_id, start_x: 500, start_y: 500, end_x: 850, end_y: 500, duration_ms: 200,
});
// → { ok: true }  |  ws error code "fibbers_bridge_error" with a message
```

A card driving a live scrub should use `atv_touch`, not repeated swipes: send one
`press` where the finger went down, `hold` frames as it moves (~30 Hz is plenty) and a
`release` where it lifts, mapping the surface's local x/y to 0–1000. Each swipe is a
complete press→release, so a stream of them reads as many separate flicks and tvOS
never engages its scrubber.

Per device, phases are applied in arrival order; a `hold` that queues behind a slow
call is coalesced with newer ones (only the latest position is sent); each call is
time-boxed; and a touch that fails mid-gesture or goes quiet for 5 s is released.

---

## Ambilight (Philips TV → RGB light)

Mirror the colour a Philips Ambilight TV derives from its screen onto any
colour-capable light. Because the TV computes the colour, this works for **any
on-screen source** — a games console, any HDMI input — not just media with
metadata. Add a TV first via the config flow (Settings → Devices & Services →
Fibbers Bridge → *Philips Ambilight TV*, then confirm the PIN it shows). The TV's
config-entry id is the `entry_id` used below.

### Services

`fibbers_bridge.ambilight_start`

| Field | Type | Req | Default | Notes |
| --- | --- | --- | --- | --- |
| `entry_id` | string | ✓ | — | a paired Philips TV config entry |
| `target` | entity_id | ✓ | — | an RGB-capable `light.*` |
| `rate` | int | | 6 | 1–20 Hz |
| `mode` | enum | | `processed` | `processed` \| `measured` |

`fibbers_bridge.ambilight_stop` — `{ target: entity_id }`

`fibbers_bridge.ambilight_probe` — `{ entry_id, mode? }`, **returns a response**:
`{ ok, color: [r,g,b] | null, topology, raw, host, name, mode }`.

### Websocket commands (custom cards)

- `fibbers_bridge/ambilight_subscribe` — `{ target?: entity_id }`. A subscription:
  emits an event per colour update; the current snapshot is replayed immediately
  on subscribe. Each event:
  ```js
  { target, source, source_name, rgb: [r,g,b] | null, active, available,
    health: { sent, errors, last_error } }
  ```
- `fibbers_bridge/ambilight_sources` → `{ sources: [{ entry_id, name, host, available }] }`

```js
const unsub = await hass.connection.subscribeMessage(
  (evt) => { /* evt.rgb → paint your visualiser */ },
  { type: "fibbers_bridge/ambilight_subscribe", target: "light.tv_strip" },
);
```

Runtime errors: an unknown/un-paired source, or a target that can't accept an
`rgb_color`, raise `ServiceValidationError` with a user-facing message.

---

## TV capability probe

`fibbers_bridge.tv_probe_settings` — `{ entry_id, include_raw? }`, **returns a
response**. Read-only: it changes nothing on the TV.

Philips advertises what its API serves in `system.featuring.jsonfeatures`, and
`ha-philipsjs` gates most calls on that. Titan OS sets (`os_type: "Linux"`, 2023+)
publish a much thinner list than the Android ones — usually no `menuitems` (the
settings tree behind picture style, brightness and contrast) and no `ambilight`.
Philips has form for serving endpoints it doesn't advertise, so this probe ignores
the advertisement and asks the TV directly.

The value is in the status codes, which `getReq` otherwise collapses to `None`:

| `verdict` | Status | Means |
| --- | --- | --- |
| `available` | 200 | present, possibly unadvertised — usable via the library's `force=True` |
| `not_implemented` | 404 | this firmware genuinely lacks it |
| `forbidden` | 401/403 | refused. 401 is a pairing problem; Titan OS answers 403 for paths it doesn't implement ([TITANOS.md](TITANOS.md)) |
| `unreachable` | — | no answer; TV asleep or off the network |

```jsonc
{
  "host": "192.168.1.159", "name": "43PUS7608/12", "os_type": "Linux",
  "advertised": { "jsonfeatures": { ... }, "systemfeatures": { ... } },
  "menuitems_advertised": false,
  "endpoints": {
    "menuitems/settings/structure": {
      "status": 404, "verdict": "not_implemented",
      "purpose": "Settings tree — picture style/profile, brightness, contrast, colour"
    }
    // ambilight/supportedstyles, ambilight/currentconfiguration, ambilight/power,
    // ambilight/topology, screenshot, applications
  },
  "settings_available": false,
  "settings_nodes": 0,
  "settings_nodes_sample": [],   // { node_id, type, context, string_id }, capped at 25
  "summary": "This firmware does not implement the settings tree (404). ..."
}
```

A node in `settings_nodes_sample` is what `menuitems/settings/current` reads and
`menuitems/settings/update` writes — so a non-empty list is the green light for
building brightness/picture-profile control. Pass `include_raw: true` for the
complete tree (large).

Where the node ids come from, and why Titan OS lies about them:
[`docs/TITANOS.md`](TITANOS.md).

---

## TV settings (Ambilight brightness, styles, ambisleep)

Read and write a paired TV's settings tree without hardcoding node ids. Titan OS
serves Ambilight settings but not picture ones — see [`docs/TITANOS.md`](TITANOS.md).

`fibbers_bridge.tv_settings_list` / `fibbers_bridge/tv_settings_list` —
`{ entry_id, refresh? }`, **returns a response**. One call renders a card: labels
and ranges from the structure, values and availability merged in from current.

```jsonc
{
  "host": "192.168.1.159", "name": "43PUS7608/12", "version": 4,
  "ambilight": { "power": "On", "leds": 0 },   // leds 0 = no strip attached
  "controls": [
    { "node_id": 710, "kind": "slider", "context": "ambilight_brightness",
      "parent_context": "ambilight_advanced", "min": 0, "max": 100, "step": 1,
      "value": 40, "controllable": true, "available": true },
    { "node_id": 320, "kind": "enum", "context": "ambilight_follow_video",
      "parent_context": "ambilight_style",
      "options": [ { "enum_id": 1, "string_id": "...", "controllable": true } ],
      "value": 1 }
  ],
  "groups": ["ambilight_style", "ambilight_advanced", "ambisleep"]
}
```

`kind` is one of `slider | enum | colors | multi_slider` (the last read-only). A node missing from the current read still ships with `value: null`,
`available: false`.

`fibbers_bridge.tv_settings_get` / `fibbers_bridge/tv_settings_get` — `{ entry_id, node_ids: [int] }` → `{ nodes: [...] }`.

`fibbers_bridge.tv_settings_set` / `fibbers_bridge/tv_settings_set` — `{ entry_id, node_id, value? , data? }`,
**returns** `{ node_id, changed, before, after, note }`. The TV answers OK to
writes it ignores, so trust **`changed`**, not the call — a card must revert an
optimistic update when `changed` is false.

A control the read never returned is marked `read_failed: true` (distinct from the
TV reporting `available: false`).

`fibbers_bridge.tv_settings_sweep` — `{ entry_id, start, end, step? }`, **returns**
`{ scanned, found: [{ node_id, string_id, controllable, value }] }`. A diagnostic
that reads a range of ids to find nodes the structure omits; a few hundred requests,
so run it by hand, not from a dashboard. Admin only; ids 0–100000, at most 2000 per
sweep.

Bodies are parsed by content type, not size: JSON up to 1 MB is parsed and mined
for node ids, non-JSON never is. A parsed body over 4 KB is dropped from the
response and flagged `json_omitted: true` — it still counts towards
`settings_nodes`.

---

## Remote key sequences

`fibbers_bridge.tv_send_keys` — `{ entry_id, keys, delay_ms?, settle_ms?, anchor? }`,
response **optional** → `{ elapsed_ms, transport, results: [{ key, status, elapsed_ms }] }`.
Runs the whole sequence server-side with fixed timing. A key is a name or
`{ key, repeat, settle_ms, delay_ms }`; `{ select: { direction, index, length, margin } }`
addresses list item *N* by saturate-then-step; `anchor: "home"` prepends
Back×3 → Home. Sent via the core `philips_js` remote where present, else the
bridge's paired client.

Limits: waits 0–10000 ms, `repeat` and `length + margin` at most 100, and at most
500 key presses once expanded.

`fibbers_bridge.tv_macro` — `{ entry_id, macro, args? }` and
`fibbers_bridge.tv_macro_list` — `{ entry_id }` → `{ macros: [{ name, description,
args, verified }] }`. Macros live at `macros/<os_type>/<model-glob>.yaml`,
overridable at `config/fibbers_bridge/macros/`. Node ids and the Titan OS
behaviour behind them: [`docs/TITANOS.md`](TITANOS.md).

**A macro/sequence reports what was *sent*, never what the TV now *is*** — Titan OS
gives no feedback.

## Probe journal

A probe is any stimulus plus what a human saw. Firing and recording are one action
so an observation is never lost.

- `probe_notebook_create` / `_list` / `_delete` — manage notebooks (Store-backed).
- `probe_fire` — `{ notebook, kind, entry_id?, target?, stimulus }` (kind:
  `remote_key` | `service` | `http`) → the recorded entry.
- `probe_annotate` — `{ notebook, id?, observation?, outcome?, tags? }` (no id →
  the most recent entry).
- `probe_note` — `{ notebook, text }`.
- `probe_export` — `{ notebook }` → `{ markdown }`.
- `probe_promote` — `{ notebook, name, entry_ids?, args? }` → `{ path, yaml }`.
  `name` is 1–64 of `a-z 0-9 _ -` and becomes `config/fibbers_bridge/macros/<name>.yaml`.

`probe_fire`, `probe_promote` and `probe_notebook_delete` are admin only (a fired
`service` stimulus runs as the caller), as are the `probe_fire` / `probe_annotate`
websocket commands.

Websocket: `fibbers_bridge/probe_subscribe` (`{ notebook }` → streams entries,
replays existing on subscribe; an unknown notebook is `not_found`), `probe_fire`, and
`probe_annotate`, which takes `entry_id` instead of `id` (the websocket envelope owns `id`).

Entry: `{ id, ts, kind, target, stimulus, elapsed_ms, observation, outcome, tags }`.

## Bank and household

Setup, options and how the numbers are worked out: [BANKING.md](BANKING.md).

Amounts are numbers rounded to cents in the account's currency, dates ISO strings
(`YYYY-MM-DD`), account numbers always masked (`NL..1234`, `···1234`,
`X ···· 2222`). Every name, number and id in the examples is made up.

### Sensors

Per bank entry (a second bank's fixed ids get `_2`):

| Entity | State | Attributes |
| --- | --- | --- |
| `sensor.<bank>_<account>_balance` | booked balance of one account | `account_type`, `recent_transactions` |
| `sensor.bank_extra_inkomen` | extra income since setup (only goes up); an account two banks link counts at the one added first | — |
| `sensor.bank_next_payday` | this person's next payday (date) | `period_start`, `period_days`, `day`, `days_left`, `employer`, `override`, `late`, `from_salary` |
| `sensor.<bank>_last_sync` | when the bank last answered (diagnostic), also when that brought nothing new | `last_error`, `needs_approval` (true when the bank refused this connection or access ends within 7 days, until someone approved again; a refused application key alone doesn't count, as approving doesn't solve that), `new_payments` (how many the last read brought), `reads_used` (reads today, of the account read most), `reads_per_day` (what banks allow), `bank`, `person` (null without a name) |
| `sensor.<bank>_<account>_reads_today` | reads of that account today (diagnostic) | — |
| `sensor.<bank>_bank_access_ends` | end of the bank consent (diagnostic) | — |

On the Household entry, once:

| Entity | State | Attributes |
| --- | --- | --- |
| `sensor.household_day_budget` | left to spend today | [day budget](#day-budget) |
| `sensor.household_money_health` | `good` \| `almost` \| `attention` | `signals`, `advice`, see [keys](#keys-and-params) |
| `number.household_save_this_period` | still to save this period; set it to choose another amount. Unavailable without a goal | — |
| `button.household_use_the_calculated_amount` | goes back to the calculated amount | — |
| `sensor.household_savings` | savings balance | [savings](#savings) |
| `sensor.bank_<category>_periode` | spent in that category this pay period, every bank, refunds subtracted | `transactions`, `period_start`, `period_end` |

List and dict attributes are kept out of the recorder. Cards refresh their
queries when `sensor.<bank>_last_sync` or `sensor.household_day_budget` changes.

#### Transaction item

One shape for `recent_transactions`, `fibbers_bridge/transactions` and
`bank_transactions`:

```json
{
  "id": "3f9c2a71d04be815",
  "date": "2026-11-27",
  "time": "14:32",
  "booked": "2026-11-30",
  "amount": -10.0,
  "currency": "EUR",
  "description": "Example Shop SOMETOWN NL..4300",
  "counterparty": "Example Shop",
  "title": "Example Shop",
  "note": null,
  "detail": null,
  "method": "card",
  "category": "winkelen",
  "category_label": "Shopping",
  "category_source": "rule",
  "kind": "expense",
  "income": null,
  "transfer_account": null,
  "pending": false,
  "account": "Person A"
}
```

| Field | |
| --- | --- |
| `id` | stable and unique per transaction (16 hex characters, made from the account and the bank's reference), for paging, keys and `set_category` |
| `date`, `time` | the day it was made, and the time (`HH:MM`) on that day or null; see [which date](#which-date) |
| `booked` | the day the bank booked it, always there |
| `amount` | signed: negative is money out |
| `currency` | the account's |
| `description` | the bank's text with every IBAN masked to country and last 4, savings numbers masked (`X ···· 2222`), and card numbers, terminal ids and transaction references removed |
| `counterparty` | always filled. An own account: its name (`Joint`, `Person A`, `Savings X`). A payment request (Tikkie, bunq, …): the person who sent it (`Alex`). Otherwise the shop without processor prefix, city, country code or terminal tail (`SumUp *Example Shop SOMETOWN NL` → `Example Shop`); `?` when the bank gives nothing usable |
| `title` | `counterparty` cut to at most 40 characters (ending in `…`) |
| `note` | what somebody wrote with a payment request, masked and without the bank's labels and references; null otherwise |
| `detail` | what the bank says about it, short; see [detail and method](#detail-and-method). Null when nothing worth reading is left |
| `method` | `card`, `debit`, `request` or `transfer` when the bank says so; null otherwise |
| `category` | for `expense` and `reimbursement`: the category key; null otherwise |
| `category_label` | the category's name as the household has it (the category subentry's title); null without a category |
| `category_source` | `rule` (the rules or the MCC code decided) or `override` (set with `set_category`); null without a category |
| `kind` | `expense`, `income`, `transfer` or `reimbursement` |
| `income` | for `income`: `salary`, `allowance` or `extra`, which an expense claim is too, also from the employer; null otherwise |
| `transfer_account` | for `transfer`: the own account on the other side, by name; null when the bridge can't name it |
| `pending` | always `false`: only booked transactions are kept |
| `account` | the account it's on, named the same way |

`expense` is spending and refunds (a refund has a positive `amount`).
`transfer` is between the household's own accounts, never spending or income.
`income` is salaries, allowances and extra income. `reimbursement` is money in
whose text matches a category but isn't a refund (a friend paying their share):
it has a category but isn't taken off that category's spending.

`bank_query` and `bank_transactions`' filters use the finer internal kinds:

| Internal kind | Item `kind` |
| --- | --- |
| `spend`, `refund` | `expense` |
| `reimbursement` | `reimbursement` |
| `own`, `savings` | `transfer` |
| `salary`, `extra_income` | `income` |

#### Detail and method

`method` is only what the bank's text says, never a guess:

| `method` | When |
| --- | --- |
| `request` | a payment request (Tikkie, bunq, …) |
| `card` | the text has no name label, and a country code, a masked card number or a phone wallet is in it or the payment has a merchant category code |
| `debit` | the text names a mandate or a direct debit |
| `transfer` | the text says it's a SEPA transfer |

`detail` is at most 80 characters, cut at a word with `…`:

- Of a card payment always null. Of a payment request the text that was written with it,
  cleaned like any other; one that needs no cleaning stays, however short.
- The text behind the bank's label for the description, up to the next label. Without
  that label the text up to the first one.
- The line of a monthly allowance from the tax office becomes "Voorschot zorgtoeslag jan. 2031".
- Without the title, the bank's own name, account numbers, "Betaling van <name> <account>" in
  front, and references: words that mix letters and digits, and long numbers, with a label
  like "Klantnummer" in front of them. A text without labels also loses the day and time of
  the payment, but a period keeps both its days.
- Without the savings account a move is to or from, as the household's *Savings account
  pattern* finds it, and the "naar" or "from" before it.
- What is left has a word of at least four letters or a date in it, else `detail` is null.
  Small words like "naar" and "from" don't count, but stay when there is more. Only words
  of the title are null too.

A payment at a shop that doesn't look like a card payment can show the shop's place. What
`description` masks, `detail` masks too.

#### Which date

A bank books a card payment a day or more after it was made. `date` is the day it was
made: from the bank's own field, else from a date with a time in the description, up to
seven days before the booking. When neither says so, `date` is the booking date and
`time` null. A salary or an allowance has a time only when it was made on the day it was booked. A direct debit is always on its booking date.

| By the day it was made | By the booking date |
| --- | --- |
| spending per day, today, the days since payday, the plan, the pace and the usual day | the start of a pay period, salaries and allowances |
| months, pay periods and categories, `left`, reimbursements, savings per month | fixed costs, and whether they are paid |
| refunds and the questions about a one-off or a shop | an account's balance |
| lists, their order, `start_date`, `end_date`, `before` and every `range` | |

- The money at the start of today is the booked balance plus the booked payments made today.
- A payment made before payday and booked after it belongs to the period before. In
  `calculation` it's in no line, so it lowers `opening`: that money was spent already.
- A payment that comes in late changes the day it was made: `insights.days`, `streak`,
  `plan`, the weeks and the months are worked out from the payments each time. Only a kept
  budget stays what it was.

#### `recent_transactions`

On every balance sensor: the newest 25 items of that account, newest first,
`description` and `note` cut at 100 characters.

```json
{
  "account_type": "CACC",
  "recent_transactions": [
    {"id": "9a1e44c0b2d37f60", "date": "2026-11-29", "time": null, "booked": "2026-11-29", "amount": -37.45, "currency": "EUR",
     "description": "", "counterparty": "Example Market", "title": "Example Market", "note": null,
     "category": "boodschappen", "category_label": "Groceries", "category_source": "rule",
     "kind": "expense", "transfer_account": null, "pending": false, "account": "Joint"},
    {"id": "c07d5e2a91f84b36", "date": "2026-11-27", "time": null, "booked": "2026-11-27", "amount": 100.0, "currency": "EUR",
     "description": "To joint", "counterparty": "Person A", "title": "Person A", "note": null,
     "category": null, "category_label": null, "category_source": null,
     "kind": "transfer", "transfer_account": "Person A", "pending": false, "account": "Joint"}
  ]
}
```

#### Category sensors

`sensor.bank_<category>_periode`: one per category of the household, over every
bank. `transactions` is `[{date, amount, shop, kind, account}]`: spending
positive, refunds negative, `kind` always `"expense"`, `shop` masked, `account`
the account's name. `period_start` / `period_end` are the household's pay period,
the same as the day budget's `period`.

```json
{"date": "2026-11-29", "amount": 37.45, "shop": "Example Market 0042", "kind": "expense", "account": "Joint"}
```

#### Day budget

`sensor.household_day_budget`: the state is `today.left`.

| Attribute | |
| --- | --- |
| `today` | `{date, budget, spent, left, holiday}`; `spent` has the payments made today that are in already, and what a later read of today found gone from the balance |
| `yesterday` | `{date, spent, budget}`, `budget` null when it isn't known. Null until yesterday is complete, see `reported_until` |
| `reported_until` | the last day that is complete at every bank, see [when a day is complete](BANKING.md#when-a-day-is-complete). In the morning that is two days ago. Null while a bank isn't loaded or an account was never read |
| `unbooked` | `{total, today, accounts: [{account, amount, entity}]}`: spent and not booked yet, below. Null while that isn't known |
| `tomorrow` | `{date, budget, note_key, note_params, holiday}` |
| `week_from_tomorrow` | `{start, end, total, days: [{date, budget, note_key, note_params, holiday}]}`, seven days, budgets only |
| `this_week` | Monday to Sunday of this week, below |
| `last_week` | Monday to Sunday of the week before, below |
| `period` | `{start, end, day_index, days_total}` |
| `next_income` | `{date, person, amount}` or null |
| `explanation_key`, `explanation_params` | how today's budget is worked out, see [keys](#keys-and-params) |
| `period_flow` | until the period ends: `{until, days, bills, to_savings, free}`. `bills` is still to pay, `to_savings` still to save this period, `free` what is left to spend now: `calculation.remaining − today.spent`, below zero when more goes out than comes in. Null while no income is known |
| `calculation` | how today's budget comes about, as one sum, below. Null while no income is known |
| `saving` | what this period still saves, below. Null without a goal |
| `insights` | how it is going, below. Null while there are no payments |
| `income_check` | an income that may be a salary, below. Null when there is none |
| `next_period` | a normal pay period, the next one: `{start, end, days, income, bills, to_savings, free, per_day}`, with a month of fixed costs and a payday's savings; null when it isn't known |
| `usual_per_day` | what a day usually costs: spending without fixed costs and one-offs over the last four full pay periods; null with fewer than two |
| `lasts_until` | the last day `period_flow.free` covers at that pace, the period's last day at most. Null when it doesn't cover today, and without `usual_per_day` |
| `below_usual` | true when today's budget is under 60% of `usual_per_day` |
| `currency` | the accounts' currency |
| `incomes` | `[{person, kind, last_date, last_amount, next_date, amount, expected, late, name}]` |
| `fixed_costs` | one row per fixed cost, below |
| `fixed_costs_due` | every expected fixed-cost payment this period, below |
| `fixed_costs_summary` | counts and totals per status, below |

**`unbooked`**: what left the current accounts and isn't on a statement yet, see
[paid, not booked yet](BANKING.md#paid-not-booked-yet).

```json
{"total": 57.0, "today": 37.0, "accounts": [{"account": "Joint", "amount": 57.0, "entity": "sensor.example_bank_joint_balance"}]}
```

- `today` is in `today.spent` already. The rest is of a day before, or of a day nobody knows.
- The days in `this_week`, `last_week` and `insights` have what is known to be theirs.
- It has no shop and no category: it's in no payment list, category, month or pay period.
- `accounts` has only those with something open; `entity` is the account's balance sensor.

**`calculation`**: from what comes in this period to the amount per day.

```json
{
  "since": "2026-12-18", "until": "2027-01-24", "days": 34,
  "next_payday": {"date": "2027-01-25", "person": "Person A"},
  "lines": [
    {"key": "salary", "section": "in", "person": "Person A", "name": null, "amount": 3000.0, "done": 3000.0, "expected": 0.0,
     "done_on": "2026-12-18", "expected_on": null, "late": false},
    {"key": "fixed_costs", "section": "out", "person": null, "name": null, "amount": -135.0, "done": -25.0, "expected": -110.0,
     "done_on": "2026-12-19", "expected_on": "2027-01-15", "late": false}
  ],
  "total_in": 3100.0, "total_out": -1190.0, "remaining": 1910.0,
  "parts": [{"start": "2026-12-22", "end": "2027-01-24", "days": 34, "per_day": 56.18, "income": null}]
}
```

(Two of its lines shown.)

- Amounts are signed: money in positive, money out negative. `amount = done +
  expected`, `done_on` is the last payment, `expected_on` the next one, `late` true
  when an expected one is overdue. A line without anything is left out.
- The lines, in this order: `salary` (per person), `allowance` (per person, `name`
  its key), `other_income` (extra income and reimbursements), `opening`, then `rent`
  (fixed costs paid in the category `wonen`), `fixed_costs`, `set_aside`, `savings`, `spent`, `unbooked`
  (paid this period and not booked yet, without today's: that is in `today.spent`) and
  `own_accounts` (net to and from own accounts outside the balance, such as another
  savings account).
- `set_aside` is the savings account [set aside for fixed costs](BANKING.md#set-aside-for-fixed-costs):
  `name` is what it's called and `for` is `rent` or `fixed_costs` (only this line has `for`). `done` is
  what moved to it and back this period, `expected` what it covers of the unpaid costs, positive,
  with `expected_on` the first of those. The costs themselves are whole in `rent` and `fixed_costs`. With
  all of the rent in it the line is 0 and still there:
  `{"key": "set_aside", "name": "Buffer", "for": "rent", "done": -845.0, "expected": 845.0, "amount": 0.0, …}`.
  Money in it can't be spent before an income: the days until then share what is on the current accounts,
  and can get less, while what there is until payday stays the same.
- `opening` is what was on the current accounts when the period started: today's
  balance less every payment since. While `unbooked` is null, a payment the bank already took
  off the balance but doesn't list yet is in it until it shows; so is one made before the period and
  booked in it.
- `remaining = total_in + total_out` is what is free from the start of today, so
  `spent` stops at yesterday: `remaining − today.spent = period_flow.free`.
- `parts` are the days that share one budget; the first one's `per_day` is
  `today.budget`. One part: `remaining / days`. More than one when a later income
  can't be spent before it's in: `income` (`{date, kind, person, name, amount}`) is
  the one that raises the part after it. Don't divide `remaining` yourself then.

**`saving`**: the amount still to move to savings this period, calculated or chosen.

```json
{
  "amount": 350.0, "calculated": 350.0, "chosen": false, "most": 1106.9, "shortfall": 0.0,
  "saved": 250.0, "date": "2031-03-07", "per_payday": 600.0, "paydays_left": 7, "goal_date": "2031-09-30",
  "number": "number.household_save_this_period", "reset": "button.household_use_the_calculated_amount"
}
```

- `amount` is what every other number uses: the day budget, `period_flow`,
  `calculation`, `next_period`, the savings sensor, `bank_budget` and the advice.
- `saved` is net into savings this period, `date` when `amount` can go: the day of the
  first income still to come this period, else today.
- `most` can be saved with every bill still paid on its day, each income counted from
  the day it's in. `shortfall` is how far `amount` takes the current accounts below
  zero.
- `number` sets the amount (0 too), `reset` goes back to `calculated`. What is kept is
  `saved + amount`: money moved after that comes off `amount`, a withdrawal goes on
  top. The next pay period starts with the amount of its payday, else the calculated one.

**`insights`**: the days since payday next to the plan, what goes well and what to watch.

```json
{
  "per_day": 80.0,
  "plan": {"per_day": 60.0, "days": 10, "planned": 600.0, "spent": 630.0, "difference": -30.0},
  "days": [{"date": "2031-03-02", "spent": 39.6, "known": true, "within": true}],
  "streak": 2,
  "good": [
    {"kind": "less_per_day", "params": {"amount": -17.0, "per_day": 63.0, "usual": 80.0}, "opens": "progress"},
    {"kind": "saved_month", "params": {"amount": 250.0, "month": "2031-03"}, "opens": "savings"}
  ],
  "watch": [
    {"kind": "late", "params": {"name": "Example Telecom", "days": 5, "amount": 24.0}, "opens": "bills"},
    {"kind": "taken", "params": {"amount": 200.0, "count": 2}, "opens": "savings"}
  ]
}
```

- `per_day` is `usual_per_day`, what a day usually costs. It isn't what the days are
  held against: that is `plan.per_day`.
- `plan.per_day` is what is left to spend at the start of today plus what was spent
  since the period started, over all days of the period (never below 0). `days` are the
  full days since the period started that every bank reported, `planned = per_day ×
  days`, `spent` what they cost and `difference = planned − spent`, below zero when over.
  `plan` is null on payday itself, until the first full day is reported and while no
  income is known.
- `days` are the full days since the period started, the last seven at most, oldest
  first; empty on payday. `known` is false until every bank was read after that day.
  `within` compares `spent` with the plan in whole euros; null when the day isn't known
  or there is no plan.
- `streak` counts the days back from yesterday that were within the plan, to the
  period's start; a day that isn't known neither counts nor ends it. It can pass seven.
- `good` and `watch` have at most two lines, in this order; `questions` comes as an extra
  last one, so `watch` has three at most. `opens` says what the line is about:

| Kind | Params | When |
| --- | --- | --- |
| `less_per_day` | `amount` (below 0), `per_day`, `usual` | a day since payday costs at least 10% less than a usual one. Can be there while over the plan |
| `streak` | `count` | three days or more within the plan, and not over it in total |
| `saved_month` | `amount`, `month` | net saved this calendar month, withdrawals counted, is above 0 |
| `month_less` | `category`, `label`, `month`, `start`, `end`, `amount` (below 0) | the first seven days of a month: the category furthest below usual in the month before |
| `late` | `name`, `days`, `amount` | a late bill, the oldest first |
| `bills_short` | `amount`, `date` (payday) | a bill comes before the money for it |
| `taken` | `amount`, `count` | taken out of savings since the period started, and in how many times |
| `month_more` | as `month_less`, `amount` above 0 | without fixed costs, a category is at least 50 and 25% above the average of the same first days of earlier months |
| `questions` | `count` | the open [`questions`](#questions--bank_questions) |

One-offs (*Eenmalig*) are never above or below usual.

**`income_check`**: `{question, person}` while an income that may be that person's salary
waits for an answer, else null. The period and every budget can change with the answer,
so don't call them certain until then.

**`holiday`** is the public holiday's name or null, on `today` and every other day,
also when `note_key` says something else.

**`this_week`**: days before today have the budget that applied then, today and
later the plan's. `spent` is null for days ahead; `left = total − spent`.
`budget_source` is `kept`, `reconstructed` (rebuilt from the transactions up to
that day) or `plan` (today and later). A kept budget becomes a reconstructed one when
the period, an income, an account's role or a fixed cost changes.

```json
{
  "start": "2026-11-30", "end": "2026-12-06",
  "total": 118.6, "spent": 41.2, "left": 77.4, "days_over": 1,
  "days": [
    {"date": "2026-11-30", "budget": 18.4, "spent": 23.9, "note_key": "normal", "note_params": {}, "budget_source": "kept"},
    {"date": "2026-12-03", "budget": 16.1, "spent": null, "note_key": "income_expected", "note_params": {"person": "Person B"}, "budget_source": "plan"}
  ]
}
```

(`days` always has seven entries; shortened here.) `this_week.total` and
`week_from_tomorrow.total` differ by design: one is the calendar week, the other
the seven days from tomorrow.

**`last_week`**: against the budget each day had.

```json
{
  "start": "2026-11-23", "end": "2026-11-29",
  "spent": 162.4, "budget": 131.6, "left": -8.4, "avg_per_day": 23.2, "days_over": 3,
  "days_compared": 6, "days_kept": 5, "spent_budgeted": 140.0, "days_without_budget": 1, "spent_without_budget": 22.4,
  "days": [
    {"date": "2026-11-23", "spent": 31.8, "budget": 17.9, "budget_source": "reconstructed", "no_money": false},
    {"date": "2026-11-28", "spent": 22.4, "budget": 0.0, "budget_source": "kept", "no_money": true}
  ]
}
```

A day with no money left has budget `0` and `no_money: true`; a day whose budget
isn't known has `null`. Neither is compared. `days_compared` counts the other
days, `budget` sums their budgets, `spent_budgeted` is the spending on them and
`left = budget − spent_budgeted` (negative is over; null with no days to compare).
`days_over` counts only those days (in `this_week` too) and `days_without_budget`
the rest of the week. `days_kept` is how many of the compared days have
`budget_source: kept`, a budget that was shown on the day; a `reconstructed` one is
worked out afterwards and changes with the rules. `spent` and `avg_per_day` are over all seven days: don't set
`spent` against `budget`, and only speak of the whole week when `days_compared`
is 7.

**`incomes`**: every salary and allowance. `kind` is `salary` or `allowance`;
`name` is the detected allowance's key (`zorgtoeslag`, `huurtoeslag`,
`kinderopvangtoeslag`, `kindgebonden_budget`, `voorlopige_teruggaaf`, `toeslag`),
null for salaries and configured allowances; `person` is the partner or the joint
account's name. `amount` is what's expected next, by the bank's *Expected amount*
option; it differs from `last_amount` with the median, or after a back payment.
`expected` is true while it hasn't arrived for this `next_date`; `late` once that day has
passed.

```json
[
  {"person": "Person A", "kind": "salary", "last_date": "2026-11-25", "last_amount": 2600.0,
   "next_date": "2026-12-18", "amount": 2600.0, "expected": true, "late": false, "name": null},
  {"person": "Joint", "kind": "allowance", "last_date": "2026-11-19", "last_amount": 98.0,
   "next_date": "2026-12-18", "amount": 98.0, "expected": true, "late": false, "name": "zorgtoeslag"}
]
```

**Fixed costs.** `fixed_costs_due`, `fixed_costs_summary`, the day budget and
money health all read one schedule: every expected payment of every fixed cost
in the pay period. Use `fixed_costs_summary` for "N still to pay" and "keep X
aside"; don't add up `fixed_costs`.

```json
{
  "fixed_costs_due": [
    {"name": "Example Telecom", "owner": "Person A", "due_date": "2026-12-19", "amount": 25.0,
     "status": "paid", "paid_on": "2026-12-19", "days_late": 0, "amount_changed": false, "due_month": "2026-12", "group": null, "rent": false, "set_aside": null},
    {"name": "Example Shop", "owner": null, "due_date": "2027-01-02", "amount": 10.0,
     "status": "open", "paid_on": null, "days_late": 0, "amount_changed": false, "due_month": "2027-01", "group": null, "rent": false, "set_aside": null}
  ],
  "fixed_costs_summary": {
    "paid": {"count": 1, "total": 25.0},
    "open": {"count": 1, "total": 10.0},
    "late": {"count": 0, "total": 0.0},
    "to_keep": 10.0
  }
}
```

`set_aside` is what is ready for an unpaid cost in the account set aside for it, or null:
`{account, amount, all, group_amount, group_all, group_count}`. `all` is true when that is the whole
cost. The `group_…` ones are the same for the unpaid costs of its `group` together, such as a rent in
two parts, and `group_count` is how many those are. The amounts and the summary stay whole.

- `status` is `paid`, `open` or `late` (more than 3 days past the expected day
  without a payment; `days_late` counts the days). A debit of the same
  counterparty up to 20 days off, for up to 30% more or less, pays it, with
  `amount_changed: true` and `amount` what was paid.
- `owner` is the person whose account pays it, null for the joint account.
- `due_month` is the month a payment is for.
- `group` says which bills belong together, by the category they are paid in: `rent`
  (`wonen`), `bank_fees` (`bankkosten`) or null.
- `rent` is true for the fixed costs in the `rent` line of `calculation`.
- `to_keep` is open plus late.
- `fixed_costs` has one row per cost: `{name, owner, day, amount, status,
  due_date, paid_on, days_late, last_paid, due_month}`. Its status and dates are
  its first unpaid payment's this period, else its last paid one's; `due_month`
  is the month `last_paid` was for.

#### Savings

`sensor.household_savings`: the state is the savings balance.

| Attribute | |
| --- | --- |
| `balance_source` | `bank`: the balance of the linked savings accounts. `transfers`: worked out from the transfers and *Savings on a date*, so without interest |
| `goal`, `goal_date`, `progress_pct` | the goal; null without one |
| `needed_this_period` | still to save before the next payday; the day budget keeps it aside (`period_flow.to_savings`) |
| `needed_per_payday`, `paydays_left` | what each of the main earner's paydays after this period adds, up to the goal date, when none has an amount of its own |
| `next_payday_amount` | what the next payday adds: its own amount, else the share (`next_period.to_savings`) |
| `share_per_payday` | what each payday without an amount of its own adds; null when they all have one |
| `plan_end`, `plan_short` | where the plan ends on the goal date, and how far below the goal that is |
| `unplaced` | `[{date, amount, reason}]`: amounts that are kept and don't count. `reason` is `after_goal`, `no_goal` (also without a savings balance) or `no_payday` (no payday within 14 days of `date`, or another amount is nearer to it) |
| `projected_at_goal_date`, `shortfall` | where the average of the last six months ends on the goal date, and how far that is from the goal |
| `avg_per_payday` | net (in − out) of the last six complete months / 6 |
| `paydays_remaining` | `[{date, person}]`, the paydays `paydays_left` counts |
| `total_in`, `total_out` | everything into and out of savings, as far as the history reaches |
| `withdrawn_this_month` | out of savings this calendar month |
| `first_deposit_date`, `last_withdrawal` | or null |
| `months` | `[{month, in, out, times_out, net, balance}]`, twelve, oldest first; `times_out` is how many times something was taken out |
| `plan` | `[{date, amount, done, after}]`: what this period put in (one `done` entry), what it still saves, then each payday. `after` is the savings then; the last one is `plan_end`, the goal unless the amounts chosen are too low or too high for it. A payday also has `chosen` (it has an amount of its own) and `short`: what its amount is above what a normal period has after its fixed costs, null while no income is known. The `done` entry has the day of the largest deposit and `taken_out`, what was taken out again; without a deposit its `amount` is the net and `taken_out` 0. Empty without a goal |
| `outlook` | where the savings end at the pace of the spending, below. Null without a goal |
| `moves` | `[{date, amount, to, account, from, entity}]`: what to move next, soonest first, below |

These hold, up to a cent per payday:

```text
projected_at_goal_date = state + paydays_left × avg_per_payday
shortfall              = max(0, goal − projected_at_goal_date)
max(0, goal − state)   = needed_this_period + paydays_left × needed_per_payday
```

With amounts of its own `needed_this_period` and the paydays in `plan` add up to
`plan_end − state`.

```json
{
  "goal": 25000, "goal_date": "2027-05-25", "progress_pct": 49.6,
  "needed_this_period": 100.0, "needed_per_payday": 2500.0, "paydays_left": 5,
  "projected_at_goal_date": 18983.35, "shortfall": 6016.65, "avg_per_payday": 1316.67,
  "paydays_remaining": [{"date": "2027-01-25", "person": "Person A"}, {"date": "2027-02-25", "person": "Person A"}],
  "total_in": 14650.0, "total_out": 2250.0, "withdrawn_this_month": 150.0,
  "first_deposit_date": "2026-02-25", "last_withdrawal": "2026-12-04",
  "months": [{"month": "2026-12", "in": 1300.0, "out": 150.0, "times_out": 1, "net": 1150.0, "balance": 12400.0}]
}
```

**`moves`**: the next transfers, to savings and to a current account that can't pay what is
still to come.

```json
[{"date": "2031-03-07", "amount": 350.0, "to": "savings", "account": null, "from": null, "entity": null},
 {"date": "2031-03-16", "amount": 10, "to": "account", "account": "Joint", "from": null, "entity": "sensor.example_bank_joint_balance"}]
```

- `to: "savings"`: the rows of `plan` that aren't done.
- `to: "account"`: a linked current account that goes below 0 before the period ends, at most
  once each. From today's balance go its unpaid fixed costs on their day (a late one today, from the
  account that paid it last; a payment of somebody else's cost at the same company doesn't count) and
  what is still saved this period (from the account the last
  transfer to savings left); an expected income comes in where it last did. On one day the costs
  go first, and a late income doesn't count. `amount` covers the lowest point, rounded up to a
  whole 10; `date` is the day before it first goes below 0, or today.
- `from` is the name of the account set aside for fixed costs, on a move back from it: what it covers of
  the costs, to the account that pays them, the day before and never before today. Costs that fall on
  the same day for the same account are one move. The other moves to an account count those costs as
  paid for that part. It's gone once the money left, also before that is booked. A cost whose
  account isn't known gives no move.
- What is paid and not booked yet is off the balance already, so a bill among it isn't taken
  off again; as much on another account isn't that bill. A transfer that left one own account
  and isn't on the other yet counts as arrived. When all of this period's saving left and isn't
  booked yet, its row isn't here, while `plan` has it until it's booked.
- Everyday spending isn't in it, nor a cost whose account isn't known or linked.
- A payday that saves nothing isn't in it.
- At most 4. Accounts go before savings when there are more, and are never left out. On one day
  the moves from the account set aside come first, then the other ones to an account.
- Without a goal only accounts. Without every bank loaded and every account read, no accounts.

**`outlook`**: the goal at three amounts a day, the same sums as the `what_if` of
[`bank_budget`](#bank_budget).

```json
{
  "status": "almost", "max_per_day": 44,
  "keep_to": {"per_day": 40.0, "projected": 10450.0, "difference": 450.0},
  "pace": {"per_day": 60.0, "projected": 8450.0, "difference": -1550.0, "since": "payday"},
  "usual": {"per_day": 90.0, "projected": 5450.0, "difference": -4550.0},
  "plan": {"per_day": 44.5, "projected": 10000.0, "difference": 0.0},
  "six_months": {"per_payday": 250.0, "projected": 9750.0, "reached_on": "2027-04-25"},
  "habits": {
    "per_payday": 350.0, "reached_on": "2027-03-25", "made": 2, "of": 3,
    "periods": [
      {"start": "2026-10-23", "end": "2026-11-24", "saved": 400.0, "partial": false},
      {"start": "2026-11-25", "end": "2026-12-17", "saved": 300.0, "partial": false},
      {"start": "2026-12-18", "end": "2026-12-20", "saved": 500.0, "partial": true}
    ]
  }
}
```

- `difference = projected − goal`. `max_per_day` is what a day can cost with the savings
  still ending on the goal, in whole euros, rounded down, never below 0.
- `keep_to` is what to spend a day: the lower of `max_per_day` and `today.budget` of
  `sensor.household_day_budget`, never below 0. It's today's budget, not what is left of it,
  so a purchase today doesn't change it. Without a day budget it's `max_per_day`.
- `pace` is what a day cost since payday, once that is three full days (`since:
  "payday"`), before that in the last pay period (`"last_period"`); null when neither is
  known. `usual` is `usual_per_day`, or null. `plan` spends what the plan leaves, so it
  ends on `plan_end`: the goal, unless the amounts chosen are too low or too high for it.
- `status` is `on_track` when the pace ends on the goal or above it, `almost` when it is
  at most 50% above `max_per_day`, else `behind`. Without a pace it's the usual day's,
  else the plan's.
- `six_months` is the longer view: `avg_per_payday`, `projected_at_goal_date`, and the
  payday the goal is reached on at that pace, also after the goal date. `reached_on` is
  null when it already is, or not within fifty years.
- `habits` is what was really saved per **pay period**, the same periods and amounts as the
  savings row of [`spending_table`](#spending_table) with `periods`. `six_months` counts **calendar months**, so
  the two can differ: what is saved from a salary at the end of October is in the October of
  `six_months` and in the period that runs into November here.
  - `periods` has the last eight complete ones and the running one (`partial`, it ends today),
    oldest first. `saved` is what went in less what came out. A period that ended before the
    first deposit isn't in it, nor one the history doesn't have in full.
  - `per_payday` is the average of the complete ones, and `reached_on` the payday the goal is
    reached on when each adds that. Null when it never is, or not within fifty years.
  - `made` is how many saved at least `needed_per_payday`, both in whole euros. `of` is the
    complete ones, and the running one once it made it.
  - Null with fewer than two complete periods and when the goal is reached. In the last period
    before the goal date `needed_per_payday` is 0, so every period that didn't lose money made it.

#### Keys and params

The bridge sends keys and params, never sentences: the card owns the text and
its language.

**`explanation_key`** (day budget). The first that applies wins. Every key but
`no_income_known` has the base params `per_day` (today's budget), `days` (days
at that budget, today included), `date` (the income that raises it, else the
period's last day) and, with an income, `person`.

| Key | When | Extra params |
| --- | --- | --- |
| `no_income_known` | no salary seen yet | none, no base either |
| `over_budget` | spent today is more than today's budget | `over`, `per_day_from_tomorrow` |
| `carried_over` | yesterday's leftover (+) or overspend (−) moves the budget per day by at least a tenth | `amount`, `per_day_change` |
| `holiday` | today is a public holiday | `name` |
| `tight` | today's budget is below *Tight below* | `threshold` |
| `until_income` | the money now has to last until an income | none |
| `until_period_end` | the same budget until the period ends, whatever comes in | none |

```json
{"explanation_key": "over_budget",
 "explanation_params": {"per_day": 16.1, "days": 2, "date": "2026-12-03", "person": "Person B",
                        "over": 4.75, "per_day_from_tomorrow": 11.35}}
```

**`note_key`** (each day in `tomorrow`, `week_from_tomorrow.days`, `this_week.days`):

| Key | Params |
| --- | --- |
| `income_expected` | `person` |
| `tight` | none |
| `holiday` | `name` |
| `normal` | none |

Holiday names come from the holidays package in Home Assistant's language when
the country has it, else in the country's own.

**Signals** (money health `signals`, each `{level, key, params}`, level `ok`,
`warn` or `bad`):

| Key | Params | Level |
| --- | --- | --- |
| `last_week_under` | `amount`, `days_compared` | ok |
| `last_week_over` | `amount`, `days`, `days_compared` | warn; bad over by more than a quarter of the budget |
| `today_over` | `amount` | warn |
| `savings_on_track` | none | ok |
| `savings_behind` | `shortfall` | warn; bad short by more than a quarter of the goal |
| `saving_too_much` | `amount` (chosen to save), `shortfall` | bad: the current accounts can't miss it |
| `fixed_costs_covered` | `amount` (`to_keep`) | ok: every bill can be paid on its day, with the income due by then |
| `fixed_costs_open` | `amount` (`to_keep`), `count` (open plus late payments) | bad: a bill comes before the money for it |
| `budget_below_usual` | `per_day` (today's budget), `usual_per_day`, `date` (`lasts_until`, so it can be null) | warn |
| `income_late` | `person`, `days` | warn; bad after a week |

The week signal, and the advice that follows from it, only look at days whose budget
was kept: `days_compared` is `last_week.days_kept`, `amount` the difference over
those days and `days` how many of them went over. Without such days there's no
signal. It differs from `last_week.left` while that week has reconstructed days.

**Advice** (money health `advice`, two or three `{key, params}`, the largest
amount at stake first):

| Key | Params |
| --- | --- |
| `cover_fixed_costs` | `amount` (how far the bills take the current accounts below zero, at worst), `to_keep` |
| `max_per_day` | `amount`, `date` |
| `save_this_period` | `amount` (`needed_this_period`), `date` (when the first income of this period is in, or today when none is coming) |
| `save_on_payday` | `amount` (`next_payday_amount`), `date` |
| `stop_savings_withdrawals` | `amount` |

**Labels.** Category keys and allowance names are translated by the cards from
the integration's backend translations:

```js
await hass.loadBackendTranslation("selector", "fibbers_bridge");
hass.localize("component.fibbers_bridge.selector.category.options.boodschappen");     // "Groceries"
hass.localize("component.fibbers_bridge.selector.allowance.options.zorgtoeslag");     // "Healthcare allowance"
```

A category the household made itself has no translation: use its label from
`fibbers_bridge/categories` (or `category_label` on a transaction), which is the
category's name as the household has it.

### Services and websocket commands

| Service | Websocket | Who | Returns |
| --- | --- | --- | --- |
| `bank_refresh` | `bank_refresh` | admin | `{results}` (optional for the service) |
| `bank_transactions` | `bank_transactions` | admin | `{transactions, has_more}` |
| `bank_accounts` | `bank_accounts` | admin | `{banks}` |
| `bank_query` | `bank_query` | admin | the query result |
| `bank_periods` | `bank_periods` | admin | `{periods, comparison}` |
| `bank_day_budget` | `bank_day_budget` | admin | the day budget for a date |
| `bank_savings` | `bank_savings` | admin | `{balance, months, withdrawals}` |
| `bank_budget` | `bank_budget` | admin | `{period, goal, what_if}` |
| `bank_preview` | `bank_preview` | any user | the pay period, or a payday, before and after an amount |
| `bank_set_payday_amount` | `set_payday_amount` | who may control *Save this period* | `{date, amount}` (optional for the service) |
| `bank_set_category` | `set_category` | admin | `{id, category}` (optional for the service) |
| `bank_rename_savings_account` | `rename_savings_account` | admin | `{account, name}` (optional for the service) |
| `bank_set_aside` | `set_aside` | admin | `{account, for, balance, date}` (optional for the service) |
| `bank_set_savings_account` | — | admin | nothing |
| `bank_add_rule` | — | admin | nothing |
| `bank_questions` | `questions` | admin | `{questions}` |
| `bank_answer_question` | `answer_question` | admin | `{question, yes}` (optional for the service) |
| — | `transactions` | any user | `{transactions, has_more}` |
| — | `categories` | any user | `{categories}` |
| — | `spending_table` | any user | the table |
| — | `money_flow` | any user | `{since, totals, transactions, has_more}` |
| — | `days` | any user | the days |
| — | `savings_accounts` | any user | `{accounts}` |

Websocket commands are `fibbers_bridge/<name>`, with the service's fields plus the
standard `id`. They read the stored transactions and never call the bank, except
`bank_refresh`. Writes change the household's options or subentries, or the
stored overrides, and apply without a reload.

`entry_id` (a bank's config entry) is optional where it's accepted: without it
every bank counts; with it only that bank's accounts. The household's period,
goal and day budget are the same either way.

#### Errors

- Services raise `ServiceValidationError` with a translated message (the
  `exceptions` in `strings.json`). Their websocket twins send error code
  `fibbers_bridge_error` with the same message.
- An admin-only service called by another user raises `Unauthorized`; the
  websocket command answers `unauthorized`.
- A field out of range is a schema error (`invalid_format` over the websocket).
- `fibbers_bridge/transactions` answers `not_found` for an entity that isn't a
  bridge balance sensor of a loaded bank, or a `before` id that isn't there.

| Key | When |
| --- | --- |
| `no_bank` | no bank entry is loaded (or not the one `entry_id` names) |
| `no_household` | no Household entry, or it has worked nothing out yet |
| `no_account` | `account` isn't a savings account or choice of any bank |
| `no_category` | `category` isn't one of the household's |
| `no_transaction` | no transaction with that id (`set_category`, `before`), or none in this flow |
| `no_question` | no open question with that id |
| `not_yes_or_no` | `answer_question` for a question of kind `category` |
| `bad_query` | a period that isn't known, or a range that ends before it starts |
| `end_before_start` | `end_date` before `start_date` |
| `spend_or_save` | `bank_preview` without `spend` or `save`, or with `payday` and no `save` |
| `no_goal` | `bank_preview` with `save`, or an amount for a payday, and no savings goal or balance |
| `no_payday` | the date isn't one of the paydays up to the goal date |
| `goal_date_past` | `goal_date` isn't after today |
| `too_many_days`, `days_after_today` | `days` for more than 31 days, or with `end` after today |
| `date_out_of_range` | `date` more than 400 days back or 62 ahead |

#### `bank_refresh`

`{entry_id?}`. Read every bank (or one) now, outside the schedule. Counts against
the bank's PSD2 limit of about 4 automatic reads a day, so a bank read less than
an hour ago is skipped and a fifth read of the day is refused.

```js
const { results } = await hass.callWS({ type: "fibbers_bridge/bank_refresh" });
// [{ entry_id: "…", title: "Bank A", status: "skipped_hourly_limit", retry_in_min: 30,
//    message: "Bank A was read less than an hour ago …", reads_today: { "Current account ···0001": 2 } }]
```

`status` is `read` (`message` is a warning for a partial read, or null),
`skipped_hourly_limit` (with `retry_in_min`), `refused` (the bank or Enable
Banking said no: rate limit, consent or key; or it had its 4 reads today) or `error`. `reads_today` counts
each account's reads today, by account name; it resets at midnight.

#### `bank_transactions`

| Field | Type | Default |
| --- | --- | --- |
| `entry_id` | string | every bank |
| `start_date` | date | the pay period's start; all history with a `limit`, `line` or `question` |
| `end_date` | date | today |
| `account` | string | all; an account key, uid or the last digits (at least 4) of its IBAN |
| `limit` | int 1–2000 | every row of the range |
| `before` | date or id | only rows made before that date, or after the row with that `id` |
| `search` | string | all; in the shop or the category's label, any case, or an amount |
| `category` | string | all; a category key |
| `kind` | `expense`, `income`, `transfer`, `reimbursement` | all |
| `question` | an `id` from `questions` | all; else the payments behind it, over all history |
| `line` | a `key` of `calculation.lines`, with that line's `person` and `name` | all; else exactly the payments in it |

→ `{ transactions: [item, …], has_more }`, newest first, items as
[above](#transaction-item). Page back by passing the last row's `id` as `before`.
Each transaction comes back once, also on a joint account that two banks link.

Every filter counts, together with the others. A `search` for `11` finds amounts of
12 and some cents, `12.34` or `12,34` that amount, whatever the sign.

The amounts of the rows of a `line` add up to its `done`: `spent` without paid bills
and without today, `fixed_costs` with a bill at a changed amount. `opening` has no
payments. Leave the dates out, or a line can miss some.

```js
const { transactions } = await hass.callWS({ type: "fibbers_bridge/bank_transactions",
                                             line: "salary", person: "Person A" });
```

```js
const first = await hass.callWS({ type: "fibbers_bridge/bank_transactions", limit: 100 });
const next = await hass.callWS({ type: "fibbers_bridge/bank_transactions", limit: 100,
                                 before: first.transactions.at(-1).id });
```

#### `fibbers_bridge/transactions`

One balance sensor's transactions, a page at a time, newest first. Any logged-in
user.

| Field | | |
| --- | --- | --- |
| `entity_id` | required | a bridge balance sensor |
| `limit` | default 50 | 1–500 |
| `before` | optional | a date (everything before that day) or an item `id` (everything after that item) |
| `kind` | optional | `expense`, `income`, `transfer` or `reimbursement` |
| `search`, `category` | optional | as in `bank_transactions` |

```js
const page = await hass.callWS({
  type: "fibbers_bridge/transactions",
  entity_id: "sensor.bank_a_current_account_0001_balance",
  limit: 50,
});
// → { transactions: [item, …], has_more: true }
```

History reaches as far back as the bank gave (up to 400 days on the first read).

#### `fibbers_bridge/days`

What past days spent and on what, next to the plan. Any logged-in user. It reads no bank and
works nothing out again.

`{start, end}`, both included, at most 31 days, `end` not after today.

```js
const { days } = await hass.callWS({ type: "fibbers_bridge/days", start: "2031-02-24", end: "2031-03-02" });
// → { days: [{ date: "2031-02-24", spent: 91.45, complete: true, budget: 60.17, budget_source: "plan",
//     within: false, categories: [{ category: "groceries", label: "Groceries", amount: 91.45 }], unbooked: 0 }, …],
//     first_day: "2030-12-20", currency: "EUR" }
```

| Field | |
| --- | --- |
| `spent`, `complete`, `within` | as `spent`, `known` and `within` in `insights.days` |
| `budget` | the plan per day of the pay period the day was in (`insights.plan.per_day`), null when it wasn't kept or was 0 |
| `budget_source` | `plan`, or null |
| `categories` | the largest first; a refund makes one smaller, also below zero. With `unbooked` they add up to `spent` |
| `unbooked` | the part that isn't booked yet |

- The plan of a period is kept while it runs, and is final once the period is over and its
  last day complete. A period it wasn't kept for has none: it isn't worked out afterwards.
- There are no days before `first_day`, the first one with payments (null without any).
- When `start` and `end` are the same day the answer also has `payments`, the ones that count,
  and `fixed_costs`, which don't: items as in `fibbers_bridge/transactions`, newest first.

#### `bank_accounts`

`{entry_id?}` → `{ banks: [{ entry_id, bank, last_sync, accounts: [{ key, name, number, type, balance, currency, linked, savings_goal, role, person }] }] }`.
Includes own savings accounts that transfers name but that aren't linked
(`linked: false`, no balance). `savings_goal` marks the savings account of the
goal. `role` is `person`, `joint` or `savings`; `person` names whose a personal
account is.

#### `bank_query`

| Field | Type | Default |
| --- | --- | --- |
| `entry_id` | string | every bank |
| `range` | `{period: 0…-12}` \| `{days: 1…400}` \| `{months: 1…13}` \| `{start, end?}` | `{period: 0}` |
| `kinds` | list of `spend`, `refund`, `reimbursement`, `own`, `savings`, `salary`, `extra_income` | `[spend, refund]` |
| `categories` | list | all |
| `exclude_categories` | list | none |
| `accounts` | list of account keys, uids or IBAN tails | all |
| `search` | string, in the counterparty or description, any case | — |
| `group_by` | 0–2 of `day`, `week`, `month`, `period`, `category`, `shop`, `store`, `account`, `kind` | none |
| `order` | `total` (largest first) \| `key` | `total` |
| `month_basis` | `paid` \| `due` | `paid` |
| `sign` | `flow` \| `saved` | `flow` |
| `fill` | boolean | false |
| `limit` | int 1–1000 | all rows |

→ `{ range: {start, end}, total, count, rows: [{ key: {<dim>: value}, total, count }] }`.

- `period: 0` is the household's running period (up to today), `-1` the one
  before. `months: 13` starts on the first of the month 12 months back. `end`
  defaults to today; both ends count.
- Spending counts positive and refunds negative; other kinds keep their booked
  sign (income positive, money to savings negative). With `sign: saved`, transfers
  into savings count positive and withdrawals negative.
- `fill: true` adds a zero row (`total: 0, count: 0`) for every day, week, month
  or period of the range without transactions, for each value of the other
  dimension that appears.
- `month_basis: due` puts each fixed-cost payment under the month it was for in
  the `month` dimension (rent due on the 1st and paid on the 30th counts for the
  next month). The range still selects by the day it was made.
- `total` and `count` cover every matched transaction, also those past `limit`.
- Key values: `day` an ISO date, `week` the Monday's date, `month` `YYYY-MM`,
  `period` the period's start date (null before the first known period), `shop`
  the cleaned name, `store` the store brand (else the cleaned name), `account`
  `Current account ···1234`, `category` the key, `kind` the internal kind.
- Without `group_by` there is one row with `key: {}`, or none when nothing matched.

```json
{"type": "fibbers_bridge/bank_query", "range": {"days": 7}, "group_by": ["day"], "order": "key"}
```
```json
{"range": {"start": "2026-12-14", "end": "2026-12-20"}, "total": 30.0, "count": 3,
 "rows": [{"key": {"day": "2026-12-14"}, "total": 10.0, "count": 1},
          {"key": {"day": "2026-12-19"}, "total": 20.0, "count": 2}]}
```

Savings per month, every month present:

```js
await hass.callWS({
  type: "fibbers_bridge/bank_query",
  range: { months: 6 }, kinds: ["savings"], group_by: ["month"], order: "key",
  sign: "saved", fill: true,
});
// rows: [{key: {month: "2026-07"}, total: 100.0, count: 1}, {key: {month: "2026-08"}, total: 0, count: 0}, …]
```

#### `fibbers_bridge/spending_table`

Spending per category per month or pay period, ready to render. Any logged-in
user.

| Field | | |
| --- | --- | --- |
| `months` | default 6, 1–13 | the last N calendar months, the running one last |
| `periods` | 1–13, instead of `months` | the last N household pay periods |
| `month_basis` | `paid` (default) or `due` | with `due`, a fixed cost's payment counts in the month it was for (months only) |

```json
{
  "basis": "month", "month_basis": "paid",
  "columns": [
    {"key": "2026-10", "start": "2026-10-01", "end": "2026-10-31", "partial": false},
    {"key": "2026-11", "start": "2026-11-01", "end": "2026-11-30", "partial": false},
    {"key": "2026-12", "start": "2026-12-01", "end": "2026-12-20", "partial": true}
  ],
  "rows": [
    {"category": "hobby", "label": "Hobby", "icon": "mdi:palette",
     "values": [10.0, 40.0, 5.0], "flags": ["below", "above", null],
     "total": 50.0, "total_with_partial": 55.0, "average": 25.0}
  ],
  "total": {"values": [10.0, 40.0, 5.0], "flags": ["below", "above", null],
            "total": 50.0, "total_with_partial": 55.0, "average": 25.0},
  "income": {"values": [3000.0, 3150.0, 0.0], "flags": ["normal", "normal", null],
             "total": 6150.0, "total_with_partial": 6150.0, "average": 3075.0},
  "came_in": {"values": [3000.0, 3170.0, 0.0], "flags": ["normal", "normal", null],
              "total": 6170.0, "total_with_partial": 6170.0, "average": 3085.0},
  "savings": {"values": [300.0, -50.0, 0.0], "in": [300.0, 0.0, 0.0], "out": [0.0, 50.0, 0.0],
              "after": [5050.0, 5000.0, 5000.0],
              "flags": ["above", "below", null], "total": 250.0, "total_with_partial": 250.0, "average": 125.0},
  "reimbursed": {"values": [0.0, 20.0, 0.0]},
  "other_pots": {"values": [100.0, 0.0, 0.0]},
  "left": {
    "values": [2590.0, 3180.0, -5.0],
    "lines": {"income": [3000.0, 3150.0, 0.0], "reimbursed": [0.0, 20.0, 0.0], "spent": [-10.0, -40.0, -5.0],
              "savings": [-300.0, 50.0, 0.0], "other_pots": [-100.0, 0.0, 0.0]}
  },
  "threshold": {"pct": 25.0, "min": 10.0, "total_pct": 15.0}
}
```

- One row per category in the household's order, plus any category only an
  override uses; `label` and `icon` from the category. Every column has a value,
  zero when nothing was spent. Spending positive, refunds negative;
  reimbursements and own or savings transfers are left out.
- `total` covers the complete columns; `total_with_partial` includes the running one.
- `average` is the usual month, the same whatever columns you ask: the average of the
  last twelve complete months since the first payment (fewer when there are fewer), with
  a bill in the month it was for. With `periods` it's the same over complete pay
  periods, by the day of the payment. Null without a complete one.
- A cell is `above` or `below` when it's further from `average` than both
  `threshold.pct` percent of it (`threshold.total_pct` for the total row) and
  `threshold.min`, else `normal`. The partial column is always `null`, and so is one
  from before the months that count. The thresholds are household options.
- The income row is salary and extra income per column, `came_in` that plus `reimbursed`.
- The savings row is net into savings (positive is saved), with `in` and `out`. `after` is
  what was in savings at the end of each column, back from the state of
  `sensor.household_savings`; null in every column while that isn't known.
- `reimbursed` is what others paid back, `other_pots` the net into own accounts that
  aren't the savings (positive is put in).
- `left` is what each column did to the current accounts, personal and joint. Its signed
  `lines` add up to `values`, and `values` over any row of months to the change in those
  accounts' total. Every payment counts on its own day, also with `month_basis: due`, and
  only on a current account: interest on the savings isn't in it. A transfer between two
  current accounts is in `other_pots` twice, so only shows when it arrives in the next
  column.

#### `fibbers_bridge/money_flow`

Everything on the current accounts in one pay period, in three flows. Any logged-in user.

| Field | | |
| --- | --- | --- |
| `flow` | `in`, `out`, `moved` or `all` | which rows; `all` is the three in one list |
| `period` | default 0, back to −12 | 0 is the running pay period, −1 the one before |
| `limit` | default 50, 1–500 | rows at a time |
| `before` | optional | a date or a row's `id`: the rows older than that |
| `search` | optional | a shop, a category, an account of a move or an amount |

→ `{ since, totals: { in, out, moved }, transactions: [row, …], has_more }`, newest first.
`since` is the period's first day.

| Flow | What | Total |
| --- | --- | --- |
| `out` | `expense`, also a refund, which makes it smaller | the `total` of the period's column in `spending_table`, negative |
| `in` | `income` and `reimbursement` | that column's `came_in` |
| `moved` | `transfer`, and what is in the category `sparen` | the sum of its rows |

- Every payment is in one flow, on the same day as in the table, and the rows of a flow add
  up to its total. `limit`, `before` and `search` don't change the totals.
- A row is a [transaction item](#transaction-item) with `flow` and `question`: `{id, name}`
  when `questions` asks for a category for this shop, else null.
- A move is one row, also when both accounts list it, with these fields:

| Field | |
| --- | --- |
| `amount` | what was moved, always positive |
| `from`, `to` | the accounts, or the name on the payment for one that isn't the household's; null when nothing says |
| `savings` | `in` or `out` when it went into or out of the savings that count, else null |
| `count` | how many moves it is: those below 5.00 on one day, between the same accounts in the same direction, are one row |

- The two sides of a move may be booked up to three days apart. It counts once, on the day
  and in the period the money left, and stays one row when the other side comes in later.

```js
const { totals, transactions } = await hass.callWS({ type: "fibbers_bridge/money_flow", flow: "out", limit: 15 });
// totals: { in: 3000.0, out: -40.0, moved: 300.0 }
const older = await hass.callWS({ type: "fibbers_bridge/money_flow", flow: "out", limit: 25,
                                  before: transactions.at(-1).id });
```

#### `bank_periods`

`{entry_id?, count?}` (`count` 1–13, default 6).

→ `{ periods: [{ start, end, days, income, fixed, variable, per_day, savings_net, categories: {<category>: amount}, to_date? }], comparison }`,
oldest first, over the household's periods. The running period ends today.
Before the main earner's salary is seen the periods follow the payday number.
`fixed` is what the fixed costs took; the rest of the spending is `variable`.

Every finished period has `to_date: {days, end, fixed, variable, total,
categories}`: its first N days, N being the days the running period has had.
`comparison` sets the running period against the previous one over as many days
(`previous_to_date`) and in full (`previous_full`); `difference` is current minus
`previous_to_date`, so negative is less. It's null with fewer than two periods.
For "less than the previous period" use `comparison.difference.variable` (or
`.total`).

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

#### `bank_day_budget`

`{date?}`: up to 400 days back and 62 ahead, default today.

→ the day budget's attributes as that date sees them, plus `currency` (without
`incomes`, `calculation`, `insights` and the fixed-cost lists): `today` is that date, `tomorrow` and
`week_from_tomorrow` follow it, `this_week` and `last_week` are its week and the
one before. Days before today have the budget they had (rebuilt when none was kept this period, else null);
later days are forecast. `period`, `next_income` and the explanation are today's.

#### `bank_savings`

`{months?}` (1–13, default 12).

```json
{
  "balance": 5000.0,
  "months": [{"month": "2026-12", "in": 300.0, "out": 200.0, "times_out": 1, "net": 100.0, "balance": 5000.0}],
  "withdrawals": [{"date": "2026-12-19", "amount": 200.0,
                   "probably_for": {"name": "Example Shop", "amount": 180.0, "date": "2026-12-20"}}]
}
```

`withdrawals` covers the same months, newest first. `probably_for` is the largest
spending in the three days after the withdrawal, or null; a guess, only here.

#### `bank_budget`

| Field | Type | Default |
| --- | --- | --- |
| `goal_amount` | number ≥ 0; 0 means no goal | the household's goal |
| `goal_date` | date after today | the household's date |
| `per_day` | up to 200 numbers | none |

```json
{
  "period": {"start": "2026-12-18", "next_payday": "2027-01-25", "days": 38, "day": 3,
             "days_left": 36, "late": false, "override": false, "from_salary": true},
  "goal": {"balance": 5000.0, "goal": 8000.0, "goal_date": "2027-06-25", "progress_pct": 62.5,
           "needed_this_period": 342.86, "needed_per_payday": 442.86, "paydays_left": 6, "projected_at_goal_date": 5900.0,
           "shortfall": 2100.0, "avg_per_payday": 150.0, "days_left": 187, "base_at_goal": 29842.86},
  "what_if": [{"per_day": 30.0, "projected": 24232.86, "difference": 16232.86}]
}
```

`base_at_goal` is the savings on the goal date if nothing more were spent from
today: the savings, what the plan still saves, and what the day budget leaves free
to spend on the days before it. It uses the day budget's own incomes, fixed costs
and savings (for this goal), so spending exactly the day budget ends on `plan_end`. A
pay period the goal date falls in counts for its days before that date; on a payday
only that payday's savings do. A what-if's `projected` is `base_at_goal − per_day ×
days_left`, and `difference` is `projected − goal`. `goal` is null without a goal
(or a savings balance), and `what_if` empty. The fields only change this answer,
not the options.

#### `bank_preview`

What an amount would do to this pay period. Changes nothing.

| Field | |
| --- | --- |
| `spend` | number ≥ 0: buying something for this amount today |
| `save` | number ≥ 0: still saving this amount this period |
| `payday` | date, with `save`: saving it on this payday instead, below |

`spend` or `save`, not both. It's the day budget itself with that amount in it, so the preview is
what the sensors say once it's done.

```js
await hass.callWS({ type: "fibbers_bridge/bank_preview", spend: 850 });
```

```json
{
  "before": {"left_to_spend": 756.9, "left_today": 42.05, "shortfall": 0.0, "per_day": 42.05,
             "parts": [{"start": "2031-03-04", "end": "2031-03-20", "days": 17, "per_day": 42.05}],
             "saved": 250.0, "to_save": 350.0, "save_on": "2031-03-07", "per_payday": 600.0, "share_per_payday": 600.0,
             "from_savings": null},
  "after": {"left_to_spend": -93.1, "left_today": 0.0, "shortfall": 93.1, "per_day": 0.0,
            "parts": [{"start": "2031-03-04", "end": "2031-03-20", "days": 17, "per_day": 0.0}],
            "saved": 250.0, "to_save": 350.0, "save_on": "2031-03-07", "per_payday": 600.0, "share_per_payday": 600.0,
            "from_savings": {"amount": 93.1, "per_payday": 613.3}},
  "period": {"until": "2031-03-20", "payday": "2031-03-21", "days": 18},
  "bills": 1098.99, "usual_per_day": 90.0, "calculated": 350.0, "most": 1106.9, "paydays_left": 7, "goal_date": "2031-09-30"
}
```

- `parts` are the days that share one budget, from tomorrow for a spend and from today
  for a save; empty when no days are left. `per_day` is the first one's, or 0.
- `shortfall` is how far the bills and savings take the current accounts below zero
  before an income makes up for it. It can be there while `left_to_spend` is above 0.
- `per_payday` is the even share of the later paydays, as `needed_per_payday`, and `share_per_payday`
  what those without an amount of their own add; null when they all have one.
- `from_savings` is for a spend that is short: the even share of the later paydays when the
  shortfall comes out of savings. Null when the savings don't have it.
- `saved`, `per_payday`, `share_per_payday`, `calculated`, `most`, `paydays_left` and `goal_date` are null
  without a goal.

With `payday`, one of `paydays_remaining`:

```json
{
  "before": {"amount": 600.0, "chosen": false, "short": 0.0, "per_day": 63.2,
             "share_per_payday": 600.0, "plan_end": 12000.0, "plan_short": 0.0},
  "after": {"amount": 900.0, "chosen": true, "short": 0.0, "per_day": 53.52,
            "share_per_payday": 550.0, "plan_end": 12000.0, "plan_short": 0.0},
  "period": {"start": "2031-03-21", "end": "2031-04-20", "days": 31},
  "calculated": 600.0, "most": 2559.1, "paydays_left": 7, "goal_date": "2031-09-30"
}
```

- `per_day` is what a day of that `period` can cost, never below 0. `most` is what a normal
  period has after its fixed costs, and `short` what the amount is above that; both null while
  no income is known.
- `calculated` is what this payday adds without an amount of its own.

#### `set_payday_amount` / `bank_set_payday_amount`

`{date, amount?}` → `{date, amount}`. What to save on one of `paydays_remaining`: 0 is an amount
too, and without `amount` (or null) it's calculated again. Any date of `unplaced` can be cleared.
For who may control the number `saving.number`.

- The paydays without an amount share what is left: the goal, less the savings, what this period
  still saves and the amounts chosen. When that is nothing they add 0.
- When the payday comes its amount is the one of that pay period, until the number changes it.
- An amount follows its payday to another day, up to 14 days away. When it's cleared, another one of
  `unplaced` that is near enough takes its place.
- It never changes the budget of a day before today.

#### `fibbers_bridge/categories`

Any logged-in user. The household's categories in order; build menus, legends
and pickers from it.

```js
const { categories } = await hass.callWS({ type: "fibbers_bridge/categories" });
// [{ key: "hobby", label: "Hobby", icon: "mdi:palette", order: 0, builtin: false },
//  { key: "boodschappen", label: "Groceries", icon: "mdi:cart-outline", order: 1, builtin: true },
//  { key: "overig", label: "Other", icon: "mdi:dots-horizontal-circle-outline", order: 2, builtin: true }]
```

`key` is what `category` holds on transactions and in `sensor.bank_<key>_periode`.
`label` and `icon` are the category subentry's name and icon. `order` is the
position. `builtin` is true for the keys a new household starts with.

#### `set_category` / `bank_set_category`

`{transaction_id, category?}` → `{id, category}`. Sets one transaction's category
by its item `id`; without `category` (or null or empty) the rules decide again.
Kept in the database by the transaction's key, so it survives a re-sync, and it
wins over the rules: money out becomes spending in that category, money in a
refund to it. The item shows `category_source: "override"`.

```js
await hass.callWS({ type: "fibbers_bridge/set_category", transaction_id: "3f9c2a71d04be815", category: "hobby" });
// → { id: "3f9c2a71d04be815", category: "hobby" }
```

#### `fibbers_bridge/savings_accounts`

Any logged-in user. Every own savings account: linked ones and those only
transfers name. Numbers are masked.

```js
const { accounts } = await hass.callWS({ type: "fibbers_bridge/savings_accounts" });
// [{ id: "cp:4f1c0a9e2b7d6e33", name: "Buffer", number: "X ···· 2222", linked: false, renamed: true, set_aside_for: "rent" },
//  { id: "a1b2c3d4", name: "Savings account ···0004", number: "NL..0004", linked: true, renamed: false, set_aside_for: null }]
```

#### `questions` / `bank_questions`

`{}` → `{questions: [...]}`: what only the household knows, at most ten, in this order.

| Kind | Fields besides `id`, `kind`, `name`, `total`, `count` | Asked when |
| --- | --- | --- |
| `salary` | `person`, `date` | an income of about that person's salary (at least 60% of it, and no more than as far above it) came within a week of the expected payday, and no keyword finds it |
| `own_account` | — | an account got money in at least three different months and looks like savings, by its name or category; money came from someone with a household member's full name at an account that isn't linked; or a wallet got money more than five times without a category. `total` is what moved, net |
| `one_off` | `date`, `usual` | a payment of the last three months of at least 200 is five times what the shop normally gets (`usual`, the median of at least three earlier payments). Not for a fixed cost or a category set by hand |
| `category` | — | a shop got 25 or more in the last three months without a category |

```json
{"questions": [
  {"id": "0123456789abcdef", "kind": "salary", "name": "Example Employer", "person": "Person A", "date": "2026-12-18", "total": 3000.0, "count": 1},
  {"id": "123456789abcdef0", "kind": "one_off", "name": "Example Garage", "date": "2026-12-02", "total": 250.0, "count": 1, "usual": 40.0}
]}
```

`count` is the number of payments; `bank_transactions` with `question` returns them. `id`
is a hash: neither it nor `name` holds an account number. Within a kind the largest
amount comes first. A shop that isn't asked about stays in the category `overig`.

#### `answer_question` / `bank_answer_question`

`{question, yes}` → `{question, yes}`, with the question's `id`. No is remembered. Yes:

- `salary`: adds the payer to the *Salary keywords* of that person's bank, which reloads;
- `own_account`: adds the account to the household's *own accounts elsewhere*, by IBAN or
  else by name, so everything to and from it is a transfer, also what is in already;
- `one_off`: puts the payment in *Eenmalig*, so it leaves the usual day and the averages.

A `category` question isn't a yes or no: use `bank_add_rule` or `set_category`.

#### `rename_savings_account` / `bank_rename_savings_account`

`{account, name?}` → `{account, name}`. `account` is an `id` from
`savings_accounts`. Adds, changes or (without a name) removes the household's
name of its *savings account* subentry; what it's set aside for stays. The name shows up
everywhere a savings account is named: `transfer_account`, `counterparty` and `account` on
transactions.

#### `set_aside` / `bank_set_aside`

`{account, for?, balance?, date?}` → the same, with what is kept. Sets a savings account (an `id` from
`savings_accounts`) aside `for` the `rent` or all `fixed_costs`; see
[set aside for fixed costs](BANKING.md#set-aside-for-fixed-costs). Without `for` it's a savings account
like any other again. Its name stays.

- `balance` and `date`: what was in it at the end of that day. Needed for an account that isn't
  linked, ignored for one that is.
- Refused: the goal's account (`set_aside_goal`), a second account (`set_aside_taken`), and one that
  isn't linked without a balance and a date (`set_aside_balance`). `bank_set_savings_account` and the
  options refuse the account set aside as the goal's (`goal_set_aside`).

#### `bank_set_savings_account`

`{account}`: a `key` from `bank_accounts`, or `none`. Sets the household's
*savings account of the goal*.

#### `bank_add_rule`

`{category, keyword}`: adds the keyword to that category subentry. Every bank
sorts its transactions again.

---

## Discovery / feature detection

Check before you offer the feature, so your card degrades cleanly when the bridge
isn't installed:

```js
const hasBridge = !!this.hass.services.fibbers_bridge?.atv_swipe;
```

Runtime errors you should handle: the device isn't an Apple TV / isn't connected, the
Apple TV integration isn't set up, or the device lacks Companion touch (pre-tvOS 15 /
MRP-only). Services raise `ServiceValidationError`; websocket calls return an error with
code `fibbers_bridge_error`.

---

## Versioning policy

- **Additive only.** New services/commands and new *optional* fields are minor bumps.
- **Deprecations** get a warning log for at least two minor releases before removal.
- Breaking a name/field is a major bump and will be called out in the CHANGELOG.
