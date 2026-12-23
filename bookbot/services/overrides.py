"""Weekly hours and slot rules, plus exceptions: leave, holidays, maintenance, special opening hours."""

from ..context import Ctx, write_lock
from ..policy import BookbotError, Principal, require, require_manage
from ..timeutil import at, parse_date, parse_dt, parse_hm
from .availability import ACTIVE_STATUSES, get_resource, windows_for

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


# --- weekly pattern

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _weekdays(text: str) -> list[int]:
    """"mon-fri,sun" -> [0, 1, 2, 3, 4, 6]"""
    out = set()
    for part in text.lower().split(","):
        try:
            first, _, last = part.strip().partition("-")
            a = DAYS.index(first.strip()[:3])
            b = DAYS.index(last.strip()[:3]) if last else a
        except ValueError:
            raise BookbotError(f"Unknown day '{part.strip()}'. Use mon, tue, wed... or a range like mon-fri.")
        out |= {d % 7 for d in range(a, (b if b >= a else b + 7) + 1)}
    return sorted(out)


def get_hours(ctx: Ctx, p: Principal, resource_id: str) -> dict:
    r = get_resource(ctx, resource_id)
    rows = [h for h in ctx.store.all("hours") if h["resource_id"] == r["id"]]
    return {
        "resource": r["name"], "slot_minutes": r["slot_minutes"], "buffer_minutes": r["buffer_minutes"] or "0",
        "hours": {name: [f"{h['start']}-{h['end']}" for h in rows if int(h["weekday"]) == d] or "closed"
                  for d, name in enumerate(DAYS)},
    }


def set_hours(ctx: Ctx, p: Principal, resource_id: str, weekdays: str, windows: str = "") -> dict:
    """Replace the weekly hours for some days. windows: "10:00-13:00,14:00-19:00", blank = closed."""
    require(p, "admin")
    r, days, times = get_resource(ctx, resource_id), _weekdays(weekdays), []
    for part in filter(None, (w.strip() for w in windows.split(","))):
        a, _, b = part.partition("-")
        try:
            times.append((parse_hm(a), parse_hm(b)))
        except ValueError:
            raise BookbotError(f"Bad time '{part}'. Use 10:00-19:00, or 10:00-13:00,14:00-19:00 for a break.")
    times.sort()
    if any(a >= b for a, b in times) or any(x[1] > y[0] for x, y in zip(times, times[1:])):
        raise BookbotError("Each start must be before its end, and times must not overlap.")
    with write_lock:
        keep = [h for h in ctx.store.all("hours", fresh=True) if h["resource_id"] == r["id"] and int(h["weekday"]) not in days]
        new = [{"resource_id": r["id"], "weekday": d, "start": f"{a:%H:%M}", "end": f"{b:%H:%M}"} for d in days for a, b in times]
        ctx.store.replace("hours", "resource_id", r["id"], keep + new)
    ctx.audit(p, "hours.set", r["id"], f"{weekdays}: {windows or 'closed'}")
    return {**get_hours(ctx, p, r["id"]), "bookings_now_outside_hours": _outside(ctx, r)}


def set_slot_rules(ctx: Ctx, p: Principal, resource_id: str, slot_minutes: int = 0, buffer_minutes: int = -1, capacity: int = 0) -> dict:
    """Session length, gap between sessions, and how many can run at once. Existing bookings keep their times."""
    require(p, "admin")
    r, changes = get_resource(ctx, resource_id), {}
    for key, value, unset, lo, hi in (("slot_minutes", slot_minutes, 0, 5, 1440), ("buffer_minutes", buffer_minutes, -1, 0, 240),
                                      ("capacity", capacity, 0, 1, 500)):
        if int(value) == unset:
            continue
        if not lo <= int(value) <= hi:
            raise BookbotError(f"{key} must be {lo}-{hi}.")
        changes[key] = int(value)
    if not changes:
        raise BookbotError("Nothing to change.")
    ctx.store.update("resources", "id", r["id"], changes)
    ctx.audit(p, "slots.set", r["id"], str(changes))
    return {"resource": r["name"], **changes}


def _outside(ctx: Ctx, r: dict) -> list[str]:
    tz, now, out = ctx.tz, ctx.now(), []
    for b in ctx.store.all("bookings"):
        if b["resource_id"] == r["id"] and b["status"] in ACTIVE_STATUSES:
            s, e = parse_dt(b["start"], tz), parse_dt(b["end"], tz)
            if s > now and not any(ws <= s and e <= we for ws, we in windows_for(ctx, r, s.date())):
                out.append(b["id"])
    return out
