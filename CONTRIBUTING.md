# Contributing to Fibbers Bridge

Fibbers Bridge is a single Home Assistant **custom integration** (HACS integration
category) — the backend companion to the [Fibbers](https://github.com/Elian0213/fibbers-home-assistant)
dashboard plugin. It ships no frontend; it publishes services and websocket commands
that any card or automation can call.

## Architecture at a glance

One package per area, Home Assistant's entry points at the root:

```
custom_components/fibbers_bridge/
  __init__.py      setup per entry kind; async_setup registers every action
  services.py      registers each area's services and websocket commands
  actions.py       the handler shape, the service table and the websocket twin
  config_flow.py   the entry menu: Apple TV, Philips TV or a bank
  sensor.py        the sensor platform: picks the bank's or the TV's sensors
  diagnostics.py   repairs.py   const.py
  bank/            Enable Banking entries and the household they share
    api.py                    the signed Enable Banking client (protocol code only)
    coordinator.py            BankCoordinator: one per bank entry, sync and re-auth
    household_coordinator.py  the shared database, the household and its coordinator
    entity.py  sensor.py      base entities and the sensors
    config_flow.py            key upload → bank → OAuth, re-auth, options
    entry.py  services.py     entry setup; the bank_* actions and fibbers_bridge/transactions
    store.py                  the SQLite transaction database
    logic/                    pure: no Home Assistant imports, unit-tested directly
      classify.py   rules, normalising, classifying, totals
      merchants.py  payday.py  income.py  fixed_costs.py  savings.py  day_budget.py
      health.py  periods.py  household.py  transactions.py  query.py
  philips/         Philips TVs: ambilight.py, jointspace.py (API), tvprobe.py,
                   tvsettings.py, remote.py, keyseq.py, macros.py (+ macros/),
                   sensor.py, entry.py, services.py
  appletv/         touch.py (TouchLane), services.py (resolve_atv, swipe/touch/click/key)
  probe/           notebook.py (the journal), export.py (markdown, macros), services.py
tests/             mirrors the areas: tests/bank, tests/philips, tests/appletv, tests/probe
```

- **Layers.** Pure logic (`bank/logic/`, `philips/keyseq.py`, `appletv/touch.py`)
  takes and returns plain data. Coordinators load and sync; entities and actions
  only read what the coordinators worked out. Protocol code stays in its client
  (`bank/api.py`, `philips/jointspace.py`), as if it were a library.
- **Actions.** Each area lists its `SERVICES` and `WS_COMMANDS` in its
  `services.py`; `services.py` at the root registers them all from `async_setup`,
  so they exist without any entry. A handler is `(hass, data, context)`, and
  `actions.ws_twin` gives a service a websocket command with the same handler.
- **Apple TV** borrows the core `apple_tv` entry's live pyatv object
  (`entry.runtime_data.atv`). That's internal API of another integration, so every
  access is wrapped and feature-detected: it degrades to a clear error, never a
  traceback.
- **`services.yaml` / `strings.json` / `translations/`**: the action schemas and UI
  copy. `en.json` is a copy of `strings.json`; `nl.json` covers the bank.
- **`manifest.json`**: `pyatv` and `ha-philipsjs` as minimum versions (`>=`), so they
  follow core's `apple_tv` / `philips_js` (hassfest rejects exact pins), and
  `after_dependencies: ["apple_tv"]`.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the why.

## Build & test

There's no build step (pure Python + YAML/JSON).

```bash
python -m compileall -q custom_components/fibbers_bridge    # syntax

pip install -r requirements-test.txt                        # test deps
pytest -q                                                    # unit tests
pip install ruff mypy
ruff check                                                   # lint and import order
mypy                                                         # types, the bank modules
```

Mypy checks the bank modules listed in `pyproject.toml` (`bank/logic/` whole). The TV modules, the flows
and the service table type against Home Assistant's own schema library, which
voluptuous doesn't satisfy statically, so they're left out.

Bank tests use made-up data only: `tests/bank/household_data.py` is a household of two
partners (Person A, Person B), Employer A and B, a supermarket, a landlord and
`NL00TEST…` IBANs. Keep real names, IBANs, account numbers, amounts and shops
out of fixtures, docs, examples, commits and logs: the repository is public.

The tests use `pytest-homeassistant-custom-component`, which pulls a matching Home
Assistant. HA is Linux-first (its runner imports `fcntl`) and 2026.3+ needs Python
3.14, so run the suite on Linux/macOS with Python 3.14 — it won't import on Windows.

The **Validate** workflow runs on every push: `hacs/action` (integration category),
Home Assistant's `hassfest`, and the `pytest` suite. All must pass. Full behaviour can
only be verified on a real Home Assistant with a Companion-paired Apple TV — call
`fibbers_bridge.atv_swipe` from Developer Tools and watch the TV.

## The contract is a promise

Cards depend on the service/command names and fields. **Only add** — never rename or
remove a field without a deprecation window. New capabilities get new services; new
options get new *optional* fields. See `docs/API.md` for the versioning policy.

## Home Assistant gotchas

- The Apple TV manager lives on `entry.runtime_data` (HA 2024.6+; `hacs.json`
  requires 2025.1). It isn't a public API — guard every access (see `_resolve_atv`).
- pyatv touch requires the **Companion** protocol (tvOS 15+); MRP-only devices won't
  have `atv.touch`. Feature-detect with `atv.features.in_state(...)`.
- Keep `manifest.json` `version` in sync with the git tag on release.

## Releasing

Commit + tag `X.Y.Z` (a `vX.Y.Z` tag also works); the `Release` workflow cuts the GitHub release. HACS
installs the tagged `custom_components/fibbers_bridge/`. Bump `version` in
`manifest.json` and add a `CHANGELOG.md` entry (`## [X.Y.Z] — YYYY-MM-DD`).
