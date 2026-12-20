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

## Bank (Enable Banking)

Setup, options and behaviour: [BANKING.md](BANKING.md).

### Sensors

The contract the Fibbers finance cards read. Entity ids are fixed:

| Entity | State | Attributes |
| --- | --- | --- |
| `sensor.bank_<category>_periode` | spent this pay period (refunds subtracted) | `transactions: [{date, amount, shop}]`, `period_start`, `period_end` |
| `sensor.spaarrekening` | savings balance | `last_withdrawal`, `months: [{month, in, out}]`, `today_in`, `today_out` |
| `sensor.bank_extra_inkomen` | running total of extra income since setup (only goes up) | — |
| `sensor.<bank>_<account>_balance` | booked balance of one account | `account_type` |
| `sensor.<bank>_last_sync` | when the bank last answered (diagnostic) | `last_error` |
| `sensor.<bank>_bank_access_ends` | end of the bank consent (diagnostic) | — |
| `sensor.bank_next_payday` | next payday (date) | `period_start`, `period_days`, `day`, `days_left`, `employer`, `override`, `late`, `from_salary` |
| `sensor.bank_wallet_today` | left to spend today | `mode`, `daily_budget`, `spent_today`, `daily_budget_tomorrow`, `days_left` |
| `sensor.bank_wallet_week` | left to spend this week | `mode`, `week_budget`, `spent_week`, `week_start`, `week_end`, `next_week_budget` |
| `sensor.bank_savings_goal` | savings balance (only with a goal) | the `goal` object of `bank_budget` without `balance` |

Cards refresh their queries when `sensor.<bank>_last_sync` or
`sensor.bank_wallet_today` changes.

### Services and websocket commands

All are admin only (`Unauthorized` for a service, `unauthorized` over the
websocket) and fail with a validation error (websocket: `fibbers_bridge_error`)
when no bank is loaded. They read the stored transactions and never call the bank,
except `bank_refresh`. Every service that returns data is also a websocket command
`fibbers_bridge/<name>` with the same fields.

| Name | Service | Websocket | Returns |
| --- | --- | --- | --- |
| `bank_refresh` | yes | — | nothing |
| `bank_transactions` | response only | yes | `{transactions}` |
| `bank_query` | response only | yes | the query result |
| `bank_budget` | response only | yes | period, wallets, goal, what-ifs |
| `bank_periods` | response only | yes | `{periods}` |
| `bank_accounts` | response only | yes | `{banks}` |
| `bank_set_savings_account` | yes | — | nothing (the entry reloads) |
| `bank_add_rule` | yes | — | nothing (the entry reloads) |

`entry_id` (a bank's config entry) is optional everywhere. Without it
`bank_transactions`, `bank_accounts` and `bank_query` cover all banks (a query
takes its periods from the first); `bank_budget` and `bank_periods` use the first.

#### `bank_refresh`
Read the bank now, outside the schedule. Counts against the bank's PSD2 limit of
about 4 automatic reads a day, so it's refused (validation error naming the wait)
within an hour of the last read.

#### `bank_transactions`

| Field | Type | Default |
| --- | --- | --- |
| `start_date` | date | the pay period's start; all history when `limit` is set |
| `end_date` | date | today |
| `account` | string | all; an account key, uid or the last digits of its IBAN |
| `limit` | int 1–2000 | all, newest first |

→ `{ transactions: [{ date, time, amount, shop, name, description, kind, category, account, account_name }] }`.
`amount` is negative for money out. `time` is `HH:MM` when the bank or the
description gives one. `name` is the cleaned counterparty name. `kind` is `spend`,
`refund`, `own` (between your own accounts), `savings` (to or from the goal's
savings account), `salary` or `extra_income`; `category` is set for `spend` and
`refund`. `account` is `···1234`, never the whole IBAN.

#### `bank_query`

| Field | Type | Default |
| --- | --- | --- |
| `range` | `{period: 0…-12}` \| `{days: 1…400}` \| `{months: 1…13}` \| `{start, end?}` | `{period: 0}` |
| `kinds` | list of `spend`, `refund`, `own`, `savings`, `salary`, `extra_income` | `[spend, refund]` |
| `categories` | list | all |
| `exclude_categories` | list | none |
| `accounts` | list of account keys, uids or IBAN tails | all |
| `search` | string, in the counterparty or description, any case | — |
| `group_by` | 0–2 of `day`, `week`, `month`, `period`, `category`, `shop`, `store`, `account`, `kind` | none |
| `order` | `total` (largest first) \| `key` | `total` |
| `limit` | int 1–1000 | all rows |

`period: 0` is the running salary period (up to today), `-1` the one before.
`months: 13` starts on the first of the month 12 months back. `end` defaults to
today; both ends count.

→ `{ range: {start, end}, total, count, rows: [{ key: {<dim>: value}, total, count }] }`.

- Spending counts positive and refunds negative; other kinds keep their booked
  sign (income positive, money to savings negative).
- `total` and `count` cover every matched transaction, also those past `limit`.
- Key values: `day` an ISO date, `week` the Monday's date, `month` `YYYY-MM`,
  `period` the period's start date (null before the first known period), `shop`
  the cleaned name, `store` the store brand (else the cleaned name), `account`
  `Betaalrekening ···1234`, `category` and `kind` as in `bank_transactions`.
- Without `group_by` there is one row with `key: {}`, or none when nothing matched.
- A period that isn't known, or a range that ends before it starts, is a
  validation error.

```json
{"type": "fibbers_bridge/bank_query", "range": {"days": 7}, "group_by": ["day"], "order": "key"}
```
```json
{"range": {"start": "2026-12-14", "end": "2026-12-20"}, "total": 192.5, "count": 5,
 "rows": [{"key": {"day": "2026-12-14"}, "total": 12.5, "count": 1},
          {"key": {"day": "2026-12-19"}, "total": 80.0, "count": 3},
          {"key": {"day": "2026-12-20"}, "total": 100.0, "count": 1}]}
```

#### `bank_budget`

| Field | Type | Default |
| --- | --- | --- |
| `goal_amount` | number ≥ 0; 0 means no goal | the configured goal |
| `goal_date` | date after today | the configured date |
| `plan` | plan name, for its budget helpers | the plan helper's state |
| `per_day` | up to 10 numbers | none |

→
```json
{
  "period": {"start": "2026-12-18", "next_payday": "2027-01-25", "days": 38, "day": 3,
             "days_left": 36, "late": false, "override": false, "from_salary": true},
  "mode": "goal",
  "wallet_today": {"wallet": -44.74, "daily_budget": 55.26, "spent_today": 100.0,
                   "daily_budget_tomorrow": 54.97, "days_left": 156},
  "wallet_week": {"wallet": -14.81, "week_budget": 165.19, "spent_week": 180.0,
                  "week_start": "2026-12-18", "week_end": "2026-12-20", "next_week_budget": 384.77},
  "goal": {"balance": 10000.0, "goal": 20000.0, "goal_date": "2027-05-25", "...": "..."},
  "what_if": [{"per_day": 30.0, "projected": 23940.0, "difference": 3940.0}]
}
```

`mode` is `goal` (a goal and a savings balance), `plan` (the plan's budgets until
the next payday) or `null`, and then the wallets and `goal` are `null`. `what_if`
is empty without a goal. The overrides only change this answer, not the options.
The formulas are in [BANKING.md](BANKING.md#goal-and-wallets).

#### `bank_periods`

| Field | Type | Default |
| --- | --- | --- |
| `count` | int 1–13 | 6 |

→ `{ periods: [{ start, end, days, income, fixed, variable, per_day, savings_net, categories: {<category>: amount} }] }`,
oldest first. The running period ends today. Before a salary is seen the periods
follow the payday number.

#### `bank_accounts`
→ `{ banks: [{ entry_id, bank, last_sync, accounts: [{ key, name, number, type, balance, currency, linked, savings_goal }] }] }`.
Includes own savings accounts that transfers name but that aren't linked
(`linked: false`, no balance). `savings_goal` marks the goal's account.

#### `bank_set_savings_account`
`account` (required): a `key` from `bank_accounts`, or `none`. Sets the goal's
savings account; the entry reloads.

#### `bank_add_rule`
`category` and `keyword` (both required): adds the keyword to that category's rule
line; the entry reloads and re-sorts the stored transactions.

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
