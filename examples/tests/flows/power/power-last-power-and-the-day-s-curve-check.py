import asyncio

LABEL = "Power · Last power and the day's curve"
SETTLE = 1.0  # seconds to wait after the first message, for the ones that follow


def verdict(msgs):
    m = msgs[0]
    return (m['payload'], m['time'], m['today'], m['series']) == (42.0, '08:25', 0.12, {'08:15': 0.0, '08:20': 18.0, '08:25': 42.0}) and isinstance(m['at'], int), m


async def decide(send):
    await asyncio.sleep(SETTLE)
    msgs = context.get("msgs")
    try:
        ok, shown = verdict(msgs)
    except Exception as exc:  # a message of the wrong shape fails the check
        ok, shown = False, f"{type(exc).__name__}: {exc}"
    ok = bool(ok)
    node.status("green" if ok else "red", "as expected" if ok else f"got {shown!r}"[:120])
    await send({"payload": shown, "ok": ok, "topic": LABEL})


def on_message(msg, send):
    msgs = context.get("msgs", []) + [msg]
    context.set("msgs", msgs)
    if len(msgs) == 1:
        context.set("task", asyncio.ensure_future(decide(send)))
