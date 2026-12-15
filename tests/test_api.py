"""The API client: signing, retries, error codes, and the answers turned into numbers.

The shapes of the answers are those the real API gives (ids replaced by fake ones).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import date, datetime

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from wirefly_apsystems import api
from wirefly_apsystems.api import (
    ERRORS,
    ApsystemsError,
    Client,
    api_error,
    date_range,
    devices_of,
    energy_of,
    headers,
    inverter_summary_of,
    inverters_power_of,
    kwh,
    labels_for,
    number,
    power_of,
    sign,
    string_to_sign,
    summary_of,
)

TS, NONCE = "1730000000000", "0123456789abcdef0123456789abcdef"
PATH = "/user/api/v2/systems/details/AZ12649A3DFF"


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(api, "BACKOFF", 0.0)


# ---------------------------------------------------------------------------------------------- signing


def test_the_string_to_sign_ends_with_the_last_segment_of_the_path() -> None:
    assert string_to_sign(TS, NONCE, "APPID", PATH, "GET", "HmacSHA256") == (
        f"{TS}/{NONCE}/APPID/AZ12649A3DFF/GET/HmacSHA256"
    )
    assert string_to_sign(TS, NONCE, "APPID", PATH + "/", "GET", "HmacSHA256").endswith("/AZ12649A3DFF/GET/HmacSHA256")


def test_known_signatures() -> None:
    text = string_to_sign(TS, NONCE, "APPID", PATH, "GET", "HmacSHA256")
    assert sign("SECRET", text, "HmacSHA256") == "9Jwli7wFmvp1YvnydYXW0taF4gCWoZFrCiBewh3ECFM="
    text1 = string_to_sign(TS, NONCE, "APPID", PATH, "GET", "HmacSHA1")
    assert sign("SECRET", text1, "HmacSHA1") == "nM6g9XAnhxqI/GsCRVFhcBvAYJY="


def test_headers_carry_a_fresh_timestamp_nonce_and_a_valid_signature() -> None:
    h1, h2 = headers("APPID", "SECRET", PATH), headers("APPID", "SECRET", PATH)
    assert h1["X-CA-AppId"] == "APPID" and h1["X-CA-Signature-Method"] == "HmacSHA256"
    assert len(h1["X-CA-Nonce"]) == 32 and h1["X-CA-Nonce"] != h2["X-CA-Nonce"]
    assert abs(int(h1["X-CA-Timestamp"]) - datetime.now().timestamp() * 1000) < 5000
    text = f"{h1['X-CA-Timestamp']}/{h1['X-CA-Nonce']}/APPID/AZ12649A3DFF/GET/HmacSHA256"
    want = base64.b64encode(hmac.new(b"SECRET", text.encode(), hashlib.sha256).digest()).decode()
    assert h1["X-CA-Signature"] == want


def test_error_texts_name_the_code() -> None:
    assert str(api_error(2003)) == "APsystems error 2003 SIGNATURE_ERROR: Signature verification failed"
    assert api_error(2003).code == 2003
    assert str(api_error(7777)) == "APsystems error 7777"
    assert all(len(v) == 3 for v in ERRORS.values())


# ---------------------------------------------------------------------------------------------- the client


def client(handler, calls: list | None = None, **kw) -> Client:
    return Client(
        "APPID",
        "SECRET",
        "http://aps.test/",
        on_call=(lambda: calls.append(1)) if calls is not None else None,
        transport=httpx.MockTransport(handler),
        **kw,
    )


async def test_a_get_is_signed_and_returns_data() -> None:
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"code": 0, "data": {"today": "1.5"}})

    calls: list = []
    c = client(handler, calls)
    try:
        assert await c.summary("SID1") == {"today": "1.5"}
    finally:
        await c.close()
    (req,) = seen
    assert str(req.url) == "http://aps.test/user/api/v2/systems/summary/SID1"
    h = req.headers
    text = f"{h['x-ca-timestamp']}/{h['x-ca-nonce']}/APPID/SID1/GET/HmacSHA256"
    assert h["x-ca-signature"] == sign("SECRET", text, "HmacSHA256")
    assert calls == [1]


async def test_hmac_sha1_when_asked() -> None:
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"code": 0, "data": []})

    c = client(handler, signature="HmacSHA1")
    try:
        await c.inverters("SID1")
    finally:
        await c.close()
    h = seen[0].headers
    assert h["x-ca-signature-method"] == "HmacSHA1"
    text = f"{h['x-ca-timestamp']}/{h['x-ca-nonce']}/APPID/SID1/GET/HmacSHA1"
    assert h["x-ca-signature"] == sign("SECRET", text, "HmacSHA1")


@pytest.mark.parametrize(
    ("call", "args", "path", "params"),
    [
        ("details", (), "/user/api/v2/systems/details/SID1", {}),
        ("inverters", (), "/user/api/v2/systems/inverters/SID1", {}),
        ("summary", (), "/user/api/v2/systems/summary/SID1", {}),
        ("summary", ("ecu", "ECU1"), "/user/api/v2/systems/SID1/devices/ecu/summary/ECU1", {}),
        ("summary", ("inverter", "INV1"), "/user/api/v2/systems/SID1/devices/inverter/summary/INV1", {}),
        (
            "energy",
            ("hourly", "2026-12-15"),
            "/user/api/v2/systems/energy/SID1",
            {"energy_level": "hourly", "date_range": "2026-12-15"},
        ),
        ("energy", ("yearly", None), "/user/api/v2/systems/energy/SID1", {"energy_level": "yearly"}),
        (
            "energy",
            ("minutely", "2026-12-15", "ecu", "ECU1"),
            "/user/api/v2/systems/SID1/devices/ecu/energy/ECU1",
            {"energy_level": "minutely", "date_range": "2026-12-15"},
        ),
        (
            "inverters_power",
            ("ECU1", "2026-12-15"),
            "/user/api/v2/systems/SID1/devices/inverter/batch/energy/ECU1",
            {"energy_level": "power", "date_range": "2026-12-15"},
        ),
    ],
)
async def test_endpoints(call, args, path, params) -> None:
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"code": 0, "data": None})

    c = client(handler)
    try:
        assert await getattr(c, call)("SID1", *args) is None
    finally:
        await c.close()
    assert seen[0].url.path == path
    assert dict(seen[0].url.params) == params


async def test_an_api_error_is_raised_without_retrying() -> None:
    calls: list = []
    c = client(lambda req: httpx.Response(200, json={"code": 2003}), calls)
    try:
        with pytest.raises(ApsystemsError, match="2003 SIGNATURE_ERROR") as e:
            await c.summary("SID1")
    finally:
        await c.close()
    assert e.value.code == 2003 and calls == [1]


@pytest.mark.parametrize("code", [2004, 2005, 3001, 5000])
async def test_retryable_codes_are_tried_again(code) -> None:
    answers = iter([{"code": code}, {"code": 0, "data": 1}])
    calls: list = []
    c = client(lambda req: httpx.Response(200, json=next(answers)), calls)
    try:
        assert await c.summary("SID1") == 1
    finally:
        await c.close()
    assert calls == [1, 1]  # every try counts


async def test_retryable_codes_give_up_after_the_retries() -> None:
    calls: list = []
    c = client(lambda req: httpx.Response(200, json={"code": 5000}), calls)
    try:
        with pytest.raises(ApsystemsError, match="5000"):
            await c.summary("SID1")
    finally:
        await c.close()
    assert len(calls) == api.RETRIES + 1


@pytest.mark.parametrize("status", [429, 500, 502, 503])
async def test_http_429_and_5xx_are_retried(status) -> None:
    answers = iter([httpx.Response(status), httpx.Response(200, json={"code": 0, "data": "ok"})])
    c = client(lambda req: next(answers))
    try:
        assert await c.summary("SID1") == "ok"
    finally:
        await c.close()


async def test_http_errors_persisting_name_the_status() -> None:
    calls: list = []
    c = client(lambda req: httpx.Response(503), calls)
    try:
        with pytest.raises(ApsystemsError, match="HTTP 503"):
            await c.summary("SID1")
    finally:
        await c.close()
    assert len(calls) == api.RETRIES + 1


async def test_network_errors_are_retried_then_named() -> None:
    def handler(req):
        raise httpx.ConnectError("refused")

    calls: list = []
    c = client(handler, calls)
    try:
        with pytest.raises(ApsystemsError, match="cannot reach APsystems: ConnectError: refused"):
            await c.summary("SID1")
    finally:
        await c.close()
    assert len(calls) == api.RETRIES + 1


async def test_a_network_error_then_an_answer() -> None:
    state = {"n": 0}

    def handler(req):
        state["n"] += 1
        if state["n"] == 1:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, json={"code": 0, "data": [1]})

    c = client(handler)
    try:
        assert await c.inverters("SID1") == [1]
    finally:
        await c.close()


@pytest.mark.parametrize(
    "body", [b"<html>nope</html>", b"{}", b'{"code": "x"}', b"[]", b'{"data": 1}', b"null", b'{"code": null}']
)
async def test_not_the_expected_json(body) -> None:
    c = client(lambda req: httpx.Response(200, content=body))
    try:
        with pytest.raises(ApsystemsError, match="not the expected JSON"):
            await c.summary("SID1")
    finally:
        await c.close()


async def test_a_4xx_with_a_code_is_that_code() -> None:
    c = client(lambda req: httpx.Response(400, json={"code": 4000}))
    try:
        with pytest.raises(ApsystemsError, match="4000 REQUEST_PARAMETER_EXCEPTION"):
            await c.summary("SID1")
    finally:
        await c.close()


# ---------------------------------------------------------------------------------------------- parsers


@pytest.mark.parametrize(
    ("value", "want"),
    [
        ("8.41", 8.41),
        (3, 3.0),
        (0, 0.0),
        ("0", 0.0),
        (None, None),
        (True, None),
        ("", None),
        ("x", None),
        ("nan", None),
        ("inf", None),
        ([], None),
        ({}, None),
        ("-1.5", -1.5),
    ],
)
def test_number(value, want) -> None:
    assert number(value) == want


def test_kwh_counts_nothing_as_zero_and_rounds() -> None:
    assert kwh(None) == 0.0 and kwh("1.23456") == 1.235 and kwh("bad") == 0.0


def test_summary_of_the_real_shape() -> None:
    assert summary_of({"today": "8.41", "month": "212.30", "year": "1834.02", "lifetime": "6120.75"}) == {
        "today": 8.41,
        "month": 212.3,
        "year": 1834.02,
        "lifetime": 6120.75,
    }
    # the real API gives null for a period without production
    assert summary_of({"today": None, "month": None, "year": "1834.02", "lifetime": "6120.75"})["today"] == 0.0
    assert summary_of(None) == {"today": 0.0, "month": 0.0, "year": 0.0, "lifetime": 0.0}
    assert summary_of([1, 2]) == {"today": 0.0, "month": 0.0, "year": 0.0, "lifetime": 0.0}


def test_inverter_summary_of_channels_and_totals() -> None:
    got = inverter_summary_of({"y1": "100.5", "y2": "99.5", "t1": "300", "t2": "310", "d1": "1.25", "d2": "1.5"})
    assert got["channels"] == {
        "1": {"today": 1.25, "month": 0.0, "year": 100.5, "lifetime": 300.0},
        "2": {"today": 1.5, "month": 0.0, "year": 99.5, "lifetime": 310.0},
    }
    assert got["today"] == 2.75 and got["year"] == 200.0 and got["lifetime"] == 610.0 and got["month"] == 0.0
    assert inverter_summary_of({"x1": 3, "d": 1, "dd": 2, 5: 1}) == {
        "today": 0.0,
        "month": 0.0,
        "year": 0.0,
        "lifetime": 0.0,
        "channels": {},
    }
    assert list(inverter_summary_of({"d10": 1, "d2": 1, "d1": 1})["channels"]) == ["1", "2", "10"]


def test_labels() -> None:
    assert (
        labels_for("hourly", date(2026, 1, 1))[:2] == ["00:00", "01:00"]
        and len(labels_for("hourly", date.today())) == 24
    )
    assert len(labels_for("daily", date(2024, 2, 10))) == 29
    assert len(labels_for("daily", date(2026, 2, 10))) == 28
    assert len(labels_for("daily", date(2026, 12, 31))) == 31
    assert labels_for("monthly", date.today())[-1] == "Dec"
    assert labels_for("yearly", date.today()) == []


def test_energy_of_each_period() -> None:
    day = date(2026, 12, 15)
    hourly = energy_of(["0"] * 8 + ["0.18", "0.31"] + ["0"] * 14, "hourly", day)
    assert list(hourly)[:1] == ["00:00"] and hourly["09:00"] == 0.31 and len(hourly) == 24
    daily = energy_of(["6.66", "11.02", None], "daily", day)
    assert daily == {"1": 6.66, "2": 11.02, "3": 0.0}
    assert energy_of(["134.86"] + [None] * 11, "monthly", day)["Jan"] == 134.86
    assert energy_of(["1000", "1500.5", "200"], "yearly", day) == {"2024": 1000.0, "2025": 1500.5, "2026": 200.0}
    assert energy_of(None, "daily", day) == {} and energy_of({"a": 1}, "yearly", day) == {}
    # more values than labels: numbered on
    assert list(energy_of(["1"] * 26, "hourly", day))[-2:] == ["25", "26"]


def test_date_range() -> None:
    d = date(2026, 3, 7)
    assert date_range("minutely", d) == "2026-03-07" and date_range("hourly", d) == "2026-03-07"
    assert (
        date_range("daily", d) == "2026-03" and date_range("monthly", d) == "2026" and date_range("yearly", d) is None
    )


def test_power_of_the_minutely_answer() -> None:
    day = date(2026, 6, 1)
    got = power_of({"today": "3.2", "time": ["08:15", "08:20", "08:25"], "power": [0, 42, "x"], "energy": []}, day)
    assert got["power"] == 42.0 and got["time"] == "08:20" and got["today"] == 3.2
    assert got["series"] == {"08:15": 0.0, "08:20": 42.0}
    assert got["at"] == int(datetime(2026, 6, 1, 8, 20).timestamp() * 1000)
    empty = power_of({}, day)
    assert empty == {"power": None, "time": None, "at": None, "today": 0.0, "series": {}}
    assert power_of(None, day)["power"] is None
    assert power_of({"time": ["bad"], "power": [5]}, day) == {
        "power": 5.0,
        "time": "bad",
        "at": None,
        "today": 0.0,
        "series": {"bad": 5.0},
    }


def test_inverters_power_of_the_batch_answer() -> None:
    got = inverters_power_of({"time": ["08:15", "08:20"], "power": {"INV1-1": ["10", "212"], "INV1-2": ["5", None]}})
    assert got == {"channels": {"INV1-1": 212.0, "INV1-2": 5.0}, "time": "08:20", "power": 217.0}
    assert inverters_power_of({"power": {"INV1-1": "bad"}}) == {"channels": {"INV1-1": None}, "time": None, "power": 0}
    assert inverters_power_of(None) == {"channels": {}, "time": None, "power": 0}


def test_devices_of_the_real_shapes() -> None:
    details = {
        "capacity": "3",
        "timezone": "Europe/Paris",
        "create_date": "2024-03-13",
        "ecu": ["ECU1"],
        "sid": "SID1",
        "type": 1,
        "light": 1,
        "authorization_code": "x",
    }
    inverters = [
        {
            "eid": "ECU1",
            "inverter": [
                {"uid": "INV1", "type": "DS3", "subType": "DS3-L"},
                {"uid": "INV2", "type": "DS3", "subType": "DS3-L"},
                {"type": "no uid"},
            ],
        }
    ]
    got = devices_of(details, inverters)
    assert got == {
        "capacity": 3.0,
        "timezone": "Europe/Paris",
        "created": "2024-03-13",
        "ecus": [
            {
                "eid": "ECU1",
                "inverters": [
                    {"uid": "INV1", "type": "DS3", "model": "DS3-L"},
                    {"uid": "INV2", "type": "DS3", "model": "DS3-L"},
                ],
            }
        ],
    }
    assert "authorization_code" not in json.dumps(got)
    assert devices_of(None, None) == {"capacity": None, "timezone": None, "created": None, "ecus": []}
    assert devices_of({}, [1, {"eid": "E"}])["ecus"] == [{"eid": "E", "inverters": []}]


# ---------------------------------------------------------------------------------------------- fuzz

JSONISH = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=8),
    lambda inner: st.lists(inner, max_size=5) | st.dictionaries(st.text(max_size=6), inner, max_size=5),
    max_leaves=20,
)


@settings(max_examples=300, deadline=None)
@given(JSONISH, st.sampled_from(["hourly", "daily", "monthly", "yearly"]), st.dates())
def test_parsers_never_fail_on_any_answer(data, period, day) -> None:
    for out in (
        summary_of(data),
        inverter_summary_of(data),
        energy_of(data, period, day),
        power_of(data, day),
        inverters_power_of(data),
        devices_of(data, data),
    ):
        json.dumps(out, allow_nan=False)
