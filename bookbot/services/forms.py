"""Dynamic pre-booking forms defined in the `forms` tab."""

from typing import Optional

from ..context import Ctx
from ..policy import BookbotError, Principal
from ..timeutil import parse_date
from .availability import get_resource


def fields(ctx: Ctx, form_id: str) -> list[dict]:
    return [f for f in ctx.store.all("forms") if f["form_id"] == form_id] if form_id else []


def get_form(ctx: Ctx, p: Principal, resource_id: str) -> dict:
    resource = get_resource(ctx, resource_id)
    return {
        "resource": resource["name"],
        "fields": [
            {k: f[k] for k in ("field", "label", "type", "required", "options")}
            for f in fields(ctx, resource["form_id"])
        ],
    }


def validate(ctx: Ctx, form_id: str, answers: Optional[dict]) -> dict:
    answers = answers or {}
    clean, errors = {}, []
    for f in fields(ctx, form_id):
        name, kind = f["field"], f["type"] or "text"
        raw = answers.get(name)
        if raw in (None, ""):
            if f["required"].upper() == "TRUE":
                errors.append(f"{f['label'] or name} is required")
            continue
        value = str(raw).strip()
        try:
            if kind == "number":
                float(value)
            elif kind == "date":
                value = parse_date(value).isoformat()
            elif kind == "bool":
                value = "yes" if value.lower() in ("yes", "y", "true", "1", "ya") else "no"
            elif kind == "choice":
                options = [o.strip() for o in f["options"].split(",") if o.strip()]
                match = next((o for o in options if o.lower() == value.lower()), None)
                if match is None:
                    raise ValueError(f"choose one of: {', '.join(options)}")
                value = match
        except ValueError as e:
            errors.append(f"{f['label'] or name}: {e}")
            continue
        clean[name] = value
    if errors:
        raise BookbotError("Form incomplete: " + "; ".join(errors))
    return clean
