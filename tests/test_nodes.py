"""The APsystems nodes against a fake API (an httpx MockTransport): what they send, their statuses, the quota."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError
from wirefly.testing import NodeHarness

import apsystems_nodes
from apsystems_nodes import (
    NO_ACCOUNT,
    NO_KEYS,
    NODES,
    ApsystemsAccount,
    ApsystemsDevices,
    ApsystemsEnergy,
    ApsystemsError,
    ApsystemsPower,
    ApsystemsSummary,
    day_of,
)
from wirefly_apsystems import api

BASE = "/user/api/v2/systems"
ANSWERS = {
    f"{BASE}/summary/SID1": {"today": "8.41", "month": "212.30", "year": "1834.02", "lifetime": "6120.75"},
    f"{BASE}/SID1/devices/ecu/summary/ECU1": {"today": None, "month": "10", "year": "20", "lifetime": "30"},
    f"{BASE}/SID1/devices/inverter/summary/INV1": {"d1": "1.25", "d2": "1.5", "y1": "5", "y2": "6"},
    f"{BASE}/details/SID1": {"capacity": "3", "timezone": "Europe/Paris", "create_date": "2024-03-13"},
    f"{BASE}/inverters/SID1": [
        {
            "eid": "ECU1",
            "inverter": [
                {"uid": "INV1", "type": "DS3", "subType": "DS3-L"},
                {"uid": "INV2", "type": "DS3", "subType": "DS3-L"},
            ],
        }
    ],
    f"{BASE}/SID1/devices/ecu/energy/ECU1": {"today": "3.2", "time": ["08:15", "08:20"], "power": [0, 42]},
    f"{BASE}/SID1/devices/inverter/batch/energy/ECU1": {
        "time": ["08:20"],
        "power": {"INV1-1": ["212"], "INV1-2": ["5"]},
    },
}


class FakeApi:
    """Answers like the API; records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.code = 0  # answer this code to everything when not 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if self.code:
            return httpx.Response(200, json={"code": self.code})
        path = req.url.path
        if (
            path == f"{BASE}/energy/SID1"
            or path == f"{BASE}/SID1/devices/ecu/energy/ECU1"
            and req.url.params.get("energy_level") != "minutely"
        ):
            level = req.url.params["energy_level"]
            data = {"hourly": ["0.5"] * 24, "daily": ["1"] * 31, "monthly": ["10"] * 12, "yearly": ["100", "200"]}[
                level
            ]
            return httpx.Response(200, json={"code": 0, "data": data})
        if path in ANSWERS:
            return httpx.Response(200, json={"code": 0, "data": ANSWERS[path]})
        return httpx.Response(200, json={"code": 1001})

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


@pytest.fixture
def fake(monkeypatch):
    f = FakeApi()
    monkeypatch.setattr(ApsystemsAccount, "transport", httpx.MockTransport(f))
    monkeypatch.setattr(api, "BACKOFF", 0.0)
    return f


@pytest.fixture
async def account(fake):
    """account(**config) -> a started account node."""
    started: list[NodeHarness] = []

    async def make(**config):
        cfg = {"app_id": "APPID", "app_secret": "SECRET", "sid": "SID1", "url": "http://aps.test"} | config
        h = NodeHarness(ApsystemsAccount, cfg, node_id="acc")
        await h.start()
        started.append(h)
        return h

    yield make
    for h in started:
        await h.stop()


@pytest.fixture
async def wire(account):
    """wire(cls, config, acc=None) -> a started node wired to an account (a new one unless given)."""
    started: list[NodeHarness] = []

    async def make(cls, config=None, acc=None):
        acc = acc or await account()
        h = NodeHarness(cls, config or {}, node_id="n")
        h.node.servers["account"] = acc.node
        await h.start()
        started.append(h)
        return h

    yield make
    for h in started:
        await h.stop()


def color(h):
    return (h.status or {}).get("color")


def payload(h):
    assert h.sent, "nothing sent"
    return h.sent[-1][1]


# ---------------------------------------------------------------------------------------------- the account


async def test_account_shows_its_calls(account) -> None:
    acc = await account()
    assert acc.status["color"] == "grey"
    assert acc.status["text"] == f"0 calls in {date.today():%B}"
    lim = await account(limit=100)
    assert lim.status["text"] == f"0/100 calls in {date.today():%B}"


async def test_every_request_counts_and_is_kept_in_the_context(account, fake) -> None:
    acc = await account()
    await acc.node.call("summary")
    assert acc.status["text"] == f"1 call in {date.today():%B}"
    await acc.node.call("details")
    assert acc.node.calls() == 2
    assert acc.node.context.get("calls") == {"month": date.today().strftime("%Y-%m"), "count": 2}


async def test_the_count_starts_again_each_month(account) -> None:
    acc = await account()
    acc.node.context.set("calls", {"month": "1999-01", "count": 500})
    assert acc.node.calls() == 0
    await acc.node.call("summary")
    assert acc.node.calls() == 1


async def test_retries_count_too(account, fake) -> None:
    acc = await account()
    fake.code = 5000
    with pytest.raises(ApsystemsError, match="5000"):
        await acc.node.call("summary")
    assert acc.node.calls() == api.RETRIES + 1
    assert acc.status["color"] == "red" and "5000" in acc.status["text"]
    fake.code = 0
    await acc.node.call("summary")
    assert acc.status["color"] == "grey"  # the next success clears the error


async def test_the_limit_refuses_without_calling(account, fake) -> None:
    acc = await account(limit=2)
    await acc.node.call("summary")
    await acc.node.call("summary")
    with pytest.raises(ApsystemsError, match="the 2 calls of this month are used up"):
        await acc.node.call("summary")
    assert len(fake.requests) == 2
    assert acc.status["color"] == "red" and "used up" in acc.status["text"]


async def test_the_account_signs_with_its_keys(account, fake) -> None:
    acc = await account(signature="HmacSHA1")
    await acc.node.call("summary")
    h = fake.requests[0].headers
    assert h["x-ca-appid"] == "APPID" and h["x-ca-signature-method"] == "HmacSHA1"
    text = f"{h['x-ca-timestamp']}/{h['x-ca-nonce']}/APPID/SID1/GET/HmacSHA1"
    assert h["x-ca-signature"] == api.sign("SECRET", text, "HmacSHA1")
    assert str(fake.requests[0].url).startswith("http://aps.test/")


async def test_a_stopped_account_refuses(account) -> None:
    acc = await account()
    await acc.stop()
    assert acc.node.client is None
    with pytest.raises(ApsystemsError, match="not started"):
        await acc.node.call("summary")
    await acc.stop()  # stopping twice is harmless


async def test_devices_are_kept_a_day(account, fake, monkeypatch) -> None:
    acc = await account()
    first = await acc.node.devices()
    assert await acc.node.devices() is first
    assert len(fake.requests) == 2
    await acc.node.devices(fresh=True)
    assert len(fake.requests) == 4
    monkeypatch.setattr(apsystems_nodes, "DEVICES_TTL", -1)
    await acc.node.devices()
    assert len(fake.requests) == 6
    assert await acc.node.first_ecu() == "ECU1"


async def test_no_ecu(account, monkeypatch) -> None:
    acc = await account()
    monkeypatch.setitem(ANSWERS, f"{BASE}/inverters/SID1", [])
    with pytest.raises(ApsystemsError, match="no ECU"):
        await acc.node.first_ecu()


@pytest.mark.parametrize("empty", ["app_id", "app_secret", "sid"])
async def test_an_account_without_its_keys_is_red_and_calls_nothing(account, fake, empty) -> None:
    acc = await account(**{empty: " "})
    assert acc.status == {"color": "red", "text": NO_KEYS}
    with pytest.raises(ApsystemsError, match="App ID"):
        await acc.node.call("summary")
    assert fake.requests == []


def test_account_config() -> None:
    cfg = ApsystemsAccount.Config.model_validate({})
    assert cfg.url == api.BASE_URL and cfg.limit == 0 and cfg.signature == "HmacSHA256"
    for bad in ({"limit": -1}, {"limit": 1_000_001}, {"signature": "MD5"}, {"app_id": "x" * 201}):
        with pytest.raises(ValidationError):
            ApsystemsAccount.Config.model_validate(bad)
    schema = ApsystemsAccount.Config.model_json_schema()
    assert schema["properties"]["app_secret"]["format"] == "password"


# ---------------------------------------------------------------------------------------------- the nodes


@pytest.mark.parametrize("cls", [ApsystemsSummary, ApsystemsPower, ApsystemsEnergy, ApsystemsDevices])
async def test_without_an_account(cls) -> None:
    h = NodeHarness(cls, {})
    await h.start()
    assert h.status == {"color": "red", "text": NO_ACCOUNT}
    with pytest.raises(ApsystemsError, match=NO_ACCOUNT):
        await h.input({"payload": 1})
    assert h.sent == []
    await h.stop()


async def test_summary_of_the_system(wire, fake) -> None:
    h = await wire(ApsystemsSummary)
    await h.input({"payload": "go", "topic": "t"})
    msg = payload(h)
    assert msg["payload"] == {"today": 8.41, "month": 212.3, "year": 1834.02, "lifetime": 6120.75}
    assert msg["topic"] == "t"  # the rest of the message goes on
    assert color(h) == "green" and h.status["text"].startswith("8.41 kWh today · ")
    assert fake.paths() == [f"{BASE}/summary/SID1"]


async def test_summary_of_an_ecu_finds_the_first_one(wire, fake) -> None:
    h = await wire(ApsystemsSummary, {"level": "ECU"})
    await h.input({})
    assert payload(h)["payload"] == {"today": 0.0, "month": 10.0, "year": 20.0, "lifetime": 30.0}
    assert payload(h)["data"] == {"today": None, "month": "10", "year": "20", "lifetime": "30"}  # as it came
    assert fake.paths() == [f"{BASE}/details/SID1", f"{BASE}/inverters/SID1", f"{BASE}/SID1/devices/ecu/summary/ECU1"]
    await h.input({})
    assert len(fake.requests) == 4  # the devices are kept


async def test_summary_of_a_given_ecu(wire, fake) -> None:
    h = await wire(ApsystemsSummary, {"level": "ECU", "device": " ECU1 "})
    await h.input({})
    assert fake.paths() == [f"{BASE}/SID1/devices/ecu/summary/ECU1"]


async def test_summary_of_an_inverter(wire, fake) -> None:
    h = await wire(ApsystemsSummary, {"level": "inverter", "device": "INV1"})
    await h.input({})
    p = payload(h)["payload"]
    assert p["today"] == 2.75 and p["year"] == 11.0 and set(p["channels"]) == {"1", "2"}


async def test_summary_of_an_inverter_needs_its_uid(wire, fake) -> None:
    h = await wire(ApsystemsSummary, {"level": "inverter"})
    with pytest.raises(ApsystemsError, match="uid"):
        await h.input({})
    assert color(h) == "red" and fake.requests == [] and h.sent == []


async def test_power_of_the_system(wire, fake) -> None:
    h = await wire(ApsystemsPower, {"ecu": "ECU1"})
    await h.input({"date": "2026-06-01"})
    msg = payload(h)
    assert msg["payload"] == 42.0 and msg["time"] == "08:20" and msg["today"] == 3.2
    assert msg["series"] == {"08:15": 0.0, "08:20": 42.0} and isinstance(msg["at"], int)
    req = fake.requests[0]
    assert dict(req.url.params) == {"energy_level": "minutely", "date_range": "2026-06-01"}
    assert h.status["text"].startswith("42 W · ")


async def test_power_at_night(wire, fake, monkeypatch) -> None:
    monkeypatch.setitem(ANSWERS, f"{BASE}/SID1/devices/ecu/energy/ECU1", {"today": None, "time": [], "power": []})
    h = await wire(ApsystemsPower, {"ecu": "ECU1"})
    await h.input({})
    assert payload(h)["payload"] is None and h.status["text"].startswith("no power yet")
    assert fake.requests[0].url.params["date_range"] == date.today().isoformat()


async def test_power_of_each_inverter(wire, fake) -> None:
    h = await wire(ApsystemsPower, {"level": "inverters", "ecu": "ECU1"})
    await h.input({})
    msg = payload(h)
    assert msg["payload"] == 217.0 and msg["channels"] == {"INV1-1": 212.0, "INV1-2": 5.0} and msg["time"] == "08:20"
    assert fake.requests[0].url.params["energy_level"] == "power"


@pytest.mark.parametrize(
    ("each", "level", "n", "total", "rng"),
    [
        ("hour", "hourly", 24, 12.0, "2026-02-10"),
        ("day", "daily", 31, 31.0, "2026-02"),
        ("month", "monthly", 12, 120.0, "2026"),
        ("year", "yearly", 2, 300.0, None),
    ],
)
async def test_energy_of_each_period(wire, fake, each, level, n, total, rng) -> None:
    h = await wire(ApsystemsEnergy, {"each": each})
    await h.input({"date": "2026-02-10"})
    msg = payload(h)
    assert len(msg["payload"]) == n and msg["total"] == total
    assert msg["period"] == each and msg["date"] == "2026-02-10"
    assert fake.requests[0].url.params.get("energy_level") == level
    assert fake.requests[0].url.params.get("date_range") == rng
    if each == "year":
        assert list(msg["payload"]) == ["2025", "2026"]


async def test_energy_of_an_ecu(wire, fake) -> None:
    h = await wire(ApsystemsEnergy, {"each": "month", "level": "ECU", "ecu": "ECU1"})
    await h.input({})
    assert fake.paths() == [f"{BASE}/SID1/devices/ecu/energy/ECU1"]
    assert payload(h)["total"] == 120.0


async def test_devices(wire, fake) -> None:
    h = await wire(ApsystemsDevices)
    await h.input({})
    p = payload(h)["payload"]
    assert p["capacity"] == 3.0 and p["ecus"][0]["eid"] == "ECU1" and len(p["ecus"][0]["inverters"]) == 2
    assert h.status["text"].startswith("1 ECU, 2 inverters")
    await h.input({})
    assert len(fake.requests) == 4  # always fresh


async def test_api_errors_reach_the_node_status_and_raise(wire, fake) -> None:
    h = await wire(ApsystemsSummary)
    fake.code = 2003
    with pytest.raises(ApsystemsError, match="2003 SIGNATURE_ERROR"):
        await h.input({})
    assert color(h) == "red" and "2003" in h.status["text"] and h.sent == []
    fake.code = 0
    await h.input({})
    assert color(h) == "green"


async def test_a_quota_shared_by_the_nodes_of_an_account(account, wire, fake) -> None:
    acc = await account(limit=1)
    a = await wire(ApsystemsSummary, acc=acc)
    b = await wire(ApsystemsEnergy, acc=acc)
    await a.input({})
    with pytest.raises(ApsystemsError, match="used up"):
        await b.input({})
    assert len(fake.requests) == 1


@pytest.mark.parametrize("bad", ["soon", "2026-13-01", "15/12/2026", "2026-02-30", [2026], {"y": 1}])
def test_a_wrong_date(bad) -> None:
    with pytest.raises(ApsystemsError, match="is not a date"):
        day_of({"date": bad})


def test_dates() -> None:
    assert (
        day_of({}) == date.today() and day_of({"date": ""}) == date.today() and day_of({"date": None}) == date.today()
    )
    assert day_of({"date": "2024-02-29"}) == date(2024, 2, 29)
    assert day_of({"date": 20261215}) == date(2026, 12, 15)  # ISO's basic form too


@settings(max_examples=300, deadline=None)
@given(st.one_of(st.none(), st.text(max_size=12), st.integers(), st.floats(), st.lists(st.integers(), max_size=2)))
def test_any_date_is_a_date_or_a_clear_error(given_) -> None:
    try:
        assert isinstance(day_of({"date": given_}), date)
    except ApsystemsError as exc:
        assert "is not a date" in str(exc)


async def test_wrong_date_calls_nothing(wire, fake) -> None:
    h = await wire(ApsystemsEnergy)
    with pytest.raises(ApsystemsError):
        await h.input({"date": "soon"})
    assert fake.requests == [] and color(h) == "red"


# ---------------------------------------------------------------------------------------------- every node


def test_the_node_list() -> None:
    assert {c.type for c in NODES} == {
        "apsystems-account",
        "apsystems-summary",
        "apsystems-power",
        "apsystems-energy",
        "apsystems-devices",
    }
    for cls in NODES:
        assert cls.category == "energy" and cls.__doc__ and "### " in cls.__doc__
        cls.Config.model_validate({})
        json.dumps(cls.Config.model_json_schema())
    for cls in NODES[1:]:
        assert cls.uses == {"account": "apsystems"} and cls.outputs == 1 and len(cls.output_labels) == 1
