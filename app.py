"""
app.py - Streamlit interface for the invoice tracker.

Run with:  streamlit run app.py
"""

import sqlite3
from datetime import date

import pandas as pd
import streamlit as st

import database as db

st.set_page_config(page_title="Store Invoice Tracker", page_icon="🧾", layout="wide")
db.init_db()  # creates the tables if they don't exist yet


def to_table(rows, columns):
    """Turn database rows into a DataFrame with friendly column names."""
    df = pd.DataFrame([dict(r) for r in rows])
    if df.empty:
        return df
    return df[list(columns.keys())].rename(columns=columns)


# ------------------------------------------------------------------ Partners

def partners_page():
    st.header("Partners")
    st.caption("Suppliers you buy from and customers you sell to.")

    with st.form("add_partner", clear_on_submit=True):
        st.subheader("Add a partner")
        col1, col2 = st.columns(2)
        name = col1.text_input("Store name *")
        type_ = col2.selectbox("Type *", ["supplier", "customer"])
        phone = col1.text_input("Phone")
        email = col2.text_input("Email")
        address = st.text_input("Address")
        submitted = st.form_submit_button("Save partner")

    if submitted:
        if not name.strip():
            st.error("Store name is required.")
        else:
            try:
                db.add_partner(name.strip(), type_, phone.strip() or None,
                               email.strip() or None, address.strip() or None)
                st.success(f"Partner '{name.strip()}' added.")
            except sqlite3.IntegrityError:
                st.error(f"A partner named '{name.strip()}' already exists.")

    st.subheader("All partners")
    filter_type = st.radio("Show", ["All", "Suppliers", "Customers"], horizontal=True)
    type_filter = {"All": None, "Suppliers": "supplier", "Customers": "customer"}[filter_type]

    rows = db.get_partners(type_filter)
    if rows:
        st.dataframe(
            to_table(rows, {"name": "Name", "type": "Type", "phone": "Phone",
                            "email": "Email", "address": "Address"}),
            hide_index=True, use_container_width=True,
        )
    else:
        st.info("No partners yet. Add one above.")


# ------------------------------------------------------------------ Products

def products_page():
    st.header("Products & Stock")
    st.caption("Stock changes automatically when invoices are saved. "
               "Use 'starting stock' only for items you already have on the shelf.")

    with st.form("add_product", clear_on_submit=True):
        st.subheader("Add a product")
        col1, col2 = st.columns(2)
        name = col1.text_input("Product name *")
        sku = col2.text_input("SKU / code (optional)")
        price = col1.number_input("Unit price", min_value=0.0, step=0.10, format="%.2f")
        stock = col2.number_input("Starting stock", min_value=0, step=1)
        submitted = st.form_submit_button("Save product")

    if submitted:
        if not name.strip():
            st.error("Product name is required.")
        else:
            try:
                db.add_product(name.strip(), sku.strip() or None, price, int(stock))
                st.success(f"Product '{name.strip()}' added.")
            except sqlite3.IntegrityError:
                st.error("A product with this name or SKU already exists.")

    st.subheader("Current stock")
    rows = db.get_products()
    if rows:
        df = to_table(rows, {"name": "Name", "sku": "SKU", "unit_price": "Unit price",
                             "quantity_in_stock": "In stock"})
        low = st.checkbox("Show only low stock (10 or fewer)")
        if low:
            df = df[df["In stock"] <= 10]
        st.dataframe(df, hide_index=True, use_container_width=True)
    else:
        st.info("No products yet. Add one above.")


# ---------------------------------------------------------------- New invoice

def clean_items(df, name_to_id):
    """
    Turn the item table the user filled in into a list for db.create_invoice().
    Returns (items, errors). Completely empty rows are ignored.
    """
    items, errors = [], []
    for n, row in enumerate(df.to_dict("records"), start=1):
        product, qty, price = row.get("Product"), row.get("Quantity"), row.get("Unit price")
        if pd.isna(product) and pd.isna(qty) and pd.isna(price):
            continue  # empty row
        if pd.isna(product) or product not in name_to_id:
            errors.append(f"Row {n}: choose a product.")
        elif pd.isna(qty) or qty < 1:
            errors.append(f"Row {n}: quantity must be at least 1.")
        elif pd.isna(price) or price < 0:
            errors.append(f"Row {n}: enter a unit price.")
        else:
            items.append({"product_id": name_to_id[product],
                          "quantity": int(qty), "unit_price": float(price)})
    return items, errors


def new_invoice_page():
    st.header("New Invoice")

    # Show the message from the previous save (we reload the page after saving)
    flash = st.session_state.pop("flash", None)
    if flash:
        st.success(flash)

    # Changing this number gives every widget a new key, which clears the form
    fid = st.session_state.setdefault("form_id", 0)

    products = db.get_products()
    if not products:
        st.warning("Add some products first (Products & Stock page).")
        return
    name_to_id = {p["name"]: p["id"] for p in products}

    kind = st.radio(
        "Invoice type", ["purchase", "sale"], horizontal=True, key=f"kind{fid}",
        format_func=lambda k: "Purchase (we buy from a supplier, stock goes UP)" if k == "purchase"
        else "Sale (we sell to a customer, stock goes DOWN)",
    )

    partners = db.get_partners("supplier" if kind == "purchase" else "customer")
    if not partners:
        who = "supplier" if kind == "purchase" else "customer"
        st.warning(f"No {who}s yet. Add one on the Partners page first.")
        return
    partner_map = {p["name"]: p["id"] for p in partners}

    col1, col2, col3 = st.columns(3)
    partner = col1.selectbox("Store name", list(partner_map), key=f"partner{fid}")
    number = col2.text_input("Invoice number *", key=f"number{fid}")
    inv_date = col3.date_input("Date", value=date.today(), key=f"date{fid}")

    st.subheader("Items")
    st.caption("Click the empty row at the bottom of the table to add an item. "
               "Select a row and press Delete to remove it.")
    empty = pd.DataFrame({
        "Product": pd.Series(dtype="object"),
        "Quantity": pd.Series(dtype="float"),
        "Unit price": pd.Series(dtype="float"),
    })
    edited = st.data_editor(
        empty, num_rows="dynamic", use_container_width=True, key=f"items{fid}",
        column_config={
            "Product": st.column_config.SelectboxColumn(options=list(name_to_id), required=True),
            "Quantity": st.column_config.NumberColumn(min_value=1, step=1, format="%d"),
            "Unit price": st.column_config.NumberColumn(min_value=0.0, step=0.10, format="%.2f"),
        },
    )

    items, errors = clean_items(edited, name_to_id)
    total = sum(i["quantity"] * i["unit_price"] for i in items)
    st.metric("Invoice total (calculated)", f"{total:,.2f}")

    if st.button("Save invoice", type="primary", key=f"save{fid}"):
        if not number.strip():
            st.error("Invoice number is required.")
        elif errors:
            for e in errors:
                st.error(e)
        elif not items:
            st.error("Add at least one item.")
        else:
            try:
                db.create_invoice(partner_map[partner], number.strip(), kind,
                                  inv_date.isoformat(), items)
            except ValueError as e:  # not enough stock, duplicate invoice, ...
                st.error(str(e))
            else:
                st.session_state["flash"] = (
                    f"Invoice {number.strip()} saved ({total:,.2f}). Stock updated.")
                st.session_state["form_id"] = fid + 1
                st.rerun()


# ------------------------------------------------------------------ Invoices

def invoices_page():
    st.header("Invoices")

    col1, col2 = st.columns(2)
    status = col1.selectbox("Payment status", ["All", "Unpaid", "Partially paid", "Paid"])
    partner_map = {p["name"]: p["id"] for p in db.get_partners()}
    partner = col2.selectbox("Store", ["All"] + list(partner_map))

    rows = db.get_invoices(partner_map.get(partner), None if status == "All" else status)
    if not rows:
        st.info("No invoices match these filters.")
        return

    st.dataframe(
        to_table(rows, {"invoice_number": "Invoice no.", "partner": "Store", "type": "Type",
                        "date": "Date", "total_amount": "Total",
                        "payment_status": "Payment status"}),
        hide_index=True, use_container_width=True,
    )

    st.subheader("Invoice details")
    labels = {f"{r['invoice_number']} · {r['partner']} · {r['date']}": r["id"] for r in rows}
    choice = st.selectbox("Choose an invoice", list(labels))
    st.dataframe(
        to_table(db.get_invoice_items(labels[choice]),
                 {"name": "Product", "quantity": "Quantity",
                  "unit_price": "Unit price", "line_total": "Line total"}),
        hide_index=True, use_container_width=True,
    )


# ------------------------------------------------------- Unpaid & payments

def payments_page():
    st.header("Unpaid Invoices & Payments")

    flash = st.session_state.pop("flash", None)
    if flash:
        st.success(flash)

    rows = db.get_unpaid_invoices()
    if not rows:
        st.success("All invoices are paid. Nothing is outstanding.")
        return

    we_owe = sum(r["remaining"] for r in rows if r["type"] == "purchase")
    they_owe = sum(r["remaining"] for r in rows if r["type"] == "sale")
    col1, col2 = st.columns(2)
    col1.metric("We still have to pay suppliers", f"{we_owe:,.2f}")
    col2.metric("Customers still have to pay us", f"{they_owe:,.2f}")

    st.dataframe(
        to_table(rows, {"invoice_number": "Invoice no.", "partner": "Store", "type": "Type",
                        "date": "Date", "total_amount": "Total", "paid": "Paid",
                        "remaining": "Remaining", "payment_status": "Status"}),
        hide_index=True, use_container_width=True,
    )

    st.subheader("Record a payment")
    labels = {f"{r['invoice_number']} · {r['partner']} · remaining {r['remaining']:,.2f}": r
              for r in rows}
    choice = st.selectbox("Invoice", list(labels))
    inv = labels[choice]
    amount = st.number_input("Amount", min_value=0.01, max_value=float(inv["remaining"]),
                             value=float(inv["remaining"]), step=1.0, format="%.2f",
                             key=f"pay_amount_{inv['id']}")
    if st.button("Save payment", type="primary"):
        try:
            db.record_payment(inv["id"], amount)
        except ValueError as e:
            st.error(str(e))
        else:
            st.session_state["flash"] = f"Payment of {amount:,.2f} saved for invoice {inv['invoice_number']}."
            st.rerun()


# ---------------------------------------------------------------- Navigation

st.sidebar.title("🧾 Invoice Tracker")
page = st.sidebar.radio(
    "Go to", ["New Invoice", "Invoices", "Unpaid & Payments", "Partners", "Products & Stock"])

if page == "New Invoice":
    new_invoice_page()
elif page == "Invoices":
    invoices_page()
elif page == "Unpaid & Payments":
    payments_page()
elif page == "Partners":
    partners_page()
else:
    products_page()