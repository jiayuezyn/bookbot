"""Booking lifecycle and manual payment verification."""

import json
import threading
from datetime import timedelta
from decimal import Decimal
from typing import Optional

from ..context import Ctx
from ..policy import BookbotError, Forbidden, Principal, can_manage, require, require_manage
from ..timeutil import fmt_dt, parse_date, parse_dt
from . import forms, pricing
from .availability import ACTIVE_STATUSES, check_slot, end_for, get_resource, parse_start, resource_or_none

# Sheets has no transactions: serialise every check-then-write in this process.
_write_lock = threading.Lock()

FINAL_STATUSES = ("completed", "no_show")


def _get(ctx: Ctx, booking_id: str) -> dict:
    b = next((b for b in ctx.store.all("bookings") if b["id"] == booking_id.strip().upper()), None)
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


def _label(ctx: Ctx, b: dict) -> str:
    r = resource_or_none(ctx, b["resource_id"]) or {}
    start = parse_dt(b["start"], ctx.tz)
    return f"{b['id']} · {r.get('name', b['resource_id'])} · {start:%a %d %b %H:%M}"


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

    with _write_lock:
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
        ctx.notify(customer_user_id, f"New booking: {_label(ctx, row)} ({row['status']}).")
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
    with _write_lock:
        b, r = _get_for(ctx, p, booking_id)
        if b["status"] not in ACTIVE_STATUSES:
            raise BookbotError(f"Booking {b['id']} is already {b['status']}.")
        _check_customer_cutoff(ctx, p, b)
        row = ctx.store.update("bookings", "id", b["id"], {"status": "cancelled", "updated_at": ctx.stamp()})
        if b["voucher_code"]:
            pricing.use_voucher(ctx, b["voucher_code"], -1)
    ctx.audit(p, "booking.cancel", b["id"], reason)
    msg = f"Cancelled: {_label(ctx, b)}" + (f" — {reason}" if reason else "")
    if p.user_id != b["customer_user_id"]:
        ctx.notify(b["customer_user_id"], msg)
    if b["payment_status"] in ("paid", "claimed"):
        ctx.notify_admins(f"Refund check needed. {msg} (payment was {b['payment_status']}).")
    return _view(ctx, p, row, r)


def reschedule_booking(ctx: Ctx, p: Principal, booking_id: str, new_start: str) -> dict:
    with _write_lock:
        b, r = _get_for(ctx, p, booking_id)
        if b["status"] not in ACTIVE_STATUSES:
            raise BookbotError(f"Booking {b['id']} is {b['status']} and can't be moved.")
        _check_customer_cutoff(ctx, p, b)
        resource = get_resource(ctx, b["resource_id"])
        begin = parse_start(ctx, new_start)
        check_slot(ctx, resource, begin, exclude_booking_id=b["id"])
        row = ctx.store.update("bookings", "id", b["id"], {
            "start": fmt_dt(begin, ctx.tz), "end": fmt_dt(end_for(resource, begin), ctx.tz),
            "reminders_sent": "", "updated_at": ctx.stamp(),
        })
    ctx.audit(p, "booking.reschedule", b["id"], f"{b['start']} -> {row['start']}")
    if p.user_id != b["customer_user_id"]:
        ctx.notify(b["customer_user_id"], f"Rescheduled: {_label(ctx, row)}")
    return _view(ctx, p, row, r)


def set_booking_status(ctx: Ctx, p: Principal, booking_id: str, status: str) -> dict:
    require(p, "staff", "admin")
    if status not in FINAL_STATUSES:
        raise BookbotError(f"status must be one of {FINAL_STATUSES}.")
    b, r = _get_for(ctx, p, booking_id)
    if b["status"] != "confirmed":
        raise BookbotError(f"Only confirmed bookings can be marked {status} (this one is {b['status']}).")
    row = ctx.store.update("bookings", "id", b["id"], {"status": status, "updated_at": ctx.stamp()})
    ctx.audit(p, f"booking.{status}", b["id"])
    return _view(ctx, p, row, r)


def claim_payment(ctx: Ctx, p: Principal, booking_id: str, reference: str = "") -> dict:
    """Customer says they paid; an admin must verify before it counts."""
    require(p, "customer")
    b, r = _get_for(ctx, p, booking_id)
    if b["status"] != "pending_payment" or b["payment_status"] not in ("unpaid", "claimed"):
        raise BookbotError(f"Booking {b['id']} doesn't need payment (status {b['status']}, {b['payment_status']}).")
    row = ctx.store.update("bookings", "id", b["id"], {
        "payment_status": "claimed", "payment_ref": reference, "updated_at": ctx.stamp(),
    })
    ctx.audit(p, "payment.claim", b["id"], reference)
    ctx.notify_admins(
        f"Payment claimed by {p.name or p.user_id}: {_label(ctx, b)} · "
        f"{ctx.settings()['currency']} {b['amount_due']} · ref: {reference or '-'}",
        actions=[("✅ Verify", f"pay:ok:{b['id']}"), ("❌ Reject", f"pay:no:{b['id']}")],
    )
    view = _view(ctx, p, row, r)
    view["next_step"] = "Thanks! The team will verify the payment and confirm shortly."
    return view


def verify_payment(ctx: Ctx, p: Principal, booking_id: str, approve: bool, note: str = "") -> dict:
    require(p, "admin")
    with _write_lock:
        b, r = _get_for(ctx, p, booking_id)
        if b["payment_status"] not in ("claimed", "unpaid"):
            raise BookbotError(f"Booking {b['id']} payment is already {b['payment_status']}.")
        if b["status"] == "cancelled":
            raise BookbotError(f"Booking {b['id']} was cancelled; handle refund manually.")
        changes = (
            {"payment_status": "paid", "status": "confirmed"} if approve
            else {"payment_status": "unpaid"}
        )
        changes["updated_at"] = ctx.stamp()
        row = ctx.store.update("bookings", "id", b["id"], changes)
    ctx.audit(p, "payment.verify" if approve else "payment.reject", b["id"], note)
    if approve:
        ctx.notify(b["customer_user_id"], f"Payment received — confirmed: {_label(ctx, b)}")
    else:
        ctx.notify(
            b["customer_user_id"],
            f"We couldn't find your payment for {_label(ctx, b)}"
            + (f" ({note})" if note else "") + ". Please check and send the reference again.",
        )
    return _view(ctx, p, row, r)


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
