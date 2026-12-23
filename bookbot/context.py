import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from .policy import Principal
from .store import Store
from .timeutil import fmt_dt

DEFAULT_SETTINGS = {
    "business_name": "My Business",
    "timezone": "Asia/Kuala_Lumpur",
    "currency": "MYR",
    "hold_minutes": "30",
    "cancel_cutoff_hours": "24",
    "reminder_hours": "24,2",
    "pay_reminder_minutes": "15",
    "busy_percent": "85",
    "quiet_percent": "30",
    "digest_hour": "8",  # morning summary to admins; "off" to stop it
    "payment_instructions": "Please transfer to <bank / DuitNow> and reply 'paid' with the reference.",
}

# Sheets has no transactions: every check-then-write in this process holds this lock.
write_lock = threading.RLock()


@dataclass
class Notification:
    user_id: str
    text: str
    actions: list[tuple[str, str]] = field(default_factory=list)  # (label, callback data)


@dataclass
class Ctx:
    """Per-request context: storage, clock, and an outbox the channel flushes."""

    store: Store
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
    outbox: list[Notification] = field(default_factory=list)

    def settings(self) -> dict:
        s = dict(DEFAULT_SETTINGS)
        s.update({r["key"]: r["value"] for r in self.store.all("settings") if r["key"] and r["value"]})
        return s

    def save_setting(self, key: str, value: str) -> None:
        if not self.store.update("settings", "key", key, {"value": value}):
            self.store.insert("settings", {"key": key, "value": value})

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.settings()["timezone"])

    def now(self) -> datetime:
        return self.clock().astimezone(self.tz)

    def stamp(self) -> str:
        return fmt_dt(self.now(), self.tz)

    def new_id(self, prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:6].upper()}"

    def notify(self, user_id: str, text: str, actions: Optional[list] = None) -> None:
        self.outbox.append(Notification(user_id, text, actions or []))

    def notify_admins(self, text: str, actions: Optional[list] = None) -> None:
        for u in self.store.all("users"):
            if u["role"] == "admin":
                self.notify(u["id"], text, actions)

    def audit(self, p: Principal, action: str, target: str, detail: str = "") -> None:
        self.store.insert("audit", {
            "at": self.stamp(), "actor_user_id": p.user_id, "role": p.role,
            "action": action, "target": target, "detail": detail, "via": p.via,
        })
