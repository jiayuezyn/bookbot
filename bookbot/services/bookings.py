"""Booking lifecycle and manual payment verification."""

import json
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

from ..context import Ctx, write_lock
from ..policy import SYSTEM, BookbotError, Forbidden, Principal, can_manage, require, require_manage
from ..timeutil import fmt_dt, parse_date, parse_dt
from . import forms, insights, pricing
from .availability import ACTIVE_STATUSES, check_slot, end_for, get_resource, parse_start, resource_or_none

FINAL_STATUSES = ("completed", "no_show")

# The whole booking lifecycle (vertebra's rule: one owner per fact, declared moves only).
# move -> (allowed status, allowed payment_status or None for any, what changes)
_PENDING = ("pending_payment",)
MOVES: dict[str, tuple[tuple, Optional[tuple], dict]] = {
    "booking.cancel": (ACTIVE_STATUSES, None, {"status": "cancelled"}),
    "booking.expire": (_PENDING, ("unpaid",), {"status": "cancelled"}),
    "booking.reschedule": (ACTIVE_STATUSES, None, {}),
    "booking.reassign": (ACTIVE_STATUSES, None, {}),
    "booking.completed": (("confirmed",), None, {"status": "completed"}),
    "booking.no_show": (("confirmed",), None, {"status": "no_show"}),
    "payment.claim": (_PENDING, ("unpaid", "claimed"), {"payment_status": "claimed"}),
    "payment.verify": (_PENDING, ("unpaid", "claimed"), {"payment_status": "paid", "status": "confirmed"}),
    "payment.reject": (_PENDING, ("claimed",), {"payment_status": "unpaid"}),
}


def _check_move(b: dict, move: str) -> None:
    statuses, payments, _ = MOVES[move]
    if b["status"] not in statuses or (payments and b["payment_status"] not in payments):
        raise BookbotError(
            f"Can't {move.split('.')[1]} {b['id']}: it is {b['status']}, payment {b['payment_status']}."
        )


def _move(ctx: Ctx, p: Principal, b: dict, move: str, detail: str = "", **fields) -> dict:
    """The only way an existing booking changes. Hold write_lock from reading `b` until this returns."""
    _check_move(b, move)
    changes = MOVES[move][2]
    row = ctx.store.update("bookings", "id", b["id"], {**changes, **fields, "updated_at": ctx.stamp()})
    if changes.get("status") == "cancelled" and b["voucher_code"]:
        pricing.use_voucher(ctx, b["voucher_code"], -1)
    ctx.audit(p, move, b["id"], detail)
    return row


def _get(ctx: Ctx, booking_id: str) -> dict:
    b = next((b for b in ctx.store.all("bookings", fresh=True) if b["id"] == booking_id.strip().upper()), None)
    if not b:
        raise BookbotError(f"Booking '{booking_id}' not found.")
    return b


def _visible(p: Principal, b: dict, resource: Optional[dict]) -> bool:
    if p.role == "admin":
        return True
    if p.role == "staff":
        return bool(resource) and can_manage(p, resource)
    return b["customer_user_id"] == p.user_id


def _get_for(ctx: Ctx, p: Principal, booking_id: str) -> tuple[dict, dict]:
    b = _get(ctx, booking_id)
    r = resource_or_none(ctx, b["resource_id"])
    if not _visible(p, b, r):
        raise BookbotError(f"Booking '{booking_id}' not found.")  # don't leak existence
    return b, r or {}


def _user(ctx: Ctx, user_id: str) -> dict:
    return next((u for u in ctx.store.all("users") if u["id"] == user_id), {})


def _view(ctx: Ctx, p: Principal, b: dict, resource: dict) -> dict:
    out = {k: b[k] for k in (
        "id", "start", "end", "status", "price", "discount", "amount_due",
        "voucher_code", "payment_status",
    )}
    out["resource"] = resource.get("name", b["resource_id"])
    if p.role in ("staff", "admin"):
        cust = _user(ctx, b["customer_user_id"])
        out.update(customer=cust.get("name", ""), customer_phone=cust.get("phone", ""),
                   customer_user_id=b["customer_user_id"], payment_ref=b["payment_ref"])
        if b["form_answers"]:
            out["form_answers"] = json.loads(b["form_answers"])
    return out


def label(ctx: Ctx, b: dict) -> str:
    r = resource_or_none(ctx, b["resource_id"]) or {}
    start = parse_dt(b["start"], ctx.tz)
    return f"{b['id']} · {r.get('name', b['resource_id'])} · {start:%a %d %b %H:%M}"


def summary(ctx: Ctx, booking_id: str) -> str:
    """One line for a confirm button: enough for a person to spot the wrong booking."""
    b = _get(ctx, booking_id)
    return (f"{label(ctx, b)} · {_user(ctx, b['customer_user_id']).get('name', '?')} · {b['status']} · "
            f"{ctx.settings()['currency']} {b['amount_due']} {b['payment_status']} · ref: {b['payment_ref'] or '-'}")


def create_booking(
    ctx: Ctx, p: Principal, resource_id: str, start: str, voucher_code: str = "",
    form_answers: Optional[dict] = None, customer_user_id: str = "",
) -> dict:
    resource = get_resource(ctx, resource_id)
    if p.role == "customer":
        customer_user_id = p.user_id
    else:
        require_manage(p, resource)
        if not customer_user_id:
            raise BookbotError("customer_user_id is required when staff/admin book for someone.")
        if not _user(ctx, customer_user_id):
            raise BookbotError(f"Unknown customer '{customer_user_id}'.")
    answers = forms.validate(ctx, resource["form_id"], form_answers)
    begin = parse_start(ctx, start)

    with write_lock:
        check_slot(ctx, resource, begin)
        q = pricing.compute(ctx, resource, voucher_code, customer_user_id)
        due = Decimal(q["amount_due_now"])
        stamp = ctx.stamp()
        row = ctx.store.insert("bookings", {
            "id": ctx.new_id("B"), "resource_id": resource["id"], "customer_user_id": customer_user_id,
            "start": fmt_dt(begin, ctx.tz), "end": fmt_dt(end_for(resource, begin), ctx.tz),
            "status": "pending_payment" if due > 0 else "confirmed",
            "price": q["price"], "discount": q["discount"], "amount_due": q["amount_due_now"],
            "voucher_code": q["voucher_code"], "payment_status": "unpaid" if due > 0 else "waived",
            "payment_ref": "", "form_answers": json.dumps(answers) if answers else "",
            "reminders_sent": "", "created_by": p.user_id, "created_at": stamp, "updated_at": stamp,
            "hold_until": _new_hold(ctx) if due > 0 else "",
        })
        if q["voucher_code"]:
            pricing.use_voucher(ctx, q["voucher_code"], +1)
    ctx.audit(p, "booking.create", row["id"], f"{resource['id']} {row['start']} due={row['amount_due']}")

    view = _view(ctx, p, row, resource)
    if due > 0:
        settings = ctx.settings()
        view["next_step"] = (
            f"Pay {settings['currency']} {row['amount_due']} within {settings['hold_minutes']} minutes "
            f"or the slot is released. {settings['payment_instructions']}"
        )
    if p.user_id != customer_user_id:
        ctx.notify(customer_user_id, f"New booking: {label(ctx, row)} ({row['status']}).")
    return view


def list_bookings(
    ctx: Ctx, p: Principal, date_from: str = "", date_to: str = "", status: str = "",
    payment_status: str = "", resource_id: str = "", customer_user_id: str = "", limit: int = 50,
) -> list[dict]:
    tz = ctx.tz
    lo = parse_date(date_from) if date_from else None
    hi = parse_date(date_to) if date_to else None
    resources = {r["id"]: r for r in ctx.store.all("resources")}
    if resource_id:
        resource_id = get_resource(ctx, resource_id)["id"]
    out = []
    for b in sorted(ctx.store.all("bookings"), key=lambda b: b["start"]):
        r = resources.get(b["resource_id"], {})
        if not _visible(p, b, r):
            continue
        day = parse_dt(b["start"], tz).date()
        if (lo and day < lo) or (hi and day > hi):
            continue
        if (status and b["status"] != status) or (payment_status and b["payment_status"] != payment_status):
            continue
        if (resource_id and b["resource_id"] != resource_id) or (
            customer_user_id and b["customer_user_id"] != customer_user_id
        ):
            continue
        out.append(_view(ctx, p, b, r))
    return out[: max(1, min(int(limit), 200))]


def _check_customer_cutoff(ctx: Ctx, p: Principal, b: dict) -> None:
    if p.role != "customer":
        return
    hours = int(ctx.settings()["cancel_cutoff_hours"])
    if parse_dt(b["start"], ctx.tz) - ctx.now() < timedelta(hours=hours):
        raise Forbidden(f"Changes need at least {hours}h notice. Please contact the business.")


def cancel_booking(ctx: Ctx, p: Principal, booking_id: str, reason: str = "") -> dict:
    with write_lock:
        b, r = _get_for(ctx, p, booking_id)
        _check_move(b, "booking.cancel")
        _check_customer_cutoff(ctx, p, b)
        row = _move(ctx, p, b, "booking.cancel", reason)
    msg = f"Cancelled: {label(ctx, b)}" + (f" — {reason}" if reason else "")
    if p.user_id != b["customer_user_id"]:
        ctx.notify(b["customer_user_id"], msg)
    if b["payment_status"] in ("paid", "claimed"):
        ctx.notify_admins(f"Refund check needed. {msg} (payment was {b['payment_status']}).")
    return _view(ctx, p, row, r)


def reschedule_booking(ctx: Ctx, p: Principal, booking_id: str, new_start: str) -> dict:
    with write_lock:
        b, r = _get_for(ctx, p, booking_id)
        _check_move(b, "booking.reschedule")
        _check_customer_cutoff(ctx, p, b)
        resource = get_resource(ctx, b["resource_id"])
        begin = parse_start(ctx, new_start)
        check_slot(ctx, resource, begin, exclude_booking_id=b["id"])
        start, end = fmt_dt(begin, ctx.tz), fmt_dt(end_for(resource, begin), ctx.tz)
        row = _move(ctx, p, b, "booking.reschedule", f"{b['start']} -> {start}",
                    start=start, end=end, reminders_sent="")
    if p.user_id != b["customer_user_id"]:
        ctx.notify(b["customer_user_id"], f"Rescheduled: {label(ctx, row)}")
    return _view(ctx, p, row, r)


def reassign_booking(ctx: Ctx, p: Principal, booking_id: str, resource_id: str) -> dict:
    """Same time and price, someone else in the same group."""
    require(p, "admin")
    with write_lock:
        b, old = _get_for(ctx, p, booking_id)
        _check_move(b, "booking.reassign")
        new, begin = get_resource(ctx, resource_id), parse_dt(b["start"], ctx.tz)
        if new["id"] == b["resource_id"]:
            raise BookbotError(f"{b['id']} is already with {new['name']}.")
        if not new.get("group") or new["group"] != old.get("group"):
            raise BookbotError(f"{new['name']} isn't in the same group, so it can't take over this booking.")
        if end_for(new, begin) != parse_dt(b["end"], ctx.tz):
            raise BookbotError(f"{new['name']} has a different session length.")
        check_slot(ctx, new, begin)
        row = _move(ctx, p, b, "booking.reassign", f"{b['resource_id']} -> {new['id']}", resource_id=new["id"])
    ctx.notify(b["customer_user_id"], f"Small change: your booking is now {label(ctx, row)}. Same time, same price. "
               "Reply here if that doesn't suit you.")
    for owner in {old.get("owner_user_id"), new["owner_user_id"]} - {"", None, p.user_id}:
        ctx.notify(owner, f"Moved from {old['name']} to {label(ctx, row)}")
    return _view(ctx, p, row, new)


def set_booking_status(ctx: Ctx, p: Principal, booking_id: str, status: str) -> dict:
    require(p, "staff", "admin")
    if status not in FINAL_STATUSES:
        raise BookbotError(f"status must be one of {FINAL_STATUSES}.")
    with write_lock:
        b, r = _get_for(ctx, p, booking_id)
        if parse_dt(b["start"], ctx.tz) > ctx.now():  # would free a slot that is still to come
            raise BookbotError(f"{b['id']} hasn't started yet. Cancel or reschedule it instead.")
        row = _move(ctx, p, b, f"booking.{status}")
    return _view(ctx, p, row, r)


def claim_payment(ctx: Ctx, p: Principal, booking_id: str, reference: str = "") -> dict:
    """Customer says they paid; an admin must verify before it counts."""
    require(p, "customer")
    with write_lock:
        b, r = _get_for(ctx, p, booking_id)
        row = _move(ctx, p, b, "payment.claim", reference, payment_ref=reference)
    ctx.notify_admins(
        f"Payment claimed by {p.name or p.user_id}: {label(ctx, b)} · "
        f"{ctx.settings()['currency']} {b['amount_due']} · ref: {reference or '-'}" + insights.reused_reference(ctx, reference, b["id"]),
        actions=verify_buttons(b["id"]),
    )
    view = _view(ctx, p, row, r)
    view["next_step"] = "Thanks! The team will verify the payment and confirm shortly."
    return view


def verify_buttons(booking_id: str) -> list[tuple[str, str]]:
    return [("✅ Verify", f"pay:ok:{booking_id}"), ("❌ Reject", f"pay:no:{booking_id}")]


def verify_payment(ctx: Ctx, p: Principal, booking_id: str, approve: bool, note: str = "") -> dict:
    require(p, "admin")
    with write_lock:
        b, r = _get_for(ctx, p, booking_id)
        if approve:
            row = _move(ctx, p, b, "payment.verify", note)
        else:  # a fresh hold, or the next tick would cancel it before the customer can reply
            row = _move(ctx, p, b, "payment.reject", note, hold_until=_new_hold(ctx), reminders_sent="")
    if approve:
        ctx.notify(b["customer_user_id"], f"Payment received — confirmed: {label(ctx, b)}")
    else:
        ctx.notify(
            b["customer_user_id"],
            f"We couldn't find your payment for {label(ctx, b)}"
            + (f" ({note})" if note else "")
            + f". Please send the reference again within {ctx.settings()['hold_minutes']} minutes.",
        )
    return _view(ctx, p, row, r)


def _new_hold(ctx: Ctx) -> str:
    return fmt_dt(ctx.now() + timedelta(minutes=int(ctx.settings()["hold_minutes"])), ctx.tz)


def hold_ends(ctx: Ctx, b: dict) -> datetime:
    if b.get("hold_until"):
        return parse_dt(b["hold_until"], ctx.tz)
    # Rows (or sheets) from before the hold_until column.
    return parse_dt(b["created_at"], ctx.tz) + timedelta(minutes=int(ctx.settings()["hold_minutes"]))


def expire_hold(ctx: Ctx, booking_id: str) -> bool:
    """Release an unpaid slot. Re-reads under the lock: the customer may have paid a second ago."""
    with write_lock:
        b = _get(ctx, booking_id)
        if (b["status"], b["payment_status"]) != ("pending_payment", "unpaid") or ctx.now() <= hold_ends(ctx, b):
            return False
        _move(ctx, SYSTEM, b, "booking.expire", "unpaid hold expired")
    ctx.notify(b["customer_user_id"], f"Slot released (no payment received): {label(ctx, b)}. You can book again anytime.")
    return True


def mark_reminded(ctx: Ctx, b: dict, tags: set[str]) -> None:
    ctx.store.update("bookings", "id", b["id"], {"reminders_sent": ",".join(sorted(tags))})


def day_summary(ctx: Ctx, p: Principal, date: str) -> dict:
    require(p, "staff", "admin")
    rows = list_bookings(ctx, p, date_from=date, date_to=date, limit=200)
    active = [b for b in rows if b["status"] != "cancelled"]
    collected = sum(Decimal(b["amount_due"]) for b in active if b["payment_status"] == "paid")
    return {
        "date": date,
        "bookings": len(active),
        "cancelled": len(rows) - len(active),
        "awaiting_payment": [b["id"] for b in active if b["payment_status"] == "unpaid"],
        "awaiting_verification": [b["id"] for b in active if b["payment_status"] == "claimed"],
        "collected": pricing.money(collected),
        "schedule": [
            {k: b.get(k, "") for k in ("id", "start", "resource", "customer", "status", "payment_status")}
            for b in active
        ],
    }
