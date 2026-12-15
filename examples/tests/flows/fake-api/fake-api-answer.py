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
