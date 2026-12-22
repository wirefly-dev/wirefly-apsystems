DATES = ['1999-05-01']


async def on_message(msg, send):
    """One message per day to ask about (an empty one: today)."""
    for d in DATES:
        out = dict(msg)
        if d:
            out["date"] = d
        await send(out)
