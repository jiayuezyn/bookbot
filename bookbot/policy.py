from dataclasses import dataclass

ROLES = ("customer", "staff", "admin")


class BookbotError(Exception):
    """Business-rule failure; the message is safe to show the user."""


class Forbidden(BookbotError):
    pass


@dataclass(frozen=True)
class Principal:
    """Who is acting. Always built from the channel identity, never from LLM output."""

    user_id: str
    role: str
    name: str = ""
    via: str = ""  # "agent" when the LLM made the call; permissions stay the user's own


SYSTEM = Principal(user_id="system", role="admin", name="system")


def require(p: Principal, *roles: str) -> None:
    if p.role not in roles:
        raise Forbidden(f"Not allowed for role '{p.role}'.")


def owns(p: Principal, resource: dict) -> bool:
    return resource.get("owner_user_id") == p.user_id


def can_manage(p: Principal, resource: dict) -> bool:
    """Admin manages everything; staff manage only resources they own."""
    return p.role == "admin" or (p.role == "staff" and owns(p, resource))


def require_manage(p: Principal, resource: dict) -> None:
    if not can_manage(p, resource):
        raise Forbidden(f"You can't manage '{resource.get('name')}'.")
