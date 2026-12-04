import time
from datetime import datetime

import streamlit as st

import config
from core import auth, db

PROFILE_TTL_SECONDS = 30




def start() -> dict:
    """First step of app.py: page setup, check configuration, require sign-in, show notices. Returns the current user's profile."""
    st.set_page_config(page_title="OrderFlow AI", page_icon="🛍️", layout="wide")
    if not auth.is_configured():
        st.title("⚙️ Not configured")
        st.error("Supabase settings are missing. Please set SUPABASE_URL, SUPABASE_ANON_KEY and SUPABASE_SERVICE_KEY in .env.")
        st.stop()
    profile = current_profile()
    if profile is None:
        login_screen()
        st.stop()
    show_flash()
    with st.sidebar:
        who = profile["display_name"] or profile["email"]
        st.caption(f"{'👑 Admin' if profile['role'] == config.ROLE_ADMIN else '🙋 Customer'}: {who}")
        st.button("Sign out", on_click=logout)
    return profile


def login_screen() -> None:
    st.title("🛍️ OrderFlow AI")
    login_tab, signup_tab = st.tabs(["Sign in", "Sign up"])

    with login_tab, st.form("login_form"):
        email = st.text_input("Email", key="login_email")
        password = st.text_input("Password", type="password", key="login_password")
        submitted = st.form_submit_button("Sign in", type="primary")
    if submitted:
        _complete(auth.sign_in(email, password), login_tab)

    with signup_tab, st.form("signup_form"):
        name = st.text_input("Name (optional)", key="signup_name")
        email2 = st.text_input("Email", key="signup_email")
        password2 = st.text_input(f"Password (at least {auth.MIN_PASSWORD_LENGTH} characters)", type="password", key="signup_password")
        submitted2 = st.form_submit_button("Sign up", type="primary")
    if submitted2:
        result = auth.sign_up(email2, password2, name)
        if result.ok and result.needs_confirmation:
            signup_tab.success(result.message)
        else:
            _complete(result, signup_tab)


def _complete(result: auth.AuthResult, container) -> None:
    if result.ok:
        st.session_state["user"] = {"id": result.user_id, "email": result.email}
        st.session_state.pop("_profile", None)
        st.rerun()
    container.error(result.message)


def logout() -> None:
    for key in ("user", "_profile"):
        st.session_state.pop(key, None)


def current_profile() -> dict | None:
    """The signed-in user's profile (including role), or None if not signed in or the profile no longer exists. Cached briefly."""
    user = st.session_state.get("user")
    if not user:
        return None
    cached = st.session_state.get("_profile")
    if cached and cached[1]["id"] == user["id"] and time.monotonic() - cached[0] < PROFILE_TTL_SECONDS:
        return cached[1]
    try:
        profile = db.get_profile(user["id"])
    except Exception:  # noqa: BLE001  e.g. the Supabase project is paused
        st.error("Can't connect to the database right now. Please refresh later.")
        st.stop()
    if profile is None:
        logout()
        return None
    st.session_state["_profile"] = (time.monotonic(), profile)
    return profile


def require_role(*roles: str) -> dict:
    """First line of every page. Shows an error and stops if not signed in or the role doesn't match; otherwise returns the profile."""
    profile = current_profile()
    if profile is None:
        st.error("Please sign in first")
        st.stop()
    if profile["role"] not in roles:
        st.error("You don't have permission to view this page")
        st.stop()
    show_flash()
    return profile


# ======================= Notices =======================

def flash(message: str, kind: str = "success") -> None:
    """Store a message to show once on the next page load (usually after st.rerun())."""
    st.session_state["_flash"] = (kind, message)


def show_flash() -> None:
    item = st.session_state.pop("_flash", None)
    if item:
        kind, message = item
        getattr(st, kind, st.info)(message)


# ======================= Time display =======================

def parse_dt(text: str | None) -> datetime | None:
    """Parse 'YYYY-MM-DD HH:MM[:SS]'; return None on failure."""
    if not text:
        return None
    try:
        return datetime.strptime(text[:16], "%Y-%m-%d %H:%M").replace(tzinfo=config.TZ)
    except ValueError:
        return None


def fmt_dt(text: str | None) -> str:
    """Format as "Today 15:00", "Tomorrow 09:30" or "12/05 14:00"."""
    dt = parse_dt(text)
    if dt is None:
        return "—"
    today = config.now().date()
    delta = (dt.date() - today).days
    day = {0: "Today", 1: "Tomorrow", -1: "Yesterday"}.get(delta, dt.strftime("%m/%d"))
    return f"{day} {dt:%H:%M}"