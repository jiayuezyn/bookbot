"""Tools the LLM may call. Each one is filtered by role AND re-checked in the service layer."""

import json
import logging
from dataclasses import dataclass
from typing import Any, Callable

from ..context import Ctx
from ..policy import BookbotError, Principal
from ..services import availability, bookings, forms, overrides, pricing, users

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
          "payment_status": {"type": "string", "enum": ["unpaid", "claimed", "paid", "waived"]},
          "resource_id": S, "customer_user_id": S}),
    Tool("cancel_booking", "Cancel a booking. Confirm with the user first.", ALL, bookings.cancel_booking,
         {"booking_id": BID, "reason": S}, ("booking_id",)),
    Tool("reschedule_booking", "Move a booking to another free slot of the same resource.", ALL,
         bookings.reschedule_booking, {"booking_id": BID, "new_start": DT}, ("booking_id", "new_start")),
    Tool("claim_payment", "Customer reports they have paid. Include the transfer reference if given.",
         ("customer",), bookings.claim_payment, {"booking_id": BID, "reference": S}, ("booking_id",)),
    Tool("verify_payment", "Approve or reject a customer's payment claim (or mark cash received).", ADMIN,
         bookings.verify_payment, {"booking_id": BID, "approve": {"type": "boolean"}, "note": S},
         ("booking_id", "approve")),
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
    Tool("create_voucher",
         "Create a promo/voucher. kind percent (value=% off), fixed (value=amount off), "
         "pass (prepaid package: each use books free; max_uses = sessions).", ADMIN, pricing.create_voucher,
         {"code": S, "kind": {"type": "string", "enum": ["percent", "fixed", "pass"]}, "value": S,
          "max_uses": {"type": "integer"}, "valid_from": DATE, "valid_to": DATE,
          "resource_ids": {"type": "string", "description": "comma-separated; blank = all"},
          "user_id": {"type": "string", "description": "restrict to one user; blank = anyone"}},
         ("code", "kind", "value")),
    Tool("list_vouchers", "All vouchers and their usage.", ADMIN, pricing.list_vouchers, {}),
    Tool("list_users", "Find users by role or name/phone.", ADMIN, users.list_users,
         {"role": {"type": "string", "enum": ["customer", "staff", "admin"]}, "search": S}),
    Tool("set_user_role", "Change a user's role.", ADMIN, users.set_user_role,
         {"user_id": S, "role": {"type": "string", "enum": ["customer", "staff", "admin"]}},
         ("user_id", "role")),
]

_BY_NAME = {t.name: t for t in TOOLS}


def tools_for(role: str) -> list[Tool]:
    return [t for t in TOOLS if role in t.roles]


def run_tool(ctx: Ctx, p: Principal, name: str, args: dict) -> tuple[str, bool]:
    """Returns (json result, is_error). Never raises: errors go back to the model."""
    tool = _BY_NAME.get(name)
    if tool is None or p.role not in tool.roles:
        return json.dumps({"error": f"Tool '{name}' is not available to you."}), True
    clean = {k: v for k, v in (args or {}).items() if k in tool.props and v not in (None, "")}
    missing = [k for k in tool.required if k not in clean]
    if missing:
        return json.dumps({"error": f"Missing: {', '.join(missing)}"}), True
    log.info("tool %s by %s(%s) args=%s", name, p.user_id, p.role, clean)
    try:
        return json.dumps(tool.fn(ctx, p, **clean), default=str, ensure_ascii=False), False
    except BookbotError as e:
        log.info("tool %s refused: %s", name, e)
        return json.dumps({"error": str(e)}), True
    except (ValueError, TypeError) as e:
        return json.dumps({"error": f"Invalid input: {e}"}), True
    except Exception:  # storage/network failure: keep the conversation alive, keep the trace
        log.exception("tool %s failed", name)
        return json.dumps({"error": "Internal error, please try again shortly."}), True
