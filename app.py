import sqlite3
import json
import os
import hashlib
from datetime import datetime
from werkzeug.utils import secure_filename
from flask import Flask, render_template, request, jsonify, session

app = Flask(__name__, template_folder="templates", static_folder="static")
app.secret_key = os.urandom(24)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "marketplace.db")
UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

MARKETPLACE_POLICIES = {
    "returns_and_exchanges": {
        "title": "30-Day Free Returns & Size Exchanges",
        "window_days": 30,
        "free_size_exchanges": True,
        "summary": "If your shoe or apparel size does not fit, exchange it for free within 30 days. No restocking fees.",
        "conditions": [
            "Items must be unworn, undamaged, with original tags and packaging intact.",
            "Footwear must be tested indoors on clean surfaces.",
            "Free size exchanges: courier collects the wrong size and delivers your requested replacement."
        ],
        "refund_timeline": "Refunds are processed within 3-5 business days after inspection to your original payment method or mobile money."
    },
    "shipping_and_delivery": {
        "title": "Shipping & Delivery Timelines",
        "free_shipping_threshold": 50.00,
        "standard_fee": 5.00,
        "currency": "USD",
        "timelines": {
            "metro_local": "1 to 3 business days",
            "regional_cross_border": "3 to 6 business days"
        },
        "dispatch_guarantee": "All verified sellers are contracted to dispatch orders within 24 to 48 business hours with live package tracking."
    },
    "payment_and_cod": {
        "title": "Payment & Cash on Delivery Protection",
        "methods": ["Cash on Delivery (COD)", "Mobile Money (M-Pesa, MTN MoMo)", "Debit/Credit Card (Visa, Mastercard)"],
        "cod_inspection_rule": "With Cash on Delivery, customers are allowed to inspect the sealed parcel with the courier before handing over physical payment."
    },
    "buyer_protection": {
        "title": "100% Buyer Protection & Authenticity Guarantee",
        "guarantee": "All independent merchants on Mercado undergo business identity verification. If you receive a damaged, defective, or incorrect item, you are entitled to an immediate 100% refund or free replacement."
    }
}

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def hash_pw(password):
    return hashlib.sha256(password.encode("utf-8")).hexdigest()

def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS

def init_db():
    with get_db() as conn:
        cursor = conn.cursor()
        
        # 1. Registered Sellers
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS sellers (
            id TEXT PRIMARY KEY,
            store_name TEXT NOT NULL,
            owner_name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            location TEXT NOT NULL,
            dispatch_time TEXT DEFAULT 'Ships within 24-48 hours',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # Migration: ensure credibility and dispatch columns exist
        cursor.execute("PRAGMA table_info(sellers)")
        seller_cols = [c[1] for c in cursor.fetchall()]
        if "dispatch_time" not in seller_cols:
            cursor.execute("ALTER TABLE sellers ADD COLUMN dispatch_time TEXT DEFAULT 'Ships within 24-48 hours'")
        if "status" not in seller_cols:
            cursor.execute("ALTER TABLE sellers ADD COLUMN status TEXT DEFAULT 'pending_approval'")
            # Automatically verify pre-existing sellers so existing catalog remains intact
            cursor.execute("UPDATE sellers SET status = 'verified' WHERE status IS NULL OR status = 'pending_approval'")
        if "business_type" not in seller_cols:
            cursor.execute("ALTER TABLE sellers ADD COLUMN business_type TEXT DEFAULT 'Independent Retailer'")
        if "id_doc_number" not in seller_cols:
            cursor.execute("ALTER TABLE sellers ADD COLUMN id_doc_number TEXT")
        if "phone_number" not in seller_cols:
            cursor.execute("ALTER TABLE sellers ADD COLUMN phone_number TEXT")
        if "admin_notes" not in seller_cols:
            cursor.execute("ALTER TABLE sellers ADD COLUMN admin_notes TEXT")
        if "verified_at" not in seller_cols:
            cursor.execute("ALTER TABLE sellers ADD COLUMN verified_at TIMESTAMP")
            cursor.execute("UPDATE sellers SET verified_at = CURRENT_TIMESTAMP WHERE status = 'verified'")

        # 2. Listed Products
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id TEXT PRIMARY KEY,
            seller_id TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT,
            price REAL NOT NULL,
            category TEXT NOT NULL,
            image_url TEXT,
            stock INTEGER NOT NULL DEFAULT 0,
            sizes_json TEXT DEFAULT '[]',
            colors_json TEXT DEFAULT '[]',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (seller_id) REFERENCES sellers (id) ON DELETE CASCADE
        )
        """)

        # 3. Orders / Transactions
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY,
            customer_name TEXT NOT NULL,
            customer_email TEXT NOT NULL,
            customer_phone TEXT,
            delivery_address TEXT NOT NULL,
            total_amount REAL NOT NULL,
            payment_method TEXT DEFAULT 'Cash on Delivery',
            status TEXT DEFAULT 'Confirmed',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # 4. Order Line Items
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL,
            product_id TEXT NOT NULL,
            seller_id TEXT NOT NULL,
            title TEXT NOT NULL,
            price REAL NOT NULL,
            size TEXT,
            color TEXT,
            qty INTEGER NOT NULL,
            FOREIGN KEY (order_id) REFERENCES orders (id) ON DELETE CASCADE,
            FOREIGN KEY (seller_id) REFERENCES sellers (id)
        )
        """)

        # 5. Verified Product Reviews
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id TEXT NOT NULL,
            author_name TEXT NOT NULL,
            rating INTEGER NOT NULL,
            comment TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (product_id) REFERENCES products (id) ON DELETE CASCADE
        )
        """)

        # 6. Customer Demand Signals (Market Opportunity Intelligence)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS demand_signals (
            id TEXT PRIMARY KEY,
            query TEXT NOT NULL,
            category TEXT,
            source TEXT DEFAULT 'search_bar',
            match_count INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # Seed initial market demand signals if empty so sellers immediately get intelligent restock insights
        cursor.execute("SELECT COUNT(*) as count FROM demand_signals")
        if cursor.fetchone()["count"] == 0:
            sample_signals = [
                ("sig-101", "Puma Suede Classic", "Footwear", "ai_chat", 0),
                ("sig-102", "Puma Suede", "Footwear", "search_bar", 0),
                ("sig-103", "Puma sneakers black", "Footwear", "ai_chat", 0),
                ("sig-104", "Timberland Boots 6-inch", "Footwear", "search_bar", 0),
                ("sig-105", "Timberland boots brown", "Footwear", "ai_chat", 0),
                ("sig-106", "Chelsea boots leather", "Footwear", "search_bar", 0),
                ("sig-107", "Air Force-1 Size UK 10", "Footwear", "ai_chat", 1),
                ("sig-108", "Air Force-1 Black", "Footwear", "ai_chat", 1),
                ("sig-109", "Wireless noise cancelling headphones", "Electronics", "search_bar", 0),
                ("sig-110", "Smart Watch waterproof", "Electronics", "ai_chat", 0),
                ("sig-111", "Vintage oversized graphic hoodie", "Apparel", "search_bar", 0),
                ("sig-112", "Canvas laptop backpack", "Accessories", "search_bar", 0),
            ]
            cursor.executemany("""
            INSERT INTO demand_signals (id, query, category, source, match_count)
            VALUES (?, ?, ?, ?, ?)
            """, sample_signals)

        conn.commit()

init_db()

# ==========================================
# PAGE ROUTES
# ==========================================

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/seller")
def seller_page():
    return render_template("seller.html")

@app.route("/store/<seller_id>")
def store_page(seller_id):
    return render_template("store.html", seller_id=seller_id)

@app.route("/api/policies", methods=["GET"])
def get_policies():
    return jsonify(MARKETPLACE_POLICIES)

# ==========================================
# FILE UPLOAD API
# ==========================================

@app.route("/api/upload", methods=["POST"])
def upload_file():
    if "image" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400

    file = request.files["image"]
    if file.filename == "":
        return jsonify({"error": "No file selected"}), 400

    if file and allowed_file(file.filename):
        ext = file.filename.rsplit(".", 1)[1].lower()
        unique_name = f"item_{int(datetime.now().timestamp() * 1000)}_{os.urandom(4).hex()}.{ext}"
        filepath = os.path.join(app.config["UPLOAD_FOLDER"], unique_name)
        file.save(filepath)

        file_url = f"/static/uploads/{unique_name}"
        return jsonify({"success": True, "url": file_url})

    return jsonify({"error": "File type not supported. Use JPG, PNG, or WebP."}), 400

# ==========================================
# SELLER AUTHENTICATION API
# ==========================================

@app.route("/api/seller/register", methods=["POST"])
def seller_register():
    data = request.json or {}
    store_name = data.get("store_name", "").strip()
    owner_name = data.get("owner_name", "").strip()
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")
    location = data.get("location", "").strip()
    dispatch_time = data.get("dispatch_time", "Ships within 24-48 hours").strip()
    business_type = data.get("business_type", "Independent Retailer").strip()
    id_doc_number = data.get("id_doc_number", "").strip()
    phone_number = data.get("phone_number", "").strip()

    if not store_name or not owner_name or not email or not password:
        return jsonify({"error": "All required fields must be filled"}), 400

    seller_id = f"seller-{int(datetime.now().timestamp() * 1000) % 1000000}"
    pw_hash = hash_pw(password)

    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO sellers (
                id, store_name, owner_name, email, password_hash, location, dispatch_time,
                status, business_type, id_doc_number, phone_number
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending_approval', ?, ?, ?)
            """, (seller_id, store_name, owner_name, email, pw_hash, location, dispatch_time,
                  business_type, id_doc_number, phone_number))
            conn.commit()

        session["seller_id"] = seller_id
        session["store_name"] = store_name
        return jsonify({
            "success": True, 
            "seller_id": seller_id, 
            "store_name": store_name,
            "status": "pending_approval"
        }), 201
    except sqlite3.IntegrityError:
        return jsonify({"error": "A store with this email already exists"}), 409
    except Exception as e:
        return jsonify({"error": f"Database error: {str(e)}"}), 500

@app.route("/api/seller/login", methods=["POST"])
def seller_login():
    data = request.json or {}
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")

    pw_hash = hash_pw(password)
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM sellers WHERE email = ? AND password_hash = ?", (email, pw_hash))
        seller = cursor.fetchone()

        if not seller:
            return jsonify({"error": "Invalid email or password"}), 401

        session["seller_id"] = seller["id"]
        session["store_name"] = seller["store_name"]

        return jsonify({
            "success": True,
            "seller_id": seller["id"],
            "store_name": seller["store_name"],
            "owner_name": seller["owner_name"],
            "email": seller["email"],
            "location": seller["location"],
            "status": seller["status"] if "status" in seller.keys() else "pending_approval",
            "business_type": seller["business_type"] if "business_type" in seller.keys() else "Independent Retailer",
            "dispatch_time": seller["dispatch_time"] if "dispatch_time" in seller.keys() else "Ships within 24-48 hours"
        })

@app.route("/api/seller/me", methods=["GET"])
def seller_me():
    seller_id = session.get("seller_id")
    if not seller_id:
        return jsonify({"authenticated": False})

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT id, store_name, owner_name, email, location, dispatch_time, 
               status, business_type, id_doc_number, phone_number, verified_at, admin_notes
        FROM sellers WHERE id = ?
        """, (seller_id,))
        seller = cursor.fetchone()
        if not seller:
            session.clear()
            return jsonify({"authenticated": False})

        return jsonify({"authenticated": True, "seller": dict(seller)})

@app.route("/api/seller/logout", methods=["POST"])
def seller_logout():
    session.clear()
    return jsonify({"success": True})

# ==========================================
# SELLER PORTAL MANAGEMENT API
# ==========================================

@app.route("/api/seller/products", methods=["GET"])
def seller_get_products():
    seller_id = session.get("seller_id")
    if not seller_id:
        return jsonify({"error": "Unauthorized"}), 401

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM products WHERE seller_id = ? ORDER BY created_at DESC", (seller_id,))
        rows = cursor.fetchall()
        products = []
        for r in rows:
            p = dict(r)
            p["sizes"] = json.loads(p.get("sizes_json") or "[]")
            p["colors"] = json.loads(p.get("colors_json") or "[]")
            products.append(p)

    return jsonify(products)

@app.route("/api/seller/products", methods=["POST"])
def seller_add_product():
    seller_id = session.get("seller_id")
    if not seller_id:
        return jsonify({"error": "Unauthorized. Please login first."}), 401

    data = request.json or {}
    title = data.get("title", "").strip()
    price = float(data.get("price", 0))
    category = data.get("category", "General").strip()
    image_url = data.get("image_url", "").strip()
    description = data.get("description", "").strip()
    stock = int(data.get("stock", 0))

    sizes = data.get("sizes", [])
    colors = data.get("colors", [])

    if not title or price <= 0:
        return jsonify({"error": "Valid product title and price are required"}), 400

    product_id = f"prod-{int(datetime.now().timestamp() * 1000) % 1000000}"

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO products (id, seller_id, title, description, price, category, image_url, stock, sizes_json, colors_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (product_id, seller_id, title, description, price, category, image_url, stock, json.dumps(sizes), json.dumps(colors)))
        conn.commit()

    return jsonify({"success": True, "product_id": product_id}), 201

@app.route("/api/seller/products/<product_id>", methods=["DELETE"])
def seller_delete_product(product_id):
    seller_id = session.get("seller_id")
    if not seller_id:
        return jsonify({"error": "Unauthorized"}), 401

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM products WHERE id = ? AND seller_id = ?", (product_id, seller_id))
        conn.commit()

    return jsonify({"success": True})

@app.route("/api/seller/orders", methods=["GET"])
def seller_get_orders():
    seller_id = session.get("seller_id")
    if not seller_id:
        return jsonify({"error": "Unauthorized"}), 401

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT oi.*, o.customer_name, o.customer_email, o.customer_phone, o.delivery_address, o.payment_method, o.status, o.created_at as order_date
        FROM order_items oi
        JOIN orders o ON oi.order_id = o.id
        WHERE oi.seller_id = ?
        ORDER BY o.created_at DESC
        """, (seller_id,))
        rows = [dict(r) for r in cursor.fetchall()]

    return jsonify(rows)

@app.route("/api/seller/stats", methods=["GET"])
def seller_get_stats():
    seller_id = session.get("seller_id")
    if not seller_id:
        return jsonify({"error": "Unauthorized"}), 401

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as prod_count, COALESCE(SUM(stock), 0) as total_stock FROM products WHERE seller_id = ?", (seller_id,))
        prod_stats = cursor.fetchone()

        cursor.execute("""
        SELECT COUNT(DISTINCT order_id) as order_count, COALESCE(SUM(price * qty), 0) as total_revenue
        FROM order_items
        WHERE seller_id = ?
        """, (seller_id,))
        sales_stats = cursor.fetchone()

    return jsonify({
        "products_count": prod_stats["prod_count"],
        "total_stock": prod_stats["total_stock"],
        "orders_count": sales_stats["order_count"],
        "total_revenue": round(sales_stats["total_revenue"], 2)
    })

@app.route("/api/seller/demand-opportunities", methods=["GET"])
def seller_demand_opportunities():
    seller_id = session.get("seller_id")
    if not seller_id:
        return jsonify({"error": "Unauthorized"}), 401

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT DISTINCT category FROM products WHERE seller_id = ?", (seller_id,))
        rows = cursor.fetchall()
        seller_categories = [r["category"] for r in rows] or ["Footwear"]

        placeholders = ",".join("?" for _ in seller_categories)
        sql = f"""
        SELECT query, category, COUNT(*) as frequency,
               SUM(CASE WHEN match_count = 0 THEN 1 ELSE 0 END) as unmet_count,
               MAX(created_at) as latest_request
        FROM demand_signals
        WHERE category IN ({placeholders}) OR category = 'General'
        GROUP BY LOWER(query)
        ORDER BY unmet_count DESC, frequency DESC
        LIMIT 6
        """
        cursor.execute(sql, seller_categories)
        signals = cursor.fetchall()

        if len(signals) < 3:
            cursor.execute("""
            SELECT query, category, COUNT(*) as frequency,
                   SUM(CASE WHEN match_count = 0 THEN 1 ELSE 0 END) as unmet_count,
                   MAX(created_at) as latest_request
            FROM demand_signals
            GROUP BY LOWER(query)
            ORDER BY unmet_count DESC, frequency DESC
            LIMIT 6
            """)
            signals = cursor.fetchall()

        opportunities = []
        for s in signals:
            unmet = s["unmet_count"] > 0
            cat = s["category"] if s["category"] != "General" else (seller_categories[0] if seller_categories else "Footwear")
            q_clean = s["query"].title()

            price_hint = 65.0
            ql = q_clean.lower()
            if "boot" in ql: price_hint = 89.0
            elif "suede" in ql: price_hint = 75.0
            elif "watch" in ql: price_hint = 45.0
            elif "headphone" in ql: price_hint = 55.0
            elif "hoodie" in ql: price_hint = 40.0
            elif "backpack" in ql: price_hint = 35.0

            opportunities.append({
                "query": q_clean,
                "category": cat,
                "searches_count": s["frequency"],
                "unmet_count": s["unmet_count"],
                "is_unmet": unmet,
                "badge": "High Demand (0 current sellers)" if unmet else "Popular Request",
                "recommendation": f"{s['frequency']} shoppers recently searched for '{q_clean}'. Listing this item gives you high customer capture with minimal competition.",
                "suggested_title": q_clean,
                "suggested_category": cat,
                "suggested_price": price_hint,
                "suggested_description": f"High-demand {cat} item requested by shoppers on Mercado. Premium quality, authentic fit, and fast dispatch."
            })

    return jsonify({
        "seller_categories": seller_categories,
        "opportunities": opportunities
    })

@app.route("/api/seller/advisor/chat", methods=["POST"])
def seller_advisor_chat():
    seller_id = session.get("seller_id")
    if not seller_id:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.json or {}
    message = data.get("message", "").strip()
    history = data.get("history", [])

    if not message:
        return jsonify({
            "reply": "Hello! I am your Studio Copilot. Ask me about high-demand items shoppers are searching for, pricing strategy, or size/color recommendations.",
            "suggested_actions": ["What products are in highest demand?", "What sizes should I restock?", "How should I price new items?"]
        })

    response = agent_service.execute_seller_advisor_chat(seller_id, message, history=history)
    return jsonify(response)

# ==========================================
# PUBLIC MARKETPLACE API
# ==========================================

@app.route("/api/products", methods=["GET"])
def public_get_products():
    seller_id = request.args.get("seller_id")
    category = request.args.get("category")
    q = request.args.get("q", "").strip().lower()

    sql = """
    SELECT p.*, s.store_name, s.location as store_location, s.dispatch_time, s.status as seller_status
    FROM products p
    JOIN sellers s ON p.seller_id = s.id
    WHERE s.status = 'verified'
    """
    params = []

    if seller_id:
        sql += " AND p.seller_id = ?"
        params.append(seller_id)
    if category and category != "All":
        sql += " AND p.category = ?"
        params.append(category)
    if q:
        sql += " AND (LOWER(p.title) LIKE ? OR LOWER(p.description) LIKE ? OR LOWER(p.category) LIKE ? OR LOWER(s.store_name) LIKE ?)"
        params.extend([f"%{q}%", f"%{q}%", f"%{q}%", f"%{q}%"])

    sql += " ORDER BY p.created_at DESC"

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(sql, params)
        rows = cursor.fetchall()
        products = []
        for r in rows:
            p = dict(r)
            p["sizes"] = json.loads(p.get("sizes_json") or "[]")
            p["colors"] = json.loads(p.get("colors_json") or "[]")

            cursor.execute("SELECT AVG(rating) as avg_rating, COUNT(*) as count FROM reviews WHERE product_id = ?", (p["id"],))
            rev = cursor.fetchone()
            p["rating"] = round(rev["avg_rating"], 1) if rev["avg_rating"] else None
            p["reviews_count"] = rev["count"] or 0

            products.append(p)

        if q and len(q) >= 3:
            try:
                sig_id = f"sig-{int(datetime.now().timestamp() * 1000) % 1000000}"
                cursor.execute("""
                INSERT INTO demand_signals (id, query, category, source, match_count)
                VALUES (?, ?, ?, 'search_bar', ?)
                """, (sig_id, q, category or "General", len(products)))
                conn.commit()
            except Exception:
                pass

    return jsonify(products)

@app.route("/api/products/<product_id>", methods=["GET"])
def public_get_product_detail(product_id):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT p.*, s.store_name, s.owner_name, s.location as store_location, s.dispatch_time, s.email as store_email, s.status as seller_status
        FROM products p
        JOIN sellers s ON p.seller_id = s.id
        WHERE p.id = ? AND s.status = 'verified'
        """, (product_id,))
        row = cursor.fetchone()
        if not row:
            return jsonify({"error": "Product not found"}), 404

        product = dict(row)
        product["sizes"] = json.loads(product.get("sizes_json") or "[]")
        product["colors"] = json.loads(product.get("colors_json") or "[]")

        cursor.execute("SELECT * FROM reviews WHERE product_id = ? ORDER BY created_at DESC", (product_id,))
        reviews = [dict(r) for r in cursor.fetchall()]
        product["reviews"] = reviews
        product["rating"] = round(sum(r["rating"] for r in reviews) / len(reviews), 1) if reviews else None
        product["reviews_count"] = len(reviews)
        product["policies"] = MARKETPLACE_POLICIES

    return jsonify(product)

@app.route("/api/sellers", methods=["GET"])
def public_get_sellers():
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT s.id, s.store_name, s.owner_name, s.location, s.dispatch_time, s.created_at,
               s.status, s.verified_at, COUNT(p.id) as product_count
        FROM sellers s
        LEFT JOIN products p ON s.id = p.seller_id
        WHERE s.status = 'verified'
        GROUP BY s.id
        ORDER BY s.created_at DESC
        """)
        sellers = [dict(r) for r in cursor.fetchall()]
    return jsonify(sellers)

@app.route("/api/sellers/<seller_id>", methods=["GET"])
def public_get_seller_profile(seller_id):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT id, store_name, owner_name, location, dispatch_time, email, created_at,
               status, business_type, verified_at
        FROM sellers WHERE id = ?
        """, (seller_id,))
        row = cursor.fetchone()
        if not row:
            return jsonify({"error": "Seller not found"}), 404
        seller = dict(row)

        cursor.execute("SELECT * FROM products WHERE seller_id = ? ORDER BY created_at DESC", (seller_id,))
        products = []
        for r in cursor.fetchall():
            p = dict(r)
            p["sizes"] = json.loads(p.get("sizes_json") or "[]")
            p["colors"] = json.loads(p.get("colors_json") or "[]")
            products.append(p)
        seller["products"] = products
        seller["policies"] = MARKETPLACE_POLICIES

    return jsonify(seller)

@app.route("/api/orders", methods=["POST"])
def public_create_order():
    data = request.json or {}
    items = data.get("items", [])
    if not items:
        return jsonify({"error": "Cart is empty"}), 400

    customer_name = data.get("customer_name", "").strip()
    customer_email = data.get("customer_email", "").strip()
    customer_phone = data.get("customer_phone", "").strip()
    delivery_address = data.get("delivery_address", "").strip()
    payment_method = data.get("payment_method", "Cash on Delivery")

    if not customer_name or not customer_email or not delivery_address:
        return jsonify({"error": "Name, email, and delivery address are required"}), 400

    total_amount = sum(float(i.get("price", 0)) * int(i.get("qty", 1)) for i in items)
    order_id = f"ORD-{int(datetime.now().timestamp()) % 1000000}"

    with get_db() as conn:
        cursor = conn.cursor()
        
        cursor.execute("""
        INSERT INTO orders (id, customer_name, customer_email, customer_phone, delivery_address, total_amount, payment_method)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (order_id, customer_name, customer_email, customer_phone, delivery_address, total_amount, payment_method))

        for item in items:
            cursor.execute("""
            INSERT INTO order_items (order_id, product_id, seller_id, title, price, size, color, qty)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                order_id,
                item.get("id"),
                item.get("seller_id"),
                item.get("title"),
                float(item.get("price", 0)),
                item.get("size", ""),
                item.get("color", ""),
                int(item.get("qty", 1))
            ))

            cursor.execute("UPDATE products SET stock = MAX(0, stock - ?) WHERE id = ?", (int(item.get("qty", 1)), item.get("id")))

        conn.commit()

    return jsonify({
        "success": True,
        "order_id": order_id,
        "total_amount": total_amount,
        "customer_name": customer_name
    }), 201

@app.route("/api/reviews", methods=["POST"])
def public_add_review():
    data = request.json or {}
    product_id = data.get("product_id")
    author_name = data.get("author_name", "").strip()
    rating = int(data.get("rating", 5))
    comment = data.get("comment", "").strip()

    if not product_id or not author_name or not comment:
        return jsonify({"error": "Author name and comment are required"}), 400

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO reviews (product_id, author_name, rating, comment)
        VALUES (?, ?, ?, ?)
        """, (product_id, author_name, rating, comment))
        conn.commit()

    return jsonify({"success": True}), 201

# ==========================================
# ADMIN PORTAL
# ==========================================

ADMIN_SECRET = os.environ.get("ADMIN_SECRET", "mercado-admin-2026")

@app.route("/admin")
def admin_page():
    return render_template("admin.html")

@app.route("/api/admin/verify", methods=["POST"])
def admin_verify():
    data = request.json or {}
    if data.get("secret") == ADMIN_SECRET:
        session["is_admin"] = True
        return jsonify({"success": True})
    return jsonify({"error": "Invalid passcode"}), 401

def require_admin():
    """Return error response if not admin, else None."""
    if not session.get("is_admin"):
        return jsonify({"error": "Unauthorized"}), 401
    return None

@app.route("/api/admin/stats", methods=["GET"])
def admin_stats():
    err = require_admin()
    if err: return err
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as c FROM sellers WHERE status = 'pending_approval'")
        pending = cursor.fetchone()["c"]
        cursor.execute("SELECT COUNT(*) as c FROM sellers WHERE status = 'verified'")
        verified = cursor.fetchone()["c"]
        cursor.execute("SELECT COUNT(*) as c FROM sellers WHERE status = 'rejected'")
        rejected = cursor.fetchone()["c"]
        cursor.execute("SELECT COUNT(*) as c FROM products")
        total_products = cursor.fetchone()["c"]
        cursor.execute("SELECT COUNT(*) as c FROM orders")
        total_orders = cursor.fetchone()["c"]
    return jsonify({
        "pending": pending,
        "verified": verified,
        "rejected": rejected,
        "total_products": total_products,
        "total_orders": total_orders
    })

@app.route("/api/admin/sellers", methods=["GET"])
def admin_list_sellers():
    err = require_admin()
    if err: return err
    status_filter = request.args.get("status", "all")
    with get_db() as conn:
        cursor = conn.cursor()
        if status_filter == "all":
            cursor.execute("""
            SELECT id, store_name, owner_name, email, location, business_type,
                   id_doc_number, phone_number, status, admin_notes, verified_at, created_at
            FROM sellers ORDER BY created_at DESC
            """)
        else:
            cursor.execute("""
            SELECT id, store_name, owner_name, email, location, business_type,
                   id_doc_number, phone_number, status, admin_notes, verified_at, created_at
            FROM sellers WHERE status = ? ORDER BY created_at DESC
            """, (status_filter,))
        sellers = [dict(r) for r in cursor.fetchall()]
    return jsonify(sellers)

@app.route("/api/admin/sellers/<seller_id>/approve", methods=["POST"])
def admin_approve_seller(seller_id):
    err = require_admin()
    if err: return err
    data = request.json or {}
    admin_notes = data.get("admin_notes", "").strip()
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        UPDATE sellers SET status = 'verified', verified_at = CURRENT_TIMESTAMP, admin_notes = ?
        WHERE id = ?
        """, (admin_notes, seller_id))
        conn.commit()
        if cursor.rowcount == 0:
            return jsonify({"error": "Seller not found"}), 404
    return jsonify({"success": True, "seller_id": seller_id, "status": "verified"})

@app.route("/api/admin/sellers/<seller_id>/reject", methods=["POST"])
def admin_reject_seller(seller_id):
    err = require_admin()
    if err: return err
    data = request.json or {}
    admin_notes = data.get("admin_notes", "").strip()
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        UPDATE sellers SET status = 'rejected', admin_notes = ?
        WHERE id = ?
        """, (admin_notes, seller_id))
        conn.commit()
        if cursor.rowcount == 0:
            return jsonify({"error": "Seller not found"}), 404
    return jsonify({"success": True, "seller_id": seller_id, "status": "rejected"})

# ==========================================
# ASSISTANT API (AZURE AI FOUNDRY AGENT)
# ==========================================

import agent_service

@app.route("/api/assistant/chat", methods=["POST"])
def assistant_chat():
    data = request.json or {}
    message = data.get("message", "").strip()
    history = data.get("history", [])

    if not message:
        return jsonify({
            "reply": "How can I help you today? You can search for products, check sizing, or ask about delivery and return policies.",
            "products": [],
            "suggested_actions": ["Browse All Products", "Return Policy", "Delivery Times"]
        })

    # Execute the autonomous tool-calling agent grounded in SQLite
    response = agent_service.execute_agent_chat(message, history=history)
    return jsonify(response)

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
