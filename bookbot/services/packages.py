"""Packages: sessions sold in bulk. A paid purchase becomes an ordinary `pass` voucher."""

from datetime import timedelta
from decimal import Decimal, InvalidOperation

from ..context import Ctx, write_lock
from ..policy import BookbotError, Principal, require
from . import insights, pricing, users
from .availability import get_resource

# move -> (allowed payment_status, new payment_status)
MOVES = {
    "package.claim": (("unpaid", "claimed"), "claimed"),
    "package.verify": (("unpaid", "claimed"), "paid"),
    "package.reject": (("claimed",), "unpaid"),
}


def create_package(
    ctx: Ctx, p: Principal, name: str, sessions: int, price: str, resource_ids: str = "", valid_days: int = 0,
) -> dict:
    require(p, "admin")
    try:
        amount = Decimal(str(price))
    except InvalidOperation:
        raise BookbotError(f"price must be a number, not '{price}'.")
    if not amount.is_finite() or amount <= 0:
        raise BookbotError("price must be above 0.")
    if not 1 <= int(sessions) <= 1000 or not 0 <= int(valid_days) <= 3650:
        raise BookbotError("sessions must be 1-1000 and valid_days 0-3650 (0 = never expires).")
    ids = ",".join(get_resource(ctx, r)["id"] for r in resource_ids.split(",") if r.strip())
    row = ctx.store.insert("packages", {
        "id": ctx.new_id("P"), "name": name.strip(), "resource_ids": ids, "sessions": int(sessions),
        "price": pricing.money(amount), "valid_days": int(valid_days) or "", "active": "TRUE",
    })
    ctx.audit(p, "package.create", row["id"], f"{name} x{sessions} for {row['price']}")
    return row


def retire_package(ctx: Ctx, p: Principal, package_id: str) -> dict:
    """Stop selling it. Passes already sold keep working."""
    require(p, "admin")
    row = ctx.store.update("packages", "id", _package(ctx, package_id)["id"], {"active": "FALSE"})
    ctx.audit(p, "package.retire", row["id"])
    return row


def list_packages(ctx: Ctx, p: Principal) -> list[dict]:
    names = {r["id"]: r["name"] for r in ctx.store.all("resources")}
    return [
        {**{k: v for k, v in k_.items() if k not in ("resource_ids", "active")},
         "per_session": pricing.money(Decimal(k_["price"]) / int(k_["sessions"])),
         "for": [names.get(r.strip(), r) for r in k_["resource_ids"].split(",") if r.strip()] or "any service"}
        for k_ in ctx.store.all("packages") if k_["active"].upper() != "FALSE"
    ]


def _package(ctx: Ctx, package_id: str) -> dict:
    key = package_id.strip().lower()
    active = [k for k in ctx.store.all("packages") if k["active"].upper() != "FALSE"]
    row = next((k for k in active if key in (k["id"].lower(), k["name"].lower())), None)
    if not row:
        options = ", ".join(f"{k['id']} ({k['name']})" for k in active) or "none on sale"
        raise BookbotError(f"Unknown package '{package_id}'. Use one of: {options}.")
    return row


def buy_package(ctx: Ctx, p: Principal, package_id: str, customer_user_id: str = "") -> dict:
    if p.role == "customer":
        customer_user_id = p.user_id
    else:
        require(p, "admin")
        if users.name_of(ctx, customer_user_id) == users.UNKNOWN:
            raise BookbotError("customer_user_id is required when you sell a package to someone.")
    pack = _package(ctx, package_id)
    with write_lock:
        row = next((s for s in ctx.store.all("purchases", fresh=True) if s["package_id"] == pack["id"]
                    and s["user_id"] == customer_user_id and s["payment_status"] == "unpaid"), None)
        if not row:  # asking twice must not create two bills
            row = ctx.store.insert("purchases", {
                "id": ctx.new_id("S"), "package_id": pack["id"], "user_id": customer_user_id, "name": pack["name"],
                "sessions": pack["sessions"], "price": pack["price"], "valid_days": pack["valid_days"],
                "resource_ids": pack["resource_ids"], "payment_status": "unpaid", "created_at": ctx.stamp(),
                "updated_at": ctx.stamp(),
            })
            ctx.audit(p, "package.buy", row["id"], f"{pack['id']} due={row['price']}")
    s = ctx.settings()
    return {**row, "next_step": f"Pay {s['currency']} {row['price']}. {s['payment_instructions']}"}


def _get_for(ctx: Ctx, p: Principal, purchase_id: str) -> dict:
    row = next((s for s in ctx.store.all("purchases", fresh=True) if s["id"] == purchase_id.strip().upper()), None)
    if not row or (p.role != "admin" and row["user_id"] != p.user_id):
        raise BookbotError(f"Purchase '{purchase_id}' not found.")
    return row


def _move(ctx: Ctx, p: Principal, row: dict, move: str, detail: str = "", **fields) -> dict:
    allowed, new = MOVES[move]
    if row["payment_status"] not in allowed:
        raise BookbotError(f"Can't {move.split('.')[1]} {row['id']}: payment is {row['payment_status']}.")
    row = ctx.store.update("purchases", "id", row["id"], {"payment_status": new, "updated_at": ctx.stamp(), **fields})
    ctx.audit(p, move, row["id"], detail)
    return row


def summary(ctx: Ctx, purchase_id: str) -> str:
    row = next((s for s in ctx.store.all("purchases") if s["id"] == purchase_id.strip().upper()), None)
    if not row:
        raise BookbotError(f"Purchase '{purchase_id}' not found.")
    return (f"{row['id']} · {row['name']} · {users.name_of(ctx, row['user_id'])} · {ctx.settings()['currency']} "
            f"{row['price']} {row['payment_status']} · ref: {row['payment_ref'] or '-'}")


def claim_package_payment(ctx: Ctx, p: Principal, purchase_id: str, reference: str = "") -> dict:
    require(p, "customer")
    with write_lock:
        row = _move(ctx, p, _get_for(ctx, p, purchase_id), "package.claim", reference, payment_ref=reference)
    ctx.notify_admins(
        f"Package payment claimed: {summary(ctx, row['id'])}" + insights.reused_reference(ctx, reference, row["id"]),
        actions=[("✅ Verify", f"pkg:ok:{row['id']}"), ("❌ Reject", f"pkg:no:{row['id']}")],
    )
    return {**row, "next_step": "Thanks! The team will verify the payment, then your sessions are ready to use."}


def verify_package_payment(ctx: Ctx, p: Principal, purchase_id: str, approve: bool) -> dict:
    require(p, "admin")
    with write_lock:
        row = _get_for(ctx, p, purchase_id)
        if not approve:
            row = _move(ctx, p, row, "package.reject")
        elif row["payment_status"] in MOVES["package.verify"][0]:
            # Pass first, named after the purchase: if the next write fails, trying again can't issue two.
            code = f"PASS-{row['id'].split('-')[1]}"
            if not pricing.find_voucher(ctx, code, fresh=True):
                days = int(row["valid_days"] or 0)
                ctx.store.insert("vouchers", {
                    "code": code, "kind": "pass", "value": 0, "max_uses": row["sessions"], "used": 0,
                    "valid_to": (ctx.now().date() + timedelta(days=days)).isoformat() if days else "",
                    "resource_ids": row["resource_ids"], "user_id": row["user_id"], "active": "TRUE",
                })
            row = _move(ctx, p, row, "package.verify", code, voucher_code=code)
        else:
            _move(ctx, p, row, "package.verify")  # raises: already paid
    ctx.notify(row["user_id"], f"Payment received: {row['name']}, {row['sessions']} sessions. "
               f"Your pass is {row['voucher_code']}; just ask me to use it when you book." if approve else
               f"We couldn't find your payment for {row['name']}. Please check and send the reference again.")
    return row


def list_purchases(ctx: Ctx, p: Principal, payment_status: str = "") -> list[dict]:
    return [
        {**s, "customer": users.name_of(ctx, s["user_id"])} for s in ctx.store.all("purchases")
        if (p.role == "admin" or s["user_id"] == p.user_id)
        and (not payment_status or s["payment_status"] == payment_status)
    ]


def my_passes(ctx: Ctx, p: Principal) -> list[dict]:
    return [
        {"code": v["code"], "sessions_left": max(0, int(v["max_uses"] or 0) - int(v["used"] or 0)) if v["max_uses"] else "unlimited",
         "valid_to": v["valid_to"] or "no expiry", "resource_ids": v["resource_ids"] or "any service"}
        for v in ctx.store.all("vouchers")
        if v["kind"] == "pass" and v["user_id"] == p.user_id and v["active"].upper() != "FALSE"
    ]
