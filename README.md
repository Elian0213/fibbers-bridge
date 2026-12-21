<div align="center">

<img src="https://raw.githubusercontent.com/Elian0213/fibbers-home-assistant/main/docs/images/logo.svg" alt="Fibbers Bridge" width="220">

### Services and websocket commands for what Home Assistant doesn't expose

A Home Assistant **integration** that publishes generic **services** and **websocket
commands** for Lovelace cards and automations: Apple TV native touch, Philips TV
Ambilight and settings, and a read-only bank import with a household day budget,
money health, savings and a query API.

[![Validate](https://github.com/Elian0213/fibbers-bridge/actions/workflows/validate.yml/badge.svg)](https://github.com/Elian0213/fibbers-bridge/actions/workflows/validate.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Elian0213&repository=fibbers-bridge&category=integration)

</div>

---

## Why

A continuous timeline scrub in Netflix on an Apple TV rides the remote's **touch
surface** over the Companion protocol. Home Assistant's `apple_tv` integration only
has discrete button presses and `media_player.media_seek`, and Netflix reports no
timeline, so neither can scrub. `pyatv` can (`atv.touch.swipe/action/click`), but HA
has no service for it.

Fibbers Bridge exposes capabilities like that as plain services and websocket
commands with a documented contract, not tied to one card. Use it from
[Fibbers](https://github.com/Elian0213/fibbers-home-assistant), `button-card` or your
own card.

## Install

1. HACS → ⋮ → **Custom repositories** → `https://github.com/Elian0213/fibbers-bridge`,
   category **Integration** → **Add** (or use the button above).
2. Install **Fibbers Bridge** and restart Home Assistant.
3. **Settings → Devices & services → Add integration → Fibbers Bridge**, then pick
   what to add:
   - **Apple TV**: no input. Needs the core Apple TV integration, paired over the
     Companion protocol (tvOS 15+); the bridge uses its connection.
   - **Philips TV**: the TV's address, then the PIN it shows.
   - **Bank**: see below.

## Bank

Reads balances and transactions through [Enable Banking](https://enablebanking.com),
a PSD2 aggregator for most European banks. Read-only, and free for your own accounts
in its restricted mode. The sensors match the
[Fibbers finance cards](https://github.com/Elian0213/fibbers-home-assistant/blob/main/docs/finance.md):
the day budget, money health and savings cards read the household sensors as they
are, without templates.

### Setup

1. In the [Enable Banking Control Panel](https://enablebanking.com/cp/applications),
   create a *Production* application. Let the browser generate the key (you get a
   `.pem` file), allow the redirect `https://my.home-assistant.io/redirect/oauth`,
   and click **Activate by linking accounts** to link your accounts at your bank.
2. Open [my.home-assistant.io](https://my.home-assistant.io/) once and enter your
   Home Assistant address, so the bank's redirect finds your instance.
3. **Add integration → Fibbers Bridge → Bank**: the application ID and the `.pem`
   file. The form checks the key and the redirect URL.
4. Pick the country and the bank, approve at the bank. You come back through My Home
   Assistant and the bank is added.

### Options

**Settings → Devices & services → Fibbers Bridge → your bank → Configure** has
three pages. Every option has a default; changes apply without reading the bank
again.

| Page | |
| --- | --- |
| *Bank, rules and sync* | Category rules, read interval, holidays, other own IBANs, store brands, an unlinked savings account |
| *Person, accounts and income* | Whose login this is, each account's role (personal, joint or savings), the salary and its payday, an allowance |
| *Household* (on the bank added first) | The savings goal, the main earner, fixed-cost corrections, savings on a date, when a day is tight |

Two partners at two banks are one household: transfers between all their accounts
are internal, and there's one day budget for both. An employer that pays on the
25th, the working day before a weekend or holiday, and in December on the Friday on
or before the 19th:

```yaml
payday_day: 25
payday_shift: previous
december_day: 19
december_weekday: friday
```

Every option and formula: **[docs/BANKING.md](docs/BANKING.md#4-tune-it-optional)**.
Coming from the Fibbers finance packages: **[docs/MIGRATION.md](docs/MIGRATION.md)**.

### Sensors

| Entity | |
| --- | --- |
| `sensor.bank_<category>_periode` | Spent this pay period, refunds subtracted |
| `sensor.bank_extra_inkomen` | Income that isn't salary, since setup |
| `sensor.<bank>_<account>_balance` | Balance per account; the newest 25 transactions in `recent_transactions` |
| `sensor.bank_next_payday` | This bank's next payday; the period's start, day and days left |
| `sensor.household_day_budget` | Left to spend today; tomorrow, this week, the week ahead, last week, incomes, fixed costs |
| `sensor.household_money_health` | Good, almost or attention, with signals and advice |
| `sensor.household_savings` | Savings, 12 months of history and the pace to the goal |
| *Last sync* / *Bank access ends* | Diagnostics; `last_error` says why a read failed |

Transactions are kept in `fibbers_bridge.db` in your configuration directory, so
history, weeks and months are local queries, never extra bank reads.

The shapes the cards read, with examples, are in
[docs/frontend-contract.md](docs/frontend-contract.md): transactions per account,
how the savings projection is worked out (`avg_per_payday`), `this_week`, the
day budget's explanation keys.

### Services and websocket commands

All admin only, except `fibbers_bridge/transactions`. They read the stored
transactions, never the bank, except `bank_refresh`.

| Name | |
| --- | --- |
| `bank_refresh` | Read the bank now, at most once an hour |
| `bank_transactions` | Stored transactions with time, category and account |
| `bank_query` | Sum transactions over a range, grouped by day, week, month, period, category, shop, store, account or kind |
| `bank_day_budget` | The day budget as another date sees it |
| `bank_savings` | Savings per month, and withdrawals with what they were probably for |
| `bank_budget` | The household's period and goal, for another goal too, with what-ifs |
| `bank_periods` | Income, fixed costs and variable spending per household period |
| `bank_accounts` | Accounts with balances, roles and persons |
| `bank_set_savings_account` / `bank_add_rule` | Set the unlinked savings account / add a keyword to a category |
| `fibbers_bridge/transactions` | Websocket only, any user: one balance sensor's transactions, a page at a time |

Each data service is also a websocket command `fibbers_bridge/<name>`:

```yaml
action: fibbers_bridge.bank_query
data:
  range: {period: 0}
  categories: [boodschappen]
  group_by: [store]
```

Consent renewal, the read budget, security and troubleshooting:
**[docs/BANKING.md](docs/BANKING.md)**. Every field and return shape:
**[docs/API.md](docs/API.md#bank-enable-banking)**.

## Apple TV and Philips TV

```yaml
action: fibbers_bridge.atv_swipe
data:
  device_id: <your Apple TV device>
  start_x: 500
  start_y: 500
  end_x: 850
  end_y: 500
  duration_ms: 400
```

Horizontal swipes are most reliable when they start well in from the edge they move
away from: 400→1000 and 900→100 work back-to-back on tvOS, while 100→900 can be
ignored. From a custom card, stream it over the websocket as the finger moves:

```js
await this.hass.connection.sendMessagePromise({
  type: "fibbers_bridge/atv_swipe",
  device_id: deviceId,
  start_x: 500, start_y: 500, end_x: 850, end_y: 500, duration_ms: 200,
});
```

| Service | |
| --- | --- |
| `atv_swipe` / `atv_touch` / `atv_click` | Swipe, press/hold/release, or click the touch surface (0–1000 coordinates) |
| `atv_key` | Press a Siri Remote button on the foreground app |
| `ambilight_start` / `ambilight_stop` / `ambilight_probe` | Mirror a Philips TV's Ambilight colour onto an RGB light; one-shot read |
| `tv_settings_list` / `_get` / `_set` / `_sweep`, `tv_probe_settings` | Read and write a Philips TV's Ambilight settings; check which endpoints it serves |
| `tv_send_keys` / `tv_macro` / `tv_macro_list` | Replay a timed key sequence or a named per-model macro |
| `probe_*` | The probe journal: fire a stimulus, annotate, export, promote to a macro |

Full contract: **[docs/API.md](docs/API.md)**. Titan OS quirks and node ids:
**[docs/TITANOS.md](docs/TITANOS.md)**. Design: **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**,
plans: **[docs/ROADMAP.md](docs/ROADMAP.md)**.

## Development

Python, no build step. Tests run with `pytest` (`requirements-test.txt`), lint with
`ruff check` and types with `mypy` (config in `pyproject.toml`); the `Validate`
workflow runs HACS and `hassfest` on every push. See
**[CONTRIBUTING.md](CONTRIBUTING.md)**.

## License

MIT © 2026 Elian Heutink
