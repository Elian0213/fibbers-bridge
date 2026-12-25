# Contributing to Fibbers Bridge

Fibbers Bridge is a single Home Assistant **custom integration** (HACS integration
category), the backend companion to the [Fibbers](https://github.com/Elian0213/fibbers-home-assistant)
dashboard plugin. It ships no frontend; it publishes services, websocket commands
and sensors that any card or automation can use.

The code layout and the design rules are in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md); the contract is
[docs/API.md](docs/API.md).

## Workflow

1. Branch off `main`.
2. Change the code, with tests next to it (`tests/` mirrors the areas; pure
   `finance/` logic gets a unit test per rule).
3. A new service or websocket command: its handler in the area's `services.py`,
   its form (selectors) in `services.yaml`, its texts and error messages in `strings.json`
   (`translations/en.json` is a copy; `nl.json` covers the bank and household),
   and its fields and result in `docs/API.md`.
4. Run the tests, lint and types (below), then open a PR. The **Validate**
   workflow runs HACS, `hassfest`, ruff, mypy and the tests on every push; all must pass.

## Tests

No build step (pure Python + YAML/JSON). The tests use
`pytest-homeassistant-custom-component`, which pulls a matching Home Assistant.
HA is Linux-first and 2026.3+ needs Python 3.14, so the suite doesn't import on
Windows. Run it in Docker, in an image with `requirements-test.txt` installed
(here `fibbers-test:frontend`):

```bash
MSYS_NO_PATHCONV=1 docker run --rm -v "$(pwd -W):/src" -w /src fibbers-test:frontend \
  sh -c 'python -m pytest -q -p no:cacheprovider; ruff check .; ruff format --check .; mypy'
```

(`$(pwd -W)` is Git Bash on Windows; use `$(pwd)` on Linux or macOS.) Without
Docker, on Linux or macOS with Python 3.14:

```bash
pip install -r requirements-test.txt
pytest -q
ruff check .
ruff format --check .
mypy
```

`git config blame.ignoreRevsFile .git-blame-ignore-revs` keeps the formatting commit out
of `git blame`.

Mypy checks the modules listed in `pyproject.toml` (`finance/` whole). The TV
modules, the flows and the service table type against Home Assistant's schema
library, which voluptuous doesn't satisfy statically, so they're left out.

Full Apple TV behaviour can only be verified on a real Home Assistant with a
Companion-paired Apple TV: call `fibbers_bridge.atv_swipe` from Developer Tools
and watch the TV.

## Invented data only

The repository is public. Fixtures, docs, examples, commits and logs use made-up
data only: `tests/bank/household_data.py` is a household of two partners
(Person A, Person B), Employer A and B, a supermarket, a landlord and
`NL00TEST…` IBANs. In docs use names like Alex, Example Shop, amounts like 10.00
and ids like `sensor.bank_a_current_account_0001_balance`. Keep real names,
IBANs, account numbers, amounts and shops out.

## The contract

Cards depend on the service and command names, fields, sensor ids and
attributes. Add rather than rename; a change that breaks a card is called out in
`CHANGELOG.md`.

## Home Assistant gotchas

- The Apple TV manager lives on the core `apple_tv` entry's `runtime_data`. It
  isn't a public API: guard every access (see `resolve_atv`).
- pyatv touch requires the **Companion** protocol (tvOS 15+); MRP-only devices
  have no `atv.touch`. Feature-detect with `atv.features.in_state(...)`.
- `manifest.json` lists `pyatv` and `ha-philipsjs` as minimum versions (`>=`), so
  they follow core's `apple_tv` / `philips_js` (hassfest rejects exact pins).

## Releasing

Bump `version` in `manifest.json`, add a `CHANGELOG.md` entry
(`## [X.Y.Z] — YYYY-MM-DD`), merge, and tag `X.Y.Z` on `main`. The `Release`
workflow cuts the GitHub release; HACS installs the tagged
`custom_components/fibbers_bridge/`.
