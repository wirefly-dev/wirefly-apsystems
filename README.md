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

## Nodes

You need API access to your EMA account: ask APsystems for it (an *App ID* and an *App secret*). The
*System ID* (`sid`) is in EMA.

Drop one **APsystems account** node, then wire the **account** port (top) of the other nodes to it. They call
the API when a message reaches them, never on their own: an Inject decides how often.

What fails (wrong keys, no data for that day, calls used up) is the node's error, in APsystems' words with its
code (`APsystems error 1001 NO_DATA: No data`), for a Catch node; the message is not sent on. While a node
works, its status shows its last answer and when it came (`42 W · 14:35`).

### APsystems account

![APsystems account: the keys, and the calls of the month](docs/nodes/apsystems-account.png)

The account the other nodes use: the keys that sign their requests, and the count of the month's calls.

- **App ID**, **App secret**: given by APsystems. The secret is kept out of the flow files, in the project's
  `secrets.yaml`. `${VAR}` reads them from an Env node.
- **System ID**: the `sid` of your installation in EMA (the APsystems devices node shows it too).
- **Calls per month**: APsystems limits the calls of an account each month. Past this number the nodes
  refuse, without calling, until the 1st. `0`: no limit here.
- **Signature** and **Address**: leave them as they are, unless APsystems tells you otherwise.

Its status counts the calls: `42/2000 calls in December`. It is red with the last error, or until the keys
are given. The count survives a restart.

A budget: power every 5 minutes from 7:00 to 22:00 is 180 calls a day, about 5,600 a month; every 15
minutes, under 2,000. Retries after a network error count too.

### APsystems summary

![APsystems summary: the energy so far, every hour](docs/nodes/apsystems-summary.png)

The energy produced today, this month, this year and since the start, in kWh: one call per message.

`payload` is `{today, month, year, lifetime}`. **Of** chooses the whole system, one ECU or one inverter
(**Device**: its id; empty, the first ECU). For an inverter, `channels` gives the same per input. `data` is
APsystems' answer as it came, where a period it left out is `null`: to tell "nothing produced" from "not
known".

### APsystems power

![APsystems power: the power now, every 30 minutes](docs/nodes/apsystems-power.png)

The power the panels produce, as the ECU last reported it (every 5 minutes, a few minutes late), and the
day's curve: one call per message.

Of the **system**:

- `payload`: the last power in W (`null` at night, before the first report);
- `time` (`"14:35"`) and `at` (ms): when it was reported;
- `today`: the day's energy in kWh;
- `series`: the day's curve, `{"08:15": 0, "08:20": 42, …}`, for a Chart.

Of the **inverters**: `payload` the total in W, and `channels` the power of each input of each inverter.
**ECU** picks one ECU (empty: the first). `msg.date` (`YYYY-MM-DD`) asks for another day than today.

### APsystems energy

![APsystems energy: the energy of each day of the month](docs/nodes/apsystems-energy.png)

The energy of each hour of a day, each day of a month, each month of a year or each year, in kWh, for
charts and reports: one call per message.

`payload` is `{label: kWh}` in order (`{"1": 6.66, "2": 11.02, …}` by day), ready for a Chart by category;
`total` is the sum. The period is today's day, month or year, or the one of `msg.date` (`YYYY-MM-DD`).
**Of** is the system or one ECU. A period without any data (before the installation) is error 1001 NO_DATA.

### APsystems devices

![APsystems devices: the ECUs and the inverters](docs/nodes/apsystems-devices.png)

The installation: its capacity (kW), its time zone, its ECUs and their inverters, with their ids and models.
Two calls per message. Use it once to find the ids the other nodes take; they also read its list, kept a
day, to find the first ECU.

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
