"""APsystems: production of APsystems microinverters, read from the EMA cloud (OpenAPI).

Unofficial: not affiliated with APsystems. An account node holds the API keys and counts the calls of the
month (APsystems limits them); the other nodes call the API when a message reaches them, nothing on their own.
"""

from __future__ import annotations

import time
from datetime import date, datetime
from typing import Any, ClassVar, Literal

from wirefly.node import Field, Msg, Node, SendFn, Server

from wirefly_apsystems.api import (
    BASE_URL,
    ApsystemsError,
    Client,
    date_range,
    devices_of,
    energy_of,
    inverter_summary_of,
    inverters_power_of,
    power_of,
    summary_of,
)

NO_ACCOUNT = "connect an APsystems account"
NO_KEYS = "give the App ID, the App secret and the System ID"
DEVICES_TTL = 24 * 3600  # seconds the list of ECUs and inverters is kept


class ApsystemsAccount(Server):
    """An APsystems EMA OpenAPI account: the keys that sign the requests, and the count of the month's calls.

    Wire its service port to the **account** port of the other APsystems nodes. Ask APsystems for API access
    to your EMA account: they give an **App ID** and an **App secret**; the **System ID** is in EMA (or in
    the answer of an APsystems devices node).

    ### Configuration
    - **App ID** — given by APsystems. `${VAR}` reads an environment variable, as in every field.
    - **App secret** — given by APsystems. Kept out of the flow files, in the project's `secrets.yaml`.
    - **System ID** — the `sid` of your installation in EMA.
    - **Calls per month** — the most calls the nodes may make in a calendar month (APsystems limits them);
      past it they refuse until the 1st, without calling. `0` (default): no limit here.
    - **Signature** — `HmacSHA256` (default) or `HmacSHA1`.
    - **Address** — the API's address. Default `https://api.apsystemsema.com:9282`.

    ### Details
    - Every request is one call, retries included. Status under the node: `12 calls in December` (grey), or
      red with the last error (or until the App ID, App secret and System ID are given). The count is kept in
      the node's context: it survives a restart.
    - The APsystems devices node lists the ECUs and inverters; the other nodes find the first ECU themselves
      (once a day), when their **ECU** field is empty.
    """

    type = "apsystems-account"
    label = "APsystems account"
    category = "energy"
    icon = "sun"
    provides = "apsystems"

    class Config(Server.Config):
        app_id: str = Field(default="", title="App ID", max_length=200)
        app_secret: str = Field(
            default="", title="App secret", max_length=500, json_schema_extra={"format": "password"}
        )
        sid: str = Field(default="", title="System ID", max_length=100)
        limit: int = Field(default=0, ge=0, le=1_000_000, title="Calls per month")
        signature: Literal["HmacSHA256", "HmacSHA1"] = Field(default="HmacSHA256", title="Signature")
        url: str = Field(default=BASE_URL, title="Address", check="required", max_length=500)

    client: Client | None = None
    transport: ClassVar[Any] = None  # tests: an httpx transport instead of the network
    _devices: dict[str, Any] | None = None
    _devices_at = 0.0

    async def on_start(self) -> None:
        c = self.config
        self.client = Client(
            c.app_id, c.app_secret, c.url, c.signature, on_call=self._counted, transport=self.transport
        )
        self._show(NO_KEYS if self.missing() else "")

    def missing(self) -> bool:
        """The App ID, App secret or System ID is not given."""
        c = self.config
        return not (c.app_id.strip() and c.app_secret.strip() and c.sid.strip())

    async def on_stop(self) -> None:
        if self.client is not None:
            await self.client.close()
            self.client = None

    # ---------------------------------------------------------------- the month's calls

    @staticmethod
    def _month() -> str:
        return date.today().strftime("%Y-%m")

    def calls(self) -> int:
        kept = self.context.get("calls") or {}
        return int(kept.get("count", 0)) if kept.get("month") == self._month() else 0

    def _counted(self) -> None:
        self.context.set("calls", {"month": self._month(), "count": self.calls() + 1})

    def _show(self, error: str = "") -> None:
        if error:
            self.status("red", error[:120])
            return
        n, limit = self.calls(), self.config.limit
        month = date.today().strftime("%B")
        self.status("grey", f"{n}{f'/{limit}' if limit else ''} call{'' if n == 1 else 's'} in {month}")

    async def call(self, what: str, *args: Any, **kwargs: Any) -> Any:
        """One endpoint of the Client; ApsystemsError when the API refuses or the month's calls are used up."""
        if self.client is None:
            raise ApsystemsError("the APsystems account is not started")
        if self.missing():
            self._show(NO_KEYS)
            raise ApsystemsError(NO_KEYS)
        if self.config.limit and self.calls() >= self.config.limit:
            text = f"the {self.config.limit} calls of this month are used up (Calls per month)"
            self._show(text)
            raise ApsystemsError(text)
        try:
            data = await getattr(self.client, what)(self.config.sid, *args, **kwargs)
        except ApsystemsError as exc:
            self._show(str(exc))
            raise
        self._show()
        return data

    async def devices(self, fresh: bool = False) -> dict[str, Any]:
        """The system's details, ECUs and inverters (2 calls, then kept a day)."""
        if fresh or self._devices is None or time.time() - self._devices_at > DEVICES_TTL:
            details = await self.call("details")
            inverters = await self.call("inverters")
            self._devices, self._devices_at = devices_of(details, inverters), time.time()
        return self._devices

    async def first_ecu(self) -> str:
        ecus = (await self.devices())["ecus"]
        if not ecus:
            raise ApsystemsError("this system has no ECU")
        return ecus[0]["eid"]


class ApsystemsNode(Node):
    """What the nodes using the API share: the account wired to them, and their status."""

    category: ClassVar[str] = "energy"
    uses = {"account": "apsystems"}  # noqa: RUF012 - class-level declaration, never mutated

    def account(self) -> ApsystemsAccount:
        acc = self.server("account")
        if not isinstance(acc, ApsystemsAccount):
            raise ApsystemsError(NO_ACCOUNT)
        return acc

    async def on_start(self) -> None:
        if not isinstance(self.server("account"), ApsystemsAccount):
            self.status("red", NO_ACCOUNT)

    async def ecu(self, given: str) -> str:
        return given.strip() or await self.account().first_ecu()

    def done(self, text: str) -> None:
        self.status("green", f"{text} · {datetime.now():%H:%M}")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        try:
            out = await self.ask(msg)
        except ApsystemsError as exc:
            self.status("red", str(exc)[:120])
            raise
        await send(out)

    async def ask(self, msg: Msg) -> Msg:
        raise NotImplementedError


def day_of(msg: Msg) -> date:
    """`msg.date` (YYYY-MM-DD) when given, else today."""
    given = msg.get("date")
    if given is None or given == "":
        return date.today()
    try:
        return date.fromisoformat(str(given))
    except ValueError as exc:
        raise ApsystemsError(f"msg.date {given!r} is not a date (YYYY-MM-DD)") from exc


class ApsystemsSummary(ApsystemsNode):
    """The energy produced today, this month, this year and since the start, in kWh.

    One call per message: send it a message when you want the figures (an Inject every hour, say).

    ### Inputs
    - Any message asks for the figures.

    ### Outputs
    - **Summary** — `payload` `{"today": 8.41, "month": 212.3, "year": 1834.02, "lifetime": 6120.75}` (kWh;
      a period without production is `0`). For an inverter, also `channels`: the same per input
      (`{"1": {...}, "2": {...}}`). `data`: the API's answer as it came (text, `null` for a period it
      left out: when the ECU stopped reporting, say), to tell "nothing produced" from "not known".

    ### Configuration
    - **Of** — `system` (default), one `ECU`, or one `inverter`.
    - **Device** — the ECU id or the inverter's uid (see the APsystems devices node). Empty with `ECU`: the
      first ECU. Required with `inverter`.

    ### Details
    - APsystems updates the figures when the ECU reports, about every 5 minutes at best.
    """

    type = "apsystems-summary"
    label = "APsystems summary"
    icon = "sun"
    inputs = 1
    outputs = 1
    output_labels: ClassVar[list[str]] = ["summary"]

    class Config(Node.Config):
        level: Literal["system", "ECU", "inverter"] = Field(default="system", title="Of")
        device: str = Field(default="", title="Device", max_length=100)

    async def ask(self, msg: Msg) -> Msg:
        c = self.config
        acc = self.account()
        if c.level == "inverter":
            if not c.device.strip():
                raise ApsystemsError("give the inverter's uid (Device)")
            data = await acc.call("summary", "inverter", c.device.strip())
            msg["payload"] = inverter_summary_of(data)
        elif c.level == "ECU":
            data = await acc.call("summary", "ecu", await self.ecu(c.device))
            msg["payload"] = summary_of(data)
        else:
            data = await acc.call("summary")
            msg["payload"] = summary_of(data)
        msg["data"] = data
        self.done(f"{msg['payload']['today']:g} kWh today")
        return msg


class ApsystemsPower(ApsystemsNode):
    """The power the panels produce, as last reported by the ECU (every 5 minutes), and the day's curve.

    One call per message.

    ### Inputs
    - Any message asks for it. `msg.date` (`YYYY-MM-DD`) asks for another day than today.

    ### Outputs
    - **Power** — with **Of** `system`: `payload` the last power in W (`null` when the day has none yet,
      at night), `time` its time (`"14:35"`), `at` the same in ms since 1970, `today` the day's energy in kWh,
      and `series` the day's curve `{"08:15": 0, "08:20": 42, …}` (for a Chart by category).
      With `inverters`: `payload` the total in W, `channels` the last power of each inverter input
      (`{"<uid>-1": 212, …}`), `time`.

    ### Configuration
    - **Of** — `system` (default: the whole ECU) or `inverters` (each input of each inverter).
    - **ECU** — the ECU id. Empty (default): the first ECU of the system.

    ### Details
    - APsystems has the power only once the ECU reported it: a few minutes late, sometimes more.
    """

    type = "apsystems-power"
    label = "APsystems power"
    icon = "zap"
    inputs = 1
    outputs = 1
    output_labels: ClassVar[list[str]] = ["power"]

    class Config(Node.Config):
        level: Literal["system", "inverters"] = Field(default="system", title="Of")
        ecu: str = Field(default="", title="ECU", max_length=100)

    async def ask(self, msg: Msg) -> Msg:
        day = day_of(msg)
        acc = self.account()
        eid = await self.ecu(self.config.ecu)
        if self.config.level == "inverters":
            got = inverters_power_of(await acc.call("inverters_power", eid, day.isoformat()))
            msg.update(payload=got["power"], channels=got["channels"], time=got["time"])
        else:
            got = power_of(await acc.call("energy", "minutely", day.isoformat(), "ecu", eid), day)
            msg.update(payload=got["power"], time=got["time"], at=got["at"], today=got["today"], series=got["series"])
        self.done("no power yet" if msg["payload"] is None else f"{msg['payload']:g} W")
        return msg


class ApsystemsEnergy(ApsystemsNode):
    """The energy of each hour, day, month or year of a period, in kWh: for charts and reports.

    One call per message.

    ### Inputs
    - Any message asks for it. `msg.date` (`YYYY-MM-DD`) picks the period: its day, month or year. Default:
      today, so this month, this year.

    ### Outputs
    - **Energy** — `payload` `{label: kWh}` in order (`{"08:00": 0.18, "09:00": 0.31, …}` by hour,
      `{"1": 6.66, "2": 11.02, …}` by day, `{"Jan": 134.86, …}` by month, `{"2024": …}` by year), ready for a
      Chart by category; `total` the sum, `period` and `date`.

    ### Configuration
    - **Each** — `hour` (of a day), `day` (of a month, default), `month` (of a year) or `year`.
    - **Of** — `system` (default) or one `ECU`.
    - **ECU** — with `ECU`: its id. Empty: the first ECU.

    ### Details
    - A period without data at all (before the installation, or not reported yet) fails with error 1001
      NO_DATA: catch it with a Catch node if it can happen.
    """

    type = "apsystems-energy"
    label = "APsystems energy"
    icon = "chart-column"
    inputs = 1
    outputs = 1
    output_labels: ClassVar[list[str]] = ["energy"]

    PERIOD: ClassVar[dict[str, str]] = {"hour": "hourly", "day": "daily", "month": "monthly", "year": "yearly"}

    class Config(Node.Config):
        each: Literal["hour", "day", "month", "year"] = Field(default="day", title="Each")
        level: Literal["system", "ECU"] = Field(default="system", title="Of")
        ecu: str = Field(default="", title="ECU", max_length=100)

    async def ask(self, msg: Msg) -> Msg:
        day = day_of(msg)
        period = self.PERIOD[self.config.each]
        acc = self.account()
        if self.config.level == "ECU":
            data = await acc.call("energy", period, date_range(period, day), "ecu", await self.ecu(self.config.ecu))
        else:
            data = await acc.call("energy", period, date_range(period, day))
        values = energy_of(data, period, day)
        total = round(sum(values.values()), 3)
        msg.update(payload=values, total=total, period=self.config.each, date=day.isoformat())
        self.done(f"{total:g} kWh")
        return msg


class ApsystemsDevices(ApsystemsNode):
    """The installation: its capacity, its ECUs and their inverters, with their ids.

    Two calls per message (the details, then the devices); the list is kept a day for the other nodes.

    ### Inputs
    - Any message asks for it.

    ### Outputs
    - **Devices** — `payload` `{"capacity": 3.0, "timezone": "Europe/Paris", "created": "2024-03-13",
      "ecus": [{"eid": "…", "inverters": [{"uid": "…", "type": "DS3", "model": "DS3-L"}]}]}` (capacity in kW).
    """

    type = "apsystems-devices"
    label = "APsystems devices"
    icon = "cpu"
    inputs = 1
    outputs = 1
    output_labels: ClassVar[list[str]] = ["devices"]

    async def ask(self, msg: Msg) -> Msg:
        msg["payload"] = await self.account().devices(fresh=True)
        n = sum(len(e["inverters"]) for e in msg["payload"]["ecus"])
        self.done(f"{len(msg['payload']['ecus'])} ECU, {n} inverter{'' if n == 1 else 's'}")
        return msg


NODES = [ApsystemsAccount, ApsystemsSummary, ApsystemsPower, ApsystemsEnergy, ApsystemsDevices]
