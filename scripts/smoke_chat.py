"""Live smoke test: a scripted multi-role conversation against the configured LLM.

Uses in-memory demo data (no Telegram, no Sheet). Prints each turn, the tool-driven
notifications, timings, and the final bookings table, then checks a few outcomes.

    python scripts/smoke_chat.py                       # uses .env / env vars
    python scripts/smoke_chat.py -v 5                  # first 5 turns, log every tool call
    LLM_PROVIDER=openai_compat LLM_MODEL=qwen3:8b python scripts/smoke_chat.py
"""

import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bookbot.agent.agent import Agent  # noqa: E402
from bookbot.agent.tools import press_button  # noqa: E402
from bookbot.config import Config  # noqa: E402
from bookbot.context import Ctx  # noqa: E402
from bookbot.demo import demo_store  # noqa: E402
from bookbot.policy import SYSTEM  # noqa: E402
from bookbot.services import bookings, users  # noqa: E402

NOW = datetime.fromisoformat("2026-12-13T09:00:00+08:00")  # the script below books for the next day

SCRIPT = [
    ("cust", "Hi, what can I book here?"),
    ("cust", "Is the meeting room free on Monday 14 Dec in the morning?"),
    ("cust", "Book 10am for me please."),
    ("cust", "Yes, confirm."),
    ("cust", "I've paid, reference DN998877"),
    ("admin", "Any payments waiting for verification? Approve Ali's meeting room payment."),
    ("amy", "I'm on leave Monday 14 Dec from 2pm to 7pm, please block my schedule."),
    ("cust2", "Boleh saya book haircut dengan Amy hari Isnin 14 Dis pukul 3 petang?"),
    ("admin", "Create promo code RAYA20, 20% off, valid until 2027-01-31, max 50 uses."),
    ("admin", "What's the schedule for Monday 14 Dec?"),
]


def main() -> int:
    if "-v" in sys.argv:
        import logging
        logging.basicConfig(level=logging.INFO, format="    · %(message)s")
        logging.getLogger("httpx").setLevel(logging.WARNING)
    only = [a for a in sys.argv[1:] if a.isdigit()]
    script = SCRIPT[: int(only[0])] if only else SCRIPT
    cfg = Config.from_env()
    print(f"LLM: {cfg.llm_provider} / {cfg.llm_model}\n")
    store = demo_store()
    agent = Agent(cfg.make_provider())
    total = 0.0
    for who, text in script:
        ctx = Ctx(store, clock=lambda: NOW)
        p = users.identify(ctx, "console", who, who)
        t0 = time.perf_counter()
        answer = agent.reply(ctx, p, text)
        dt = time.perf_counter() - t0
        total += dt
        print(f"[{who}/{p.role}] {text}\n  → ({dt:.1f}s) {answer}")
        for n in list(ctx.outbox):
            print(f"    📨 {n.user_id}: {n.text}")
            if n.user_id == p.user_id and n.actions and n.actions[0][1].startswith("act:"):
                print(f"    👆 {who} presses Confirm: {press_button(ctx, p, n.actions[0][1])}")
        print()

    ctx = Ctx(store, clock=lambda: NOW)
    rows = bookings.list_bookings(ctx, SYSTEM, limit=200)
    print("Bookings:")
    for b in rows:
        print(f"  {b['id']} {b['resource']:<20} {b['start']} {b['status']:<16} {b['payment_status']:<8} {b['customer']}")
    vouchers = {v["code"] for v in store.all("vouchers")}
    overrides = store.all("overrides")

    checks = {
        "room booked for Ali at 10:00 and paid": any(
            b["resource"] == "Meeting Room" and "T10:00" in b["start"] and b["payment_status"] == "paid" for b in rows
        ),
        "Amy's leave recorded": any(o["resource_id"] == "R-AMY" and o["kind"] == "closed" for o in overrides),
        "no haircut booked inside Amy's leave": not any(
            b["resource"] == "Haircut with Amy" and "T15:00" in b["start"] and b["status"] != "cancelled" for b in rows
        ),
        "RAYA20 created": "RAYA20" in vouchers,
    }
    print(f"\nTotal LLM time {total:.0f}s")
    for name, ok in checks.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
