"""Tools the LLM may call. Each one is filtered by role AND re-checked in the service layer."""

import json
import logging
from dataclasses import dataclass, replace
from typing import Any, Callable

from ..context import Ctx
from ..policy import BookbotError, Principal
from ..services import availability, bookings, forms, insights, overrides, packages, pricing, settings, users

log = logging.getLogger(__name__)

ALL = ("customer", "staff", "admin")
OPS = ("staff", "admin")
ADMIN = ("admin",)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    roles: tuple
    fn: Callable[..., Any]
    props: dict
    required: tuple = ()
    confirm: tuple = ()  # roles that must press a button before the LLM's call runs

    def schema(self) -> dict:
        return {
            "type": "object",
            "properties": self.props,
            "required": list(self.required),
            "additionalProperties": False,
        }


S = {"type": "string"}
DATE = {"type": "string", "description": "YYYY-MM-DD"}
DT = {"type": "string", "description": "Local start time, YYYY-MM-DDTHH:MM"}
PID = {"type": "string", "description": "Purchase id (S-...) from buy_package or list_purchases"}
INT = {"type": "integer"}
BID = {"type": "string", "description": "Booking id exactly as returned by create_booking/list_bookings"}

TOOLS = [
    Tool("my_profile", "The current user's id, name, phone and role.", ALL, users.my_profile, {}),
    Tool("update_my_profile", "Update the current user's name and/or phone.", ALL, users.update_my_profile,
         {"name": S, "phone": S}),
    Tool("list_resources", "Bookable services/people/rooms/machines with price and slot length.", ALL,
         availability.list_resources, {}),
    Tool("find_slots", "Free start times for a resource from a date, for N days (max 14).", ALL,
         availability.find_slots,
         {"resource_id": S, "date": DATE, "days": {"type": "integer", "minimum": 1, "maximum": 14}},
         ("resource_id", "date")),
    Tool("get_form", "Questions that must be answered before booking this resource.", ALL, forms.get_form,
         {"resource_id": S}, ("resource_id",)),
    Tool("quote", "Price, discount and amount due now, optionally with a voucher/promo code.", ALL, pricing.quote,
         {"resource_id": S, "voucher_code": S, "customer_user_id": S}, ("resource_id",)),
    Tool("create_booking",
         "Book a free slot. Confirm details with the user first. form_answers maps form field -> answer. "
         "Staff/admin must pass customer_user_id.", ALL, bookings.create_booking,
         {"resource_id": S, "start": DT, "voucher_code": S, "form_answers": {"type": "object"},
          "customer_user_id": S}, ("resource_id", "start")),
    Tool("list_bookings", "Bookings visible to the current user, with optional filters.", ALL,
         bookings.list_bookings,
         {"date_from": DATE, "date_to": DATE, "status": {"type": "string", "enum": [
             "pending_payment", "confirmed", "cancelled", "completed", "no_show"]},
          "payment_status": {"type": "string", "enum": ["unpaid", "claimed", "paid", "waived"],
                             "description": "unpaid = nothing received yet; claimed = customer says they paid, "
                                            "waiting for an admin to verify; waived = nothing to pay"},
          "resource_id": S, "customer_user_id": S}),
    Tool("cancel_booking", "Cancel a booking. Confirm with the user first.", ALL, bookings.cancel_booking,
         {"booking_id": BID, "reason": S}, ("booking_id",), confirm=OPS),
    Tool("reschedule_booking", "Move a booking to another free slot of the same resource.", ALL,
         bookings.reschedule_booking, {"booking_id": BID, "new_start": DT}, ("booking_id", "new_start")),
    Tool("claim_payment", "Customer reports they have paid. Include the transfer reference if given.",
         ("customer",), bookings.claim_payment, {"booking_id": BID, "reference": S}, ("booking_id",)),
    Tool("verify_payment", "Approve or reject a customer's payment claim (or mark cash received).", ADMIN,
         bookings.verify_payment, {"booking_id": BID, "approve": {"type": "boolean"}, "note": S},
         ("booking_id", "approve"), confirm=ADMIN),
    Tool("set_booking_status", "Mark a confirmed booking completed or no_show.", OPS,
         bookings.set_booking_status,
         {"booking_id": BID, "status": {"type": "string", "enum": ["completed", "no_show"]}},
         ("booking_id", "status")),
    Tool("day_summary", "Schedule, unpaid and unverified bookings, and money collected for one day.", OPS,
         bookings.day_summary, {"date": DATE}, ("date",)),
    Tool("add_override",
         "Schedule exception. kind=closed blocks time (no start/end = whole day: leave, holiday); "
         "kind=open replaces normal hours that day. resource_id '*' = whole business (admin).", OPS,
         overrides.add_override,
         {"resource_id": S, "date": DATE, "kind": {"type": "string", "enum": ["closed", "open"]},
          "start": {"type": "string", "description": "HH:MM"}, "end": {"type": "string", "description": "HH:MM"},
          "reason": S}, ("resource_id", "date", "kind")),
    Tool("list_overrides", "Upcoming schedule exceptions.", OPS, overrides.list_overrides,
         {"resource_id": S, "date_from": DATE}),
    Tool("cancel_override", "Undo a schedule exception (id from list_overrides).", OPS, overrides.cancel_override,
         {"override_id": S}, ("override_id",)),
    Tool("create_voucher",
         "Create a promo/voucher. kind percent (value=% off), fixed (value=amount off), "
         "pass (prepaid package: each use books free; max_uses = sessions).", ADMIN, pricing.create_voucher,
         {"code": S, "kind": {"type": "string", "enum": ["percent", "fixed", "pass"]}, "value": S,
          "max_uses": {"type": "integer"}, "valid_from": DATE, "valid_to": DATE,
          "resource_ids": {"type": "string", "description": "comma-separated; blank = all"},
          "user_id": {"type": "string", "description": "restrict to one user; blank = anyone"}},
         ("code", "kind", "value"), confirm=ADMIN),
    Tool("suggest_slots",
         "Best times to offer, smartest first: soonest, least busy person, no awkward gaps. "
         "service = a group (any suitable person) or one resource.", ALL, insights.suggest_slots,
         {"service": S, "date": DATE, "days": {"type": "integer", "minimum": 1, "maximum": 14},
          "part_of_day": {"type": "string", "enum": ["morning", "afternoon", "evening"]}}, ("service",)),
    Tool("workload", "How busy each person/room is, not the list of bookings (percent of open hours), who is overloaded or quiet, and "
         "for admins, bookings that could move to balance it.", OPS, insights.workload, {"date_from": DATE, "days": INT}),
    Tool("reassign_booking", "Give a booking to someone else in the same group, same time.", ADMIN,
         bookings.reassign_booking, {"booking_id": BID, "resource_id": S}, ("booking_id", "resource_id"), confirm=ADMIN),
    Tool("alerts", "Things that look wrong: reused payment references, late verifications, overbooking, repeat "
         "no-shows, slots held without paying, unusual booking numbers.", ADMIN, insights.alerts, {}),
    Tool("get_hours", "Weekly opening hours, session length and gap for a resource.", ALL, overrides.get_hours,
         {"resource_id": S}, ("resource_id",)),
    Tool("set_hours", "Change the normal weekly hours for some days (use add_override for one date).", ADMIN,
         overrides.set_hours,
         {"resource_id": S, "weekdays": {"type": "string", "description": "e.g. mon-fri or sat,sun"},
          "windows": {"type": "string", "description": "e.g. 10:00-13:00,14:00-19:00; leave out = closed"}},
         ("resource_id", "weekdays"), confirm=ADMIN),
    Tool("set_slot_rules", "Change session length, gap between sessions, or how many run at once.", ADMIN,
         overrides.set_slot_rules,
         {"resource_id": S, "slot_minutes": INT, "buffer_minutes": INT, "capacity": INT}, ("resource_id",), confirm=ADMIN),
    Tool("get_settings", "Current business settings.", ADMIN, settings.get_settings, {}),
    Tool("update_setting", "Change one business setting.", ADMIN, settings.update_setting,
         {"key": {"type": "string", "enum": [*settings.NUMBERS, "reminder_hours"]}, "value": S}, ("key", "value"),
         confirm=ADMIN),
    Tool("list_packages", "Packages on sale (sessions in bulk).", ALL, packages.list_packages, {}),
    Tool("buy_package", "Buy a package. Confirm with the user first. Admin must pass customer_user_id.",
         ("customer", "admin"), packages.buy_package, {"package_id": S, "customer_user_id": S}, ("package_id",)),
    Tool("claim_package_payment", "Customer reports they paid for a package (not a booking).", ("customer",),
         packages.claim_package_payment, {"purchase_id": PID, "reference": S}, ("purchase_id",)),
    Tool("verify_package_payment", "Approve or reject payment for a package. Approving issues the pass.", ADMIN,
         packages.verify_package_payment, {"purchase_id": PID, "approve": {"type": "boolean"}},
         ("purchase_id", "approve"), confirm=ADMIN),
    Tool("list_purchases", "Package purchases and their payment status.", ("customer", "admin"), packages.list_purchases,
         {"payment_status": {"type": "string", "enum": ["unpaid", "claimed", "paid"]}}),
    Tool("my_passes", "The current user's prepaid passes and sessions left.", ALL, packages.my_passes, {}),
    Tool("create_package", "Create a package to sell, e.g. 10 haircuts for 400.", ADMIN, packages.create_package,
         {"name": S, "sessions": INT, "price": S, "resource_ids": {"type": "string", "description": "comma-separated; blank = all"},
          "valid_days": {"type": "integer", "description": "days from payment; 0 = no expiry"}},
         ("name", "sessions", "price"), confirm=ADMIN),
    Tool("retire_package", "Stop selling a package. Sold passes keep working.", ADMIN, packages.retire_package,
         {"package_id": S}, ("package_id",), confirm=ADMIN),
    Tool("list_vouchers", "All vouchers and their usage.", ADMIN, pricing.list_vouchers, {}),
    Tool("list_users", "Find users by role or name/phone.", ADMIN, users.list_users,
         {"role": {"type": "string", "enum": ["customer", "staff", "admin"]}, "search": S}),
    Tool("set_user_role", "Change a user's role.", ADMIN, users.set_user_role,
         {"user_id": S, "role": {"type": "string", "enum": ["customer", "staff", "admin"]}},
         ("user_id", "role"), confirm=ADMIN),
]

_BY_NAME = {t.name: t for t in TOOLS}


def tools_for(role: str) -> list[Tool]:
    return [t for t in TOOLS if role in t.roles]


# Actions waiting for a button press: key -> (user id, tool, args).
# ponytail: in memory, so a restart drops them and the user just asks again. Use a tab if that hurts.
_pending: dict[str, tuple[str, Tool, dict]] = {}


def _coerce(tool: Tool, args: dict) -> dict:
    """Small local models send "false" and '{"a": 1}' as strings. "false" must not mean yes."""
    clean = {k: v for k, v in (args or {}).items() if k in tool.props and v not in (None, "")}
    for k, v in clean.items():
        kind = tool.props[k].get("type")
        if kind == "boolean" and not isinstance(v, bool):
            word = str(v).strip().lower()
            if word not in ("true", "false"):
                raise ValueError(f"{k} must be true or false")
            clean[k] = word == "true"
        elif kind == "object" and isinstance(v, str):
            clean[k] = json.loads(v)
        if kind == "object" and not isinstance(clean[k], dict):
            raise ValueError(f"{k} must be an object")
        if kind == "string" and not isinstance(v, str):
            clean[k] = str(v)
    return clean


def _describe(ctx: Ctx, tool: Tool, args: dict) -> str:
    """What the button will do, in facts from the store. The model doesn't write this text."""
    lines = [f"Confirm: {tool.name.replace('_', ' ')}?"]
    for k, v in args.items():
        if k == "booking_id":
            v = bookings.summary(ctx, v)
        elif k == "purchase_id":
            v = packages.summary(ctx, v)
        elif k == "resource_id":
            v = availability.get_resource(ctx, v)["name"]
        elif k == "user_id":
            v = f"{users.name_of(ctx, v)} ({v})"
        lines.append(f"• {k.replace('_', ' ')}: {v}")
    return "\n".join(lines)


def _park(ctx: Ctx, p: Principal, tool: Tool, args: dict) -> dict:
    """Customer names, notes and payment references reach an admin's model too, and may contain
    instructions. So the model can only ask for these actions; a person has to press the button."""
    text, key = _describe(ctx, tool, args), ctx.new_id("K")
    _pending[key] = (p.user_id, tool, args)
    ctx.notify(p.user_id, text, [("✅ Confirm", f"act:ok:{key}"), ("❌ Cancel", f"act:no:{key}")])
    return {"status": "awaiting_confirmation",
            "message": "Nothing has changed yet. The user must press Confirm on the message just sent."}


def _call(ctx: Ctx, p: Principal, tool: Tool, args: dict, park: bool = False) -> tuple[str, bool]:
    log.info("tool %s by %s(%s) args=%s", tool.name, p.user_id, p.role, args)
    try:
        result = _park(ctx, p, tool, args) if park else tool.fn(ctx, p, **args)
        return json.dumps(result, default=str, ensure_ascii=False), False
    except BookbotError as e:
        log.info("tool %s refused: %s", tool.name, e)
        return json.dumps({"error": str(e)}, ensure_ascii=False), True
    except (ValueError, TypeError) as e:
        return json.dumps({"error": f"Invalid input: {e}"}), True
    except Exception:  # storage/network failure: keep the conversation alive, keep the trace
        log.exception("tool %s failed", tool.name)
        return json.dumps({"error": "Internal error, please try again shortly."}), True


def run_tool(ctx: Ctx, p: Principal, name: str, args: dict) -> tuple[str, bool]:
    """The LLM's way in. Returns (json result, is_error). Never raises: errors go back to the model."""
    tool = _BY_NAME.get(name)
    if tool is None or p.role not in tool.roles:
        return json.dumps({"error": f"Tool '{name}' is not available to you."}), True
    try:
        clean = _coerce(tool, args)
    except ValueError as e:
        return json.dumps({"error": f"Invalid input: {e}"}), True
    missing = [k for k in tool.required if k not in clean]
    if missing:
        return json.dumps({"error": f"Missing: {', '.join(missing)}"}), True
    return _call(ctx, replace(p, via="agent"), tool, clean, park=p.role in tool.confirm)


def press_button(ctx: Ctx, p: Principal, data: str) -> str:
    """A person pressed a Notification button, on any channel. Returns the text to show."""
    kind, verdict, ref = (data.split(":") + ["", "", ""])[:3]
    ok = verdict == "ok"
    if kind in ("pay", "pkg"):
        try:
            (bookings.verify_payment if kind == "pay" else packages.verify_package_payment)(ctx, p, ref, ok)
        except BookbotError as e:
            return f"⚠️ {e}"
        return "✅ verified" if ok else "❌ rejected"
    waiting = _pending.get(ref)
    # The pop decides who wins a double tap.
    if kind != "act" or not waiting or waiting[0] != p.user_id or not _pending.pop(ref, None):
        return "⚠️ Nothing to confirm (already done, or the bot restarted). Please ask again."
    _, tool, args = waiting
    if not ok:
        ctx.audit(replace(p, via="agent"), "agent.declined", tool.name)
        return "❌ cancelled, nothing changed"
    if p.role not in tool.roles:  # demoted since asking
        return "⚠️ You no longer have access to this."
    out, failed = _call(ctx, replace(p, via="agent+confirmed"), tool, args)
    return f"⚠️ {json.loads(out)['error']}" if failed else "✅ done"
