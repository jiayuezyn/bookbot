"""Schedule exceptions: leave, holidays, maintenance, special opening hours."""

from ..context import Ctx
from ..policy import BookbotError, Principal, require, require_manage
from ..timeutil import at, parse_date, parse_dt, parse_hm
from .availability import ACTIVE_STATUSES, get_resource

KINDS = ("closed", "open")


def add_override(
    ctx: Ctx, p: Principal, resource_id: str, date: str, kind: str,
    start: str = "", end: str = "", reason: str = "",
) -> dict:
    require(p, "staff", "admin")
    if kind not in KINDS:
        raise BookbotError(f"kind must be one of {KINDS}.")
    if resource_id == "*":
        require(p, "admin")  # business-wide closure, e.g. public holiday
    else:
        resource = get_resource(ctx, resource_id)
        require_manage(p, resource)
        resource_id = resource["id"]
    day = parse_date(date)
    if bool(start) != bool(end):
        raise BookbotError("Give both start and end, or neither (whole day).")
    if kind == "open" and not start:
        raise BookbotError("Special opening needs start and end times.")
    if start and parse_hm(start) >= parse_hm(end):
        raise BookbotError("start must be before end.")

    row = ctx.store.insert("overrides", {
        "id": ctx.new_id("O"), "resource_id": resource_id, "date": day.isoformat(),
        "start": start, "end": end, "kind": kind, "reason": reason, "created_by": p.user_id,
    })
    ctx.audit(p, "override.add", row["id"], f"{resource_id} {day} {kind} {start}-{end} {reason}")

    # Existing bookings are kept; report the ones now outside opening hours so a
    # human decides whether to reschedule.
    affected = []
    if kind == "closed":
        tz = ctx.tz
        lo = at(day, parse_hm(start), tz) if start else None
        hi = at(day, parse_hm(end), tz) if end else None
        for b in ctx.store.all("bookings"):
            if b["status"] not in ACTIVE_STATUSES or resource_id not in ("*", b["resource_id"]):
                continue
            bs, be = parse_dt(b["start"], tz), parse_dt(b["end"], tz)
            if bs.date() == day and (lo is None or (bs < hi and lo < be)):
                affected.append(b["id"])
        if affected:
            ctx.notify_admins(f"Schedule change {row['id']} ({reason or kind}) clashes with bookings: {', '.join(affected)}")
    return {"override": row, "clashing_bookings": affected}


def cancel_override(ctx: Ctx, p: Principal, override_id: str) -> dict:
    """Undo a leave / closure / special opening. The row stays, as history."""
    require(p, "staff", "admin")
    o = next((o for o in ctx.store.all("overrides", fresh=True) if o["id"] == override_id.strip().upper()), None)
    if not o or o["kind"] not in KINDS:
        raise BookbotError(f"Schedule change '{override_id}' not found.")
    if o["resource_id"] == "*":
        require(p, "admin")
    else:
        require_manage(p, get_resource(ctx, o["resource_id"]))
    row = ctx.store.update("overrides", "id", o["id"], {"kind": "cancelled"})
    ctx.audit(p, "override.cancel", o["id"], f"{o['resource_id']} {o['date']} {o['kind']}")
    return row


def list_overrides(ctx: Ctx, p: Principal, resource_id: str = "", date_from: str = "") -> list[dict]:
    require(p, "staff", "admin")
    lo = parse_date(date_from) if date_from else ctx.now().date()
    if resource_id:
        resource_id = get_resource(ctx, resource_id)["id"]
    out = []
    for o in ctx.store.all("overrides"):
        if o["kind"] not in KINDS or parse_date(o["date"]) < lo or (resource_id and o["resource_id"] not in (resource_id, "*")):
            continue
        out.append(o)
    return sorted(out, key=lambda o: o["date"])
