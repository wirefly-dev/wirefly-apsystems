# Wirefly — APsystems

APsystems nodes for Wirefly: the production of APsystems microinverters (DS3, QS1, EZ1…), read from the
EMA cloud through its OpenAPI. The power now and the day's curve, the energy of today, the month, the year,
each hour, day, month or year, and the list of ECUs and inverters. Unofficial: not affiliated with APsystems.

## Install

In Wirefly: **Manage palette** › **Install**, pick **APsystems** in the catalogue, or *From git* with this
repository's address, `https://github.com/wirefly-dev/wirefly-apsystems` (a path to a local clone works
too), then **Preview**. Wirefly reads `wirefly-pack.toml` and shows every check it made: the Wirefly version it
needs (0.17 or later) and the node file. No Python dependency to install. The nodes appear in the palette's
**Energy** category.

## Use

You need API access to your EMA account: ask APsystems for it (an *App ID* and an *App secret*). The
*System ID* (`sid`) is in EMA.

1. Drop an **APsystems account** node: App ID, App secret (kept in the project's `secrets.yaml`), System ID,
   and **Calls per month**: APsystems limits the calls of an account each month, the nodes stop at this
   number until the 1st (`0`: no limit). Its status counts them: `42/1000 calls in December`.
2. Drop the other nodes and wire their **account** port (top) to it. They call the API when a message
   reaches them, never on their own: an Inject decides how often.

| Node | Calls | Out |
| --- | --- | --- |
| APsystems power | 1 | `payload` the last power in W (`null` at night), `time`, `at`, `today` (kWh), `series` the day's curve; or each inverter input (`channels`) |
| APsystems summary | 1 | `payload` `{today, month, year, lifetime}` in kWh, of the system, an ECU or an inverter (with its `channels`) |
| APsystems energy | 1 | `payload` `{label: kWh}` of each hour, day, month or year, `total` |
| APsystems devices | 2 | `payload` capacity, time zone, ECUs and their inverters with their ids |

`msg.date` (`YYYY-MM-DD`) asks the power or energy nodes for another day than today. What fails (wrong
keys, no data for that day, calls used up) is the node's error, in APsystems' words with its code
(`APsystems error 1001 NO_DATA: No data`), for a Catch node; the message is not sent on.

A budget: power every 5 minutes from 7:00 to 22:00 is 180 calls a day, about 5,600 a month; every
15 minutes, under 2,000. Retries after a network error count too.

## Example flows

`examples/apsystems.yaml` asks for the power every 5 minutes in daytime and the totals every hour, the energy
of each day of the month and the devices on a button. After installing the pack, copy it into the project's
`flows/` folder, restart Wirefly and fill in the account:

```bash
cp examples/apsystems.yaml <project>/flows/
```

## Test flows

`examples/tests` is a Wirefly project that checks the nodes against a fake API it serves itself (its tab
**Fake API**, HTTP in nodes on `/fake-aps`, which check the signature of each request): no APsystems account
needed, no call spent. **All tests** turns green on the **Tests** page when the 15 checks pass (a few
seconds). The fake API is reached on the port of `WIREFLY_PORT` (1890 by default):

```bash
cp -r examples/tests/{flows,dashboard.yaml,wirefly.yaml} <project>/   # an empty project: they replace its flows
```

## Development

```bash
uv sync                 # Wirefly (../wirefly/backend, editable), pytest, hypothesis
uv run wirefly pack check   # the checks Manage palette runs before installing: https://wirefly.dev/nodes/pack-checks/
uv run ruff check . && uv run ruff format --check .   # lint, as the CI
uv run pytest           # WIREFLY_OFFLINE=1 skips the install-as-a-pack test (it needs PyPI)
uv run python scripts/build_test_flows.py   # writes examples/tests again after a change of its checks
```

CI (`.github/workflows/ci.yml`) runs ruff, `wirefly pack check --head` and the tests against the newest Wirefly
release on every push and every Monday; Actions › CI › Run workflow tests another Wirefly tag or branch.

The pack is what `wirefly-pack.toml` names: the node file at the root (`apsystems_nodes.py`) and the package
`wirefly_apsystems/` (the signed client and the reading of the answers, no node). `pyproject.toml`,
`scripts/` and `tests/` are for development only.
