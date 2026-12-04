import logging

from core import ai, db

log = logging.getLogger(__name__)


def deliver(customer_id: str, text: str) -> bool:
    try:
        db.save_message(str(customer_id), "ai", text)
        return True
    except Exception:  # noqa: BLE001
        log.exception("Failed to save notification customer_id=%s", customer_id)
        return False


def _last_customer_text(customer_id: str) -> str:
    for m in reversed(db.get_recent_messages(customer_id, 6)):
        if m["role"] == "user":
            return m["content"]
    return ""


def _notify(order_id: int, kind: str) -> bool:
    try:
        order = db.get_order(order_id)
        if order is None:
            return False
        summary = ", ".join(f"{i['name']} x{i['qty']}" for i in order["items"])
        ctx = {"order_id": order_id, "summary": summary, "must_include": [str(order_id)]}
        text = ai.generate_reply(kind, ctx, _last_customer_text(order["customer_id"]))
        return deliver(order["customer_id"], text)
    except Exception:  # noqa: BLE001
        log.exception("Failed to notify customer order_id=%s kind=%s", order_id, kind)
        return False


def notify_order_ready(order_id: int) -> bool:
    return _notify(order_id, "order_ready")


def notify_order_cancelled(order_id: int) -> bool:
    return _notify(order_id, "order_cancelled")