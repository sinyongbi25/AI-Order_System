import math
from typing import Any

from core import db


def _text(value: Any) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return str(value).strip()


def _number(value: Any) -> float | None:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) else x


def apply_product_edits(old_rows: list[dict], new_rows: list[dict]) -> tuple[int, list[str]]:

    if len(old_rows) != len(new_rows):
        return 0, ["The number of rows doesn't match. Please refresh the page and try again"]

    errors: list[str] = []
    cleaned = []
    for old, new in zip(old_rows, new_rows):
        label = f"\"{old['name']}\""
        name = _text(new.get("name"))
        price = _number(new.get("price"))
        prep = _number(new.get("min_prep_minutes"))
        if not name:
            errors.append(f"{label}: product name can't be empty")
        if price is None or price < 0:
            errors.append(f"{label}: price must be a number of 0 or more")
        if prep is None or prep < 0:
            errors.append(f"{label}: prep time must be a number of 0 or more")
        cleaned.append((old, new, name, price, prep))

    lowered = [c[2].lower() for c in cleaned if c[2]]
    dupes = sorted({n for n in lowered if lowered.count(n) > 1})
    if dupes:
        errors.append("Product names must be unique: " + ", ".join(dupes))
    if errors:
        return 0, errors

    saved = 0
    for old, new, name, price, prep in cleaned:
        fields: dict[str, Any] = {}
        if name != old["name"]:
            fields["name"] = name
        if _text(new.get("aliases")) != _text(old.get("aliases")):
            fields["aliases"] = _text(new.get("aliases"))
        if round(price, 2) != round(float(old["price"]), 2):
            fields["price"] = round(price, 2)
        if int(prep) != int(old["min_prep_minutes"]):
            fields["min_prep_minutes"] = int(prep)
        if bool(new.get("is_available")) != bool(old["is_available"]):
            fields["is_available"] = bool(new.get("is_available"))
        if fields:
            try:
                db.update_product(int(old["id"]), **fields)
            except ValueError as e:  # e.g. someone else took the new name first
                return saved, [str(e)]
            saved += 1
    return saved, []


def add_product_checked(
    name: str, price: float, min_prep_minutes: int, aliases: str = ""
) -> tuple[bool, str]:
    name = _text(name)
    if not name:
        return False, "Please enter a product name"
    p, prep = _number(price), _number(min_prep_minutes)
    if p is None or p < 0:
        return False, "Price must be a number of 0 or more"
    if prep is None or prep < 0:
        return False, "Prep time must be a number of 0 or more"
    if name.lower() in {x["name"].lower() for x in db.list_products()}:
        return False, f"A product named \"{name}\" already exists"
    try:
        db.add_product(name, p, int(prep), _text(aliases))
    except ValueError as e:
        return False, str(e)
    return True, f"Added \"{name}\""