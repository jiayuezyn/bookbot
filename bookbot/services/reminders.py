"""The always-on part: run every minute, no LLM involved."""

import logging
from datetime import timedelta

from ..context import Ctx
from ..policy import SYSTEM
from ..timeutil import parse_dt
from . import bookings, insights

log = logging.getLogger(__name__)


def tick(ctx: Ctx) -> int:
    """Send due reminders and release expired holds. Returns actions taken."""
    actions = _morning_brief(ctx)
    for b in ctx.store.all("bookings"):
        if b["status"] not in bookings.ACTIVE_STATUSES:
            continue
        try:
            actions += _tick_one(ctx, b)
        except Exception:  # one badly edited row must not stop everyone else's reminders
            log.exception("reminders for booking %s failed", b["id"])
    return actions


def _morning_brief(ctx: Ctx) -> int:
    s, now = ctx.settings(), ctx.now()
    today = now.date().isoformat()
    try:
        hour = s["digest_hour"].strip().lower()
        # Up to 4 hours late if the bot was down; after that it isn't a morning message.
        if hour == "off" or not int(hour) <= now.hour < int(hour) + 4 or s.get("_last_digest") == today:
            return 0
        ctx.save_setting("_last_digest", today)  # first, so a failure can't repeat it every minute
        text = insights.daily_brief(ctx, SYSTEM)
    except Exception:
        log.exception("morning summary failed")
        return 0
    if text:
        ctx.notify_admins(text)
    return int(bool(text))


def _tick_one(ctx: Ctx, b: dict) -> int:
    s, now = ctx.settings(), ctx.now()
    nudge_after = timedelta(minutes=int(s["pay_reminder_minutes"]))
    start, created = parse_dt(b["start"], ctx.tz), parse_dt(b["created_at"], ctx.tz)
    sent = {t for t in b["reminders_sent"].split(",") if t}
    label = bookings.label(ctx, b)

    if b["payment_status"] == "unpaid":
        if now > bookings.hold_ends(ctx, b):
            return int(bookings.expire_hold(ctx, b["id"]))
        if "pay" not in sent and now - created > nudge_after:
            ctx.notify(b["customer_user_id"],
                       f"Reminder: {s['currency']} {b['amount_due']} pending for {label}. {s['payment_instructions']}")
            bookings.mark_reminded(ctx, b, sent | {"pay"})
            return 1

    # updated_at is when the customer claimed: admins were already pinged then.
    if b["payment_status"] == "claimed" and "admin" not in sent and now - parse_dt(b["updated_at"], ctx.tz) > nudge_after:
        ctx.notify_admins(f"Still waiting for payment verification: {label}", actions=bookings.verify_buttons(b["id"]))
        bookings.mark_reminded(ctx, b, sent | {"admin"})
        return 1

    if b["status"] == "confirmed" and start > now:
        lead_hours = {int(h) for h in s["reminder_hours"].split(",") if h.strip()}
        due = {
            f"{h}h" for h in lead_hours
            # Skip thresholds already past when it was booked: they don't need reminding yet.
            if start - now <= timedelta(hours=h) < start - created
        } - sent
        if due:
            minutes = round((start - now).total_seconds() / 60)
            left = f"{round(minutes / 60)}h" if minutes >= 60 else f"{minutes} min"
            ctx.notify(b["customer_user_id"], f"Reminder: {label} (in about {left}). Reply here to cancel or reschedule.")
            bookings.mark_reminded(ctx, b, sent | due)  # all at once, so a late tick doesn't send two
            return 1
    return 0
