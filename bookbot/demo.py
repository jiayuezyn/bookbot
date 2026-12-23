"""Demo business: two stylists (people), a meeting room, and 3 washing machines."""

from .store import MemoryStore

DEMO_USERS = [
    {"id": "U-ADMIN", "channel": "console", "channel_user_id": "admin", "name": "Owner", "phone": "60120000001", "role": "admin"},
    {"id": "U-AMY", "channel": "console", "channel_user_id": "amy", "name": "Amy", "phone": "60120000002", "role": "staff"},
    {"id": "U-BEN", "channel": "console", "channel_user_id": "ben", "name": "Ben", "phone": "60120000005", "role": "staff"},
    {"id": "U-CUST", "channel": "console", "channel_user_id": "cust", "name": "Ali", "phone": "60120000003", "role": "customer"},
    {"id": "U-CUST2", "channel": "console", "channel_user_id": "cust2", "name": "Mei", "phone": "60120000004", "role": "customer"},
]

DEMO_DATA = {
    "settings": [
        {"key": "business_name", "value": "Demo Studio"},
        {"key": "timezone", "value": "Asia/Kuala_Lumpur"},
        {"key": "currency", "value": "MYR"},
        {"key": "payment_instructions", "value": "DuitNow to 012-000 0001 (Demo Studio), then reply 'paid' + reference."},
    ],
    "resources": [
        {"id": "R-AMY", "name": "Haircut with Amy", "kind": "person", "owner_user_id": "U-AMY", "capacity": 1,
         "slot_minutes": 60, "buffer_minutes": 0, "price": 50, "deposit": 20, "form_id": "F-HAIR", "active": "TRUE", "group": "Haircut"},
        {"id": "R-BEN", "name": "Haircut with Ben", "kind": "person", "owner_user_id": "U-BEN", "capacity": 1,
         "slot_minutes": 60, "buffer_minutes": 0, "price": 50, "deposit": 20, "form_id": "F-HAIR", "active": "TRUE", "group": "Haircut"},
        {"id": "R-ROOM", "name": "Meeting Room", "kind": "room", "owner_user_id": "", "capacity": 1,
         "slot_minutes": 60, "buffer_minutes": 0, "price": 30, "deposit": 0, "form_id": "", "active": "TRUE"},
        {"id": "R-WASH", "name": "Washing Machine", "kind": "machine", "owner_user_id": "", "capacity": 3,
         "slot_minutes": 30, "buffer_minutes": 0, "price": 5, "deposit": 0, "form_id": "", "active": "TRUE"},
    ],
    "hours": (
        [{"resource_id": "R-AMY", "weekday": d, "start": "10:00", "end": "19:00"} for d in range(6)]
        + [{"resource_id": "R-BEN", "weekday": d, "start": "10:00", "end": "19:00"} for d in range(6)]
        + [{"resource_id": "R-ROOM", "weekday": d, "start": "09:00", "end": "22:00"} for d in range(7)]
        + [{"resource_id": "R-WASH", "weekday": d, "start": "08:00", "end": "22:00"} for d in range(7)]
    ),
    "packages": [
        {"id": "P-CUT5", "name": "5 haircuts", "resource_ids": "R-AMY,R-BEN", "sessions": 5, "price": "220.00", "valid_days": 180, "active": "TRUE"},
    ],
    "forms": [
        {"form_id": "F-HAIR", "field": "hair_length", "label": "Hair length", "type": "choice", "required": "TRUE", "options": "short,medium,long"},
        {"form_id": "F-HAIR", "field": "notes", "label": "Anything we should know?", "type": "text", "required": "FALSE", "options": ""},
    ],
    "vouchers": [
        {"code": "WELCOME10", "kind": "percent", "value": 10, "max_uses": 100, "used": 0, "active": "TRUE"},
        {"code": "RM20OFF", "kind": "fixed", "value": 20, "max_uses": 10, "used": 0, "resource_ids": "R-AMY", "active": "TRUE"},
        {"code": "PASS-ALI", "kind": "pass", "value": 0, "max_uses": 5, "used": 0, "user_id": "U-CUST", "active": "TRUE"},
    ],
}


def demo_store(with_users: bool = True) -> MemoryStore:
    seed = dict(DEMO_DATA)
    if with_users:
        seed["users"] = DEMO_USERS
    return MemoryStore(seed)
