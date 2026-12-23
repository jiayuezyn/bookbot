"""The always-on part: run every minute, no LLM involved."""

from datetime import timedelta

from ..context import Ctx
from ..policy import SYSTEM
from ..timeutil import parse_dt
from . import bookings, pricing


def _sent(b: dict) -> set[str]:
    return {t for t in b["reminders_sent"].split(",") if t}


def _mark(ctx: Ctx, b: dict, tag: str) -> None:
    ctx.store.update("bookings", "id", b["id"], {"reminders_sent": ",".join(sorted(_sent(b) | {tag}))})


def tick(ctx: Ctx) -> int:
    """Send due reminders and release expired holds. Returns actions taken."""
    s = ctx.settings()
    tz, now = ctx.tz, ctx.now()
    hold = timedelta(minutes=int(s["hold_minutes"]))
    pay_nudge = timedelta(minutes=int(s["pay_reminder_minutes"]))
    lead_hours = sorted({int(h) for h in s["reminder_hours"].split(",") if h.strip()}, reverse=True)
    actions = 0

    for b in ctx.store.all("bookings"):
        if b["status"] not in ("pending_payment", "confirmed"):
            continue
        start = parse_dt(b["start"], tz)
        created = parse_dt(b["created_at"], tz)
        sent = _sent(b)
        label = bookings._label(ctx, b)

        if b["status"] == "pending_payment" and b["payment_status"] == "unpaid" and now - created > hold:
            ctx.store.update("bookings", "id", b["id"], {"status": "cancelled", "updated_at": ctx.stamp()})
            if b["voucher_code"]:
                pricing.use_voucher(ctx, b["voucher_code"], -1)
            ctx.audit(SYSTEM, "booking.expire", b["id"], "unpaid hold expired")
            ctx.notify(b["customer_user_id"], f"Slot released (no payment received): {label}. You can book again anytime.")
            actions += 1
            continue

        if b["status"] == "pending_payment" and b["payment_status"] == "unpaid" and "pay" not in sent and now - created > pay_nudge:
            ctx.notify(b["customer_user_id"],
                       f"Reminder: {s['currency']} {b['amount_due']} pending for {label}. {s['payment_instructions']}")
            _mark(ctx, b, "pay")
            actions += 1

        if b["payment_status"] == "claimed" and "admin" not in sent:
            ctx.notify_admins(f"Still waiting for payment verification: {label}",
                              actions=[("✅ Verify", f"pay:ok:{b['id']}"), ("❌ Reject", f"pay:no:{b['id']}")])
            _mark(ctx, b, "admin")
            actions += 1

        if b["status"] == "confirmed" and start > now:
            # Only the closest due threshold fires, so a late booking doesn't get two at once.
            due = [h for h in lead_hours if start - now <= timedelta(hours=h) and f"{h}h" not in sent]
            if due:
                h = min(due)
                ctx.notify(b["customer_user_id"], f"Reminder: {label} (in about {h}h). Reply here to cancel or reschedule.")
                tags = sorted(sent | {f"{x}h" for x in due})
                ctx.store.update("bookings", "id", b["id"], {"reminders_sent": ",".join(tags)})
                actions += 1
    return actions
