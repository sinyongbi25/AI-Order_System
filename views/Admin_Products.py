#负责人 : Sin Yong En
import pandas as pd
import streamlit as st

import config
from core import db, product_admin, ui

ui.require_role(config.ROLE_ADMIN)  # must stay first

st.title("📦 Product Management")
st.caption(
    "When a product is unavailable, the AI tells customers it's out for now. "
    "Add English and Malay aliases so the AI recognises how customers name things."
)

COLUMNS = ["id", "name", "aliases", "price", "min_prep_minutes", "is_available"]

# Version numbers let us reset the table and form after a successful save
editor_version = st.session_state.get("editor_version", 0)
form_version = st.session_state.get("add_form_version", 0)

products = db.list_products()

if products:
    active = sum(1 for p in products if p["is_available"])
    st.write(f"{len(products)} products, {active} available")

    original = pd.DataFrame(products)[COLUMNS]
    edited = st.data_editor(
        original,
        hide_index=True,
        disabled=["id"],
        key=f"product_editor_{editor_version}",
        column_config={
            "id": st.column_config.NumberColumn("ID", width="small"),
            "name": st.column_config.TextColumn("Product name", required=True),
            "aliases": st.column_config.TextColumn("Aliases (comma separated)"),
            "price": st.column_config.NumberColumn(
                "Price (RM)", min_value=0.0, step=0.5, format="%.2f"
            ),
            "min_prep_minutes": st.column_config.NumberColumn(
                "Min prep (minutes)", min_value=0, step=5, format="%d"
            ),
            "is_available": st.column_config.CheckboxColumn("Available"),
        },
    )

    if st.button("💾 Save changes", type="primary"):
        saved, errors = product_admin.apply_product_edits(
            original.to_dict("records"), edited.to_dict("records")
        )
        if errors:
            for message in errors:
                st.error(message)
        else:
            if saved == 0:
                ui.flash("No changes to save", "info")
            else:
                ui.flash(f"Saved changes to {saved} product(s)")
            st.session_state["editor_version"] = editor_version + 1
            st.rerun()
else:
    st.info("No products yet. Add the first one below.")

st.divider()
st.subheader("➕ Add product")

with st.form(f"add_product_{form_version}"):
    c1, c2, c3 = st.columns(3)
    name = c1.text_input("Product name")
    price = c2.number_input(
        "Price (RM)", min_value=0.0, value=10.0, step=0.5, format="%.2f"
    )
    prep = c3.number_input("Min prep time (minutes)", min_value=0, value=30, step=5)
    aliases = st.text_input(
        "Aliases (comma separated, optional)",
        placeholder="e.g. mango cake, 芒果cake",
    )
    submitted = st.form_submit_button("Add product", type="primary")

if submitted:
    ok, message = product_admin.add_product_checked(name, price, prep, aliases)
    if ok:
        ui.flash(message)
        st.session_state["add_form_version"] = form_version + 1
        st.rerun()
    else:
        st.error(message)