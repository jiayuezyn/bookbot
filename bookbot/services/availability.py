"""Slots = weekly hours, adjusted by overrides, minus existing bookings (with capacity)."""

from datetime import date, datetime, timedelta
from typing import Optional

from ..context import Ctx
from ..policy import BookbotError, Principal
from ..timeutil import at, fmt_dt, parse_date, parse_dt, parse_hm

ACTIVE_STATUSES = ("pending_payment", "confirmed")

Interval = tuple[datetime, datetime]


def get_resource(ctx: Ctx, resource_id: str) -> dict:
    """Accepts an id or a (partial) name: small LLMs often pass 'meeting room' instead of R-ROOM."""
    active = [r for r in ctx.store.all("resources") if r["active"].upper() != "FALSE"]
    key = resource_id.strip().lower()
    exact = [r for r in active if key in (r["id"].lower(), r["name"].lower())]
    partial = [r for r in active if key and (key in r["name"].lower() or r["name"].lower() in key)]
    match = exact or partial
    if len(match) == 1:
        return match[0]
    options = ", ".join(f"{r['id']} ({r['name']})" for r in (match or active))
    raise BookbotError(f"Unknown or ambiguous resource '{resource_id}'. Use one of: {options}.")


def list_resources(ctx: Ctx, p: Principal) -> list[dict]:
    keep = ("id", "name", "kind", "slot_minutes", "price", "deposit", "form_id", "capacity", "group")
    return [
        {k: r.get(k, "") for k in keep}
        for r in ctx.store.all("resources")
        if r["active"].upper() != "FALSE"
    ]


def _subtract(windows: list[Interval], cut: Interval) -> list[Interval]:
    out = []
    for s, e in windows:
        if cut[1] <= s or cut[0] >= e:
            out.append((s, e))
            continue
        if s < cut[0]:
            out.append((s, cut[0]))
        if cut[1] < e:
            out.append((cut[1], e))
    return out


def windows_for(ctx: Ctx, resource: dict, day: date) -> list[Interval]:
    tz = ctx.tz
    overrides = [
        o for o in ctx.store.all("overrides")
        if o["resource_id"] in (resource["id"], "*") and o["date"][:10] == day.isoformat()
    ]
    opens = [o for o in overrides if o["kind"] == "open" and o["start"] and o["end"]]
    if opens:  # special opening hours replace the weekly pattern for that date
        windows = [(at(day, parse_hm(o["start"]), tz), at(day, parse_hm(o["end"]), tz)) for o in opens]
    else:
        windows = [
            (at(day, parse_hm(h["start"]), tz), at(day, parse_hm(h["end"]), tz))
            for h in ctx.store.all("hours")
            if h["resource_id"] == resource["id"] and int(h["weekday"]) == day.weekday()
        ]
    for o in overrides:
        if o["kind"] != "closed":
            continue
        if not o["start"] or not o["end"]:
            return []  # whole day closed
        windows = _subtract(windows, (at(day, parse_hm(o["start"]), tz), at(day, parse_hm(o["end"]), tz)))
    return sorted(windows)


def _bookings_on(ctx: Ctx, resource_id: str, exclude_id: str = "", fresh: bool = False) -> list[Interval]:
    tz = ctx.tz
    return [
        (parse_dt(b["start"], tz), parse_dt(b["end"], tz))
        for b in ctx.store.all("bookings", fresh)
        if b["resource_id"] == resource_id and b["status"] in ACTIVE_STATUSES and b["id"] != exclude_id
    ]


def free_slots(
    ctx: Ctx, resource: dict, day: date, exclude_booking_id: str = "", fresh: bool = False,
) -> list[datetime]:
    dur = timedelta(minutes=int(resource["slot_minutes"] or 60))
    buf = timedelta(minutes=int(resource["buffer_minutes"] or 0))
    cap = int(resource["capacity"] or 1)
    taken = _bookings_on(ctx, resource["id"], exclude_booking_id, fresh)
    now = ctx.now()
    out = []
    for ws, we in windows_for(ctx, resource, day):
        t = ws
        while t + dur <= we:
            # Buffer keeps a gap after (and before) every booking.
            clashes = sum(1 for bs, be in taken if t < be + buf and bs < t + dur + buf)
            if t > now and clashes < cap:
                out.append(t)
            t += dur + buf  # the grid includes the gap, or a 10-min buffer would waste a whole slot
    return sorted(set(out))


def check_slot(ctx: Ctx, resource: dict, start: datetime, exclude_booking_id: str = "") -> None:
    if start not in free_slots(ctx, resource, start.astimezone(ctx.tz).date(), exclude_booking_id, fresh=True):
        raise BookbotError(
            f"{fmt_dt(start, ctx.tz)} is not available for {resource['name']}. Ask for free slots first."
        )


def find_slots(ctx: Ctx, p: Principal, resource_id: str, date: str, days: int = 1) -> dict:
    resource = get_resource(ctx, resource_id)
    first = parse_date(date)
    days = max(1, min(int(days), 14))
    result = {}
    for i in range(days):
        day = first + timedelta(days=i)
        slots = free_slots(ctx, resource, day)
        result[day.isoformat()] = [s.strftime("%H:%M") for s in slots]
    return {"resource": resource["name"], "slot_minutes": resource["slot_minutes"], "free": result}


def end_for(resource: dict, start: datetime) -> datetime:
    return start + timedelta(minutes=int(resource["slot_minutes"] or 60))


def parse_start(ctx: Ctx, value: str) -> datetime:
    try:
        return parse_dt(value, ctx.tz)
    except ValueError:
        raise BookbotError(f"Bad start time '{value}', use YYYY-MM-DDTHH:MM.")


def resource_or_none(ctx: Ctx, resource_id: str) -> Optional[dict]:
    return next((r for r in ctx.store.all("resources") if r["id"] == resource_id), None)
