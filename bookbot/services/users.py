from typing import Iterable

from ..context import Ctx, write_lock
from ..policy import ROLES, BookbotError, Principal, require


def identify(ctx: Ctx, channel: str, channel_user_id: str, name: str, admin_ids: Iterable[str] = ()) -> Principal:
    """Map a chat identity to a user row, creating a customer on first contact."""
    cid = str(channel_user_id)
    with write_lock:  # two quick first messages must not create two users
        user = _find_or_register(ctx, channel, cid, name, admin_ids)
    role = user["role"].strip().lower()  # owners edit this column by hand
    return Principal(user_id=user["id"], role=role if role in ROLES else "customer", name=user["name"])


def _find_or_register(ctx: Ctx, channel: str, cid: str, name: str, admin_ids: Iterable[str]) -> dict:
    user = next(
        (u for u in ctx.store.all("users") if u["channel"] == channel and u["channel_user_id"] == cid),
        None,
    )
    if user is None:
        role = "admin" if cid in set(admin_ids) else "customer"
        user = ctx.store.insert("users", {
            "id": ctx.new_id("U"), "channel": channel, "channel_user_id": cid, "name": name,
            "phone": "", "role": role, "created_at": ctx.stamp(),
        })
        ctx.audit(Principal(user["id"], role, name), "user.register", user["id"], channel)
    elif cid in set(admin_ids) and user["role"] != "admin":
        user = ctx.store.update("users", "id", user["id"], {"role": "admin"})
    return user


UNKNOWN = "unknown user"


def name_of(ctx: Ctx, user_id: str) -> str:
    return next((u["name"] for u in ctx.store.all("users") if u["id"] == user_id), UNKNOWN)


def my_profile(ctx: Ctx, p: Principal) -> dict:
    u = next(u for u in ctx.store.all("users") if u["id"] == p.user_id)
    return {k: u[k] for k in ("id", "name", "phone", "role")}


def update_my_profile(ctx: Ctx, p: Principal, name: str = "", phone: str = "") -> dict:
    changes = {k: v.strip() for k, v in (("name", name), ("phone", phone)) if v and v.strip()}
    if not changes:
        raise BookbotError("Nothing to update.")
    ctx.store.update("users", "id", p.user_id, changes)
    ctx.audit(p, "user.profile", p.user_id, ",".join(changes))
    return my_profile(ctx, p)


def list_users(ctx: Ctx, p: Principal, role: str = "", search: str = "") -> list[dict]:
    require(p, "admin")
    s = search.lower()
    return [
        {k: u[k] for k in ("id", "name", "phone", "role", "channel")}
        for u in ctx.store.all("users")
        if (not role or u["role"] == role) and (not s or s in u["name"].lower() or s in u["phone"])
    ]


def set_user_role(ctx: Ctx, p: Principal, user_id: str, role: str) -> dict:
    require(p, "admin")
    if role not in ROLES:
        raise BookbotError(f"role must be one of {ROLES}.")
    if user_id == p.user_id:
        raise BookbotError("You can't change your own role.")
    row = ctx.store.update("users", "id", user_id, {"role": role})
    if not row:
        raise BookbotError(f"Unknown user '{user_id}'.")
    ctx.audit(p, "user.role", user_id, role)
    ctx.notify(user_id, f"Your role is now: {role}.")
    return {k: row[k] for k in ("id", "name", "role")}
