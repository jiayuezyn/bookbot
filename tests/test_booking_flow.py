from datetime import timedelta

import pytest

from bookbot.agent.tools import run_tool, tools_for
from bookbot.policy import BookbotError, Forbidden
from bookbot.services import availability, bookings, overrides, pricing, reminders, users

from .conftest import ADMIN, ALI, AMY, MEI

MON = "2026-12-14"
HAIR = {"hair_length": "medium"}


def test_slots_follow_weekly_hours(ctx):
    free = availability.find_slots(ctx, ALI, "R-AMY", MON)["free"][MON]
    assert free[0] == "10:00" and free[-1] == "18:00" and len(free) == 9
    sunday = availability.find_slots(ctx, ALI, "R-AMY", "2026-12-13")["free"]["2026-12-13"]
    assert sunday == []  # Amy doesn't work Sundays


def test_booking_takes_slot_and_needs_deposit(ctx):
    b = bookings.create_booking(ctx, ALI, "R-AMY", f"{MON}T10:00", form_answers=HAIR)
    assert b["status"] == "pending_payment" and b["amount_due"] == "20.00"  # deposit, not full price
    assert "10:00" not in availability.find_slots(ctx, MEI, "R-AMY", MON)["free"][MON]
    with pytest.raises(BookbotError):
        bookings.create_booking(ctx, MEI, "R-AMY", f"{MON}T10:00", form_answers=HAIR)


def test_capacity_allows_parallel_machine_bookings(ctx):
    for _ in range(3):
        bookings.create_booking(ctx, ALI, "R-WASH", f"{MON}T08:00")
    with pytest.raises(BookbotError):
        bookings.create_booking(ctx, MEI, "R-WASH", f"{MON}T08:00")


def test_form_is_required(ctx):
    with pytest.raises(BookbotError, match="Hair length"):
        bookings.create_booking(ctx, ALI, "R-AMY", f"{MON}T11:00")
    with pytest.raises(BookbotError, match="choose one of"):
        bookings.create_booking(ctx, ALI, "R-AMY", f"{MON}T11:00", form_answers={"hair_length": "bald"})


def test_overrides_leave_and_special_hours(ctx):
    overrides.add_override(ctx, AMY, "R-AMY", MON, "closed", "13:00", "15:00", "dentist")
    free = availability.find_slots(ctx, ALI, "R-AMY", MON)["free"][MON]
    assert "13:00" not in free and "14:00" not in free and "15:00" in free

    overrides.add_override(ctx, ADMIN, "*", "2026-12-15", "closed", reason="public holiday")
    assert availability.find_slots(ctx, ALI, "R-ROOM", "2026-12-15")["free"]["2026-12-15"] == []

    overrides.add_override(ctx, AMY, "R-AMY", "2026-12-13", "open", "12:00", "14:00", "Sunday special")
    assert availability.find_slots(ctx, ALI, "R-AMY", "2026-12-13")["free"]["2026-12-13"] == ["12:00", "13:00"]


def test_override_reports_clashes(ctx):
    b = bookings.create_booking(ctx, ALI, "R-AMY", f"{MON}T10:00", form_answers=HAIR)
    res = overrides.add_override(ctx, AMY, "R-AMY", MON, "closed", reason="sick")
    assert res["clashing_bookings"] == [b["id"]]


def test_staff_cannot_touch_other_resources(ctx):
    with pytest.raises(Forbidden):
        overrides.add_override(ctx, AMY, "R-ROOM", MON, "closed")
    with pytest.raises(Forbidden):
        overrides.add_override(ctx, AMY, "*", MON, "closed")


def test_row_level_visibility(ctx):
    a = bookings.create_booking(ctx, ALI, "R-AMY", f"{MON}T10:00", form_answers=HAIR)
    m = bookings.create_booking(ctx, MEI, "R-ROOM", f"{MON}T10:00")
    assert [b["id"] for b in bookings.list_bookings(ctx, ALI)] == [a["id"]]
    assert [b["id"] for b in bookings.list_bookings(ctx, AMY)] == [a["id"]]  # only her resource
    assert {b["id"] for b in bookings.list_bookings(ctx, ADMIN)} == {a["id"], m["id"]}
    assert "customer_phone" not in bookings.list_bookings(ctx, ALI)[0]
    with pytest.raises(BookbotError, match="not found"):
        bookings.cancel_booking(ctx, ALI, m["id"])  # someone else's booking looks like it doesn't exist


def test_vouchers(ctx):
    assert pricing.quote(ctx, ALI, "R-ROOM", "WELCOME10")["total"] == "27.00"
    assert pricing.quote(ctx, ALI, "R-AMY", "RM20OFF")["total"] == "30.00"
    with pytest.raises(BookbotError, match="can't be used"):
        pricing.quote(ctx, ALI, "R-ROOM", "RM20OFF")
    with pytest.raises(BookbotError, match="someone else"):
        pricing.quote(ctx, MEI, "R-AMY", "PASS-ALI")
    b = bookings.create_booking(ctx, ALI, "R-AMY", f"{MON}T12:00", voucher_code="PASS-ALI", form_answers=HAIR)
    assert b["status"] == "confirmed" and b["payment_status"] == "waived"
    assert pricing.find_voucher(ctx, "PASS-ALI")["used"] == "1"
    bookings.cancel_booking(ctx, ALI, b["id"])
    assert pricing.find_voucher(ctx, "PASS-ALI")["used"] == "0"  # pass session refunded


def test_payment_claim_and_verify(ctx):
    b = bookings.create_booking(ctx, ALI, "R-ROOM", f"{MON}T10:00")
    ctx.outbox.clear()
    bookings.claim_payment(ctx, ALI, b["id"], "DN123")
    assert ctx.outbox[0].user_id == "U-ADMIN" and ctx.outbox[0].actions
    with pytest.raises(Forbidden):
        bookings.verify_payment(ctx, AMY, b["id"], True)
    row = bookings.verify_payment(ctx, ADMIN, b["id"], True)
    assert row["status"] == "confirmed" and row["payment_status"] == "paid"


def test_customer_cancel_cutoff(ctx, clock):
    b = bookings.create_booking(ctx, ALI, "R-ROOM", f"{MON}T10:00")
    clock.now += timedelta(hours=10)  # Sunday 19:00, 15h before
    with pytest.raises(Forbidden, match="24h"):
        bookings.cancel_booking(ctx, ALI, b["id"])
    assert bookings.cancel_booking(ctx, ADMIN, b["id"], "owner override")["status"] == "cancelled"


def test_reschedule_keeps_own_slot_free(ctx):
    b = bookings.create_booking(ctx, ALI, "R-ROOM", f"{MON}T10:00")
    moved = bookings.reschedule_booking(ctx, ALI, b["id"], f"{MON}T11:00")
    assert moved["start"].startswith(f"{MON}T11:00")
    assert "10:00" in availability.find_slots(ctx, MEI, "R-ROOM", MON)["free"][MON]


def test_tick_expires_unpaid_and_reminds(ctx, clock):
    unpaid = bookings.create_booking(ctx, ALI, "R-ROOM", f"{MON}T10:00")
    free = bookings.create_booking(ctx, ALI, "R-AMY", f"{MON}T10:00", voucher_code="PASS-ALI", form_answers=HAIR)
    clock.now += timedelta(hours=1)
    ctx.outbox.clear()
    reminders.tick(ctx)
    status = {b["id"]: b["status"] for b in bookings.list_bookings(ctx, ADMIN)}
    assert status[unpaid["id"]] == "cancelled"
    assert status[free["id"]] == "confirmed"

    assert any("about 24h" in n.text for n in ctx.outbox)  # Monday 10:00 is now 24h away

    clock.now = clock.now.replace(day=14, hour=0, minute=30)  # Monday 08:30 local
    ctx.outbox.clear()
    reminders.tick(ctx)
    reminders.tick(ctx)
    assert [n.text for n in ctx.outbox if "about 2h" in n.text] and len(ctx.outbox) == 1  # once


def test_roles_and_identity(ctx):
    p = users.identify(ctx, "telegram", "999", "New Guy", admin_ids=())
    assert p.role == "customer"
    users.set_user_role(ctx, ADMIN, p.user_id, "staff")
    assert users.identify(ctx, "telegram", "999", "New Guy").role == "staff"
    with pytest.raises(Forbidden):
        users.set_user_role(ctx, AMY, p.user_id, "admin")


def test_tool_layer_blocks_role_escalation(ctx):
    names = {t.name for t in tools_for("customer")}
    assert "verify_payment" not in names and "create_voucher" not in names
    out, err = run_tool(ctx, ALI, "verify_payment", {"booking_id": "B-X", "approve": True})
    assert err and "not available" in out
    out, err = run_tool(ctx, ALI, "find_slots", {"resource_id": "R-ROOM", "date": MON})
    assert not err and "09:00" in out


def test_resource_lookup_by_name_and_helpful_error(ctx):
    assert availability.get_resource(ctx, "meeting room")["id"] == "R-ROOM"
    assert availability.get_resource(ctx, "Haircut with Amy")["id"] == "R-AMY"
    with pytest.raises(BookbotError, match=r"R-ROOM \(Meeting Room\)"):
        availability.get_resource(ctx, "R-ROOM-001")
    res = overrides.add_override(ctx, AMY, "haircut", MON, "closed", "14:00", "19:00")
    assert res["override"]["resource_id"] == "R-AMY"
