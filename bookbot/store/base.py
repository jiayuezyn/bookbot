from typing import Optional, Protocol

# Tab name -> header row. The sheet is the schema; `python -m bookbot init-sheet` creates it.
TABLES: dict[str, list[str]] = {
    "settings": ["key", "value"],
    "users": ["id", "channel", "channel_user_id", "name", "phone", "role", "created_at"],
    "resources": [
        "id", "name", "kind", "owner_user_id", "capacity", "slot_minutes",
        "buffer_minutes", "price", "deposit", "form_id", "active",
        "group",
    ],
    "hours": ["resource_id", "weekday", "start", "end"],
    "overrides": ["id", "resource_id", "date", "start", "end", "kind", "reason", "created_by"],
    "bookings": [
        "id", "resource_id", "customer_user_id", "start", "end", "status", "price",
        "discount", "amount_due", "voucher_code", "payment_status", "payment_ref",
        "form_answers", "reminders_sent", "created_by", "created_at", "updated_at",
        "hold_until",
    ],
    "vouchers": [
        "code", "kind", "value", "max_uses", "used", "valid_from", "valid_to",
        "resource_ids", "user_id", "active",
    ],
    "packages": ["id", "name", "resource_ids", "sessions", "price", "valid_days", "active"],
    "purchases": [
        "id", "package_id", "user_id", "name", "sessions", "price", "valid_days", "resource_ids",
        "payment_status", "payment_ref", "voucher_code", "created_at", "updated_at",
    ],
    "forms": ["form_id", "field", "label", "type", "required", "options"],
    "audit": ["at", "actor_user_id", "role", "action", "target", "detail", "via"],
}


class Store(Protocol):
    """Rows are dicts of strings, exactly as they sit in the sheet."""

    def all(self, table: str, fresh: bool = False) -> list[dict]:
        """fresh=True skips any cache: use it for check-then-write."""
        ...

    def insert(self, table: str, row: dict) -> dict: ...

    def update(self, table: str, key_col: str, key: str, changes: dict) -> Optional[dict]: ...

    def replace(self, table: str, key_col: str, key: str, rows: list[dict]) -> None:
        """Swap every row where key_col == key for `rows`."""
        ...
