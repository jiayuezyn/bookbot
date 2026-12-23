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
                           "bookings", "audit", "packages", "purchases", "vouchers", "overrides", "users", "resources", "hours", "settings")}},
                      ensure_ascii=False)


def reset() -> str:
    """Monday 09:00 next week. Tomorrow Amy is nearly full, Ben is quiet, and two things look wrong."""
    global store, now
    today = datetime.now(KL)
    now = (today + timedelta(days=7 - today.weekday())).replace(hour=9, minute=0, second=0, microsecond=0)
    store = demo_store()
    ctx = _ctx()
    owner, *guests = (users.identify(ctx, "console", who.lower() if who in ("admin", "cust2") else who, who)
                      for who in ("admin", "cust2", "Siti", "Raj", "Wei Ling"))
    day = (now + timedelta(days=1)).date().isoformat()

    def paid(guest, resource, hour, ref):
        b = bookings.create_booking(ctx, guest, resource, f"{day}T{hour}:00",
                                    form_answers={"hair_length": "short"} if resource != "R-ROOM" else None)
        bookings.claim_payment(ctx, guest, b["id"], ref)
        bookings.verify_payment(ctx, owner, b["id"], True)

    paid(guests[0], "R-ROOM", 10, "DN551203")
    for i, hour in enumerate((10, 12, 13, 14, 15, 16, 17, 18)):
        paid(guests[1 + i % 3], "R-AMY", hour, f"DN6000{hour}")
    paid(guests[2], "R-BEN", 12, "DN700112")
    wash = bookings.create_booking(ctx, guests[1], "R-WASH", f"{day}T09:00")
    bookings.claim_payment(ctx, guests[1], wash["id"], "DN551203")  # the reference Mei already used
    for days in (10, 24):  # Raj didn't turn up, twice
        start = (now - timedelta(days=days)).replace(hour=15)
        store.insert("bookings", {
            "id": f"B-OLD0{days}", "resource_id": "R-BEN", "customer_user_id": guests[2].user_id, "price": "50.00",
            "discount": "0.00", "amount_due": "20.00", "start": start.isoformat(timespec="minutes"),
            "end": (start + timedelta(hours=1)).isoformat(timespec="minutes"), "status": "no_show", "payment_status": "paid",
            "payment_ref": f"DN5000{days}", "created_at": start.isoformat(timespec="minutes"),
            "updated_at": start.isoformat(timespec="minutes")})
    store._rows["audit"].clear()  # start the history with what the visitor does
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
