
import copy
import logging
import threading
from datetime import datetime
from typing import Any

from postgrest.exceptions import APIError
from supabase import Client, ClientOptions, create_client

import config


log = logging.getLogger(__name__)



# Default Configuration
DEFAULT_DRAFT: dict[str, Any] = {
    "state": config.DRAFT_IDLE,
    "items": [],
    "pickup_time": None,
    "pickup_hint": None,
    "fail_count": 0,
}

PRODUCT_FIELDS = {
    "name",
    "aliases",
    "price",
    "is_available",
    "min_prep_minutes",
}


MESSAGE_ROLES = {"user", "ai", "merchant"}

PROFILE_ROLES = {config.ROLE_CUSTOMER, config.ROLE_ADMIN}


UNIQUE_VIOLATION = "23505"

ITEM_CHUNK = 100



# Supabase Client
_client: Client | None = None
_lock = threading.Lock()


def get_client() -> Client:

    global _client

    with _lock:
        if _client is None:
            if not (config.SUPABASE_URL and config.SUPABASE_SERVICE_KEY):
                raise RuntimeError(
                    "Please configure SUPABASE_URL and "
                    "SUPABASE_SERVICE_KEY in your .env file."
                )

            _client = create_client(
                config.SUPABASE_URL,
                config.SUPABASE_SERVICE_KEY,
                options=ClientOptions(
                    auto_refresh_token=False,
                    persist_session=False,
                ),
            )

        return _client


def ping() -> bool:

    try:
        get_client().table("products").select("id").limit(1).execute()
        return True

    except Exception:  # noqa: BLE001
        log.exception("Database connection check failed.")
        return False




def _to_db(text: str | None) -> str | None:
    """
    Convert a local datetime string in UTC+8 into
    a timezone-aware ISO 8601 string.

    Supported input formats:
    - YYYY-MM-DD HH:MM
    - YYYY-MM-DD HH:MM:SS
    """
    if not text:
        return None

    if len(text) >= 19:
        dt = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
    else:
        dt = datetime.strptime(text[:16], "%Y-%m-%d %H:%M")

    return dt.replace(tzinfo=config.TZ).isoformat()


def _from_db(text: str | None) -> str | None:
    if not text:
        return None

    return (
        datetime.fromisoformat(text)
        .astimezone(config.TZ)
        .strftime(config.TIME_FMT)
    )


def _is_unique_violation(e: APIError) -> bool:
    return str(getattr(e, "code", "")) == UNIQUE_VIOLATION



# Products
def _product(row: dict) -> dict:
    """Convert a database product row into an application dictionary."""
    return {
        "id": row["id"],
        "name": row["name"],
        "aliases": row["aliases"],
        "price": float(row["price"]),
        "is_available": bool(row["is_available"]),
        "min_prep_minutes": row["min_prep_minutes"],
    }


def list_products(only_available: bool = False) -> list[dict]:
    q = get_client().table("products").select("*")

    if only_available:
        q = q.eq("is_available", True)

    return [
        _product(r)
        for r in q.order("id").execute().data
    ]


def get_product(product_id: int) -> dict | None:
    rows = (
        get_client()
        .table("products")
        .select("*")
        .eq("id", product_id)
        .limit(1)
        .execute()
        .data
    )

    return _product(rows[0]) if rows else None


def add_product(
    name: str,
    price: float,
    min_prep_minutes: int,
    aliases: str = "",
) -> int:
    try:
        rows = get_client().table("products").insert({
            "name": name.strip(),
            "aliases": aliases.strip(),
            "price": round(float(price), 2),
            "min_prep_minutes": int(min_prep_minutes),
        }).execute().data

    except APIError as e:
        if _is_unique_violation(e):
            raise ValueError(
                f"A product named '{name.strip()}' already exists."
            ) from e

        raise

    return rows[0]["id"]


def update_product(product_id: int, **fields: Any) -> bool:
    unknown = set(fields) - PRODUCT_FIELDS

    if unknown:
        raise ValueError(f"Unsupported product fields: {unknown}")

    if not fields:
        return False

    if "is_available" in fields:
        fields["is_available"] = bool(fields["is_available"])

    if "price" in fields:
        fields["price"] = round(float(fields["price"]), 2)

    if "name" in fields:
        fields["name"] = str(fields["name"]).strip()

    try:
        rows = (
            get_client()
            .table("products")
            .update(fields)
            .eq("id", product_id)
            .execute()
            .data
        )

    except APIError as e:
        if _is_unique_violation(e):
            raise ValueError(
                f"A product named '{fields.get('name', '')}' already exists."
            ) from e

        raise

    return bool(rows)


def set_availability(product_id: int, is_available: bool) -> bool:
    return update_product(product_id, is_available=is_available)



def _profile(row: dict) -> dict:
    return {
        "id": row["id"],
        "email": row["email"],
        "display_name": row["display_name"],
        "role": row["role"],
    }


def get_profile(user_id: str) -> dict | None:
    rows = (
        get_client()
        .table("profiles")
        .select("*")
        .eq("id", str(user_id))
        .limit(1)
        .execute()
        .data
    )

    return _profile(rows[0]) if rows else None


def upsert_profile(
    user_id: str,
    email: str,
    display_name: str = "",
) -> dict:
    get_client().table("profiles").upsert(
        {
            "id": str(user_id),
            "email": email,
            "display_name": display_name,
        },
        on_conflict="id",
        ignore_duplicates=True,
    ).execute()

    profile = get_profile(user_id)

    if profile is None:
        raise RuntimeError("Failed to create user profile.")

    return profile


def set_role(user_id: str, role: str) -> bool:

    if role not in PROFILE_ROLES:
        raise ValueError(f"Unknown role: {role}")

    try:
        rows = (
            get_client()
            .table("profiles")
            .update({"role": role})
            .eq("id", str(user_id))
            .execute()
            .data
        )

    except APIError as e:
        if _is_unique_violation(e):
            raise ValueError(
                "An administrator already exists. "
                "Only one admin is allowed in the system."
            ) from e

        raise

    return bool(rows)


def get_admin() -> dict | None:
    rows = (
        get_client()
        .table("profiles")
        .select("*")
        .eq("role", config.ROLE_ADMIN)
        .limit(1)
        .execute()
        .data
    )

    return _profile(rows[0]) if rows else None


def _profiles_by_id(ids: list[str]) -> dict[str, dict]:
    ids = sorted(set(ids))
    found: dict[str, dict] = {}

    for i in range(0, len(ids), ITEM_CHUNK):
        rows = (
            get_client()
            .table("profiles")
            .select("*")
            .in_("id", ids[i:i + ITEM_CHUNK])
            .execute()
            .data
        )

        found.update({
            r["id"]: _profile(r)
            for r in rows
        })

    return found




def save_message(customer_id: str, role: str, content: str) -> None:
    if role not in MESSAGE_ROLES:
        raise ValueError(f"role must be one of {MESSAGE_ROLES}")

    get_client().table("messages").insert(
        {
            "customer_id": str(customer_id),
            "role": role,
            "content": content,
        }
    ).execute()


def get_recent_messages(
    customer_id: str,
    limit: int = 6,
) -> list[dict]:
    rows = (
        get_client()
        .table("messages")
        .select("role,content,created_at")
        .eq("customer_id", str(customer_id))
        .order("id", desc=True)
        .limit(limit)
        .execute()
        .data
    )

    return [
        {
            "role": r["role"],
            "content": r["content"],
            "created_at": _from_db(r["created_at"]),
        }
        for r in reversed(rows)
    ]



def get_draft(customer_id: str) -> dict:
    rows = (
        get_client()
        .table("drafts")
        .select("data")
        .eq("customer_id", str(customer_id))
        .limit(1)
        .execute()
        .data
    )

    if not rows:
        return copy.deepcopy(DEFAULT_DRAFT)

    return rows[0]["data"]


def save_draft(customer_id: str, draft: dict) -> None:
    get_client().table("drafts").upsert(
        {
            "customer_id": str(customer_id),
            "data": draft,
            "updated_at": config.now().isoformat(),
        },
        on_conflict="customer_id",
    ).execute()


def clear_draft(customer_id: str) -> None:
    get_client().table("drafts").delete().eq(
        "customer_id",
        str(customer_id),
    ).execute()




def create_order(
    customer_id: str,
    customer_name: str,
    items: list[dict],
    pickup_time: str | None,
    total_price: float,
    estimated_ready_at: str | None,
    created_at: str | None = None,
) -> int:

    if not items:
        raise ValueError("An order must contain at least one product.")

    payload_items = [
        {
            "product_id": it.get("product_id"),
            "name": it["name"],
            "price": round(float(it["price"]), 2),
            "qty": int(it["qty"]),
            "note": it.get("note", ""),
        }
        for it in items
    ]

    return get_client().rpc("create_order", {
        "p_customer_id": str(customer_id),
        "p_customer_name": customer_name or "",
        "p_items": payload_items,
        "p_pickup_time": _to_db(pickup_time),
        "p_total_price": round(float(total_price), 2),
        "p_estimated_ready_at": _to_db(estimated_ready_at),
        "p_created_at": _to_db(created_at),
    }).execute().data


def _order(row: dict, items: list[dict]) -> dict:
    """Convert a database order row into an application dictionary."""
    return {
        "id": row["id"],
        "customer_id": row["customer_id"],
        "customer_name": row["customer_name"],
        "status": row["status"],
        "total_price": float(row["total_price"]),
        "pickup_time": _from_db(row["pickup_time"]),
        "created_at": _from_db(row["created_at"]),
        "estimated_ready_at": _from_db(row["estimated_ready_at"]),
        "completed_at": _from_db(row["completed_at"]),
        "items": items,
    }


def _items_by_order(order_ids: list[int]) -> dict[int, list[dict]]:

    grouped: dict[int, list[dict]] = {
        oid: []
        for oid in order_ids
    }

    for i in range(0, len(order_ids), ITEM_CHUNK):
        rows = (
            get_client()
            .table("order_items")
            .select("*")
            .in_("order_id", order_ids[i:i + ITEM_CHUNK])
            .order("id")
            .execute()
            .data
        )

        for r in rows:
            grouped[r["order_id"]].append({
                "product_id": r["product_id"],
                "name": r["product_name"],
                "price": float(r["unit_price"]),
                "qty": r["quantity"],
                "note": r["note"],
            })

    return grouped


def get_order(order_id: int) -> dict | None:

    rows = (
        get_client()
        .table("orders")
        .select("*")
        .eq("id", order_id)
        .limit(1)
        .execute()
        .data
    )

    if not rows:
        return None

    return _order(
        rows[0],
        _items_by_order([order_id])[order_id],
    )


def list_orders(
    status: str | None = None,
    customer_id: str | None = None,
    limit: int | None = None,
) -> list[dict]:

    q = get_client().table("orders").select("*")

    if status is not None:
        q = q.eq("status", status)

    if customer_id is not None:
        q = q.eq("customer_id", str(customer_id))

    q = q.order("id", desc=True)

    if limit is not None:
        q = q.limit(limit)

    rows = q.execute().data

    items = _items_by_order([
        r["id"]
        for r in rows
    ])

    return [
        _order(r, items[r["id"]])
        for r in rows
    ]


def update_order_status(
    order_id: int,
    status: str,
    completed_at: str | None = None,
) -> bool:

    if status not in config.ALL_STATUSES:
        raise ValueError(f"Unknown order status: {status}")

    done = (
        _to_db(completed_at or config.now_str())
        if status == config.STATUS_DONE
        else None
    )

    rows = (
        get_client()
        .table("orders")
        .update({
            "status": status,
            "completed_at": done,
        })
        .eq("id", order_id)
        .execute()
        .data
    )

    return bool(rows)




def _handoff(row: dict, profiles: dict[str, dict]) -> dict:
    p = profiles.get(row["customer_id"], {})

    return {
        "id": row["id"],
        "customer_id": row["customer_id"],
        "customer_name": p.get("display_name") or p.get("email", ""),
        "reason": row["reason"],
        "resolved": bool(row["resolved"]),
        "created_at": _from_db(row["created_at"]),
    }


def create_handoff(customer_id: str, reason: str = "") -> int:
    cid = str(customer_id)
    table = get_client().table("handoffs")

    def existing() -> int | None:
        rows = (
            table
            .select("id")
            .eq("customer_id", cid)
            .eq("resolved", False)
            .limit(1)
            .execute()
            .data
        )

        return rows[0]["id"] if rows else None

    found = existing()

    if found is not None:
        return found

    try:
        return (
            table
            .insert({
                "customer_id": cid,
                "reason": reason,
            })
            .execute()
            .data[0]["id"]
        )

    except APIError as e:
        if _is_unique_violation(e):
            found = existing()

            if found is not None:
                return found

        raise


def list_handoffs(resolved: bool = False) -> list[dict]:
    rows = (
        get_client()
        .table("handoffs")
        .select("*")
        .eq("resolved", resolved)
        .order("id", desc=True)
        .execute()
        .data
    )

    profiles = _profiles_by_id([
        r["customer_id"]
        for r in rows
    ])

    return [
        _handoff(r, profiles)
        for r in rows
    ]


def resolve_handoff(handoff_id: int) -> bool:
    rows = (
        get_client()
        .table("handoffs")
        .update({"resolved": True})
        .eq("id", handoff_id)
        .execute()
        .data
    )

    return bool(rows)
