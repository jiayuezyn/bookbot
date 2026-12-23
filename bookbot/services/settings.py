"""Settings the owner can change by chat."""

from ..context import Ctx
from ..policy import BookbotError, Principal, require

# key -> (lowest, highest). payment_instructions is left out on purpose: changing where customers
# send money should mean opening the sheet.
NUMBERS = {
    "hold_minutes": (5, 10080), "pay_reminder_minutes": (1, 10080), "cancel_cutoff_hours": (0, 720),
    "busy_percent": (1, 100), "quiet_percent": (0, 99), "digest_hour": (0, 23),
}


def get_settings(ctx: Ctx, p: Principal) -> dict:
    require(p, "admin")
    return {k: v for k, v in ctx.settings().items() if not k.startswith("_")}


def update_setting(ctx: Ctx, p: Principal, key: str, value: str) -> dict:
    require(p, "admin")
    value = value.strip().lower()
    if key == "reminder_hours":
        hours = [h.strip() for h in value.split(",")]
        if not all(h.isdigit() and 0 < int(h) <= 720 for h in hours):
            raise BookbotError("reminder_hours looks like 24,2 (hours before the booking).")
        value = ",".join(hours)
    elif key not in NUMBERS:
        raise BookbotError(f"You can change {', '.join([*NUMBERS, 'reminder_hours'])} here. Edit others in the sheet.")
    elif not (key == "digest_hour" and value == "off"):
        lo, hi = NUMBERS[key]
        if not value.isdigit() or not lo <= int(value) <= hi:
            raise BookbotError(f"{key} must be a whole number from {lo} to {hi}.")
    s = {**ctx.settings(), key: value}
    if int(s["pay_reminder_minutes"]) >= int(s["hold_minutes"]):
        raise BookbotError("pay_reminder_minutes must be less than hold_minutes, or the slot is gone before the reminder.")
    if int(s["quiet_percent"]) >= int(s["busy_percent"]):
        raise BookbotError("quiet_percent must be less than busy_percent.")
    ctx.save_setting(key, value)
    ctx.audit(p, "setting.update", key, value)
    return {key: value}
