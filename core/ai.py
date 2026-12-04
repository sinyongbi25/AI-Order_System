import json
import logging
import re
from datetime import datetime
from typing import Any

from openai import OpenAI

import config
from core import prompt as prompts

log = logging.getLogger(__name__)

USE_AI_REPLIES = True
TIMEOUT_SECONDS = 30
MAX_ATTEMPTS = 2
MAX_QTY = 99

_client: OpenAI | None = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(api_key=config.ILMU_API_KEY, base_url=config.ILMU_BASE_URL)
    return _client


def _chat(messages: list[dict], temperature: float) -> str | None:
    try:
        resp = _get_client().chat.completions.create(
            model=config.ILMU_MODEL,
            messages=messages,
            temperature=temperature,
            timeout=TIMEOUT_SECONDS,
        )
        text = resp.choices[0].message.content
        return text.strip() if text and text.strip() else None
    except Exception:
        log.exception("ILMU call failed")
        return None


def extract_json(raw: str) -> dict | None:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            data = json.loads(text[start : end + 1])
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def _to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clean_time(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip().replace("T", " ")
    try:
        return datetime.strptime(candidate[:16], "%Y-%m-%d %H:%M").strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return None


def _unknown() -> dict:
    return {"intent": "unknown", "items": [], "pickup_time": None, "pickup_hint": None}


def clean_parse_result(data: dict, menu: list[dict]) -> dict | None:
    intent = data.get("intent")
    if intent not in config.INTENTS or intent == "unknown":
        return None

    by_id = {p["id"]: p for p in menu}
    items: list[dict] = []
    raw_items = data.get("items")
    for it in raw_items if isinstance(raw_items, list) else []:
        if not isinstance(it, dict):
            continue
        pid = _to_int(it.get("product_id"))
        if pid not in by_id:  # Treat any id the AI made up as unmatched; never trust it
            pid = None
        name = str(it.get("name") or "").strip()
        if pid is not None and not name:
            name = by_id[pid]["name"]
        if not name:
            continue
        qty = _to_int(it.get("qty"))
        if qty is None or qty < 1 or qty > MAX_QTY:
            qty = None
        items.append({"product_id": pid, "name": name, "qty": qty})

    pickup_time = _clean_time(data.get("pickup_time"))
    hint = data.get("pickup_hint")
    hint = str(hint).strip() if hint else None
    if pickup_time is None and not hint and data.get("pickup_time"):
        hint = str(data["pickup_time"]).strip()

    return {
        "intent": intent,
        "items": items,
        "pickup_time": pickup_time,
        "pickup_hint": hint or None,
    }


def parse_message(
    user_text: str, history: list[dict], draft: dict, menu: list[dict]
) -> dict:
    messages = prompts.build_parse_messages(user_text, history, draft, menu, config.now())
    for attempt in range(1, MAX_ATTEMPTS + 1):
        raw = _chat(messages, temperature=0)
        if raw is None:
            continue
        data = extract_json(raw)
        result = clean_parse_result(data, menu) if data is not None else None
        if result is not None:
            return result
        log.warning("Parse attempt %d returned an unusable result: %r", attempt, raw[:200])
    return _unknown()


def generate_reply(kind: str, context: dict | None = None, user_text: str = "") -> str:
    context = context or {}
    try:
        fallback = prompts.fallback_reply(kind, context)
    except Exception:
        log.exception("Failed to generate fallback reply: kind=%s", kind)
        fallback = prompts.fallback_reply("clarify", {})
    if not USE_AI_REPLIES:
        return fallback

    try:
        messages = prompts.build_reply_messages(kind, context, user_text)
    except Exception:
        log.exception("Failed to build reply prompt: kind=%s", kind)
        return fallback
    raw = _chat(messages, temperature=0.4)
    if raw is None:
        return fallback
    reply = raw.strip().strip('"').strip()
    for must in context.get("must_include", []):
        if str(must) not in reply:
            log.warning("AI reply missing required content %r; using fallback template", must)
            return fallback
    return reply or fallback