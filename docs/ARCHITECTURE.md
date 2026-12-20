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
                    _resolve_atv(device_id)
                                ▼
        device_registry → apple_tv config entry
                                ▼
             entry.runtime_data.atv                  ← live pyatv object
                                ▼
            TouchLane (touch.py): in order, time-boxed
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

- every access goes through `_resolve_atv()` and is wrapped;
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
key sequences and the probe journal). The shape is meant to scale: each new
capability is a small module of handlers `(hass, data, context)`; one table in
`__init__.py` registers each as a service and, where a card needs it, a ws command. The bridge stays a thin host;
`docs/API.md` stays the single source of truth for the contract.

## The bank

The bank import is the one part that holds data, so it's split into pure modules
(no Home Assistant imports, unit-tested directly) and a thin layer that wires them
into Home Assistant.

```
  Enable Banking ──► BankCoordinator (bank.py), one per bank entry
                       │  reads at most every update_hours; a sync writes what it read
                       ▼
               fibbers_bridge.db (store.py) ◄──── budget_history
                       │  loaded once per entry, kept in memory
                       ▼
               classify through the Household (household.py)
                       │  category sensors, balances, next payday per entry
                       ▼
           HouseholdCoordinator (bank_household.py), on the oldest bank entry
             income.py ─ fixed_costs.py ─ savings.py ─ day_budget.py ─ health.py
                       ▼
     sensor.household_day_budget / _money_health / _savings, bank_* services
```

- **Store.** `store.py` keeps every bank entry's transactions in one SQLite file in
  the config directory, `fibbers_bridge.db`: stdlib `sqlite3` on its own
  single-thread executor with one connection (so no two calls touch it at once),
  WAL, and `PRAGMA user_version` migrations. Rows are keyed by (account,
  transaction key), so re-reads and a joint account two entries link are stored
  once. It opens with the first bank entry and closes with the last, or when Home
  Assistant stops. Each entry's small `.storage` file keeps only read stamps,
  balances and the extra-income tally.
- **Household.** `household.py` builds one `Household` from every loaded bank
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
- **Pure rules.** `income.py` finds each person's salary and allowance and the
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
