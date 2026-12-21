# Architecture

## The idea

Home Assistant deliberately exposes devices through **stable, generic entity
services** (`media_player.media_seek`, `remote.send_command`, …). That's great until
you want a capability a device has but HA doesn't model — the classic example being
the Apple TV's **touch surface** (continuous swipe/scrub), which only exists over
pyatv's Companion protocol and has no HA service.

**Fibbers Bridge** is a place to put those capabilities. It's a backend integration
that publishes them as:

- **Services** — `fibbers_bridge.atv_swipe`, etc. Good for automations and any card's
  `tap_action: call-service`. Discoverable in Developer Tools → Actions.
- **Websocket commands** — `fibbers_bridge/atv_swipe`, etc. Good for custom cards that
  need to *stream* input at low latency (reusing the frontend's already-open socket),
  e.g. a touchpad card sending a swipe as the finger moves.

Both are plain, documented contracts (see [API.md](API.md)) — nothing is coupled to
the Fibbers cards. This is the "generic API" part: anyone's dashboard can use it.

```
          Lovelace card / automation
                    │  call-service          │  ws command
                    ▼                        ▼
        fibbers_bridge.atv_swipe     fibbers_bridge/atv_swipe
                    └───────────┬────────────┘
                                ▼
                    resolve_atv(device_id)
                                ▼
        device_registry → apple_tv config entry
                                ▼
             entry.runtime_data.atv                  ← live pyatv object
                                ▼
            TouchLane (appletv/touch.py): in order, time-boxed
                                ▼
    atv.touch.action / click, Companion remote_control  ← Companion protocol → Apple TV
```

## Borrowing the Apple TV connection

The core `apple_tv` integration already pairs and holds a live `pyatv` connection.
Rather than pair a second Companion session, Fibbers Bridge **borrows** it:
`device_id` → the device's `apple_tv` config entry → `entry.runtime_data.atv` (the
`AppleTVManager`, on `runtime_data` since HA 2024.6).

That is **internal API** of another integration — the `runtime_data` object is not a
public contract and can change between HA releases. So:

- every access goes through `resolve_atv()` (`appletv/services.py`) and is wrapped;
- capabilities are **feature-detected**: a call is refused only when pyatv reports the
  feature `Unsupported` or `Unavailable` (`atv.features.in_state(...)`);
- failures raise `ServiceValidationError` / send a ws error with a clear message —
  never an unhandled exception.

### Alternative considered (future)

Fibbers Bridge could pair its **own** Companion session via its config flow (host +
credentials), making it independent of the `apple_tv` integration's internals. That's
more robust but asks the user to pair twice and store credentials. For now the borrow
approach wins on simplicity; the own-session path is on the [roadmap](ROADMAP.md) if the
internal API proves fragile.

## Growing into a capability registry

Today there are two device families (Apple TV touch; Philips TV Ambilight, settings,
key sequences and the probe journal). The shape is meant to scale: each
area is a package with its own `services.py`, a table of handlers
`(hass, data, context)` registered as services and, where a card needs it, a ws
command. The root `services.py` registers every area's from `async_setup`. The
bridge stays a thin host; `docs/API.md` stays the single source of truth for the
contract.

## Code layout

Home Assistant's entry points (`__init__.py`, `config_flow.py`, `sensor.py`,
`diagnostics.py`, `repairs.py`, `services.py`) sit at the root, as the integration
file-structure guidelines expect; everything else lives in a package per area:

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

The rules that keep it maintainable:

- **Pure logic is separate.** `bank/logic/` has no Home Assistant imports: plain
  data in, plain data out, a unit test per rule.
- **Protocol code stays in its client.** `bank/api.py` and `philips/jointspace.py`
  are the only modules that talk to a remote API, the way core keeps protocol code
  in a library.
- **Coordinators hold state, entities and actions read it.** `coordinator.py` per
  area, base entities in `entity.py`, actions in `services.py`, registered in
  `async_setup`.
- **Tests mirror the code** (`tests/bank/…`), with made-up data only.

## The bank

The bank import is the one part that holds data, so it's split into pure modules
(no Home Assistant imports, unit-tested directly) and a thin layer that wires them
into Home Assistant.

```
  Enable Banking ──► BankCoordinator (bank/coordinator.py), one per bank entry
                       │  reads at most every update_hours; a sync writes what it read
                       ▼
               fibbers_bridge.db (bank/store.py) ◄──── budget_history
                       │  loaded once per entry, kept in memory
                       ▼
               classify through the Household (bank/logic/household.py)
                       │  category sensors, balances, next payday per entry
                       ▼
           HouseholdCoordinator (bank/household_coordinator.py), on the oldest bank entry
             bank/logic: income ─ fixed_costs ─ savings ─ day_budget ─ health
                       ▼
     sensor.household_day_budget / _money_health / _savings, bank_* services
```

- **Store.** `bank/store.py` keeps every bank entry's transactions in one SQLite file in
  the config directory, `fibbers_bridge.db`: stdlib `sqlite3` on its own
  single-thread executor with one connection (so no two calls touch it at once),
  WAL, and `PRAGMA user_version` migrations. Rows are keyed by (account,
  transaction key), so re-reads and a joint account two entries link are stored
  once. It opens with the first bank entry and closes with the last, or when Home
  Assistant stops. Each entry's small `.storage` file keeps only read stamps,
  balances and the extra-income tally.
- **Household.** `bank/logic/household.py` builds one `Household` from every loaded bank
  entry: the own IBANs (all linked accounts plus each entry's extra ones), each
  account's role (`person`, `joint`, `savings`) and the persons. It lives in
  `hass.data[DOMAIN]["household"]`, is rebuilt when an entry loads or unloads, and
  every coordinator classifies through it, so a transfer between partners at two
  banks is internal on both sides.
- **Host.** The oldest enabled bank entry hosts the `HouseholdCoordinator`, the
  household's options and its three sensors. That coordinator has no update
  interval: it recomputes whenever a bank coordinator updates (a sync, midnight, a
  payday helper change), and never reads a bank. When the host is removed or
  disabled, the next entry reloads and takes over.
- **Pure rules.** In `bank/logic/`, `income.py` finds each person's salary and allowance and the
  next ones; `fixed_costs.py` finds recurring debits and applies the household's
  edits; `savings.py` gives the balance, months and pace; `day_budget.py` spreads
  the money over the days to each income; `health.py` turns all that into signals
  and advice. They take plain data and return plain data, so every rule has its
  own tests.
- **Keys, not sentences.** Notes, explanations, signals and advice are keys with
  params. Home Assistant only translates fixed state values, so the Fibbers cards
  build the sentences in their own language.
- **The service table.** `bank_query`, `bank_periods`, `bank_budget`,
  `bank_day_budget` and `bank_savings` read the household coordinator's data;
  like the other services they're admin only, return data only, and have a
  websocket twin.
