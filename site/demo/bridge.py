"""Browser side of the demo: the page calls these, they call the real bookbot code."""

import json
from datetime import datetime, timedelta, timezone

from bookbot.agent.tools import press_button, run_tool
from bookbot.context import Ctx
from bookbot.demo import demo_store
from bookbot.services import bookings, reminders, users

KL = timezone(timedelta(hours=8))
store, now = None, None


def _ctx() -> Ctx:
    return Ctx(store, clock=lambda: now)


def _reply(ctx: Ctx, **extra) -> str:
    out = [{"to": n.user_id, "text": n.text, "actions": n.actions} for n in ctx.outbox]
    return json.dumps({**extra, "outbox": out, "now": now.strftime("%a %d %b, %H:%M"),
                       "tomorrow": (now + timedelta(days=1)).date().isoformat(),
                       "tables": {t: store.all(t) for t in (
                           "bookings", "audit", "vouchers", "overrides", "users", "resources", "hours", "settings")}},
                      ensure_ascii=False)


def reset() -> str:
    """Monday 09:00 next week, with a little traffic already in the book."""
    global store, now
    today = datetime.now(KL)
    now = (today + timedelta(days=7 - today.weekday())).replace(hour=9, minute=0, second=0, microsecond=0)
    store = demo_store()
    ctx = _ctx()
    owner, mei = (users.identify(ctx, "console", who, who) for who in ("admin", "cust2"))
    day = (now + timedelta(days=1)).date().isoformat()
    room = bookings.create_booking(ctx, mei, "R-ROOM", f"{day}T10:00")
    bookings.claim_payment(ctx, mei, room["id"], "DN551203")
    bookings.verify_payment(ctx, owner, room["id"], True)
    return _reply(_ctx())


def call(who: str, tool: str, args: str) -> str:
    """Exactly what happens when the AI model picks a tool for this person."""
    ctx = _ctx()
    out, failed = run_tool(ctx, users.identify(ctx, "console", who, who), tool, json.loads(args))
    return _reply(ctx, result=json.loads(out), failed=failed)


def press(who: str, data: str) -> str:
    ctx = _ctx()
    return _reply(ctx, result=press_button(ctx, users.identify(ctx, "console", who, who), data))


def wait(minutes: int) -> str:
    """Move the clock, running the every-minute job along the way (5-minute steps are enough here)."""
    global now
    ctx = _ctx()
    for _ in range(minutes // 5):
        now += timedelta(minutes=5)
        reminders.tick(ctx)
    return _reply(ctx)
