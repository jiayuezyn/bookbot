from datetime import datetime, timezone

import pytest

from bookbot.context import Ctx
from bookbot.demo import demo_store
from bookbot.policy import Principal


class Clock:
    def __init__(self, iso: str):
        self.now = datetime.fromisoformat(iso)

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    # Sunday 13 Dec 2026, 09:00 in Kuala Lumpur (UTC+8)
    return Clock("2026-12-13T01:00:00+00:00")


@pytest.fixture
def ctx(clock):
    ctx = Ctx(demo_store(), clock=clock)
    ctx.save_setting("digest_hour", "off")  # the morning summary has its own test
    return ctx


ADMIN = Principal("U-ADMIN", "admin", "Owner")
AMY = Principal("U-AMY", "staff", "Amy")
ALI = Principal("U-CUST", "customer", "Ali")
MEI = Principal("U-CUST2", "customer", "Mei")
