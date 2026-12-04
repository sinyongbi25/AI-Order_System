import logging
import re
from dataclasses import dataclass

from supabase import AuthApiError, ClientOptions, create_client

import config
from core import db

log = logging.getLogger(__name__)

MIN_PASSWORD_LENGTH = 8
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass
class AuthResult:
    ok: bool
    message: str = ""
    user_id: str | None = None
    email: str | None = None
    needs_confirmation: bool = False  # Sign-up succeeded, but the user must click the verification link in their email first


def is_configured() -> bool:
    return bool(config.SUPABASE_URL and config.SUPABASE_ANON_KEY and config.SUPABASE_SERVICE_KEY)


def _anon_client():
    return create_client(
        config.SUPABASE_URL,
        config.SUPABASE_ANON_KEY,
        options=ClientOptions(auto_refresh_token=False, persist_session=False),
    )


def _friendly(e: AuthApiError) -> str:
    """Turn a Supabase error into a user-friendly message."""
    code = str(getattr(e, "code", "") or "")
    message = str(getattr(e, "message", "") or e).lower()
    if code == "invalid_credentials":
        return "Incorrect email or password"
    if code == "email_not_confirmed":
        return "This email hasn't been verified yet. Please click the verification link in your inbox first"
    if code in ("user_already_exists", "email_exists") or "already registered" in message:
        return "This email is already registered. Please sign in instead"
    if code == "weak_password":
        return f"Password is too weak. Use at least {MIN_PASSWORD_LENGTH} characters with a mix of letters and numbers"
    if code in ("over_email_send_rate_limit", "over_request_rate_limit") or "rate limit" in message:
        return "Too many attempts or the email sending limit was reached. Please try again later"
    if code in ("email_address_invalid", "validation_failed") or "invalid" in message and "email" in message:
        return "Invalid email format"
    if "not authorized" in message:
        return "The site's email service isn't set up yet, so verification emails can't be sent. Please contact the shop"
    if code == "signup_disabled":
        return "Sign-up is currently closed"
    return f"The sign-in service ran into a problem ({code or e.__class__.__name__}). Please try again later"


def _unavailable() -> AuthResult:
    return AuthResult(False, "Can't connect to the sign-in service. Please try again later")


def _finish_login(user) -> AuthResult:
    """After authentication, make sure the database has a profile for this user (created on first sign-in, default role customer)."""
    meta = getattr(user, "user_metadata", None) or {}
    name = str(meta.get("display_name") or "").strip()
    try:
        profile = db.upsert_profile(user.id, user.email or "", name)
    except Exception:  # noqa: BLE001  Database paused, network issues, etc.
        log.exception("Failed to create user profile")
        return AuthResult(False, "The database is temporarily unavailable. Please try again later")
    return AuthResult(True, user_id=profile["id"], email=profile["email"])


def sign_in(email: str, password: str) -> AuthResult:
    email = (email or "").strip().lower()
    if not email or not password:
        return AuthResult(False, "Please enter your email and password")
    try:
        res = _anon_client().auth.sign_in_with_password({"email": email, "password": password})
    except AuthApiError as e:
        return AuthResult(False, _friendly(e))
    except Exception:  # noqa: BLE001
        log.exception("Sign-in failed (unexpected error)")
        return _unavailable()
    if res is None or res.user is None:
        return AuthResult(False, "Incorrect email or password")
    return _finish_login(res.user)


def sign_up(email: str, password: str, display_name: str = "") -> AuthResult:
    email = (email or "").strip().lower()
    display_name = (display_name or "").strip()[:50]
    if not _EMAIL.match(email):
        return AuthResult(False, "Invalid email format")
    if len(password or "") < MIN_PASSWORD_LENGTH:
        return AuthResult(False, f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
    try:
        res = _anon_client().auth.sign_up({
            "email": email,
            "password": password,
            "options": {"data": {"display_name": display_name or email.split("@")[0]}},
        })
    except AuthApiError as e:
        return AuthResult(False, _friendly(e))
    except Exception:  # noqa: BLE001
        log.exception("Sign-up failed (unexpected error)")
        return _unavailable()

    user = getattr(res, "user", None)
    if user is None:
        return AuthResult(False, "Sign-up failed. Please try again later")
    # With "Confirm email" enabled, Supabase returns a fake user with empty identities
    # for an existing email, so others can't probe which emails are registered
    if getattr(user, "identities", None) == []:
        return AuthResult(False, "This email is already registered. Please sign in instead (if you haven't verified it yet, check your inbox)")
    if getattr(res, "session", None) is None:
        return AuthResult(True, "A verification email has been sent. Click the link in your inbox to finish signing up, then come back to sign in", needs_confirmation=True)
    return _finish_login(user)