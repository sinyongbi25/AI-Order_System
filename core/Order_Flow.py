import logging
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import config
from core import ai, db, matcher

log = logging.getLogger(__name__)

# ---- Adjustable business rules ----
ASK_QUANTITY_WHEN_MISSING = True   # True: ask when no quantity is given; False: default to 1
PREP_MODE = "max"                  # "max": items are prepared in parallel, use the longest; "sum": prepared one by one, add them up
MAX_FAILS_BEFORE_HANDOFF = 2       # Hand off to a human after this many consecutive misunderstandings
HISTORY_LIMIT = 6                  # How many recent messages the AI gets to see
ERROR_REPLY = "The system is a bit busy right now. Please send your message again later, thank you!"

# Process only one message per customer at a time, so two quick messages don't overwrite each other's draft
_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
_locks_guard = threading.Lock()


def _lock_for(customer_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks[customer_id]


# ======================= Helpers =======================

def _money(value: float) -> str:
    return f"RM {value:.2f}"


def _parse_dt(text: str) -> datetime:
    return datetime.strptime(text[:16], "%Y-%m-%d %H:%M").replace(tzinfo=config.TZ)


def _fmt_time(dt: datetime) -> str:
    today = config.now().date()
    if dt.date() == today:
        day = "Today"
    elif dt.date() == today + timedelta(days=1):
        day = "Tomorrow"
    else:
        day = dt.strftime("%m/%d")
    return f"{day} {dt:%H:%M}"


def _earliest_ready(prep_minutes: list[int]) -> datetime:
    """Earliest pickup time = now + prep time, rounded up to the next minute."""
    prep = sum(prep_minutes) if PREP_MODE == "sum" else max(prep_minutes, default=0)
    t = config.now() + timedelta(minutes=prep)
    if t.second or t.microsecond:
        t = t.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return t


def _menu_lines(menu: list[dict]) -> list[str]:
    return [f"{p['name']} {_money(p['price'])}" for p in menu]


# ======================= Draft handling =======================

def _sanitize_draft(draft: dict, by_id: dict[int, dict]) -> list[str]:
    """The merchant may take a product off sale mid-conversation. Remove items that can no longer be sold from the draft and return their names."""
    removed: list[str] = []
    kept: list[dict] = []
    for it in draft["items"]:
        pid = it.get("product_id")
        if pid is not None:
            p = by_id.get(pid)
            if p and p["is_available"]:
                it["name"] = p["name"]
                kept.append(it)
            else:
                removed.append(it["name"])
            continue
        # Unresolved item: recheck how many candidate products are still available
        avail = [c for c in it.get("candidates", []) if c in by_id and by_id[c]["is_available"]]
        if len(avail) >= 2:
            it["candidates"] = avail
            kept.append(it)
        elif len(avail) == 1:
            p = by_id[avail[0]]
            kept.append({"product_id": p["id"], "name": p["name"], "qty": it.get("qty")})
        else:
            removed.append(it["name"])
    draft["items"] = kept
    return removed


def _merge_item(items: list[dict], new: dict) -> None:
    """If the same product appears twice, merge the quantities."""
    for it in items:
        if it["product_id"] == new["product_id"]:
            if it["qty"] is None:
                it["qty"] = new["qty"]
            elif new["qty"] is not None:
                it["qty"] += new["qty"]
            return
    items.append(new)


def _apply_order(
    draft: dict, parsed: dict, products: list[dict], by_id: dict[int, dict]
) -> list[str]:
    """Apply the AI parse result to the draft. Return the names of products that are unavailable."""
    unavailable: list[str] = []
    new_items: list[dict] = []

    for it in parsed["items"]:
        name, qty = it["name"], it["qty"]
        if qty is None and not ASK_QUANTITY_WHEN_MISSING:
            qty = 1

        product = by_id.get(it["product_id"]) if it["product_id"] is not None else None
        if product is None:  # AI found no match; fall back to code matching (all products, including unavailable ones)
            m = matcher.match_product(name, products)
            if m.status == "matched":
                product = m.product
            elif m.status == "ambiguous":
                avail = [c for c in m.candidates if c["is_available"]]
                if len(avail) >= 2:
                    new_items.append(
                        {"product_id": None, "name": name, "qty": qty,
                         "candidates": [c["id"] for c in avail]}
                    )
                    continue
                if len(avail) == 1:
                    product = avail[0]
                else:
                    unavailable.append(name)
                    continue
            else:
                unavailable.append(name)
                continue

        if not product["is_available"]:
            unavailable.append(product["name"])
            continue
        _merge_item(new_items, {"product_id": product["id"], "name": product["name"], "qty": qty})

    # If the AI returned no items (e.g. the customer only added a time), keep the draft's existing items instead of clearing them
    if parsed["items"]:
        draft["items"] = new_items

    if parsed["pickup_time"]:
        draft["pickup_time"] = parsed["pickup_time"]
        draft["pickup_hint"] = None
    elif parsed["pickup_hint"]:
        draft["pickup_time"] = None
        draft["pickup_hint"] = parsed["pickup_hint"]

    return unavailable


# ======================= Decide "what to do next" =======================

@dataclass
class Evaluation:
    step: str  # empty / ambiguous / ask_quantity / ask_pickup / too_early / ready
    ctx: dict = field(default_factory=dict)   # Facts passed to generate_reply
    order: dict | None = None                 # Data needed to create the order when step == ready


def _evaluate(draft: dict, by_id: dict[int, dict]) -> Evaluation:
    items = draft["items"]
    if not items:
        return Evaluation("empty")

    pending = [i for i in items if i.get("product_id") is None]
    if pending:
        first = pending[0]
        options = [by_id[c]["name"] for c in first.get("candidates", []) if c in by_id]
        ctx = {"name": first["name"], "options": options, "must_include": list(options)}
        later = [
            {"name": i["name"], "options": [by_id[c]["name"] for c in i.get("candidates", []) if c in by_id]}
            for i in pending[1:]
        ]
        if later:  # Tell the AI the other items exist and will be asked about later; it must not say they are unavailable
            ctx["asked_later"] = later
        return Evaluation("ambiguous", ctx)

    so_far = [f"{i['name']} x{i['qty']}" if i.get("qty") else i["name"] for i in items]

    missing_qty = [i["name"] for i in items if i.get("qty") is None]
    if missing_qty:
        return Evaluation(
            "ask_quantity",
            {"missing": ["quantity"], "names": ", ".join(missing_qty), "order_so_far": so_far},
        )

    if not draft.get("pickup_time"):
        return Evaluation(
            "ask_pickup",
            {"missing": ["pickup_time"], "pickup_hint": draft.get("pickup_hint"),
             "order_so_far": so_far},
        )

    earliest = _earliest_ready([by_id[i["product_id"]]["min_prep_minutes"] for i in items])
    pickup = _parse_dt(draft["pickup_time"])
    if pickup < earliest:
        return Evaluation(
            "too_early",
            {"earliest": _fmt_time(earliest), "must_include": [earliest.strftime("%H:%M")]},
        )

    # Always use the latest prices from the database; never trust the draft or the AI
    order_items = [
        {"product_id": i["product_id"], "name": i["name"],
         "price": by_id[i["product_id"]]["price"], "qty": i["qty"], "note": ""}
        for i in items
    ]
    total = round(sum(i["price"] * i["qty"] for i in order_items), 2)
    ctx = {
        "summary_lines": [
            f"{i['name']} x{i['qty']}  {_money(i['price'] * i['qty'])}" for i in order_items
        ],
        "total": _money(total),
        "pickup_text": _fmt_time(pickup),
        "must_include": [_money(total), pickup.strftime("%H:%M")],
    }
    order = {
        "items": order_items,
        "total": total,
        "pickup_time": pickup.strftime(config.TIME_FMT),
        "estimated_ready_at": earliest.strftime(config.TIME_FMT),
    }
    return Evaluation("ready", ctx, order)


_STEP_TO_KIND = {
    "empty": "greeting",
    "ambiguous": "ambiguous",
    "ask_quantity": "ask_missing",
    "ask_pickup": "ask_missing",
    "too_early": "too_early",
    "ready": "confirm_order",
}


def _respond(ev: Evaluation, text: str, unavailable: list[str], menu_lines: list[str]) -> str:
    """Build the reply: first explain any unavailable products, then the next question or confirmation."""
    parts: list[str] = []
    names = list(dict.fromkeys(unavailable))  # Deduplicate while keeping order
    if names:
        ctx = {"names": names, "menu_lines": menu_lines if ev.step == "empty" else []}
        parts.append(ai.generate_reply("unavailable", ctx, text))
        if ev.step == "empty":  # Nothing else to discuss; explaining and listing the menu is enough
            return parts[0]
    parts.append(ai.generate_reply(_STEP_TO_KIND[ev.step], ev.ctx, text))
    return "\n\n".join(parts)


def _finish(
    customer_id: str, draft: dict, ev: Evaluation, text: str,
    unavailable: list[str], menu_lines: list[str],
) -> str:
    """Update the draft state from the evaluation, save it, and generate the reply."""
    if ev.step == "too_early":  # Not enough time: clear it and wait for a new time; remember the suggestion so a "yes" accepts it
        draft["pickup_time"] = None
        draft["pickup_hint"] = None
        draft["suggested_pickup"] = True
    elif ev.step in ("ready", "ask_pickup") or draft.get("pickup_time"):
        draft.pop("suggested_pickup", None)
    draft["state"] = {
        "empty": config.DRAFT_IDLE,
        "ready": config.DRAFT_CONFIRMING,
    }.get(ev.step, config.DRAFT_COLLECTING)
    db.save_draft(customer_id, draft)
    return _respond(ev, text, unavailable, menu_lines)


def _create_order(customer_id: str, customer_name: str, ev: Evaluation, text: str) -> str:
    data = ev.order
    order_id = db.create_order(
        customer_id=customer_id,
        customer_name=customer_name,
        items=data["items"],
        pickup_time=data["pickup_time"],
        total_price=data["total"],
        estimated_ready_at=data["estimated_ready_at"],
    )
    db.clear_draft(customer_id)
    ctx = {
        "order_id": order_id,
        "pickup_text": ev.ctx["pickup_text"],
        "total": ev.ctx["total"],
        "must_include": [str(order_id)],
    }
    return ai.generate_reply("order_created", ctx, text)


def _has_active_order(customer_id: str) -> bool:
    return any(o["status"] in config.BOARD_STATUSES for o in db.list_orders(customer_id=customer_id))


def _accept_suggested_pickup(draft: dict, by_id: dict[int, dict]) -> None:
    """If the last reply said "that time is too soon, the earliest is XX:XX" and the customer replies "yes/OK", treat it as accepting the earliest time."""
    if not draft.pop("suggested_pickup", False) or draft.get("pickup_time"):
        return
    items = draft["items"]
    if not items or any(i.get("product_id") is None or i["product_id"] not in by_id for i in items):
        return
    earliest = _earliest_ready([by_id[i["product_id"]]["min_prep_minutes"] for i in items])
    draft["pickup_time"] = earliest.strftime(config.TIME_FMT)
    draft["pickup_hint"] = None


# ======================= Public entry point =======================

def handle_message(customer_id: str, text: str, customer_name: str = "") -> str:
    """Handle one customer message and return the text to send back. This function never raises."""
    customer_id = str(customer_id)
    with _lock_for(customer_id):
        try:
            reply = _handle(customer_id, (text or "").strip(), customer_name)
        except Exception:  # noqa: BLE001  An error for one customer must never crash the whole bot
            log.exception("Failed to handle message customer_id=%s", customer_id)
            reply = ERROR_REPLY
        try:
            db.save_message(customer_id, "ai", reply)
        except Exception:  # noqa: BLE001
            log.exception("Failed to save reply customer_id=%s", customer_id)
        return reply


def _handle(customer_id: str, text: str, customer_name: str) -> str:
    if not text:  # Stickers, images, empty messages
        return ai.generate_reply("clarify", {}, "")

    history = db.get_recent_messages(customer_id, HISTORY_LIMIT)  # Must be fetched before saving this message
    db.save_message(customer_id, "user", text)

    products = db.list_products()
    by_id = {p["id"]: p for p in products}
    menu = [p for p in products if p["is_available"]]
    menu_lines = _menu_lines(menu)

    draft = db.get_draft(customer_id)
    draft.setdefault("pickup_hint", None)
    draft.setdefault("fail_count", 0)
    removed = _sanitize_draft(draft, by_id)  # Handles products taken off sale mid-conversation

    parsed = ai.parse_message(text, history, draft, menu)
    intent = parsed["intent"]

    # ---- Not understood: count failures and hand off to a human after too many ----
    if intent == "unknown":
        draft["fail_count"] += 1
        if draft["fail_count"] >= MAX_FAILS_BEFORE_HANDOFF:
            db.create_handoff(customer_id, "AI repeatedly failed to understand the customer's messages")
            draft["fail_count"] = 0
            db.save_draft(customer_id, draft)
            return ai.generate_reply("handoff", {}, text)
        db.save_draft(customer_id, draft)
        return ai.generate_reply("clarify", {}, text)

    draft["fail_count"] = 0

    if intent == "human":
        db.create_handoff(customer_id, "Customer requested a human")
        db.save_draft(customer_id, draft)
        return ai.generate_reply("handoff", {}, text)

    if intent == "ask_menu":
        db.save_draft(customer_id, draft)
        return ai.generate_reply("menu", {"menu_lines": menu_lines}, text)

    if intent == "cancel":
        if draft["items"]:
            db.clear_draft(customer_id)
            return ai.generate_reply("cancelled", {}, text)
        if _has_active_order(customer_id):  # Cancelling a placed order: the code can't decide this for the merchant
            db.create_handoff(customer_id, "Customer wants to cancel or change a placed order")
            db.save_draft(customer_id, draft)
            return ai.generate_reply("handoff", {}, text)
        db.save_draft(customer_id, draft)
        return ai.generate_reply("cancelled", {}, text)

    if intent == "confirm":
        _accept_suggested_pickup(draft, by_id)
        ev = _evaluate(draft, by_id)
        if draft["state"] == config.DRAFT_CONFIRMING and ev.step == "ready":
            return _create_order(customer_id, customer_name, ev, text)
        if draft["items"]:  # Not at the confirmation step yet, or the order changed: confirm again
            return _finish(customer_id, draft, ev, text, removed, menu_lines)
        db.save_draft(customer_id, draft)
        if removed:
            return _respond(ev, text, removed, menu_lines)
        return ai.generate_reply("nothing_to_confirm", {}, text)

    # ---- order / other: apply the content (not for other), then decide the next step ----
    unavailable = list(removed)
    if intent == "order":
        unavailable += _apply_order(draft, parsed, products, by_id)
    ev = _evaluate(draft, by_id)
    return _finish(customer_id, draft, ev, text, unavailable, menu_lines)