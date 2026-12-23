"""Regression tests: each one failed (or let something through) before it was written."""

import json
from datetime import timedelta
from pathlib import Path

import pytest

from bookbot.agent.tools import press_button, run_tool
from bookbot.policy import BookbotError, Forbidden
from bookbot.services import availability, bookings, overrides, pricing, reminders, users

from .conftest import ADMIN, ALI, AMY, MEI

MON = "2026-12-14"
HAIR = {"hair_length": "long"}


def status(ctx, bid):
    b = next(b for b in ctx.store.all("bookings") if b["id"] == bid)
    return b["status"], b["payment_status"]


def room(ctx, who=ALI, at="10:00"):
    return bookings.create_booking(ctx, who, "R-ROOM", f"{MON}T{at}")["id"]


# --- one writer, declared moves

def test_only_bookings_py_updates_bookings():
    src = Path(bookings.__file__).parents[1]
    writers = {f.name for f in src.rglob("*.py") if 'update("bookings"' in f.read_text(encoding="utf-8")}
    assert writers == {"bookings.py"}


def test_undeclared_moves_are_refused(ctx):
    bid = room(ctx)
    with pytest.raises(BookbotError, match="Can't reject"):
        bookings.verify_payment(ctx, ADMIN, bid, False)  # nothing was claimed
    bookings.verify_payment(ctx, ADMIN, bid, True)
    with pytest.raises(BookbotError, match="payment paid"):
        bookings.verify_payment(ctx, ADMIN, bid, True)  # second admin taps Verify too
    bookings.cancel_booking(ctx, ADMIN, bid)
    with pytest.raises(BookbotError, match="cancelled"):
        bookings.reschedule_booking(ctx, ADMIN, bid, f"{MON}T11:00")


def test_cannot_complete_a_booking_that_has_not_started(ctx, clock):
    b = bookings.create_booking(ctx, ALI, "R-AMY", f"{MON}T10:00", "PASS-ALI", HAIR)
    with pytest.raises(BookbotError, match="hasn't started"):
        bookings.set_booking_status(ctx, AMY, b["id"], "completed")
    clock.now += timedelta(hours=26)
    assert bookings.set_booking_status(ctx, AMY, b["id"], "completed")["status"] == "completed"


# --- the agent asks, a person confirms

def test_risky_agent_action_waits_for_the_button(ctx):
    bid = room(ctx)
    ctx.outbox.clear()
    out, err = run_tool(ctx, ADMIN, "verify_payment", {"booking_id": bid, "approve": True})
    assert not err and json.loads(out)["status"] == "awaiting_confirmation"
    assert status(ctx, bid) == ("pending_payment", "unpaid")

    note = ctx.outbox[-1]
    assert note.user_id == ADMIN.user_id and "Ali" in note.text and "unpaid" in note.text
    ok = note.actions[0][1]
    assert "Nothing to confirm" in press_button(ctx, ALI, ok)  # not Ali's button
    assert press_button(ctx, ADMIN, ok) == "✅ done"
    assert status(ctx, bid) == ("confirmed", "paid")
    assert "Nothing to confirm" in press_button(ctx, ADMIN, ok)  # double tap
    assert [a["via"] for a in ctx.store.all("audit") if a["target"] == bid] == ["", "agent+confirmed"]


def test_declined_action_changes_nothing(ctx):
    run_tool(ctx, ADMIN, "set_user_role", {"user_id": "U-CUST2", "role": "admin"})
    assert "nothing changed" in press_button(ctx, ADMIN, ctx.outbox[-1].actions[1][1])
    assert next(u for u in ctx.store.all("users") if u["id"] == "U-CUST2")["role"] == "customer"


def test_asking_about_an_unknown_booking_is_an_error_not_a_crash(ctx):
    out, err = run_tool(ctx, ADMIN, "cancel_booking", {"booking_id": "B-NOPE"})
    assert err and "not found" in out and not ctx.outbox


def test_customer_cancels_without_a_button(ctx):
    bid = room(ctx)
    out, _ = run_tool(ctx, ALI, "cancel_booking", {"booking_id": bid})
    assert json.loads(out)["status"] == "cancelled"


def test_string_arguments_from_small_models(ctx):
    bid = room(ctx)
    bookings.claim_payment(ctx, ALI, bid, "X")
    run_tool(ctx, ADMIN, "verify_payment", {"booking_id": bid, "approve": "false"})
    press_button(ctx, ADMIN, ctx.outbox[-1].actions[0][1])
    assert status(ctx, bid) == ("pending_payment", "unpaid")  # "false" used to approve
    out, err = run_tool(ctx, ALI, "create_booking", {
        "resource_id": "R-AMY", "start": f"{MON}T10:00", "form_answers": json.dumps(HAIR)})
    assert not err, out


# --- payment holds and reminders

def test_rejected_claim_gets_a_fresh_hold(ctx, clock):
    bid = room(ctx)
    bookings.claim_payment(ctx, ALI, bid, "typo")
    clock.now += timedelta(minutes=45)
    bookings.verify_payment(ctx, ADMIN, bid, False)
    reminders.tick(ctx)
    assert status(ctx, bid)[0] == "pending_payment"
    clock.now += timedelta(minutes=31)
    reminders.tick(ctx)
    assert status(ctx, bid)[0] == "cancelled"


def test_rescheduling_does_not_extend_an_unpaid_hold(ctx, clock):
    bid = room(ctx)
    clock.now += timedelta(minutes=20)
    bookings.reschedule_booking(ctx, ALI, bid, f"{MON}T12:00")
    clock.now += timedelta(minutes=11)
    reminders.tick(ctx)
    assert status(ctx, bid)[0] == "cancelled"


def test_nudges_come_in_time_and_not_at_once(ctx, clock):
    unpaid, claimed = room(ctx), room(ctx, MEI, "11:00")
    bookings.claim_payment(ctx, MEI, claimed, "X")
    ctx.outbox.clear()
    clock.now += timedelta(minutes=1)
    assert reminders.tick(ctx) == 0
    clock.now += timedelta(minutes=15)
    reminders.tick(ctx)
    assert sorted(n.user_id for n in ctx.outbox) == ["U-ADMIN", "U-CUST"]
    assert status(ctx, unpaid)[0] == "pending_payment"


def test_late_booking_reminder_is_accurate_and_bad_rows_are_isolated(ctx, clock):
    clock.now += timedelta(hours=14)  # 23:00, 11h before
    ctx.store.insert("bookings", {"id": "B-BAD", "status": "confirmed", "start": "tomorrow-ish"})
    bookings.create_booking(ctx, ALI, "R-AMY", f"{MON}T10:00", "PASS-ALI", HAIR)
    assert reminders.tick(ctx) == 0  # just booked: no "in about 24h"
    clock.now += timedelta(hours=9)
    reminders.tick(ctx)
    assert "in about 2h" in ctx.outbox[-1].text


# --- schedule, vouchers, users

def test_buffer_moves_the_grid_instead_of_wasting_a_slot(ctx):
    ctx.store.update("resources", "id", "R-ROOM", {"buffer_minutes": 10})
    room(ctx, at="09:00")
    assert availability.find_slots(ctx, ALI, "R-ROOM", MON)["free"][MON][:2] == ["10:10", "11:20"]


def test_hand_typed_hours(ctx):
    ctx.store.update("hours", "resource_id", "R-ROOM", {"start": "9:00"})
    assert availability.find_slots(ctx, ALI, "R-ROOM", MON)["free"][MON][0] == "09:00"


def test_undo_leave(ctx):
    leave = overrides.add_override(ctx, AMY, "R-AMY", MON, "closed")["override"]["id"]
    holiday = overrides.add_override(ctx, ADMIN, "*", "2026-12-15", "closed")["override"]["id"]
    with pytest.raises(Forbidden):
        overrides.cancel_override(ctx, AMY, holiday)
    overrides.cancel_override(ctx, AMY, leave)
    assert len(availability.find_slots(ctx, ALI, "R-AMY", MON)["free"][MON]) == 9
    assert [o["id"] for o in overrides.list_overrides(ctx, AMY)] == [holiday]


@pytest.mark.parametrize("kind,value", [("percent", "-50"), ("percent", "150"), ("fixed", "ten"), ("fixed", "NaN"), ("fixed", "0")])
def test_bad_voucher_values(ctx, kind, value):
    with pytest.raises(BookbotError):
        pricing.create_voucher(ctx, ADMIN, "X", kind, value)


def test_customer_cannot_quote_with_someone_elses_pass(ctx):
    with pytest.raises(BookbotError, match="someone else"):
        pricing.quote(ctx, MEI, "R-ROOM", "PASS-ALI", customer_user_id="U-CUST")


def test_hand_typed_role(ctx):
    ctx.store.update("users", "id", "U-AMY", {"role": "Staff "})
    assert users.identify(ctx, "console", "amy", "Amy").role == "staff"
    ctx.store.update("users", "id", "U-AMY", {"role": "boss"})
    assert users.identify(ctx, "console", "amy", "Amy").role == "customer"
