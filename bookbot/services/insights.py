"""Smart scheduling, workload and alerts. Plain rules over the sheet, so every answer can be explained.

Nothing here changes a booking: it suggests, and a person decides.
"""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from ..context import Ctx
from ..policy import BookbotError, Principal, can_manage, require
from ..timeutil import fmt_dt, parse_date, parse_dt
from .availability import ACTIVE_STATUSES, free_slots, get_resource, windows_for

PARTS = {"morning": (0, 12), "afternoon": (12, 17), "evening": (17, 24)}


def _minutes(intervals) -> float:
    return sum((e - s).total_seconds() for s, e in intervals) / 60


def _active(ctx: Ctx) -> list[dict]:
    return [r for r in ctx.store.all("resources") if r["active"].upper() != "FALSE"]


def _booked(ctx: Ctx) -> dict[str, list[tuple[datetime, datetime, dict]]]:
    """resource id -> its bookings (start, end, row), skipping cancelled and unreadable rows."""
    out = defaultdict(list)
    for b in ctx.store.all("bookings"):
        if b["status"] != "cancelled":
            try:
                out[b["resource_id"]].append((parse_dt(b["start"], ctx.tz), parse_dt(b["end"], ctx.tz), b))
            except ValueError:
                pass  # alerts() reports these
    return out


def _load(ctx: Ctx, r: dict, day: date, booked: list) -> tuple[float, float]:
    """(booked minutes, open minutes) for one day, counting every parallel place."""
    used = _minutes((s, e) for s, e, _ in booked if s.date() == day)
    return used, _minutes(windows_for(ctx, r, day)) * int(r["capacity"] or 1)


def _percent(used: float, total: float) -> int:
    return round(100 * used / total) if total else (100 if used else 0)


# --- smart scheduling

def suggest_slots(ctx: Ctx, p: Principal, service: str, date: str = "", days: int = 3, part_of_day: str = "") -> dict:
    """Best times first: soonest day, then whoever is least busy, then times that leave no odd gaps."""
    if part_of_day and part_of_day not in PARTS:
        raise BookbotError(f"part_of_day must be one of {tuple(PARTS)}.")
    key = service.strip().lower()
    choices = [r for r in _active(ctx) if key and key == r.get("group", "").strip().lower()] or [get_resource(ctx, service)]
    first = parse_date(date) if date else ctx.now().date()
    lo, hi = PARTS.get(part_of_day, (0, 24))
    booked, ranked = _booked(ctx), []
    for offset in range(max(1, min(int(days), 14))):
        day = first + timedelta(days=offset)
        for r in choices:
            load = _percent(*_load(ctx, r, day, booked[r["id"]]))
            step = timedelta(minutes=int(r["slot_minutes"] or 60))
            gap = timedelta(minutes=int(r["buffer_minutes"] or 0))
            edges = {t for w in windows_for(ctx, r, day) for t in w}
            edges |= {t for s, e, _ in booked[r["id"]] for t in (s - gap, e + gap)}
            slots = [t for t in free_slots(ctx, r, day) if lo <= t.hour < hi]
            slots.sort(key=lambda t: (t not in edges and t + step not in edges, t))
            for t in slots[:3]:  # a few each, so one quiet person doesn't fill the list
                ranked.append((offset, load, t not in edges and t + step not in edges, t, r))
    ranked.sort(key=lambda x: x[:4])
    out = []
    for _, load, leaves_gap, t, r in ranked[:6]:
        s = {"resource_id": r["id"], "resource": r["name"], "start": fmt_dt(t, ctx.tz)[:16], "price": r["price"]}
        if p.role != "customer":  # how busy someone is stays inside the business
            s["why"] = f"{load}% booked that day" + ("" if leaves_gap else ", no gap left before or after")
        out.append(s)
    return {"suggestions": out}


# --- workload

def workload(ctx: Ctx, p: Principal, date_from: str = "", days: int = 7) -> dict:
    require(p, "staff", "admin")
    s = ctx.settings()
    first = parse_date(date_from) if date_from else ctx.now().date()
    span = [first + timedelta(days=i) for i in range(max(1, min(int(days), 31)))]
    booked, rows = _booked(ctx), []
    for r in _active(ctx):
        if not can_manage(p, r):
            continue
        daily = {d: _load(ctx, r, d, booked[r["id"]]) for d in span}
        used, total = (sum(x) for x in zip(*daily.values()))
        pct = _percent(used, total)
        peak = max(span, key=lambda d: _percent(*daily[d]))
        rows.append({
            "resource_id": r["id"], "resource": r["name"], "group": r.get("group", ""), "percent": pct,
            "booked_hours": round(used / 60, 1), "open_hours": round(total / 60, 1),
            "busiest_day": peak.isoformat(), "busiest_percent": _percent(*daily[peak]),
            "status": "closed" if not (total or used) else "overloaded" if pct >= int(s["busy_percent"])
            else "quiet" if pct <= int(s["quiet_percent"]) else "normal",
        })
    rows.sort(key=lambda x: -x["percent"])
    out = {"from": span[0].isoformat(), "to": span[-1].isoformat(), "workload": rows}
    if p.role == "admin":
        out["suggested_moves"] = _balance(ctx, span, booked, rows)
    return out


def _balance(ctx: Ctx, span: list[date], booked: dict, rows: list[dict]) -> list[dict]:
    """Same-time moves from the busiest to the quietest person in a group, until they are about even."""
    by_id, moves = {r["id"]: r for r in _active(ctx)}, []
    for group in {x["group"] for x in rows if x["group"]}:
        team = [x for x in rows if x["group"] == group and x["open_hours"]]
        if len(team) < 2:
            continue
        busy, quiet = team[0], team[-1]
        a, b = by_id[busy["resource_id"]], by_id[quiet["resource_id"]]
        if busy["percent"] - quiet["percent"] < 25 or a["slot_minutes"] != b["slot_minutes"]:
            continue
        hours = [busy["booked_hours"], quiet["booked_hours"]]
        free = {t for d in span for t in free_slots(ctx, b, d)}
        for start, end, row in sorted(booked[a["id"]], key=lambda x: x[0]):
            h = (end - start).total_seconds() / 3600
            after = (hours[0] - h) / busy["open_hours"], (hours[1] + h) / quiet["open_hours"]
            if after[0] < after[1] or len(moves) == 5:
                break
            if row["status"] in ACTIVE_STATUSES and start in free:
                free.discard(start)
                hours = [hours[0] - h, hours[1] + h]
                moves.append({"booking_id": row["id"], "start": fmt_dt(start, ctx.tz)[:16], "from": a["name"],
                              "to": b["name"], "to_resource_id": b["id"]})
    return moves


# --- things that look wrong

def _paid_refs(ctx: Ctx) -> dict[str, list[dict]]:
    refs = defaultdict(list)
    for row in [*ctx.store.all("bookings"), *ctx.store.all("purchases")]:
        ref = row["payment_ref"].strip().lower()
        if len(ref) >= 4 and row["payment_status"] in ("claimed", "paid"):
            refs[ref].append(row)
    return refs


def reused_reference(ctx: Ctx, reference: str, own_id: str) -> str:
    """Added to the message an admin sees before pressing Verify."""
    others = [r["id"] for r in _paid_refs(ctx).get(reference.strip().lower(), []) if r["id"] != own_id]
    return f"\n⚠️ The same reference was already used for {', '.join(others)}." if others else ""


def alerts(ctx: Ctx, p: Principal) -> list[dict]:
    require(p, "admin")
    now, tz, found = ctx.now(), ctx.tz, []
    names = {u["id"]: u["name"] for u in ctx.store.all("users")}
    resources = {r["id"]: r for r in ctx.store.all("resources")}

    def add(kind: str, text: str, ids: list) -> None:
        found.append({"kind": kind, "text": text, "ids": ids})

    rows = []
    for b in ctx.store.all("bookings"):
        try:
            rows.append((parse_dt(b["start"], tz), parse_dt(b["end"], tz), parse_dt(b["created_at"], tz),
                         parse_dt(b["updated_at"] or b["created_at"], tz), b))
        except ValueError:
            add("unreadable", f"{b['id'] or 'A booking'} has a date that can't be read. Please fix it in the sheet.", [b["id"]])

    # Money
    for ref, used in _paid_refs(ctx).items():
        recent = any(now - parse_dt(r["updated_at"] or r["created_at"], tz) < timedelta(days=30) for r in used)
        if len(used) > 1 and recent:
            add("reused_reference", f"Payment reference '{ref}' is on {len(used)} payments. It may be one transfer for "
                "all of them, or a reused receipt.", [r["id"] for r in used])
    waiting = [b for *_, updated, b in rows if b["payment_status"] == "claimed" and b["status"] == "pending_payment"
               and now - updated > timedelta(hours=24)]
    waiting += [s for s in ctx.store.all("purchases") if s["payment_status"] == "claimed"
                and now - parse_dt(s["updated_at"], tz) > timedelta(hours=24)]
    if waiting:
        add("unverified", f"{len(waiting)} payment claim(s) have waited over a day for you to verify.", [b["id"] for b in waiting])

    # Schedule: usually leave added later, or a row typed straight into the sheet
    future = defaultdict(list)
    for start, end, _, _, b in rows:
        if b["status"] in ACTIVE_STATUSES and start > now:
            future[b["resource_id"]].append((start, end, b["id"]))
    for rid, items in future.items():
        r = resources.get(rid)
        if not r:
            add("unknown_service", f"Bookings for '{rid}', which isn't in the resources tab.", [i for *_, i in items])
            continue
        # ponytail: compares every pair, fine for a few hundred upcoming bookings per service.
        over = [i for s, _, i in items if sum(1 for s2, e2, _ in items if s2 <= s < e2) > int(r["capacity"] or 1)]
        if over:
            add("overbooked", f"{r['name']} has more bookings than places at the same time.", over)
        closed = [i for s, e, i in items if not any(ws <= s and e <= we for ws, we in windows_for(ctx, r, s.date()))]
        if closed:
            add("outside_hours", f"{r['name']} has bookings outside its opening hours.", closed)

    # People
    missed = Counter(b["customer_user_id"] for s, *_, b in rows if b["status"] == "no_show" and now - s < timedelta(days=90))
    for uid, n in missed.items():
        if n >= 2:
            add("no_shows", f"{names.get(uid, uid)} missed {n} bookings in 90 days. Consider asking for a deposit.", [uid])
    dropped = Counter(b["customer_user_id"] for _, _, made, _, b in rows if b["status"] == "cancelled"
                      and b["payment_status"] == "unpaid" and now - made < timedelta(days=7))
    for uid, n in dropped.items():
        if n >= 3:
            add("dropped_holds", f"{names.get(uid, uid)} held {n} slots this week without paying.", [uid])

    # Trend: only once there are five weeks of history and enough bookings to mean something
    ages = [(now - made).days // 7 for _, _, made, _, _ in rows if made <= now]
    usual = sum(1 for a in ages if 1 <= a <= 4) / 4
    this_week = ages.count(0)
    if ages and max(ages) >= 4 and usual >= 4 and not 0.5 < this_week / usual < 2:
        add("trend", f"{this_week} new bookings in the last 7 days. The usual is about {round(usual)}.", [])

    unfinished = [b["id"] for s, *_, b in rows if b["status"] == "confirmed" and timedelta(days=1) < now - s < timedelta(days=14)]
    if unfinished:
        add("unfinished", f"{len(unfinished)} past booking(s) from the last two weeks were never marked completed or no-show.", unfinished)
    return found


def daily_brief(ctx: Ctx, p: Principal) -> str:
    """The owner's morning message. Empty when there is nothing to say."""
    today = ctx.now().date()
    todays = [b for rows in _booked(ctx).values() for s, _, b in rows if s.date() == today]
    load = workload(ctx, p, today.isoformat(), 1)
    lines = [f"⚠️ {a['text']}" for a in alerts(ctx, p)]
    lines += [f"🔥 {w['resource']} is {w['percent']}% booked today." for w in load["workload"] if w["status"] == "overloaded"]
    if load["suggested_moves"]:
        lines.append(f"⚖️ {len(load['suggested_moves'])} booking(s) could move to even out today. Ask me about the workload.")
    if not todays and not lines:
        return ""
    unpaid = sum(1 for b in todays if b["payment_status"] in ("unpaid", "claimed"))
    return "\n".join([f"Today: {len(todays)} booking(s), {unpaid} not paid or not verified yet.", *lines])
