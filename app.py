import os
import sqlite3
import uuid
import hmac
from urllib.parse import quote
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from flask import Flask, render_template, request, redirect, url_for, session, send_from_directory

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "apna-store-v12-secret-key")
DB_PATH = os.environ.get("DB_PATH", "/tmp/apna_store_v12.db")
UPLOAD_FOLDER = os.environ.get("UPLOAD_FOLDER", "/tmp/store_uploads_v12")
COMMISSION_RATE = float(os.environ.get("COMMISSION_RATE", "0.10"))
ADMIN_PIN = os.environ.get("ADMIN_PIN", "9999").strip()
UPI_ID = os.environ.get("UPI_ID", "apnastore@upi").strip()
UPI_PAYEE_NAME = os.environ.get("UPI_PAYEE_NAME", "Apna Store").strip()
ALLOWED_EXT = {"png", "jpg", "jpeg", "webp", "gif"}

PAYMENT_OPTIONS = [
    "UPI",
    "COD (Cash on Delivery)",
    "Net Banking",
    "Debit / Credit Card",
    "Extra (Wallet / Bank Transfer)",
]

TRACK_STAGES = [
    "Pending Payment Verification",
    "Confirmed & Paid",
    "Packed",
    "Shipped",
    "Delivered",
    "Cancelled",
]


def build_upi_link(amount_inr, note_text="Apna Store Order"):
    amt_str = f"{float(amount_inr):.2f}"
    return f"upi://pay?pa={quote(UPI_ID)}&pn={quote(UPI_PAYEE_NAME)}&am={amt_str}&cu=INR&tn={quote(note_text[:50])}"


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXT


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT NOT NULL,
            name TEXT NOT NULL,
            shop_name TEXT,
            phone TEXT NOT NULL UNIQUE,
            city_or_address TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            vendor_status TEXT NOT NULL DEFAULT 'approved',
            cod_enabled INTEGER NOT NULL DEFAULT 1
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vendor_id INTEGER,
            vendor_name TEXT NOT NULL,
            vendor_phone TEXT NOT NULL,
            product_name TEXT NOT NULL,
            category TEXT NOT NULL,
            price REAL NOT NULL,
            image_url TEXT NOT NULL,
            cod_allowed INTEGER NOT NULL DEFAULT 1
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tracking_id TEXT NOT NULL,
            buyer_id INTEGER,
            buyer_name TEXT NOT NULL,
            buyer_phone TEXT NOT NULL,
            buyer_address TEXT NOT NULL,
            product_id INTEGER NOT NULL,
            product_name TEXT NOT NULL,
            vendor_name TEXT NOT NULL,
            qty INTEGER NOT NULL,
            total_amount REAL NOT NULL,
            advance_paid REAL NOT NULL,
            commission_amount REAL NOT NULL,
            vendor_earning REAL NOT NULL,
            payment_method TEXT NOT NULL,
            payment_ref TEXT NOT NULL,
            payment_status TEXT NOT NULL,
            order_status TEXT NOT NULL DEFAULT 'Pending Payment Verification'
        )
    """)
    if cur.execute("SELECT COUNT(*) FROM users WHERE role = 'vendor'").fetchone()[0] == 0:
        sample_vendors = [
            ("vendor", "Ramesh Sharma", "Jaipur Craft Hub", "9829000001", "Jaipur", generate_password_hash("seller123"), "approved", 1),
            ("vendor", "Suresh Jat", "Rajasthan Agro Mart", "9829000002", "Sikar", generate_password_hash("seller123"), "approved", 1),
            ("vendor", "Vikram Singh", "Desi Tech & Gears", "9829000003", "Jodhpur", generate_password_hash("seller123"), "approved", 0),
        ]
        cur.executemany(
            "INSERT INTO users (role, name, shop_name, phone, city_or_address, password_hash, vendor_status, cod_enabled) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            sample_vendors,
        )
    if cur.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO products (vendor_id, vendor_name, vendor_phone, product_name, category, price, image_url, cod_allowed) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, "Jaipur Craft Hub", "9829000001", "Handcrafted Kurta Set", "Fashion", 1200.0, "https://images.unsplash.com/photo-1610030469983-98e550d6193c?auto=format&fit=crop&w=600&q=70", 1),
                (2, "Rajasthan Agro Mart", "9829000002", "Pure Desi Ghee (1L)", "Grocery", 850.0, "https://images.unsplash.com/photo-1589985270826-4b7bb135bc9d?auto=format&fit=crop&w=600&q=70", 1),
                (3, "Desi Tech & Gears", "9829000003", "Wireless Earbuds Pro", "Electronics", 1500.0, "https://images.unsplash.com/photo-1590658268037-6bf12165a8df?auto=format&fit=crop&w=600&q=70", 0),
            ],
        )
    conn.commit()
    conn.close()


def is_cod_allowed_for_product(conn, prod):
    if not prod or int(prod["cod_allowed"] or 0) != 1:
        return False
    vendor = conn.execute("SELECT cod_enabled, vendor_status FROM users WHERE shop_name = ? AND role = 'vendor'", (prod["vendor_name"],)).fetchone()
    if vendor:
        if vendor["vendor_status"] != "approved" or int(vendor["cod_enabled"] or 0) != 1:
            return False
    return True


def get_cart_items(conn):
    cart = session.get("cart", {})
    items, cart_total, cart_count, all_cod_ok = [], 0.0, 0, True
    for pid_str, qty in list(cart.items()):
        try:
            pid, q = int(pid_str), int(qty)
        except ValueError:
            continue
        if q <= 0:
            continue
        prod = conn.execute("SELECT * FROM products WHERE id = ?", (pid,)).fetchone()
        if prod:
            line_total = round(float(prod["price"]) * q, 2)
            cod_ok = is_cod_allowed_for_product(conn, prod)
            if not cod_ok:
                all_cod_ok = False
            items.append({
                "id": prod["id"], "product_name": prod["product_name"], "vendor_name": prod["vendor_name"],
                "vendor_phone": prod["vendor_phone"], "category": prod["category"], "price": float(prod["price"]),
                "image_url": prod["image_url"], "qty": q, "line_total": line_total, "cod_ok": cod_ok,
            })
            cart_total = round(cart_total + line_total, 2)
            cart_count += q
    if not items:
        all_cod_ok = False
    return items, cart_total, cart_count, all_cod_ok


def insert_order_rows(conn, buyer_id, buyer_name, buyer_phone, buyer_address, payment_method, extra_note, rows):
    is_cod = payment_method.startswith("COD")
    trk_id = f"TRK-{uuid.uuid4().hex[:8].upper()}"
    ref_code = ("COD-" if is_cod else "UPI-WAIT-") + uuid.uuid4().hex[:8].upper()
    method_label = f"{payment_method} ({extra_note})" if extra_note else payment_method
    pay_status = "COD - Pay on Delivery" if is_cod else "Pending UPI Verification"
    ord_status = "Confirmed (COD)" if is_cod else "Pending Payment Verification"
    created_ids = []

    for row in rows:
        total_amount = round(float(row["price"]) * int(row["qty"]), 2)
        advance_paid = 0.0
        commission_amount = round(total_amount * COMMISSION_RATE, 2)
        vendor_earning = round(total_amount - commission_amount, 2)
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO orders (
                tracking_id, buyer_id, buyer_name, buyer_phone, buyer_address, product_id, product_name,
                vendor_name, qty, total_amount, advance_paid, commission_amount,
                vendor_earning, payment_method, payment_ref, payment_status, order_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            trk_id, buyer_id, buyer_name, buyer_phone, buyer_address, row["id"], row["product_name"],
            row["vendor_name"], int(row["qty"]), total_amount, advance_paid, commission_amount,
            vendor_earning, method_label, ref_code, pay_status, ord_status,
        ))
        created_ids.append(cur.lastrowid)
    return trk_id, created_ids


init_db()


@app.route("/uploads/<filename>")
def uploaded_file(filename):
    return send_from_directory(UPLOAD_FOLDER, filename)


@app.route("/account/register", methods=["POST"])
def account_register():
    init_db()
    role = request.form.get("role", "customer").strip()
    if role not in ("customer", "vendor"):
        role = "customer"
    name = request.form.get("name", "").strip()
    shop_name = request.form.get("shop_name", "").strip()
    phone = request.form.get("phone", "").strip()
    city_or_address = request.form.get("city_or_address", "").strip()
    password = request.form.get("password", "").strip()
    if not name or not phone or not password:
        return redirect(url_for("index", tab="account", auth_err="missing"))
    if role == "vendor" and not shop_name:
        shop_name = f"{name} Store"
    conn = get_db()
    if conn.execute("SELECT id FROM users WHERE phone = ?", (phone,)).fetchone():
        conn.close()
        return redirect(url_for("index", tab="account", auth_err="exists"))
    v_status = "pending" if role == "vendor" else "approved"
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO users (role, name, shop_name, phone, city_or_address, password_hash, vendor_status, cod_enabled) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
        (role, name, shop_name if role == "vendor" else None, phone, city_or_address or "India", generate_password_hash(password), v_status),
    )
    user_id = cur.lastrowid
    conn.commit()
    conn.close()
    session.update({
        "user_id": user_id, "user_role": role, "user_name": name,
        "shop_name": shop_name if role == "vendor" else "",
        "user_phone": phone, "user_addr": city_or_address or "India",
        "vendor_status": v_status, "cod_enabled": 1,
    })
    return redirect(url_for("index", tab="vendor" if role == "vendor" else "store"))


@app.route("/account/login", methods=["POST"])
def account_login():
    init_db()
    phone = request.form.get("phone", "").strip()
    password = request.form.get("password", "").strip()
    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE phone = ?", (phone,)).fetchone()
    conn.close()
    if user and check_password_hash(user["password_hash"], password):
        session.update({
            "user_id": user["id"], "user_role": user["role"], "user_name": user["name"],
            "shop_name": user["shop_name"] or "", "user_phone": user["phone"],
            "user_addr": user["city_or_address"], "vendor_status": user["vendor_status"],
            "cod_enabled": int(user["cod_enabled"] or 0),
        })
        return redirect(url_for("index", tab="vendor" if user["role"] == "vendor" else "store"))
    return redirect(url_for("index", tab="account", auth_err="invalid"))


@app.route("/account/logout", methods=["POST"])
def account_logout():
    for k in ("user_id", "user_role", "user_name", "shop_name", "user_phone", "user_addr", "vendor_status", "cod_enabled", "admin_unlocked", "direct_buy", "pending_order_ids"):
        session.pop(k, None)
    return redirect(url_for("index"))


@app.route("/admin/unlock", methods=["POST"])
def admin_unlock():
    pin = request.form.get("pin", "").strip()
    if hmac.compare_digest(pin, ADMIN_PIN):
        session["admin_unlocked"] = True
        return redirect(url_for("index", tab="admin"))
    return redirect(url_for("index", tab="admin", pin_err="1"))


@app.route("/admin/shopkeeper/add", methods=["POST"])
def admin_add_shopkeeper():
    if not session.get("admin_unlocked"):
        return redirect(url_for("index", tab="admin"))
    init_db()
    name = request.form.get("owner_name", "").strip()
    shop_name = request.form.get("shop_name", "").strip()
    phone = request.form.get("phone", "").strip()
    city = request.form.get("city", "").strip() or "India"
    password = request.form.get("password", "").strip() or "seller123"
    cod_enabled = 1 if request.form.get("cod_enabled") == "1" else 0
    if name and shop_name and phone:
        conn = get_db()
        if not conn.execute("SELECT id FROM users WHERE phone = ?", (phone,)).fetchone():
            conn.execute(
                "INSERT INTO users (role, name, shop_name, phone, city_or_address, password_hash, vendor_status, cod_enabled) VALUES ('vendor', ?, ?, ?, ?, ?, 'approved', ?)",
                (name, shop_name, phone, city, generate_password_hash(password), cod_enabled),
            )
            conn.commit()
        conn.close()
    return redirect(url_for("index", tab="admin"))


@app.route("/admin/shopkeeper/action", methods=["POST"])
def admin_shopkeeper_action():
    if not session.get("admin_unlocked"):
        return redirect(url_for("index", tab="admin"))
    init_db()
    try:
        uid = int(request.form.get("user_id", "").strip())
    except ValueError:
        return redirect(url_for("index", tab="admin"))
    action = request.form.get("action", "").strip()
    conn = get_db()
    if action == "approve":
        conn.execute("UPDATE users SET vendor_status = 'approved' WHERE id = ? AND role = 'vendor'", (uid,))
    elif action == "reject":
        conn.execute("UPDATE users SET vendor_status = 'rejected' WHERE id = ? AND role = 'vendor'", (uid,))
    elif action == "toggle_cod":
        row = conn.execute("SELECT cod_enabled FROM users WHERE id = ? AND role = 'vendor'", (uid,)).fetchone()
        if row:
            conn.execute("UPDATE users SET cod_enabled = ? WHERE id = ? AND role = 'vendor'", (0 if int(row["cod_enabled"] or 0) == 1 else 1, uid))
    elif action == "delete":
        row = conn.execute("SELECT shop_name FROM users WHERE id = ? AND role = 'vendor'", (uid,)).fetchone()
        if row and row["shop_name"]:
            conn.execute("DELETE FROM products WHERE vendor_name = ?", (row["shop_name"],))
        conn.execute("DELETE FROM users WHERE id = ? AND role = 'vendor'", (uid,))
    conn.commit()
    conn.close()
    return redirect(url_for("index", tab="admin"))


@app.route("/vendor/cod-toggle", methods=["POST"])
def vendor_cod_toggle():
    if session.get("user_role") != "vendor" or not session.get("user_id"):
        return redirect(url_for("index", tab="account"))
    init_db()
    cod_val = 1 if request.form.get("cod_enabled") == "1" else 0
    conn = get_db()
    conn.execute("UPDATE users SET cod_enabled = ? WHERE id = ?", (cod_val, session.get("user_id")))
    conn.commit()
    conn.close()
    session["cod_enabled"] = cod_val
    return redirect(url_for("index", tab="vendor"))


@app.route("/vendor/product/cod-toggle", methods=["POST"])
def vendor_product_cod_toggle():
    if session.get("user_role") != "vendor" or not session.get("shop_name"):
        return redirect(url_for("index", tab="account"))
    init_db()
    try:
        pid = int(request.form.get("product_id", ""))
    except ValueError:
        return redirect(url_for("index", tab="vendor"))
    conn = get_db()
    prod = conn.execute("SELECT id, cod_allowed FROM products WHERE id = ? AND vendor_name = ?", (pid, session.get("shop_name"))).fetchone()
    if prod:
        conn.execute("UPDATE products SET cod_allowed = ? WHERE id = ?", (0 if int(prod["cod_allowed"] or 0) == 1 else 1, pid))
        conn.commit()
    conn.close()
    return redirect(url_for("index", tab="vendor"))


@app.route("/order/submit-utr", methods=["POST"])
def order_submit_utr():
    utr = request.form.get("utr_ref", "").strip()
    ids_raw = request.form.get("order_ids", "").strip()
    if not utr or not ids_raw:
        return redirect(url_for("index", tab="store"))
    valid_ids = []
    for x in ids_raw.split(","):
        try:
            valid_ids.append(int(x.strip()))
        except ValueError:
            pass
    if valid_ids:
        init_db()
        conn = get_db()
        for oid in valid_ids:
            conn.execute(
                "UPDATE orders SET payment_ref = ?, payment_status = 'Paid - Awaiting Confirmation', order_status = 'Paid - Awaiting Confirmation' WHERE id = ?",
                (utr[:40], oid),
            )
        conn.commit()
        conn.close()
        session.pop("pending_order_ids", None)
    return redirect(url_for("index", tab="store"))


@app.route("/order/manage", methods=["POST"])
def order_manage():
    is_admin = bool(session.get("admin_unlocked"))
    is_vendor = session.get("user_role") == "vendor" and bool(session.get("shop_name"))
    if not (is_admin or is_vendor):
        return redirect(url_for("index", tab="store"))
    try:
        oid = int(request.form.get("order_id", "").strip())
    except ValueError:
        return redirect(url_for("index", tab="admin" if is_admin else "vendor"))
    action = request.form.get("action", "").strip()
    init_db()
    conn = get_db()
    row = conn.execute("SELECT * FROM orders WHERE id = ?", (oid,)).fetchone()
    if row and (is_admin or row["vendor_name"] == session.get("shop_name")):
        if action == "verify_payment":
            conn.execute(
                "UPDATE orders SET advance_paid = total_amount, payment_status = 'Confirmed & Paid', order_status = 'Confirmed & Paid' WHERE id = ?",
                (oid,),
            )
        elif action in ("Packed", "Shipped", "Delivered", "Cancelled"):
            if action == "Delivered" and not row["payment_status"].startswith("COD"):
                conn.execute("UPDATE orders SET advance_paid = total_amount, payment_status = 'Confirmed & Paid', order_status = ? WHERE id = ?", (action, oid))
            else:
                conn.execute("UPDATE orders SET order_status = ? WHERE id = ?", (action, oid))
        conn.commit()
    conn.close()
    return redirect(url_for("index", tab="admin" if is_admin else "vendor"))


@app.route("/", methods=["GET"])
def index():
    init_db()
    tab = request.args.get("tab", "store")
    if tab not in ("store", "account", "vendor", "admin"):
        tab = "store"

    user_id = session.get("user_id")
    user_role = session.get("user_role", "")
    user_name = session.get("user_name", "")
    shop_name = session.get("shop_name", "")
    user_phone = session.get("user_phone", "")
    user_addr = session.get("user_addr", "")
    admin_ok = bool(session.get("admin_unlocked"))
    track_q = request.args.get("track", "").strip()

    conn = get_db()
    vendor_status = session.get("vendor_status", "approved")
    cod_enabled = int(session.get("cod_enabled", 1))
    if user_id:
        u_row = conn.execute("SELECT vendor_status, cod_enabled FROM users WHERE id = ?", (user_id,)).fetchone()
        if u_row:
            vendor_status = u_row["vendor_status"]
            cod_enabled = int(u_row["cod_enabled"] or 0)

    rejected_shops = [r["shop_name"] for r in conn.execute("SELECT shop_name FROM users WHERE role = 'vendor' AND vendor_status = 'rejected' AND shop_name IS NOT NULL").fetchall()]
    products = [p for p in conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall() if p["vendor_name"] not in rejected_shops]

    direct_item = None
    db_data = session.get("direct_buy")
    if db_data:
        prod = conn.execute("SELECT * FROM products WHERE id = ?", (db_data.get("product_id"),)).fetchone()
        if prod and prod["vendor_name"] not in rejected_shops:
            q = max(1, int(db_data.get("qty", 1)))
            tot = round(float(prod["price"]) * q, 2)
            direct_item = {
                "id": prod["id"], "product_name": prod["product_name"], "vendor_name": prod["vendor_name"],
                "price": float(prod["price"]), "image_url": prod["image_url"], "qty": q, "total": tot,
                "cod_ok": is_cod_allowed_for_product(conn, prod),
                "upi_link": build_upi_link(tot, f"Buy Now: {prod['product_name']}"),
            }

    pending_orders = []
    p_ids = session.get("pending_order_ids") or []
    if p_ids:
        placeholders = ",".join("?" for _ in p_ids)
        pending_orders = conn.execute(f"SELECT * FROM orders WHERE id IN ({placeholders}) ORDER BY id ASC", p_ids).fetchall()

    tracked_orders = []
    if track_q:
        tracked_orders = conn.execute(
            "SELECT * FROM orders WHERE tracking_id LIKE ? OR buyer_phone LIKE ? ORDER BY id DESC",
            (f"%{track_q}%", f"%{track_q}%"),
        ).fetchall()

    my_orders = []
    if user_phone:
        my_orders = conn.execute("SELECT * FROM orders WHERE buyer_phone = ? ORDER BY id DESC", (user_phone,)).fetchall()

    vendor_products, vendor_orders = [], []
    if user_role == "vendor" and shop_name:
        vendor_products = conn.execute("SELECT * FROM products WHERE vendor_name = ? ORDER BY id DESC", (shop_name,)).fetchall()
        vendor_orders = conn.execute("SELECT * FROM orders WHERE vendor_name = ? ORDER BY id DESC", (shop_name,)).fetchall()

    vendors_list, all_orders = [], []
    totals = {"total_sales": 0.0, "total_advance": 0.0, "total_commission": 0.0, "total_vendor_payout": 0.0}
    if admin_ok:
        vendors_list = conn.execute("SELECT id, name, shop_name, phone, city_or_address, vendor_status, cod_enabled FROM users WHERE role = 'vendor' ORDER BY id DESC").fetchall()
        all_orders = conn.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
        totals = conn.execute("""
            SELECT COALESCE(SUM(total_amount), 0) AS total_sales, COALESCE(SUM(advance_paid), 0) AS total_advance,
                   COALESCE(SUM(commission_amount), 0) AS total_commission, COALESCE(SUM(vendor_earning), 0) AS total_vendor_payout
            FROM orders
        """).fetchone()

    cart_items, cart_total, cart_count, all_cart_cod_ok = get_cart_items(conn)
    conn.close()

    return render_template(
        "index.html", tab=tab, user_id=user_id, user_role=user_role, user_name=user_name, shop_name=shop_name,
        user_phone=user_phone, user_addr=user_addr, vendor_status=vendor_status, cod_enabled=cod_enabled,
        admin_ok=admin_ok, auth_err=request.args.get("auth_err", ""), pin_err=request.args.get("pin_err", ""),
        products=products, direct_item=direct_item,
        cart_upi_link=build_upi_link(cart_total, "Apna Store Cart Order"),
        all_cart_cod_ok=all_cart_cod_ok, pending_orders=pending_orders,
        pending_ids_csv=",".join(str(r["id"]) for r in pending_orders),
        pending_total=round(sum(float(r["total_amount"]) for r in pending_orders), 2),
        pending_upi_link=build_upi_link(sum(float(r["total_amount"]) for r in pending_orders), "Confirm UPI Order"),
        track_q=track_q, tracked_orders=tracked_orders, track_stages=TRACK_STAGES,
        my_orders=my_orders, vendor_products=vendor_products, vendor_orders=vendor_orders,
        vendors_list=vendors_list, all_orders=all_orders, totals=totals,
        cart_items=cart_items, cart_total=cart_total, cart_count=cart_count,
        payment_options=PAYMENT_OPTIONS, upi_id=UPI_ID, commission_pct=int(round(COMMISSION_RATE * 100)),
    )


@app.route("/vendor/add-product", methods=["POST"])
def vendor_add_product():
    if session.get("user_role") != "vendor" or not session.get("shop_name"):
        return redirect(url_for("index", tab="account"))
    init_db()
    conn = get_db()
    u_row = conn.execute("SELECT vendor_status FROM users WHERE id = ?", (session.get("user_id"),)).fetchone()
    if u_row and u_row["vendor_status"] != "approved":
        conn.close()
        return redirect(url_for("index", tab="vendor"))
    product_name = request.form.get("product_name", "").strip()
    category = request.form.get("category", "General").strip() or "General"
    try:
        price = float(request.form.get("price", "0").strip())
    except ValueError:
        price = 0.0
    cod_allowed = 1 if request.form.get("cod_allowed") == "1" else 0
    image_url_input = request.form.get("image_url", "").strip()
    file = request.files.get("image_file")
    final_image = "https://images.unsplash.com/photo-1523275335684-37898b6baf30?auto=format&fit=crop&w=600&q=70"
    if file and file.filename and allowed_file(file.filename):
        ext = file.filename.rsplit(".", 1)[1].lower()
        safe_name = f"{uuid.uuid4().hex}_{secure_filename(file.filename.rsplit('.', 1)[0])}.{ext}"
        file.save(os.path.join(UPLOAD_FOLDER, safe_name))
        final_image = url_for("uploaded_file", filename=safe_name)
    elif image_url_input.startswith(("http://", "https://")):
        final_image = image_url_input
    if product_name and price > 0:
        conn.execute(
            "INSERT INTO products (vendor_id, vendor_name, vendor_phone, product_name, category, price, image_url, cod_allowed) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (session.get("user_id"), session.get("shop_name"), session.get("user_phone", ""), product_name, category, price, final_image, cod_allowed),
        )
        conn.commit()
    conn.close()
    return redirect(url_for("index", tab="vendor"))


@app.route("/buy-now/start", methods=["POST"])
def buy_now_start():
    try:
        pid = int(request.form.get("product_id", "").strip())
    except ValueError:
        return redirect(url_for("index", tab="store"))
    session["direct_buy"] = {"product_id": pid, "qty": 1}
    session.modified = True
    return redirect(url_for("index", tab="store") + "#direct-buy-box")


@app.route("/buy-now/qty", methods=["POST"])
def buy_now_qty():
    db_data = session.get("direct_buy")
    action = request.form.get("action", "").strip()
    if db_data:
        qty = max(1, int(db_data.get("qty", 1)))
        if action == "inc":
            db_data["qty"] = qty + 1
        elif action == "dec" and qty > 1:
            db_data["qty"] = qty - 1
        elif action == "cancel":
            session.pop("direct_buy", None)
            session.modified = True
            return redirect(url_for("index", tab="store"))
        session["direct_buy"] = db_data
        session.modified = True
    return redirect(url_for("index", tab="store") + "#direct-buy-box")


@app.route("/cart/add", methods=["POST"])
def cart_add():
    pid = str(request.form.get("product_id", "")).strip()
    if pid:
        cart = session.get("cart", {})
        cart[pid] = int(cart.get(pid, 0)) + 1
        session["cart"] = cart
        session.modified = True
    return redirect(url_for("index", tab="store"))


@app.route("/cart/update", methods=["POST"])
def cart_update():
    pid = str(request.form.get("product_id", "")).strip()
    action = request.form.get("action", "").strip()
    cart = session.get("cart", {})
    if pid in cart:
        qty = int(cart[pid])
        if action == "inc":
            cart[pid] = qty + 1
        elif action == "dec":
            if qty - 1 <= 0:
                del cart[pid]
            else:
                cart[pid] = qty - 1
        elif action == "remove":
            del cart[pid]
        session["cart"] = cart
        session.modified = True
    return redirect(url_for("index", tab="store"))


def process_checkout(source_mode):
    buyer_id = session.get("user_id")
    buyer_name = request.form.get("buyer_name", "").strip() or session.get("user_name") or "Customer"
    buyer_phone = request.form.get("buyer_phone", "").strip() or session.get("user_phone") or "0000000000"
    buyer_address = request.form.get("buyer_address", "").strip() or session.get("user_addr") or "Address not provided"
    payment_method = request.form.get("payment_method", "UPI").strip()
    extra_note = request.form.get("extra_note", "").strip()
    if payment_method not in ("UPI", "COD (Cash on Delivery)"):
        return redirect(url_for("index", tab="store"))
    session.update({"user_name": buyer_name, "user_phone": buyer_phone, "user_addr": buyer_address})
    init_db()
    conn = get_db()
    rows, cod_ok = [], True
    if source_mode == "direct":
        db_data = session.get("direct_buy")
        if db_data:
            prod = conn.execute("SELECT * FROM products WHERE id = ?", (db_data.get("product_id"),)).fetchone()
            if prod:
                cod_ok = is_cod_allowed_for_product(conn, prod)
                rows = [{"id": prod["id"], "product_name": prod["product_name"], "vendor_name": prod["vendor_name"], "price": float(prod["price"]), "qty": max(1, int(db_data.get("qty", 1)))}]
    else:
        rows, _, _, cod_ok = get_cart_items(conn)
    if not rows:
        conn.close()
        return redirect(url_for("index", tab="store"))
    if payment_method.startswith("COD") and not cod_ok:
        payment_method = "UPI"
    _, created_ids = insert_order_rows(conn, buyer_id, buyer_name, buyer_phone, buyer_address, payment_method, extra_note, rows)
    conn.commit()
    conn.close()
    if source_mode == "direct":
        session.pop("direct_buy", None)
    else:
        session["cart"] = {}
    session["pending_order_ids"] = created_ids if not payment_method.startswith("COD") else []
    session.modified = True
    return redirect(url_for("index", tab="store") + ("#upi-verify-box" if not payment_method.startswith("COD") else ""))


@app.route("/buy-now/pay", methods=["POST"])
def buy_now_pay():
    return process_checkout("direct")


@app.route("/checkout/pay", methods=["POST"])
def checkout_pay():
    return process_checkout("cart")


@app.route("/health")
def health():
    return "OK", 200
