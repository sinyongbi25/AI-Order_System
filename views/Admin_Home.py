import streamlit as st

import config
from core import db, ui

ui.require_role(config.ROLE_ADMIN)  # must stay first

st.title("🛍 OrderFlow AI Merchant Dashboard")

orders = db.list_orders(limit=300)

# Count orders per status (pending / preparing / ready for pickup)
counts = {
    s: sum(o["status"] == s for o in orders)
    for s in config.BOARD_STATUSES
}

# Orders completed today
today = config.now().strftime("%Y-%m-%d")
done_today = []
for o in orders:
    # "or ''" handles completed_at being None
    if o["status"] == config.STATUS_DONE and (o["completed_at"] or "").startswith(today):
        done_today.append(o)

done_total = sum((o["total_price"] or 0) for o in done_today)

# Five number cards
cols = st.columns(5)
for i, s in enumerate(config.BOARD_STATUSES):
    cols[i].metric(s, counts[s])
cols[3].metric("Completed Today", len(done_today))
cols[4].metric("Revenue Today", f"RM{done_total:.2f}")

# Reminders
handoffs = db.list_handoffs()
if handoffs:
    st.warning(
        f"{len(handoffs)} customer(s) need manual help "
        "(the AI couldn't understand, or they asked for a human)"
    )

if not db.list_products():
    st.info("No products yet. Please add some in Product Management first.")

# System status
st.subheader("System Status")
ilmu_ok = bool(config.ILMU_API_KEY and config.ILMU_BASE_URL and config.ILMU_MODEL)
st.write("✅ ILMU (AI) fully configured" if ilmu_ok else "⚠️ ILMU (AI) not fully configured, AI will not work")
st.write("✅ Database connected" if db.ping() else "⚠️ Database not connected")