"""The APsystems EMA OpenAPI: signed requests, error codes, and the shapes of its answers turned into numbers.

Unofficial: not affiliated with APsystems. Every request is signed with the app's secret (HMAC, `X-CA-*`
headers) and costs one call of the account's monthly quota, so the nodes call only when a message asks.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import math
import time
import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

import httpx

BASE_URL = "https://api.apsystemsema.com:9282"
TIMEOUT = 20.0
RETRIES = 2  # after the first try: network errors, HTTP 429 and 5xx
BACKOFF = 1.0  # seconds before retry n: BACKOFF * 2**n

# from the APsystems OpenAPI manual: code → (name, description, worth retrying)
ERRORS: dict[int, tuple[str, str, bool]] = {
    1001: ("NO_DATA", "No data", False),
    2000: ("ACCOUNT_NOT_EXIST", "Account does not exist", False),
    2001: ("APP_ID_NOT_EXIST", "AppId does not exist", False),
    2002: ("APP_SECRET_INVALID", "AppSecret is invalid", False),
    2003: ("SIGNATURE_ERROR", "Signature verification failed", False),
    2004: ("TIMESTAMP_EXPIRED", "Timestamp expired or invalid", True),
    2005: ("NONCE_DUPLICATE", "Nonce already used", True),
    3000: ("TOKEN_NOT_EXIST", "Token does not exist", False),
    3001: ("TOKEN_EXPIRED", "Token expired", True),
    3002: ("TOKEN_INVALID", "Token invalid", False),
    4000: (
        "REQUEST_PARAMETER_EXCEPTION",
        "Request parameter exception (missing, malformed, or invalid parameter)",
        False,
    ),
    4001: ("INVALID_REQUEST_PARAMETER", "Invalid request parameter value", False),
    5000: ("INTERNAL_SERVER_ERROR", "Internal server error", True),
}


class ApsystemsError(RuntimeError):
    """The API refused or could not be reached: the message says why, a Catch node can handle it."""

    def __init__(self, text: str, code: int | None = None) -> None:
        super().__init__(text)
        self.code = code


def api_error(code: int) -> ApsystemsError:
    name, about, _ = ERRORS.get(code, ("", "", False))
    return ApsystemsError(f"APsystems error {code}{f' {name}' if name else ''}{f': {about}' if about else ''}", code)


def string_to_sign(timestamp: str, nonce: str, app_id: str, path: str, method: str, signature: str) -> str:
    # the manual's RequestPath is the last segment of the path: the full path is refused (error 4000)
    last = path.rstrip("/").split("/")[-1]
    return f"{timestamp}/{nonce}/{app_id}/{last}/{method}/{signature}"


def sign(secret: str, text: str, signature: str) -> str:
    digest = hashlib.sha256 if signature == "HmacSHA256" else hashlib.sha1
    return base64.b64encode(hmac.new(secret.encode(), text.encode(), digest).digest()).decode()


def headers(app_id: str, secret: str, path: str, method: str = "GET", signature: str = "HmacSHA256") -> dict[str, str]:
    ts, nonce = str(int(time.time() * 1000)), uuid.uuid4().hex
    return {
        "X-CA-AppId": app_id,
        "X-CA-Timestamp": ts,
        "X-CA-Nonce": nonce,
        "X-CA-Signature-Method": signature,
        "X-CA-Signature": sign(secret, string_to_sign(ts, nonce, app_id, path, method, signature), signature),
        "Accept": "application/json",
    }


class Client:
    """Signed GETs to the API. `on_call` is told of every request sent (the quota counts them all)."""

    def __init__(
        self,
        app_id: str,
        secret: str,
        base_url: str = BASE_URL,
        signature: str = "HmacSHA256",
        on_call: Callable[[], None] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.app_id, self.secret, self.signature = app_id, secret, signature
        self.base_url = base_url.rstrip("/")
        self.on_call = on_call
        self.http = httpx.AsyncClient(timeout=TIMEOUT, transport=transport)

    async def close(self) -> None:
        await self.http.aclose()

    async def get(self, path: str, params: dict[str, str] | None = None) -> Any:
        """The `data` of the answer; ApsystemsError when the API says no or cannot be reached."""
        last: Exception | None = None
        for attempt in range(RETRIES + 1):
            if attempt:
                await asyncio.sleep(BACKOFF * 2 ** (attempt - 1))
            try:
                if self.on_call:
                    self.on_call()
                r = await self.http.get(
                    self.base_url + path,
                    params=params,
                    headers=headers(self.app_id, self.secret, path, "GET", self.signature),
                )
            except httpx.HTTPError as exc:
                last = exc
                continue
            if r.status_code == 429 or r.status_code >= 500:
                last = ApsystemsError(f"APsystems answered HTTP {r.status_code}")
                continue
            try:
                body = r.json()
                code = int(body["code"])
            except (ValueError, KeyError, TypeError) as exc:
                raise ApsystemsError(f"APsystems answered HTTP {r.status_code}, not the expected JSON") from exc
            if code == 0:
                return body.get("data")
            if ERRORS.get(code, ("", "", False))[2] and attempt < RETRIES:
                last = api_error(code)
                continue
            raise api_error(code)
        if isinstance(last, ApsystemsError):
            raise last
        raise ApsystemsError(
            f"cannot reach APsystems: {type(last).__name__}: {last}" if last else "cannot reach APsystems"
        )

    # ---------------------------------------------------------------- endpoints (section of the manual)

    async def details(self, sid: str) -> Any:  # 3.1.1
        return await self.get(f"/user/api/v2/systems/details/{sid}")

    async def inverters(self, sid: str) -> Any:  # 3.1.2
        return await self.get(f"/user/api/v2/systems/inverters/{sid}")

    async def summary(self, sid: str, level: str = "system", device: str = "") -> Any:  # 3.2.1, 3.3.1, 3.5.1
        if level == "ecu":
            return await self.get(f"/user/api/v2/systems/{sid}/devices/ecu/summary/{device}")
        if level == "inverter":
            return await self.get(f"/user/api/v2/systems/{sid}/devices/inverter/summary/{device}")
        return await self.get(f"/user/api/v2/systems/summary/{sid}")

    async def energy(
        self, sid: str, period: str, date_range: str | None, level: str = "system", device: str = ""
    ) -> Any:
        params = {"energy_level": period} | ({"date_range": date_range} if date_range else {})
        if level == "ecu":  # 3.3.2: also "minutely" (power and energy every 5 minutes)
            return await self.get(f"/user/api/v2/systems/{sid}/devices/ecu/energy/{device}", params)
        return await self.get(f"/user/api/v2/systems/energy/{sid}", params)  # 3.2.2

    async def inverters_power(self, sid: str, eid: str, day: str) -> Any:  # 3.5.3, energy_level "power"
        return await self.get(
            f"/user/api/v2/systems/{sid}/devices/inverter/batch/energy/{eid}",
            {"energy_level": "power", "date_range": day},
        )


# -------------------------------------------------------------------- answers → numbers


def number(value: Any) -> float | None:
    """The API's numbers come as text ("8.41"), sometimes null: a float, or None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None  # NaN and infinities are not numbers here


def kwh(value: Any) -> float:
    """Energy in kWh: null (nothing produced in the period) counts as 0."""
    n = number(value)
    return round(n, 3) if n is not None else 0.0


PERIODS = ("today", "month", "year", "lifetime")
INVERTER_KEYS = {"d": "today", "m": "month", "y": "year", "t": "lifetime"}


def summary_of(data: Any) -> dict[str, float]:
    """System or ECU summary: {"today": 8.41, "month": …, "year": …, "lifetime": …} in kWh."""
    data = data if isinstance(data, dict) else {}
    return {p: kwh(data.get(p)) for p in PERIODS}


def inverter_summary_of(data: Any) -> dict[str, Any]:
    """Inverter summary ({"d1": …, "y2": …}): the totals of the inverter, and of each channel."""
    data = data if isinstance(data, dict) else {}
    channels: dict[int, dict[str, float]] = {}
    for key, value in data.items():
        if isinstance(key, str) and len(key) >= 2 and key[0] in INVERTER_KEYS and key[1:].isdigit():
            channels.setdefault(int(key[1:]), {p: 0.0 for p in PERIODS})[INVERTER_KEYS[key[0]]] = kwh(value)
    total = {p: round(sum(c[p] for c in channels.values()), 3) for p in PERIODS}
    return {**total, "channels": {str(n): channels[n] for n in sorted(channels)}}


def labels_for(period: str, day: date) -> list[str]:
    """What each value of a period's list is: hours, days of the month, months, or years."""
    if period == "hourly":
        return [f"{h:02d}:00" for h in range(24)]
    if period == "daily":
        nxt = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
        return [str(d) for d in range(1, (nxt - timedelta(days=1)).day + 1)]
    if period == "monthly":
        return ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return []


def energy_of(data: Any, period: str, day: date) -> dict[str, float]:
    """A period's energy as {label: kWh}, in order (the label of a year is the year)."""
    values = data if isinstance(data, list) else []
    if period == "yearly":
        # one value per year, the last one this year (the manual gives no years: they are counted back)
        first = day.year - len(values) + 1
        return {str(first + i): kwh(v) for i, v in enumerate(values)}
    labels = labels_for(period, day)
    return {labels[i] if i < len(labels) else str(i + 1): kwh(v) for i, v in enumerate(values)}


def date_range(period: str, day: date) -> str | None:
    return {
        "minutely": day.isoformat(),
        "hourly": day.isoformat(),
        "daily": day.strftime("%Y-%m"),
        "monthly": str(day.year),
    }.get(period)


def power_of(data: Any, day: date) -> dict[str, Any]:
    """ECU minutely ({"time": [...], "power": [...], "today": …}): the last power reported, and the day's curve.

    `power` is the newest point in W (None when the day has none yet), `at` its time (ms since 1970, local),
    `series` {"HH:MM": W} for a chart, `today` the day's energy in kWh.
    """
    data = data if isinstance(data, dict) else {}
    times, powers = data.get("time") or [], data.get("power") or []
    series: dict[str, float] = {}
    for t, p in zip(times, powers, strict=False):
        n = number(p)
        if isinstance(t, str) and n is not None:
            series[t] = n
    last = next(reversed(series), None)
    at = None
    if last is not None:
        try:
            hh, mm = (int(x) for x in last.split(":"))
            at = int(datetime(day.year, day.month, day.day, hh, mm).timestamp() * 1000)
        except ValueError:
            at = None
    return {
        "power": series[last] if last is not None else None,
        "time": last,
        "at": at,
        "today": kwh(data.get("today")),
        "series": series,
    }


def inverters_power_of(data: Any) -> dict[str, Any]:
    """Batch power ({"time": [...], "power": {"uid-channel": [...]}}): the last power of each channel, in W."""
    data = data if isinstance(data, dict) else {}
    times = data.get("time") or []
    out: dict[str, float | None] = {}
    for channel, values in (data.get("power") or {}).items():
        last = None
        for v in values if isinstance(values, list) else []:
            n = number(v)
            if n is not None:
                last = n
        out[str(channel)] = last
    return {
        "channels": out,
        "time": times[-1] if times else None,
        "power": round(sum(v for v in out.values() if v is not None), 1),
    }


def devices_of(details: Any, inverters: Any) -> dict[str, Any]:
    """The system: capacity (kW), time zone, its ECUs and their inverters."""
    details = details if isinstance(details, dict) else {}
    ecus = []
    for ecu in inverters if isinstance(inverters, list) else []:
        if isinstance(ecu, dict):
            invs = [
                {"uid": str(i.get("uid")), "type": i.get("type"), "model": i.get("subType")}
                for i in ecu.get("inverter") or []
                if isinstance(i, dict) and i.get("uid")
            ]
            ecus.append({"eid": str(ecu.get("eid")), "inverters": invs})
    return {
        "capacity": number(details.get("capacity")),
        "timezone": details.get("timezone"),
        "created": details.get("create_date"),
        "ecus": ecus,
    }
