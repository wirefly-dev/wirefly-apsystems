"""Writes examples/tests: the test flows of the pack, run in a real Wirefly (tests/test_flows.py).

The tab "Fake API" answers as the APsystems OpenAPI would, from the same Wirefly (HTTP in nodes under
/fake-aps/…), with the shapes the real API sends: the checks need no APsystems account. Each check is a small
flow: an inject (and a Function setting msg.date when the check needs a day), the node under test, a Function
gathering what comes out (messages or errors) and deciding after SETTLE seconds, a Light on the Tests page, and
a link to the Summary tab that counts them.

    uv run python scripts/build_test_flows.py
"""

from __future__ import annotations

import re
import shutil
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent / "examples" / "tests"
CHANNEL = "apsystems-tests-results"
BASE = "http://127.0.0.1:${WIREFLY_PORT:-1890}/fake-aps"
ACCOUNT = {"name": "test account", "app_id": "test-app", "app_secret": "test-secret", "sid": "SID1", "url": BASE}
ACCOUNTS = {  # id → config: the main one, one APsystems refuses, one with a monthly limit of 1 call
    "account": ACCOUNT,
    "account-refused": {**ACCOUNT, "name": "refused account", "sid": "BADSIG"},
    "account-limited": {**ACCOUNT, "name": "1 call a month", "limit": 1},
}

# what the fake API answers: path (after /fake-aps) → data, or a function of the query in the Function's code
P = "/user/api/v2/systems"
FAKE_CODE = '''\
P = "/fake-aps/user/api/v2/systems"
MINUTELY = {
    "today": "0.12",
    "time": ["08:15", "08:20", "08:25", "08:30"],
    "power": [0, 18, 42, None],
    "energy": ["0.00", "0.01", "0.03", "0.03"],
}
STATIC = {
    f"{P}/summary/SID1": {"today": "8.41", "month": "212.30", "year": "1834.02", "lifetime": "6120.75"},
    f"{P}/SID1/devices/ecu/summary/ECU1": {"today": None, "month": None, "year": "3153.66", "lifetime": "10161.44"},
    f"{P}/SID1/devices/inverter/summary/INV1": {"d1": "1.5", "m1": "40", "y1": "402.14", "t1": "1297.68",
                                                "d2": "1.25", "y2": "385.46", "t2": "1252.45"},
    f"{P}/details/SID1": {"capacity": "3", "timezone": "Europe/Paris", "create_date": "2024-03-13",
                          "ecu": ["ECU1"], "sid": "SID1", "type": 1},
    f"{P}/inverters/SID1": [{"eid": "ECU1", "inverter": [{"uid": "INV1", "type": "DS3", "subType": "DS3-L"},
                                                         {"uid": "INV2", "type": "DS3", "subType": "DS3-L"}]}],
    f"{P}/SID1/devices/inverter/batch/energy/ECU1": {"time": ["08:15", "08:20"],
                                                     "power": {"INV1-1": ["0", "200"], "INV1-2": ["0", "150"]}},
}
SIGNED = ("X-CA-AppId", "X-CA-Timestamp", "X-CA-Nonce", "X-CA-Signature-Method", "X-CA-Signature")


def answer(path, query, headers):
    """The body APsystems would send: {"code": 0, "data": …}, or {"code": <error>}."""
    names = {k.lower() for k in headers}
    if not all(h.lower() in names for h in SIGNED):
        return {"code": 2003}  # not signed
    if path.endswith("/BADSIG"):
        return {"code": 2003}
    level, day = query.get("energy_level"), query.get("date_range", "")
    if day.startswith("1999"):
        return {"code": 1001}
    if path == f"{P}/energy/SID1":
        data = {
            "hourly": ["0"] * 8 + ["0.01", "0.18", "0.31"] + ["0"] * 13,
            "daily": [str(d) for d in range(1, 29)],
            "monthly": ["134.86", "168.68", None, None, None, None, None, None, None, None, None, None],
            "yearly": ["1000.5", "3153.66"],
        }.get(level)
        return {"code": 0, "data": data} if data is not None else {"code": 4000}
    if path == f"{P}/SID1/devices/ecu/energy/ECU1" and level == "minutely":
        if day.startswith("2001"):  # a day not started yet: nothing reported
            return {"code": 0, "data": {"today": None, "time": [], "power": [], "energy": []}}
        return {"code": 0, "data": MINUTELY}
    if path in STATIC:
        return {"code": 0, "data": STATIC[path]}
    return {"code": 4000}


def on_message(msg, send):
    req = msg["req"]
    msg["payload"] = answer(req["path"], req.get("query") or {}, req.get("headers") or {})
    msg["statusCode"] = 200  # APsystems answers HTTP 200 even when it refuses
    return msg
'''
FAKE_PATHS = [
    f"{P}/summary/SID1",
    f"{P}/summary/BADSIG",
    f"{P}/SID1/devices/ecu/summary/ECU1",
    f"{P}/SID1/devices/inverter/summary/INV1",
    f"{P}/details/SID1",
    f"{P}/inverters/SID1",
    f"{P}/energy/SID1",
    f"{P}/SID1/devices/ecu/energy/ECU1",
    f"{P}/SID1/devices/inverter/batch/energy/ECU1",
]


@dataclass
class Check:
    tab: str
    label: str
    type: str
    verdict: str  # body of verdict(msgs) -> (ok, shown)
    config: dict[str, Any] = field(default_factory=dict)
    dates: list[str] | None = None  # msg.date of each message sent (None: one message, no date)
    account: str = "account"
    errors: bool = False  # the node's errors go to the check (not its output)
    settle: float = 1.0

    @property
    def slug(self) -> str:
        return re.sub(r"[^a-z0-9]+", "-", self.label.lower()).strip("-")


TABS = {
    "totals": ("Totals", "The energy of today, the month, the year and the lifetime: system, ECU, inverter."),
    "power": ("Power", "The last power reported and the day's curve; each input of each inverter."),
    "energy": ("Energy", "The energy of each hour, day, month or year, ready for a Chart by category."),
    "devices": ("Devices", "The installation: its capacity, ECUs and inverters."),
    "apsystems-errors": (
        "Errors",
        "What APsystems refuses is an error a Catch node gets, with the code and its meaning.",
    ),
}

ERR = "shown = [m.get('error', {}).get('message', 'no error') for m in msgs]\n"

CHECKS = [
    Check(
        "totals",
        "System",
        "apsystems-summary",
        "p = msgs[0]['payload']\nreturn p == {'today': 8.41, 'month': 212.3, 'year': 1834.02, 'lifetime': 6120.75}, p",
    ),
    Check(
        "totals",
        "Nothing produced counts 0",
        "apsystems-summary",
        "p = msgs[0]['payload']\nreturn p == {'today': 0.0, 'month': 0.0, 'year': 3153.66, 'lifetime': 10161.44}, p",
        {"level": "ECU"},  # the ECU found by itself: the first of the system
    ),
    Check(
        "totals",
        "Inverter and its inputs",
        "apsystems-summary",
        "p = msgs[0]['payload']\n"
        "return (p['today'], p['year'], p['channels']['2']['lifetime'], p['channels']['1']['month']) "
        "== (2.75, 787.6, 1252.45, 40.0), p",
        {"level": "inverter", "device": "INV1"},
    ),
    Check(
        "power",
        "Last power and the day's curve",
        "apsystems-power",
        "m = msgs[0]\n"
        "return (m['payload'], m['time'], m['today'], m['series']) == "
        "(42.0, '08:25', 0.12, {'08:15': 0.0, '08:20': 18.0, '08:25': 42.0}) and isinstance(m['at'], int), m",
    ),
    Check(
        "power",
        "No power yet",
        "apsystems-power",
        "m = msgs[0]\nreturn m['payload'] is None and m['series'] == {} and m['time'] is None, m",
        dates=["2001-06-01"],
    ),
    Check(
        "power",
        "Each inverter input",
        "apsystems-power",
        "m = msgs[0]\nreturn (m['payload'], m['channels']) == (350.0, {'INV1-1': 200.0, 'INV1-2': 150.0}), m",
        {"level": "inverters", "ecu": "ECU1"},
    ),
    Check(
        "energy",
        "Each hour",
        "apsystems-energy",
        "m = msgs[0]\nreturn (len(m['payload']), m['payload']['09:00'], m['total']) == (24, 0.18, 0.5), m['payload']",
        {"each": "hour"},
    ),
    Check(
        "energy",
        "Each day of February",
        "apsystems-energy",
        "m = msgs[0]\nreturn (list(m['payload'])[-1], m['payload']['28'], m['date']) == ('28', 28.0, '2026-02-10'), m",
        {"each": "day"},
        dates=["2026-02-10"],
    ),
    Check(
        "energy",
        "Each month",
        "apsystems-energy",
        "m = msgs[0]\nreturn (m['payload']['Feb'], m['payload']['Dec'], m['total']) == (168.68, 0.0, 303.54), m['payload']",
        {"each": "month"},
    ),
    Check(
        "energy",
        "Each year",
        "apsystems-energy",
        "import datetime\ny = datetime.date.today().year\n"
        "return msgs[0]['payload'] == {str(y - 1): 1000.5, str(y): 3153.66}, msgs[0]['payload']",
        {"each": "year"},
    ),
    Check(
        "devices",
        "Capacity, ECUs and inverters",
        "apsystems-devices",
        "p = msgs[0]['payload']\n"
        "return (p['capacity'], p['ecus'][0]['eid'], [i['uid'] for i in p['ecus'][0]['inverters']]) "
        "== (3.0, 'ECU1', ['INV1', 'INV2']), p",
    ),
    Check(
        "apsystems-errors",
        "Refused signature",
        "apsystems-summary",
        ERR + "return len(msgs) == 1 and 'APsystems error 2003 SIGNATURE_ERROR' in shown[0], shown",
        account="account-refused",
        errors=True,
    ),
    Check(
        "apsystems-errors",
        "No data",
        "apsystems-energy",
        ERR + "return len(msgs) == 1 and 'APsystems error 1001 NO_DATA' in shown[0], shown",
        dates=["1999-05-01"],
        errors=True,
    ),
    Check(
        "apsystems-errors",
        "Not a date",
        "apsystems-power",
        ERR + "return len(msgs) == 1 and \"msg.date 'soon' is not a date\" in shown[0], shown",
        dates=["soon"],
        errors=True,
    ),
    Check(
        "apsystems-errors",
        "Calls per month used up",
        "apsystems-summary",
        # the count lasts the month: on a later run the first message is refused too
        ERR + "return 1 <= len(msgs) <= 2 and 'calls of this month are used up' in shown[-1], shown",
        dates=["", ""],
        account="account-limited",
        errors=True,
    ),
]

CHECK_CODE = """\
import asyncio

LABEL = {label!r}
SETTLE = {settle!r}  # seconds to wait after the first message, for the ones that follow


def verdict(msgs):
{verdict}


MSGS = []  # not in the context, which is kept: the code runs afresh at each start, so a restart runs the check again
RUN = {{}}  # the pending verdict


async def decide(send):
    await asyncio.sleep(SETTLE)
    msgs = MSGS[:]
    try:
        ok, shown = verdict(msgs)
    except Exception as exc:  # a message of the wrong shape fails the check
        ok, shown = False, f"{{type(exc).__name__}}: {{exc}}"
    ok = bool(ok)
    node.status("green" if ok else "red", "as expected" if ok else f"got {{shown!r}}"[:120])
    await send({{"payload": shown, "ok": ok, "topic": LABEL}})


def on_message(msg, send):
    MSGS.append(msg)
    if len(MSGS) == 1:
        RUN["task"] = asyncio.ensure_future(decide(send))
"""

DATES_CODE = '''\
DATES = {dates!r}


async def on_message(msg, send):
    """One message per day to ask about (an empty one: today)."""
    for d in DATES:
        out = dict(msg)
        if d:
            out["date"] = d
        await send(out)
'''

SUMMARY_CODE = '''\
TOTAL = {total}


def on_message(msg, send):
    """Counts the results of the checks (one per Light of the Tests page)."""
    results = context.get("results", {{}})
    results[msg["topic"]] = bool(msg.get("ok"))
    context.set("results", results)
    failed = sorted(k for k, ok in results.items() if not ok)
    passed = sum(results.values())
    ok = passed == TOTAL
    text = f"{{passed}}/{{TOTAL}} passed"
    if failed:
        text += " — failed: " + ", ".join(failed)
    elif len(results) < TOTAL:
        text += f" — {{TOTAL - len(results)}} waiting"
    node.status("green" if ok else ("red" if failed else "blue"), text[:120])
    return {{"payload": text, "ok": ok, "topic": "All tests"}}
'''


def node(id_: str, type_: str, x: int, y: int, config: dict[str, Any] | None = None, wires=None, **extra) -> dict:
    n = {"id": id_, "type": type_, "x": x, "y": y, "config": config or {}, "wires": wires if wires is not None else []}
    n.update(extra)
    return n


def dump(path: Path, data: Any) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110))


def fake_tab(flows_dir: Path) -> None:
    (flows_dir / "fake-api").mkdir()
    (flows_dir / "fake-api" / "fake-api-answer.py").write_text(FAKE_CODE)
    nodes = [
        node("fake-about", "comment", 0, -90, {"name": "Fake API", "text": "Answers as the APsystems OpenAPI would."}),
        node(
            "fake-answer",
            "function",
            460,
            0,
            {"name": "answer", "code": {"$file": "fake-api/fake-api-answer.py"}},
            [["fake-response"]],
        ),
        node("fake-response", "http-response", 690, 0, {"name": "send"}),
    ]
    for i, path in enumerate(FAKE_PATHS):
        nodes.append(
            node(
                f"fake-in-{i}",
                "http-in",
                0,
                i * 70,
                {"name": path.rsplit("/", 2)[-2], "method": "GET", "url": "/fake-aps" + path},
                [["fake-answer"]],
            )
        )
    for i, (aid, cfg) in enumerate(ACCOUNTS.items()):
        nodes.append(node(aid, "apsystems-account", 920, i * 90, cfg))
    dump(flows_dir / "fake-api.yaml", {"id": "fake-api", "label": "Fake API", "nodes": nodes})


def build() -> None:
    if ROOT.exists():
        shutil.rmtree(ROOT)
    flows_dir = ROOT / "flows"
    flows_dir.mkdir(parents=True)
    layouts = [
        {"id": "apsystems-summary-light", "x": 0, "y": 0, "w": 3, "h": 1},
        {"id": "apsystems-summary-text", "x": 3, "y": 0, "w": 9, "h": 1},
    ]
    order = ["apsystems-summary", "fake-api"]
    fake_tab(flows_dir)

    for tab, (title, about) in TABS.items():
        (flows_dir / tab).mkdir()
        nodes = [
            node(f"{tab}-about", "comment", 0, -90, {"name": title, "text": about}),
            node(f"{tab}-report", "link-out", 1380, -90, {"name": "to the summary", "channel": CHANNEL}),
        ]
        refs: set[str] = set()
        y = 0
        for c in [c for c in CHECKS if c.tab == tab]:
            base = f"{tab}-{c.slug}"
            label = f"{title} · {c.label}"
            check_id, light_id, nut = f"{base}-check", f"{base}-light", f"{base}-node"
            (flows_dir / tab / f"{base}-check.py").write_text(
                CHECK_CODE.format(label=label, settle=float(c.settle), verdict=textwrap.indent(c.verdict, "    "))
            )
            nodes.append(
                node(
                    check_id,
                    "function",
                    920,
                    y,
                    {"name": f"check: {c.label}", "code": {"$file": f"{tab}/{base}-check.py"}},
                    [[light_id, f"{tab}-report"]],
                )
            )
            nodes.append(
                node(
                    light_id, "ui-light", 1150, y, {"name": c.label, "group": "Tests", "label": label, "property": "ok"}
                )
            )
            layouts.append(
                {"id": light_id, "x": 3 * (len(layouts) - 2) % 12, "y": 1 + (len(layouts) - 2) // 4, "w": 3, "h": 1}
            )
            ref = f"{tab}-{c.account}"
            if ref not in refs:
                nodes.append(node(ref, "server-ref", 0, -200 - 70 * len(refs), {"server": c.account}))
                refs.add(ref)
            nodes.append(
                node(
                    nut,
                    c.type,
                    460,
                    y,
                    {"name": c.label, **c.config},
                    [[] if c.errors else [check_id]],
                    uses={"account": ref},
                )
            )
            first = nut
            if c.dates is not None:
                setter = f"{base}-dates"
                (flows_dir / tab / f"{setter}.py").write_text(DATES_CODE.format(dates=c.dates))
                nodes.append(
                    node(
                        setter, "function", 230, y, {"name": "dates", "code": {"$file": f"{tab}/{setter}.py"}}, [[nut]]
                    )
                )
                first = setter
            nodes.append(
                node(f"{base}-in", "inject", 0, y, {"name": c.label, "once": True, "payload": '"go"'}, [[first]])
            )
            if c.errors:
                nodes.append(
                    node(
                        f"{base}-error", "catch", 690, y + 60, {"scope": "selected nodes", "nodes": [nut]}, [[check_id]]
                    )
                )
            y += 140
        dump(flows_dir / f"{tab}.yaml", {"id": tab, "label": title, "nodes": nodes})
        order.append(tab)

    total = len(CHECKS)
    (flows_dir / "apsystems-summary").mkdir()
    (flows_dir / "apsystems-summary" / "apsystems-summary-count.py").write_text(SUMMARY_CODE.format(total=total))
    dump(
        flows_dir / "apsystems-summary.yaml",
        {
            "id": "apsystems-summary",
            "label": "Summary",
            "nodes": [
                node(
                    "apsystems-summary-about",
                    "comment",
                    0,
                    -90,
                    {"name": "Summary", "text": f"Every check reports here through the link channel `{CHANNEL}`."},
                ),
                node(
                    "apsystems-summary-in",
                    "link-in",
                    0,
                    0,
                    {"name": "results", "channel": CHANNEL},
                    [["apsystems-summary-count"]],
                ),
                node(
                    "apsystems-summary-count",
                    "function",
                    230,
                    0,
                    {"name": "count the results", "code": {"$file": "apsystems-summary/apsystems-summary-count.py"}},
                    [["apsystems-summary-light", "apsystems-summary-text"]],
                ),
                node(
                    "apsystems-summary-light",
                    "ui-light",
                    460,
                    0,
                    {"name": "All tests", "group": "Tests", "label": "All tests", "property": "ok"},
                ),
                node(
                    "apsystems-summary-text",
                    "ui-text",
                    460,
                    90,
                    {"name": "Results", "group": "Tests", "label": "Results"},
                ),
            ],
        },
    )
    (ROOT / "dashboard.yaml").write_text(
        yaml.safe_dump({"pages": ["Tests"], "layouts": {"Tests": layouts}}, sort_keys=False)
    )
    (ROOT / "wirefly.yaml").write_text(yaml.safe_dump({"name": "apsystems-tests", "flows": order}, sort_keys=False))
    print(f"{total} checks in {len(order)} tabs → {ROOT}")


if __name__ == "__main__":
    build()
