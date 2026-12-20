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
4. **Settings → Devices & Services → Add Integration → Fibbers Bridge** — the Apple TV entry needs no input; a Philips TV is paired with the PIN it shows

**Requirements:** the core **Apple TV** integration set up and paired via the
**Companion** protocol (tvOS 15+). Fibbers Bridge borrows its live connection.

## Your bank on the finance page

Connect your bank through [Enable Banking](https://enablebanking.com) (PSD2, read-only,
free for your own accounts). The bridge publishes the sensors the
[Fibbers finance cards](https://github.com/Elian0213/fibbers-home-assistant/blob/main/docs/finance.md)
read: spending per category this pay period, the savings account and extra income.
**Add integration → Fibbers Bridge → Bank**, upload your application's key, pick your
bank and approve. Setup guide, category rules and security notes:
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
| `fibbers_bridge.bank_refresh` / `bank_transactions` | Read the bank now; list stored transactions with their category |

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
