
import sqlite3
from datetime import date

DB_PATH = "store.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS partners (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT NOT NULL UNIQUE,
    type    TEXT NOT NULL CHECK (type IN ('supplier', 'customer')),
    phone   TEXT,
    email   TEXT,
    address TEXT
);

CREATE TABLE IF NOT EXISTS products (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT NOT NULL UNIQUE,
    sku               TEXT UNIQUE,
    unit_price        REAL NOT NULL DEFAULT 0 CHECK (unit_price >= 0),
    quantity_in_stock INTEGER NOT NULL DEFAULT 0 CHECK (quantity_in_stock >= 0)
);

CREATE TABLE IF NOT EXISTS invoices (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    partner_id     INTEGER NOT NULL REFERENCES partners(id),
    invoice_number TEXT NOT NULL,
    type           TEXT NOT NULL CHECK (type IN ('purchase', 'sale')),
    date           TEXT NOT NULL,              -- format YYYY-MM-DD
    total_amount   REAL NOT NULL DEFAULT 0,
    payment_status TEXT NOT NULL DEFAULT 'Unpaid'
                   CHECK (payment_status IN ('Unpaid', 'Partially paid', 'Paid')),
    scan_path      TEXT,                       -- path to the scanned image
    UNIQUE (partner_id, invoice_number)        -- prevents duplicate invoices
);

CREATE TABLE IF NOT EXISTS invoice_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity   INTEGER NOT NULL CHECK (quantity > 0),
    unit_price REAL NOT NULL CHECK (unit_price >= 0)
);

CREATE TABLE IF NOT EXISTS payments (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    amount     REAL NOT NULL CHECK (amount > 0),
    date       TEXT NOT NULL
);
"""


# ---------------------------------------------------------------- connection

def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row           # rows behave like dicts
    conn.execute("PRAGMA foreign_keys = ON")  # SQLite needs this on every connection
    return conn


def init_db():
    with get_connection() as conn:
        conn.executescript(SCHEMA)


# ------------------------------------------------------------ partners/products

def add_partner(name, type_, phone=None, email=None, address=None):
    with get_connection() as conn:
        cur = conn.execute(
            "INSERT INTO partners (name, type, phone, email, address) VALUES (?, ?, ?, ?, ?)",
            (name, type_, phone, email, address),
        )
        return cur.lastrowid


def add_product(name, sku=None, unit_price=0.0, quantity_in_stock=0):
    with get_connection() as conn:
        cur = conn.execute(
            "INSERT INTO products (name, sku, unit_price, quantity_in_stock) VALUES (?, ?, ?, ?)",
            (name, sku, unit_price, quantity_in_stock),
        )
        return cur.lastrowid


def get_partners(type_=None):
    with get_connection() as conn:
        if type_:
            return conn.execute("SELECT * FROM partners WHERE type = ? ORDER BY name", (type_,)).fetchall()
        return conn.execute("SELECT * FROM partners ORDER BY name").fetchall()


def get_products():
    with get_connection() as conn:
        return conn.execute("SELECT * FROM products ORDER BY name").fetchall()


# ------------------------------------------------------------------- invoices

def create_invoice(partner_id, invoice_number, type_, invoice_date, items, scan_path=None):
    """
    Save an invoice, its items, and update stock, all in ONE transaction.
    If anything fails, nothing is saved.

    items = [{"product_id": 1, "quantity": 10, "unit_price": 2.5}, ...]
    type_ = 'purchase' (stock goes up) or 'sale' (stock goes down)
    Returns the new invoice id.
    """
    if not items:
        raise ValueError("An invoice needs at least one item.")

    total = sum(i["quantity"] * i["unit_price"] for i in items)

    conn = get_connection()
    try:
        with conn:  # commits on success, rolls back on any exception
            cur = conn.execute(
                """INSERT INTO invoices
                   (partner_id, invoice_number, type, date, total_amount, scan_path)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (partner_id, invoice_number, type_, invoice_date, round(total, 2), scan_path),
            )
            invoice_id = cur.lastrowid

            for item in items:
                conn.execute(
                    """INSERT INTO invoice_items (invoice_id, product_id, quantity, unit_price)
                       VALUES (?, ?, ?, ?)""",
                    (invoice_id, item["product_id"], item["quantity"], item["unit_price"]),
                )

                if type_ == "purchase":
                    conn.execute(
                        "UPDATE products SET quantity_in_stock = quantity_in_stock + ? WHERE id = ?",
                        (item["quantity"], item["product_id"]),
                    )
                else:  # sale
                    stock = conn.execute(
                        "SELECT name, quantity_in_stock FROM products WHERE id = ?",
                        (item["product_id"],),
                    ).fetchone()
                    if stock["quantity_in_stock"] < item["quantity"]:
                        raise ValueError(
                            f"Not enough stock for '{stock['name']}': "
                            f"{stock['quantity_in_stock']} available, {item['quantity']} requested."
                        )
                    conn.execute(
                        "UPDATE products SET quantity_in_stock = quantity_in_stock - ? WHERE id = ?",
                        (item["quantity"], item["product_id"]),
                    )
        return invoice_id
    except sqlite3.IntegrityError as e:
        if "invoices.partner_id" in str(e) or "UNIQUE" in str(e):
            raise ValueError("This invoice number already exists for this partner.") from e
        raise
    finally:
        conn.close()


def record_payment(invoice_id, amount, payment_date=None):
    """Add a payment and update the invoice's payment status automatically."""
    payment_date = payment_date or date.today().isoformat()
    conn = get_connection()
    try:
        with conn:
            inv = conn.execute(
                "SELECT total_amount FROM invoices WHERE id = ?", (invoice_id,)
            ).fetchone()
            if inv is None:
                raise ValueError("Invoice not found.")

            paid = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) AS paid FROM payments WHERE invoice_id = ?",
                (invoice_id,),
            ).fetchone()["paid"]

            if paid + amount > inv["total_amount"] + 0.005:
                raise ValueError(
                    f"Payment too high. Remaining balance is {inv['total_amount'] - paid:.2f}."
                )

            conn.execute(
                "INSERT INTO payments (invoice_id, amount, date) VALUES (?, ?, ?)",
                (invoice_id, amount, payment_date),
            )

            new_paid = paid + amount
            if new_paid >= inv["total_amount"] - 0.005:
                status = "Paid"
            elif new_paid > 0:
                status = "Partially paid"
            else:
                status = "Unpaid"
            conn.execute("UPDATE invoices SET payment_status = ? WHERE id = ?", (status, invoice_id))
    finally:
        conn.close()


# -------------------------------------------------------------------- reports

def get_unpaid_invoices():
    """Invoices that are not fully paid, with the remaining balance."""
    with get_connection() as conn:
        return conn.execute(
            """
            SELECT i.id, i.invoice_number, p.name AS partner, i.type, i.date,
                   i.total_amount,
                   COALESCE(SUM(pay.amount), 0)                    AS paid,
                   i.total_amount - COALESCE(SUM(pay.amount), 0)   AS remaining,
                   i.payment_status
            FROM invoices i
            JOIN partners p ON p.id = i.partner_id
            LEFT JOIN payments pay ON pay.invoice_id = i.id
            WHERE i.payment_status != 'Paid'
            GROUP BY i.id
            ORDER BY i.date
            """
        ).fetchall()


def get_stock():
    with get_connection() as conn:
        return conn.execute(
            "SELECT name, sku, unit_price, quantity_in_stock FROM products ORDER BY name"
        ).fetchall()


def get_invoices(partner_id=None, status=None):
    query = """
        SELECT i.*, p.name AS partner
        FROM invoices i JOIN partners p ON p.id = i.partner_id
        WHERE 1 = 1
    """
    params = []
    if partner_id:
        query += " AND i.partner_id = ?"
        params.append(partner_id)
    if status:
        query += " AND i.payment_status = ?"
        params.append(status)
    query += " ORDER BY i.date DESC"
    with get_connection() as conn:
        return conn.execute(query, params).fetchall()


def get_invoice_items(invoice_id):
    with get_connection() as conn:
        return conn.execute(
            """SELECT pr.name, it.quantity, it.unit_price, it.quantity * it.unit_price AS line_total
               FROM invoice_items it JOIN products pr ON pr.id = it.product_id
               WHERE it.invoice_id = ?""",
            (invoice_id,),
        ).fetchall()


# ---------------------------------------------------------------- sample data

def load_sample_data():
    """Insert a few test rows. Safe to run only on an empty database."""
    if get_partners():
        print("Database already has data, skipping sample data.")
        return

    supplier = add_partner("Fresh Wholesale Ltd", "supplier", phone="0400 000 001")
    supplier2 = add_partner("Metro Supplies", "supplier", phone="0400 000 002")
    customer = add_partner("Corner Mini Mart", "customer", phone="0400 000 003")

    milk = add_product("Milk 1L", "MLK-001", 1.80)
    bread = add_product("Bread Loaf", "BRD-001", 2.50)
    rice = add_product("Rice 5kg", "RIC-005", 9.00)
    oil = add_product("Olive Oil 1L", "OIL-001", 12.00)
    add_product("Coca Cola 1L", "COC-001", 2.20)

    # Purchase: stock goes up
    inv1 = create_invoice(supplier, "FW-1001", "purchase", "2026-11-10", [
        {"product_id": milk, "quantity": 100, "unit_price": 1.20},
        {"product_id": bread, "quantity": 50, "unit_price": 1.60},
    ])
    inv2 = create_invoice(supplier2, "MS-554", "purchase", "2026-11-12", [
        {"product_id": rice, "quantity": 40, "unit_price": 6.50},
        {"product_id": oil, "quantity": 20, "unit_price": 8.00},
    ])

    # Sale: stock goes down
    inv3 = create_invoice(customer, "S-0001", "sale", "2026-11-15", [
        {"product_id": milk, "quantity": 30, "unit_price": 1.80},
        {"product_id": rice, "quantity": 10, "unit_price": 9.00},
    ])

    record_payment(inv1, 200.00)   # invoice total is 200 -> becomes "Paid"
    record_payment(inv2, 100.00)   # invoice total is 420 -> "Partially paid"
    # inv3 has no payment -> stays "Unpaid"
    print("Sample data loaded.")


# ----------------------------------------------------------------- quick test

if __name__ == "__main__":
    init_db()
    load_sample_data()

    print("\n--- Stock ---")
    for r in get_stock():
        print(f"{r['name']:<15} {r['quantity_in_stock']:>5}")

    print("\n--- Unpaid / partially paid invoices ---")
    for r in get_unpaid_invoices():
        print(f"{r['invoice_number']:<10} {r['partner']:<22} "
              f"total {r['total_amount']:>8.2f}  remaining {r['remaining']:>8.2f}  [{r['payment_status']}]")