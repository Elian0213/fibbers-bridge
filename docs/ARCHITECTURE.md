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

Home Assistant's entry points sit at the root, as the integration file-structure
guidelines expect; everything else lives in a package per area:

```
custom_components/fibbers_bridge/
  __init__.py       setup per entry kind; async_setup registers every action
  config_flow.py    the entry menu: bank, household, Philips TV, plain services entry
  sensor.py         the sensor platform: hands each entry to its area's sensors
  number.py  button.py  the household's number and button
  services.py       registers each area's services and websocket commands
  actions.py        the handler shape, the service table and the websocket twin
  runtime.py        what the TV, Apple TV and probe areas keep across entries
  diagnostics.py    const.py    icons.json    services.yaml    strings.json    translations/
  bank/             one Enable Banking login per entry
    api.py            the signed Enable Banking client (protocol code only)
    coordinator.py    BankCoordinator: sync, re-auth, classify, the per-bank view
    store.py          the SQLite transaction database (fibbers_bridge.db)
    config_flow.py    key upload → bank → OAuth, re-auth, options
    entry.py  entity.py  sensor.py  services.py
  household/        the one Household entry and what the banks share
    data.py           FinanceData: the database, the banks, the household, its settings
    config.py         HouseholdConfig: options and subentries read into plain values
    config_flow.py    adding the household (with default categories and stores), its options
    subentry_flow.py  the lists: category, amount_rule, store, own_account,
                      savings_account, fixed_cost
    coordinator.py    HouseholdCoordinator: incomes, period, fixed costs, savings,
                      day budget, health, categories; never reads a bank
    entry.py  entity.py  sensor.py  number.py  button.py  services.py
  finance/          pure: no Home Assistant imports, unit-tested directly
    rules.py  classify.py  merchants.py  redact.py  labels.py  detail.py  kinds.py  household.py
    dates.py  payday.py  income.py  fixed_costs.py  savings.py  moves.py  set_aside.py  day_budget.py  health.py
    insights.py  calculation.py  preview.py  periods.py  query.py  questions.py  table.py  transactions.py
    money_flow.py
  philips/          ambilight.py, jointspace.py (API), tvprobe.py, tvsettings.py,
                    remote.py, keyseq.py, macros.py (+ macros/), fanout.py,
                    sensor.py, entry.py, services.py
  appletv/          touch.py (TouchLane), services.py (resolve_atv, swipe/touch/click/key)
  probe/            notebook.py (the journal), export.py (markdown, macros), services.py
tests/              tests/bank (finance and bank), tests/philips, tests/appletv, tests/probe,
                    and setup, flows, access, errors and translations at the root
```

## Design rules

- **Pure logic is separate.** `finance/`, `philips/keyseq.py` and
  `appletv/touch.py` have no Home Assistant imports: plain data in, plain data
  out, a unit test per rule. Coordinators load and sync; entities and actions
  only read what the coordinators worked out.
- **Protocol code stays in its client.** `bank/api.py` and `philips/jointspace.py`
  are the only modules that talk to a remote API, the way core keeps protocol code
  in a library.
- **Actions are registered once.** Each area lists its `SERVICES` and
  `WS_COMMANDS` in its `services.py`; the root `services.py` registers them all
  from `async_setup`, so they exist without any entry. A handler is
  `(hass, data, context)`, and `actions.ws_twin` gives a service a websocket
  command with the same handler.
- **Errors are translated.** Actions raise `ServiceValidationError` with a
  `translation_key` from `exceptions` in `strings.json`; the websocket twin sends
  the same message as `fibbers_bridge_error`. No bare strings, no tracebacks.
- **Keys, not sentences.** Notes, explanations, signals and advice are keys with
  params; category and allowance labels are translations under `selector`. The
  cards build the sentences in their own language.
- **Tests mirror the code**, with made-up data only.

## Bank and household

```
  Enable Banking ──► BankCoordinator (bank/coordinator.py), one per bank entry
                       │  reads at the times of finance/reads.py; a sync writes what it read
                       ▼
               fibbers_bridge.db (bank/store.py)  ◄── day budgets, category overrides
                       │  loaded once per entry, kept in memory
                       ▼
               classified through the shared Household and HouseholdConfig
                       │  balances, recent transactions, next payday per bank
                       ▼
           HouseholdCoordinator (household/coordinator.py), on the Household entry
             finance: income ─ period ─ fixed_costs ─ savings ─ day_budget ─ health
                       ▼
     household sensors, sensor.bank_<category>_periode, the bank_* queries
```

- **FinanceData is the shared state.** `household/data.py` keeps one
  `FinanceData` in `hass.data`: the database, the loaded bank coordinators, the
  household coordinator, the `Household` (every account of every bank and whose
  it is), the `HouseholdConfig`, the household's period, the holiday calendar and
  the category overrides. The first bank or household entry to load opens the
  database; the last to unload closes it.
- **The Household entry owns the household.** Exactly one (unique id
  `household`), started by the first bank through a `system` flow. It holds the
  household's options and subentries and its sensors. Without it the banks still
  sync and use the defaults.
- **Lists are subentries.** Categories, amount rules, store brands, own accounts,
  savings account names and fixed-cost corrections are config subentries of the
  Household entry, so Home Assistant gives each its own list with add, edit and
  delete. `household/config.py` reads them, with the options, into one frozen
  `HouseholdConfig` per change.
- **No reload on a settings change.** A household option or subentry change
  rebuilds the `Household`, lets every bank classify again and recomputes the
  household, in place. Only a category that comes or goes reloads the Household
  entry, to add or drop its sensor. Bank options reload that bank entry, which
  never reads the bank.
- **One period.** The household coordinator works out the period from the main
  earner's salary and shares it; every bank's period-based numbers follow it. It
  has no update interval: it recomputes when a bank updates (a sync, midnight, a
  payday helper change) or the settings change, once when several banks change
  together (`one_update`).
- **Only what changed.** A payment keeps its category and its row until the payment, the
  rules, the own accounts or the names change (`classify.Sorted`, `transactions.Shown`).
  Past days without a kept budget are worked out one at a time, so the event loop gets
  its turn in between.
- **Two dates.** `d` is the booking, `made` the day the payment was made.
  `finance/dates.made_on` gives the day to count on; use `d` only for incomes, bills and
  how far back the bank goes. `transaction_key` has `d` in it and never `made`.
- **Store.** stdlib `sqlite3` on its own single-thread executor with one
  connection, WAL, and `PRAGMA user_version` migrations. Rows are keyed by
  (account, transaction key), so re-reads and a joint account two banks link are
  stored once. Each bank's small `.storage` file keeps only read stamps,
  balances and the extra-income tally.
