"""Packages, hours by chat, smart scheduling, workload and alerts."""

from datetime import timedelta

import pytest

from bookbot.agent.tools import press_button, run_tool
from bookbot.policy import BookbotError, Forbidden
from bookbot.services import availability, bookings, insights, overrides, packages, pricing, reminders, settings

from .conftest import ADMIN, ALI, AMY, MEI

MON = "2026-12-14"
HAIR = {"hair_length": "long"}


def cut(ctx, at, who=ALI, r="R-AMY", day=MON, code=""):
    return bookings.create_booking(ctx, who, r, f"{day}T{at}", code, HAIR)["id"]


def raw(ctx, **over):
    """A row as if typed into the sheet or left from the past."""
    n = len(ctx.store.all("bookings"))
    return ctx.store.insert("bookings", {
        "id": f"B-RAW{n}", "resource_id": "R-ROOM", "customer_user_id": "U-CUST", "start": f"{MON}T10:00+08:00",
        "end": f"{MON}T11:00+08:00", "status": "confirmed", "payment_status": "waived", "price": "0", "amount_due": "0",
        "created_at": ctx.stamp(), "updated_at": ctx.stamp(), **over})["id"]


def kinds(ctx):
    return {a["kind"] for a in insights.alerts(ctx, ADMIN)}


# --- packages

def test_package_from_purchase_to_booking(ctx):
    s = packages.buy_package(ctx, ALI, "5 haircuts")
    assert packages.buy_package(ctx, ALI, "P-CUT5")["id"] == s["id"]  # asking twice is one bill
    with pytest.raises(BookbotError, match="not found"):
        packages.claim_package_payment(ctx, MEI, s["id"], "X")
    packages.claim_package_payment(ctx, ALI, s["id"], "DN777")
    assert [v["code"] for v in packages.my_passes(ctx, ALI)] == ["PASS-ALI"]  # nothing until it's verified
    assert press_button(ctx, ADMIN, ctx.outbox[-1].actions[0][1]) == "✅ verified"
    assert "Can't verify" in press_button(ctx, ADMIN, f"pkg:ok:{s['id']}")  # double tap

    code = f"PASS-{s['id'][2:]}"
    assert len([v for v in ctx.store.all("vouchers") if v["code"] == code]) == 1
    b = bookings.create_booking(ctx, ALI, "R-BEN", f"{MON}T10:00", code, HAIR)
    assert b["status"] == "confirmed" and b["amount_due"] == "0.00"
    mine = next(v for v in packages.my_passes(ctx, ALI) if v["code"] == code)
    assert mine["sessions_left"] == 4 and mine["valid_to"] == "2027-06-11"
    with pytest.raises(BookbotError, match="can't be used"):
        pricing.quote(ctx, ALI, "R-ROOM", code)
    with pytest.raises(BookbotError, match="someone else"):
        pricing.quote(ctx, MEI, "R-AMY", code)


def test_rejected_package_payment_issues_nothing(ctx):
    s = packages.buy_package(ctx, MEI, "P-CUT5")
    packages.claim_package_payment(ctx, MEI, s["id"], "nope")
    press_button(ctx, ADMIN, f"pkg:no:{s['id']}")
    assert packages.my_passes(ctx, MEI) == []
    assert packages.list_purchases(ctx, MEI)[0]["payment_status"] == "unpaid"
    assert packages.list_purchases(ctx, ALI) == []


def test_owner_creates_and_retires_packages(ctx):
    k = packages.create_package(ctx, ADMIN, "10 washes", 10, "40", "washing machine")
    assert packages.list_packages(ctx, ALI)[-1]["per_session"] == "4.00"
    packages.retire_package(ctx, ADMIN, k["id"])
    with pytest.raises(BookbotError, match="Unknown package"):
        packages.buy_package(ctx, ALI, k["id"])
    for bad in ({"sessions": 0, "price": "1"}, {"sessions": 5, "price": "-1"}, {"sessions": 5, "price": "lots"}):
        with pytest.raises(BookbotError):
            packages.create_package(ctx, ADMIN, "x", **bad)


# --- hours, slots, settings

def test_set_hours_with_a_break_reports_stranded_bookings(ctx):
    b = cut(ctx, "13:00")
    res = overrides.set_hours(ctx, ADMIN, "R-AMY", "mon-wed", "14:00-16:00, 10:00-13:00")
    assert res["bookings_now_outside_hours"] == [b]
    assert res["hours"]["mon"] == ["10:00-13:00", "14:00-16:00"] and res["hours"]["thu"] == ["10:00-19:00"]
    assert availability.find_slots(ctx, ALI, "R-AMY", MON)["free"][MON] == ["10:00", "11:00", "12:00", "14:00", "15:00"]
    overrides.set_hours(ctx, ADMIN, "R-AMY", "sat-mon")
    assert overrides.get_hours(ctx, ALI, "R-AMY")["hours"]["sat"] == "closed"
    assert overrides.get_hours(ctx, ALI, "R-BEN")["hours"]["sat"] == ["10:00-19:00"]  # nobody else changed
    for days, windows in (("someday", ""), ("mon", "9am-5pm"), ("mon", "10:00-12:00,11:00-13:00"), ("mon", "12:00-10:00")):
        with pytest.raises(BookbotError):
            overrides.set_hours(ctx, ADMIN, "R-AMY", days, windows)
    with pytest.raises(Forbidden):
        overrides.set_hours(ctx, AMY, "R-AMY", "mon")


def test_slot_rules_and_settings(ctx):
    overrides.set_slot_rules(ctx, ADMIN, "R-ROOM", slot_minutes=90, buffer_minutes=30)
    assert availability.find_slots(ctx, ALI, "R-ROOM", MON)["free"][MON][:2] == ["09:00", "11:00"]
    settings.update_setting(ctx, ADMIN, "hold_minutes", "45")
    assert ctx.settings()["hold_minutes"] == "45"
    for key, value in (("hold_minutes", "10"), ("hold_minutes", "soon"), ("busy_percent", "20"), ("reminder_hours", "x"),
                       ("payment_instructions", "pay me")):
        with pytest.raises(BookbotError):
            settings.update_setting(ctx, ADMIN, key, value)


def test_owner_changes_by_agent_need_the_button(ctx):
    for tool, args in (("set_hours", {"resource_id": "R-AMY", "weekdays": "mon"}),
                       ("update_setting", {"key": "hold_minutes", "value": "60"}),
                       ("create_package", {"name": "x", "sessions": 2, "price": "5"})):
        assert "awaiting_confirmation" in run_tool(ctx, ADMIN, tool, args)[0]
        assert "not available" in run_tool(ctx, ALI, tool, args)[0]
    assert ctx.settings()["hold_minutes"] == "30"


# --- smart scheduling and balancing

def test_suggests_the_least_busy_person_without_leaving_gaps(ctx):
    for at in ("10:00", "11:00", "12:00", "13:00"):
        cut(ctx, at)
    cut(ctx, "14:00", r="R-BEN")
    top = insights.suggest_slots(ctx, ADMIN, "haircut", MON, 1)["suggestions"]
    assert [(s["resource_id"], s["start"][-5:]) for s in top[:2]] == [("R-BEN", "10:00"), ("R-BEN", "13:00")]
    assert "11% booked" in top[0]["why"]
    assert {s["resource_id"] for s in top} == {"R-BEN", "R-AMY"}
    seen = insights.suggest_slots(ctx, MEI, "haircut", MON, 1, "evening")["suggestions"]
    assert all(s["start"][-5:] >= "17:00" and "why" not in s for s in seen)  # customers don't see how busy staff are
    assert {s["resource_id"] for s in insights.suggest_slots(ctx, MEI, "Haircut with Amy", MON, 1)["suggestions"]} == {"R-AMY"}


def test_workload_balance_and_reassign(ctx):
    ids = [cut(ctx, f"{h}:00") for h in range(10, 18)]
    cut(ctx, "10:00", MEI, "R-BEN")
    w = insights.workload(ctx, ADMIN, MON, 1)
    assert [(x["resource_id"], x["percent"], x["status"]) for x in w["workload"][:2]] == [
        ("R-AMY", 89, "overloaded"), ("R-BEN", 11, "quiet")]
    moves = w["suggested_moves"]
    assert [m["booking_id"] for m in moves] == ids[1:4]  # 10:00 is taken at Ben's; 5 vs 4 is as even as it gets
    assert all(b["resource_id"] == "R-AMY" for b in ctx.store.all("bookings") if b["id"] in ids)  # only a suggestion

    ctx.outbox.clear()
    bookings.reassign_booking(ctx, ADMIN, ids[1], moves[0]["to_resource_id"])
    assert {n.user_id for n in ctx.outbox} == {"U-CUST", "U-AMY", "U-BEN"}
    assert "11:00" in availability.find_slots(ctx, ALI, "R-AMY", MON)["free"][MON]
    with pytest.raises(BookbotError, match="not available"):
        bookings.reassign_booking(ctx, ADMIN, ids[0], "R-BEN")
    with pytest.raises(BookbotError, match="same group"):
        bookings.reassign_booking(ctx, ADMIN, ids[2], "R-ROOM")

    mine = insights.workload(ctx, AMY, MON, 1)
    assert [x["resource_id"] for x in mine["workload"]] == ["R-AMY"] and "suggested_moves" not in mine
    with pytest.raises(Forbidden):
        insights.workload(ctx, ALI)


# --- alerts

def test_normal_business_raises_no_alerts(ctx):
    b = cut(ctx, "10:00")
    bookings.claim_payment(ctx, ALI, b, "DN100")
    cut(ctx, "11:00", MEI)
    assert insights.alerts(ctx, ADMIN) == []
    with pytest.raises(Forbidden):
        insights.alerts(ctx, AMY)


def test_reused_payment_reference(ctx):
    a, b = cut(ctx, "10:00"), cut(ctx, "11:00", MEI)
    bookings.claim_payment(ctx, ALI, a, "DN100")
    assert "same reference" not in ctx.outbox[-1].text
    bookings.claim_payment(ctx, MEI, b, "dn100 ")
    assert f"already used for {a}" in ctx.outbox[-1].text  # seen before pressing Verify
    assert kinds(ctx) == {"reused_reference"}


def test_schedule_and_people_alerts(ctx, clock):
    raw(ctx), raw(ctx)                                                     # two in a room for one
    raw(ctx, start=f"{MON}T23:00+08:00", end=f"{MON}T23:30+08:00")         # after closing
    raw(ctx, start="next monday")
    raw(ctx, resource_id="R-GONE")
    for _ in range(2):
        raw(ctx, status="no_show", start="2026-12-01T10:00+08:00", end="2026-12-01T11:00+08:00")
    for _ in range(3):
        raw(ctx, status="cancelled", payment_status="unpaid")
    raw(ctx, start="2026-12-10T10:00+08:00", end="2026-12-10T11:00+08:00")
    raw(ctx, resource_id="R-WASH", status="pending_payment", payment_status="claimed", updated_at="2026-12-11T09:00+08:00")
    assert kinds(ctx) == {"overbooked", "outside_hours", "unreadable", "unknown_service", "no_shows", "dropped_holds",
                          "unfinished", "unverified"}


def test_unusual_volume_needs_history(ctx, clock):
    old = {"start": "2026-11-20T10:00+08:00", "end": "2026-11-20T11:00+08:00", "status": "completed"}
    for days in range(8, 36):  # one booking a day for four weeks, then nothing
        raw(ctx, **old, created_at=(clock.now - timedelta(days=days)).isoformat())
    assert kinds(ctx) == {"trend"}


def test_morning_summary_once_a_day(ctx, clock):
    ctx.save_setting("digest_hour", "8")
    assert reminders.tick(ctx) == 0  # nothing to say, so nothing is sent
    clock.now += timedelta(days=1)
    raw(ctx)
    raw(ctx)
    reminders.tick(ctx)
    reminders.tick(ctx)
    texts = [n.text for n in ctx.outbox if n.text.startswith("Today:")]
    assert len(texts) == 1 and "2 booking(s)" in texts[0] and "more bookings than places" in texts[0]
