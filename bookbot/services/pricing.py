"""Prices, vouchers, promo codes and prepaid passes."""

from decimal import Decimal, InvalidOperation
from typing import Optional

from ..context import Ctx, write_lock
from ..policy import BookbotError, Principal, require
from ..timeutil import parse_date
from .availability import get_resource

VOUCHER_KINDS = ("percent", "fixed", "pass")


def money(v) -> str:
    return str(Decimal(str(v or 0)).quantize(Decimal("0.01")))


def find_voucher(ctx: Ctx, code: str, fresh: bool = False) -> Optional[dict]:
    code = code.strip().upper()
    return next((v for v in ctx.store.all("vouchers", fresh) if v["code"].upper() == code), None)


def check_voucher(ctx: Ctx, code: str, resource_id: str, user_id: str) -> dict:
    v = find_voucher(ctx, code, fresh=True)
    today = ctx.now().date()
    if not v or v["active"].upper() == "FALSE":
        raise BookbotError(f"Voucher '{code}' is not valid.")
    if v["valid_from"] and today < parse_date(v["valid_from"]):
        raise BookbotError(f"Voucher '{code}' is not active yet.")
    if v["valid_to"] and today > parse_date(v["valid_to"]):
        raise BookbotError(f"Voucher '{code}' has expired.")
    if v["max_uses"] and int(v["used"] or 0) >= int(v["max_uses"]):
        raise BookbotError(f"Voucher '{code}' is fully used.")
    allowed = [r.strip() for r in v["resource_ids"].split(",") if r.strip()]
    if allowed and resource_id not in allowed:
        raise BookbotError(f"Voucher '{code}' can't be used for this service.")
    if v["user_id"] and v["user_id"] != user_id:
        raise BookbotError(f"Voucher '{code}' belongs to someone else.")
    return v


def compute(ctx: Ctx, resource: dict, voucher_code: str, user_id: str) -> dict:
    price = Decimal(resource["price"] or 0)
    discount = Decimal(0)
    voucher = None
    if voucher_code:
        voucher = check_voucher(ctx, voucher_code, resource["id"], user_id)
        value = Decimal(voucher["value"] or 0)
        if voucher["kind"] == "percent":
            discount = price * value / 100
        elif voucher["kind"] == "fixed":
            discount = value
        else:  # pass: prepaid package covers the whole session
            discount = price
    discount = min(discount, price)
    net = price - discount
    deposit = Decimal(resource["deposit"] or 0)
    due = min(deposit, net) if deposit > 0 else net
    return {
        "price": money(price), "discount": money(discount), "total": money(net),
        "amount_due_now": money(due), "currency": ctx.settings()["currency"],
        "voucher_code": voucher["code"] if voucher else "",
    }


def quote(ctx: Ctx, p: Principal, resource_id: str, voucher_code: str = "", customer_user_id: str = "") -> dict:
    resource = get_resource(ctx, resource_id)
    if p.role == "customer":
        customer_user_id = p.user_id  # never price with someone else's voucher
    return compute(ctx, resource, voucher_code, customer_user_id or p.user_id)


def use_voucher(ctx: Ctx, code: str, delta: int) -> None:
    v = find_voucher(ctx, code)
    if v:
        ctx.store.update("vouchers", "code", v["code"], {"used": max(0, int(v["used"] or 0) + delta)})


def create_voucher(
    ctx: Ctx, p: Principal, code: str, kind: str, value: str, max_uses: int = 0,
    valid_from: str = "", valid_to: str = "", resource_ids: str = "", user_id: str = "",
) -> dict:
    require(p, "admin")
    if kind not in VOUCHER_KINDS:
        raise BookbotError(f"kind must be one of {VOUCHER_KINDS}.")
    try:
        amount = Decimal(str(value or 0))
    except InvalidOperation:
        raise BookbotError(f"value must be a number, not '{value}'.")
    if kind != "pass" and not (amount.is_finite() and 0 < amount <= (100 if kind == "percent" else 1_000_000)):
        raise BookbotError("value must be above 0" + (" and at most 100." if kind == "percent" else "."))
    if int(max_uses) < 0:
        raise BookbotError("max_uses can't be negative (0 = unlimited).")
    valid_from, valid_to = (parse_date(d).isoformat() if d else "" for d in (valid_from, valid_to))
    resource_ids = ",".join(get_resource(ctx, r)["id"] for r in resource_ids.split(",") if r.strip())
    if user_id and not any(u["id"] == user_id for u in ctx.store.all("users")):
        raise BookbotError(f"Unknown user '{user_id}'.")
    with write_lock:
        if find_voucher(ctx, code, fresh=True):
            raise BookbotError(f"Voucher '{code}' already exists.")
        row = ctx.store.insert("vouchers", {
            "code": code.strip().upper(), "kind": kind, "value": value, "max_uses": max_uses or "",
            "used": 0, "valid_from": valid_from, "valid_to": valid_to,
            "resource_ids": resource_ids, "user_id": user_id, "active": "TRUE",
        })
    ctx.audit(p, "voucher.create", row["code"], f"{kind} {value}")
    return row


def list_vouchers(ctx: Ctx, p: Principal) -> list[dict]:
    require(p, "admin")
    return ctx.store.all("vouchers")
