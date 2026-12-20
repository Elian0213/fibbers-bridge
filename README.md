<div align="center">

<img src="https://raw.githubusercontent.com/Elian0213/fibbers-home-assistant/main/docs/images/logo.svg" alt="Fibbers Bridge" width="220">

### The backend that gives your cards powers Home Assistant doesn't expose

A small Home Assistant **integration** that publishes generic, reusable **services**
and **websocket commands** — so any Lovelace card or automation can drive low-level
device capabilities the core APIs leave out. The first one: **Apple TV native touch**
(the real Siri-Remote touch surface, over pyatv's Companion protocol).

[![Validate](https://github.com/Elian0213/fibbers-bridge/actions/workflows/validate.yml/badge.svg)](https://github.com/Elian0213/fibbers-bridge/actions/workflows/validate.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Elian0213&repository=fibbers-bridge&category=integration)

</div>

---

## Why

Some things the Apple TV remote does — like a **continuous timeline scrub in Netflix**
(the playhead follows your finger) — ride the Apple TV's **touch surface** over the
Companion protocol. Home Assistant's `apple_tv` integration only exposes discrete
button presses (`remote.send_command`) and `media_player.media_seek`, and Netflix
reports no timeline to HA — so neither can do a real scrub. `pyatv` **can**
(`atv.touch.swipe/action/click`), but HA ships no service for it.

Fibbers Bridge fills that gap, and does it **generically**: it exposes the capability
as plain services + websocket commands with a documented, stable contract, so it's not
tied to any one card. Point [Fibbers](https://github.com/Elian0213/fibbers-home-assistant),
`button-card`, or your own card at it.

## Install

**HACS → custom repository** (until it's in the default store):

1. HACS → ⋮ → **Custom repositories**
2. Repository: `https://github.com/Elian0213/fibbers-bridge`, Category: **Integration** → **Add**
3. Install **Fibbers Bridge**, then **restart** Home Assistant
4. **Settings → Devices & Services → Add Integration → Fibbers Bridge** — the Apple TV entry needs no input; a Philips TV is paired with the PIN it shows; a bank is below

**Requirements:** the core **Apple TV** integration set up and paired via the
**Companion** protocol (tvOS 15+). Fibbers Bridge borrows its live connection.

## Your bank on the finance page

Reads your accounts through [Enable Banking](https://enablebanking.com), a PSD2
aggregator for most European banks (ING, Rabobank, ABN AMRO, …). Read-only, and
free for your own accounts in its restricted mode. The bridge turns the
transactions into the sensors the
[Fibbers finance cards](https://github.com/Elian0213/fibbers-home-assistant/blob/main/docs/finance.md)
read, so with Fibbers' `packages/finance.yaml` the finance page fills itself.

| Entity | |
| --- | --- |
| `sensor.bank_<category>_periode` | Spent this pay period, refunds subtracted; `transactions: [{date, amount, shop}]` |
| `sensor.spaarrekening` | Savings balance; `last_withdrawal`, `months`, `today_in`, `today_out` |
| `sensor.bank_extra_inkomen` | Income that isn't salary, a refund or your own transfer, since setup |
| `sensor.<bank>_<account>_balance` | Booked balance per account (available if the bank gives none) |
| *Last sync* / *Bank access ends* | Diagnostics; `last_error` says why the last read failed |
| `sensor.bank_next_payday` / `_wallet_today` / `_wallet_week` / `_savings_goal` | The salary-based pay period, what's left to spend today and this week, the savings goal |

Breakdowns and history are websocket queries (`bank_query`, `bank_budget`,
`bank_periods`) that cards call with the parameters they need.

**Setup**

1. [Enable Banking Control Panel](https://enablebanking.com/cp/applications) → new
   *Production* application. Let the browser generate the key (you get a `.pem`),
   allow the redirect `https://my.home-assistant.io/redirect/oauth`, then
   **Activate by linking accounts** at your bank.
2. **Add integration → Fibbers Bridge → Bank**: the application ID and the `.pem`.
3. Pick country and bank, approve at the bank. The bank sends you back through
   My Home Assistant and the entry is created.
4. Optional, **Configure**: savings account, payday rule and holidays, read
   interval, `category: keyword, …` rules, salary keywords, your IBANs at other
   banks, store brands; and a savings goal.

**Renewing access.** A bank consent lasts 90–180 days; the bank decides. A week
before it ends, **Repairs** says so and the entry asks to re-authenticate:
approve at the bank again and history, settings and entity ids stay. If the bank
drops the consent early, the same happens and the sensors keep their last values
meanwhile.

**Read budget.** Banks may refuse more than 4 automatic reads a day. The default
interval is 8 h; `bank_refresh` reads now, at most once an hour. Transactions are
cached in `.storage`, so restarts and option changes don't read the bank.

**Security.** The key is checked (unencrypted RSA, 2048–4096 bits) and only the
key itself is stored, in the config entry; it's never logged, shown or in
diagnostics, and signs one-hour tokens only. The bank redirect is HTTPS with Home
Assistant's signed state plus a per-flow nonce. Bank services are admin only;
transaction lists stay out of the recorder. Removing the bank deletes its data and
closes the consent.

Everything else (category rules, how transactions are matched, troubleshooting):
**[docs/BANKING.md](docs/BANKING.md)**.

## Use it from a card or automation

```yaml
# Any card's tap_action, or an automation action:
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
ignored. See [docs/API.md](docs/API.md#fibbers_bridgeatv_swipe).

From a **custom card** (low-latency, stream it as the finger moves):

```js
await this.hass.connection.sendMessagePromise({
  type: "fibbers_bridge/atv_swipe",
  device_id: deviceId,
  start_x: 500, start_y: 500, end_x: 850, end_y: 500, duration_ms: 200,
});
```

Full contract — every service, websocket command, parameter, and a feature-detection
snippet — is in **[docs/API.md](docs/API.md)**.

## Services

| Service | Does |
| --- | --- |
| `fibbers_bridge.atv_swipe` | Swipe the touch surface (0–1000 coords) — continuous scrub, list traversal |
| `fibbers_bridge.atv_touch` | One press / hold / release at a point (build custom gestures) |
| `fibbers_bridge.atv_click` | Click the surface: single, double, or hold |
| `fibbers_bridge.atv_key` | Press a Siri Remote button (play/pause, select, menu, arrows…) on the foreground app |
| `fibbers_bridge.ambilight_start` / `_stop` | Mirror a Philips TV's Ambilight colour onto an RGB light |
| `fibbers_bridge.ambilight_probe` | One-shot Ambilight read: raw zones, averaged colour, topology |
| `fibbers_bridge.tv_settings_list` / `_get` / `_set` / `_sweep` | Read/write a Philips TV's Ambilight settings (brightness, styles, ambisleep) |
| `fibbers_bridge.tv_probe_settings` | Read-only check of which JointSpace endpoints the TV really serves |
| `fibbers_bridge.tv_send_keys` / `tv_macro` / `tv_macro_list` | Replay a timed key sequence or a named per-model macro |
| `fibbers_bridge.probe_*` | The probe journal: fire a stimulus, annotate, export, promote to a macro |
| `fibbers_bridge.bank_refresh` / `bank_transactions` | Read the bank now (admin, once an hour); list stored transactions with their category |
| `fibbers_bridge.bank_query` / `bank_budget` / `bank_periods` | Sum transactions by day, store, category…; wallets and the savings goal with what-ifs; per-period history (admin) |

Websocket equivalents exist for the streaming/low-latency ones. Full contract in
**[docs/API.md](docs/API.md)**; Titan OS quirks and node ids in
**[docs/TITANOS.md](docs/TITANOS.md)**.

## How it works

See **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** — the bridge concept, how it
reaches the Apple TV's pyatv object, why that's guarded, and where it's going
(**[docs/ROADMAP.md](docs/ROADMAP.md)**).

## Development

Python, no build step. `python -m py_compile custom_components/fibbers_bridge/*.py`
for a quick sanity check; the `Validate` workflow runs HACS + `hassfest` on every
push. See **[CONTRIBUTING.md](CONTRIBUTING.md)**.

## License

MIT © 2026 Elian Heutink
