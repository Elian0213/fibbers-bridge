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
timeline, so neither can scrub. `pyatv` can, but HA has no service for it.

Fibbers Bridge exposes capabilities like that as plain services and websocket
commands with a documented contract, not tied to one card. Use it from
[Fibbers](https://github.com/Elian0213/fibbers-home-assistant), `button-card` or your
own card.

## Install

1. Add the repository, `https://github.com/Elian0213/fibbers-bridge`:
   - Home Assistant 2026.11 and later, which has HACS built in as the Marketplace:
     **Settings → Marketplace → Add from link**, then the URL.
   - Before 2026.11: HACS → ⋮ → **Custom repositories**, then the URL with category
     **Integration** (or use the button above).
2. Install **Fibbers Bridge** and restart Home Assistant.
3. **Settings → Devices & services → Add integration → Fibbers Bridge**, then pick
   what to add.

## Remove

1. **Settings → Devices & services → Fibbers Bridge**: delete each entry. Deleting a bank ends its
   access and deletes its transactions.
2. Remove Fibbers Bridge where you installed it, and restart Home Assistant.
3. `fibbers_bridge.db` in your configuration directory still has the day budgets and the categories
   you set by hand. Delete it when you don't need them.

## Entry kinds

- **Bank**: one Enable Banking login, so one person. Balances, transactions,
  extra income and that person's next payday. Setup: [docs/BANKING.md](docs/BANKING.md#setup).
- **Household**: exactly one, added by the first bank. It owns what the banks
  share: the goal and money settings, the lists of categories, rules, stores,
  own accounts and fixed-cost corrections, the day budget, money health, savings
  and spending-per-category sensors, and the amount to save this period.
- **Philips TV**: the TV's address, then the PIN it shows. Ambilight mirroring,
  settings and key sequences.
- **Fibbers Bridge (reusable services)**: no input. Loads the integration for the
  Apple TV and probe services when you add nothing else. Apple TV needs the core
  Apple TV integration, paired over the Companion protocol (tvOS 15+).

## Docs

| | |
| --- | --- |
| [docs/BANKING.md](docs/BANKING.md) | The bank and the household: setup, options, lists, how it's worked out, privacy, troubleshooting |
| [docs/API.md](docs/API.md) | The contract: every sensor, service and websocket command, with fields and results |
| [docs/TITANOS.md](docs/TITANOS.md) | Philips Titan OS quirks and node ids |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Code layout and design rules |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Plans |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Development and tests |

## License

MIT © 2026 Elian Heutink
