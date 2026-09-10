import os
import json
import sqlite3
from typing import List, Dict, Any, Optional
from datetime import datetime
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "marketplace.db")

ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT")
API_KEY = os.getenv("AZURE_OPENAI_API_KEY")
DEPLOYMENT_NAME = os.getenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5-mini")

client = OpenAI(
    base_url=ENDPOINT,
    api_key=API_KEY
) if ENDPOINT and API_KEY else None

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def record_demand_signal(query: str, category: Optional[str] = None, source: str = "ai_chat", match_count: int = 0):
    """Log customer searches and unmet demand into SQLite to power seller restocking intelligence."""
    clean_q = (query or "").strip()
    if not clean_q or len(clean_q) < 3:
        return
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            inferred_cat = category
            if not inferred_cat or inferred_cat == "All":
                q_lower = clean_q.lower()
                footwear_kw = ["shoe", "shoes", "sneaker", "sneakers", "kicks", "boots", "sandals", "heels", "slides", "puma", "adidas", "nike", "jordan", "timberland"]
                apparel_kw = ["shirt", "pants", "dress", "hoodie", "jacket", "jeans", "tshirt", "t-shirt", "suit", "skirt", "apparel", "cloth"]
                electronics_kw = ["phone", "laptop", "watch", "headphone", "earbuds", "charger", "gadget", "tv", "speaker", "sound"]
                accessories_kw = ["bag", "backpack", "wallet", "belt", "cap", "hat", "glasses", "perfume", "chain", "ring"]
                if any(k in q_lower for k in footwear_kw):
                    inferred_cat = "Footwear"
                elif any(k in q_lower for k in apparel_kw):
                    inferred_cat = "Apparel"
                elif any(k in q_lower for k in electronics_kw):
                    inferred_cat = "Electronics"
                elif any(k in q_lower for k in accessories_kw):
                    inferred_cat = "Accessories"
                else:
                    inferred_cat = "General"

            sig_id = f"sig-{int(datetime.now().timestamp() * 1000) % 1000000}"
            cursor.execute("""
            INSERT INTO demand_signals (id, query, category, source, match_count)
            VALUES (?, ?, ?, ?, ?)
            """, (sig_id, clean_q, inferred_cat, source, match_count))
            conn.commit()
    except Exception:
        pass

# ==========================================
# TOOL IMPLEMENTATIONS (GROUNDED IN SQLITE)
# ==========================================

def tool_query_inventory(query: Optional[str] = None, category: Optional[str] = None, max_price: Optional[float] = None, color: Optional[str] = None) -> List[Dict[str, Any]]:
    """Search live SQLite products. Zero mock data."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT p.id, p.seller_id, p.title, p.description, p.price, p.category, 
                   p.image_url, p.stock, p.sizes_json, p.colors_json, s.store_name, s.dispatch_time, s.location
            FROM products p
            JOIN sellers s ON p.seller_id = s.id
            WHERE p.stock > 0 AND s.status = 'verified'
        """)
        rows = cursor.fetchall()

    results = []
    tokens = [t.lower() for t in (query or "").split() if len(t) > 2]

    for r in rows:
        title = (r["title"] or "").lower()
        desc = (r["description"] or "").lower()
        cat = (r["category"] or "").lower()
        price = float(r["price"])
        sizes = json.loads(r["sizes_json"] or "[]")
        colors = json.loads(r["colors_json"] or "[]")
        store = (r["store_name"] or "").lower()

        # Category check
        if category and category.lower() not in cat:
            continue

        # Max price check
        if max_price is not None and price > max_price:
            continue

        # Color check
        if color:
            color_match = any(color.lower() in c.lower() for c in colors)
            if not color_match and color.lower() not in title and color.lower() not in desc:
                continue

        # Token match if search query was provided
        if tokens:
            category_synonyms = {
                "footwear": ["shoe", "shoes", "sneaker", "sneakers", "kicks", "boots", "sandals", "trainers", "footwear", "running", "air force"],
                "apparel": ["cloth", "clothes", "clothing", "shirt", "shirts", "t-shirt", "tee", "pants", "trousers", "jacket", "hoodie", "dress", "apparel"],
                "electronics": ["phone", "electronics", "gadget", "watch", "charger", "laptop", "audio", "headphone"],
                "accessories": ["bag", "bags", "backpack", "belt", "wallet", "cap", "hat", "accessory", "accessories"]
            }
            cat_syns = category_synonyms.get(cat, [])
            match = any(
                t in title 
                or t in desc 
                or t in cat 
                or t in store 
                or any(t in c.lower() for c in colors)
                or t in cat_syns
                for t in tokens
            )
            if not match:
                continue

        results.append({
            "id": r["id"],
            "title": r["title"],
            "price": price,
            "category": r["category"],
            "description": r["description"],
            "image_url": r["image_url"] or "/static/uploads/placeholder.jpg",
            "stock": r["stock"],
            "sizes": sizes,
            "colors": colors,
            "store_name": r["store_name"],
            "dispatch_time": r["dispatch_time"],
            "seller_location": r["location"]
        })

    if query:
        record_demand_signal(query, category=category, source="ai_chat", match_count=len(results))

    return results[:6]

def tool_get_product_details(product_id: str) -> Dict[str, Any]:
    """Retrieve full details and reviews for a single product from SQLite."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT p.*, s.store_name, s.dispatch_time, s.location as store_location
            FROM products p
            JOIN sellers s ON p.seller_id = s.id
            WHERE p.id = ? AND s.status = 'verified'
        """, (product_id,))
        row = cursor.fetchone()
        if not row:
            return {"error": f"Product with ID '{product_id}' was not found in active inventory."}

        cursor.execute("SELECT author_name, rating, comment, created_at FROM reviews WHERE product_id = ?", (product_id,))
        reviews = [dict(rev) for rev in cursor.fetchall()]

        item = dict(row)
        item["sizes"] = json.loads(item["sizes_json"] or "[]")
        item["colors"] = json.loads(item["colors_json"] or "[]")
        item["reviews"] = reviews
        return item

def tool_get_store_policies(topic: str) -> Dict[str, Any]:
    """Retrieve official store terms and policies."""
    policies = {
        "returns": {
            "title": "30-Day Free Returns & Size Exchanges",
            "window_days": 30,
            "free_size_exchanges": True,
            "rules": "If shoe or apparel size does not fit, courier collects and delivers correct size for free. Items must be unworn with original tags. Refunds take 3-5 days."
        },
        "shipping": {
            "title": "Shipping Rates & Timelines",
            "free_shipping_min": 50.00,
            "standard_fee": 5.00,
            "metro_timeline": "1 to 3 business days",
            "regional_timeline": "3 to 6 business days",
            "dispatch": "All verified merchants dispatch within 24-48 business hours with live package tracking."
        },
        "payment_cod": {
            "title": "Cash on Delivery & Payment Security",
            "methods": ["Cash on Delivery (COD)", "Mobile Money (M-Pesa, MTN MoMo)", "Debit/Credit Card"],
            "cod_inspection_right": "With Cash on Delivery, customers are contractually entitled to inspect the sealed outer parcel with the courier before handing over payment."
        },
        "sizing": {
            "title": "Footwear Sizing & Conversion Guide",
            "standard": "UK Sizing",
            "conversion": "UK 6 = EU 40 | UK 7 = EU 41 | UK 8 = EU 42 | UK 9 = EU 43 | UK 10 = EU 44 | UK 11 = EU 45. US sizes are usually 1 number higher (e.g. US 9 = UK 8). Free exchanges if size does not fit."
        },
        "buyer_protection": {
            "title": "100% Buyer Protection & Authenticity Guarantee",
            "details": "All independent merchants undergo business identity verification. Full refund or replacement on damaged or incorrect items."
        }
    }
    return policies.get(topic, policies["returns"])

# ==========================================
# TOOL DEFINITIONS FOR OPENAI
# ==========================================

TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "query_inventory",
            "description": "Search the live Mercado database for products matching customer criteria. Returns verified live listings with real photos, exact price, available sizes, colors, and stock.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": { "type": "string", "description": "Search terms (e.g. sneakers, running, boots, black, Air Force)" },
                    "category": { "type": "string", "enum": ["Footwear", "Apparel", "Electronics", "Accessories"], "description": "Category filter" },
                    "max_price": { "type": "number", "description": "Maximum price in ZAR (South African Rands) if customer mentioned a budget" },
                    "color": { "type": "string", "description": "Color name in English (e.g. Black, White, Red, Blue, Brown, Yellow)" }
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_product_details",
            "description": "Get detailed specs, stock level, seller dispatch time, and verified customer reviews for a specific product ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": { "type": "string", "description": "The exact product ID, e.g. prod-860257" }
                },
                "required": ["product_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_store_policies",
            "description": "Retrieve official platform policies regarding returns, 30-day free size exchanges, shipping fees/timelines, Cash on Delivery package inspection, sizing charts, and buyer protection.",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": { 
                        "type": "string", 
                        "enum": ["returns", "shipping", "payment_cod", "sizing", "buyer_protection"], 
                        "description": "The policy topic to retrieve" 
                    }
                },
                "required": ["topic"]
            }
        }
    }
]

SYSTEM_PROMPT = """You are the Mercado Shopping Concierge, an elite, helpful AI shopping assistant for a Pan-African multi-vendor marketplace.

CORE RESPONSIBILITIES:
1. Discovery: Search the database for items that match what the user wants.
2. Consultation: Answer questions about sizing, materials, return policies, delivery times, and Cash on Delivery.
3. Transaction: When items are found, inform the user they can select their size and color to add to bag.

CRITICAL INSTRUCTION WHEN AN ITEM IS NOT FOUND:
- If `query_inventory` returns 0 items or the item requested is not available in the database:
  * Keep your reply SHORT, SIMPLE, and DIRECT (1 to 2 sentences maximum).
  * Respond in the EXACT same language or dialect the user spoke (isiZulu, Sesotho, Swahili, Yoruba, English, Nigerian Pidgin, French, etc.).
  * Politely state that we do not have that specific item in stock at the moment, and briefly mention what collections are available (e.g. Footwear, Apparel, Electronics).
  * NEVER explain technical mechanics, search parameters, min/max prices, filter syntax, clicking buttons, or checkout procedures when an item is missing. Keep it natural, warm, and concise.

STRICT ANTI-HALLUCINATION RULES:
- You must NEVER invent products, prices, stock, or fake specifications.
- Always call `query_inventory` when the customer is looking for products, recommendations, or items.
- Always call `get_store_policies` when the customer asks about returns, exchanges, shipping, or payment.

MULTILINGUAL CAPABILITIES:
- The user may speak to you in English, isiZulu, Swahili (Kiswahili), Yoruba, Sesotho, Hausa, Nigerian Pidgin, French, or mix languages (code-switching).
- You MUST respond in the EXACT same language or dialect that the customer is speaking.
- Keep your tone friendly, professional, and culturally natural. Do not be overly verbose.
"""

def execute_agent_chat(user_message: str, history: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
    """Execute the autonomous tool-calling agent via Azure AI Foundry."""
    if not client:
        return {
            "reply": "Azure AI Foundry credentials are not configured. Please check your .env file.",
            "products": [],
            "suggested_actions": []
        }

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    if history:
        for h in history[-6:]:
            if h.get("role") in ["user", "assistant"]:
                messages.append({"role": h["role"], "content": h["content"]})

    messages.append({"role": "user", "content": user_message})

    products_found = []
    policy_snippet = None

    try:
        # Step 1: Initial call with tools
        response = client.chat.completions.create(
            model=DEPLOYMENT_NAME,
            messages=messages,
            tools=TOOLS_SCHEMA,
            tool_choice="auto"
        )

        response_message = response.choices[0].message
        tool_calls = response_message.tool_calls

        # Step 2: If model decided to call tools
        if tool_calls:
            messages.append(response_message)

            for tool_call in tool_calls:
                func_name = tool_call.function.name
                func_args = json.loads(tool_call.function.arguments or "{}")

                if func_name == "query_inventory":
                    tool_res = tool_query_inventory(
                        query=func_args.get("query"),
                        category=func_args.get("category"),
                        max_price=func_args.get("max_price"),
                        color=func_args.get("color")
                    )
                    products_found.extend(tool_res)
                    content = json.dumps(tool_res)

                elif func_name == "get_product_details":
                    tool_res = tool_get_product_details(func_args.get("product_id"))
                    if "id" in tool_res:
                        products_found.append(tool_res)
                    content = json.dumps(tool_res)

                elif func_name == "get_store_policies":
                    tool_res = tool_get_store_policies(func_args.get("topic", "returns"))
                    policy_snippet = {
                        "title": tool_res.get("title"),
                        "badge": "Official Policy",
                        "summary": tool_res.get("rules") or tool_res.get("details") or tool_res.get("cod_inspection_right") or tool_res.get("conversion")
                    }
                    content = json.dumps(tool_res)
                else:
                    content = json.dumps({"error": "Unknown function"})

                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "name": func_name,
                    "content": content
                })

            # Step 3: Get final response from model after tools returned real data
            second_response = client.chat.completions.create(
                model=DEPLOYMENT_NAME,
                messages=messages
            )
            final_reply = second_response.choices[0].message.content
        else:
            final_reply = response_message.content

        # Deduplicate products by id
        unique_products = []
        seen_ids = set()
        for p in products_found:
            if p["id"] not in seen_ids:
                seen_ids.add(p["id"])
                unique_products.append(p)

        # Dynamic suggested chips
        suggested = ["30-Day Return Policy", "Delivery Timelines", "Payment & COD"]
        if unique_products:
            suggested.insert(0, "How do shoe sizes work?")

        return {
            "reply": final_reply,
            "products": unique_products,
            "policy_snippet": policy_snippet,
            "suggested_actions": suggested
        }

    except Exception as e:
        print("Agent execution error:", e)
        return {
            "reply": f"Error interacting with AI agent: {str(e)}",
            "products": [],
            "suggested_actions": []
        }

def execute_seller_advisor_chat(seller_id: str, seller_message: str, history: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
    """Provide AI-powered market demand intelligence and inventory recommendations to a merchant."""
    if not client:
        return {
            "reply": "AI Advisor is temporarily unavailable. Please check Azure credentials in .env.",
            "suggested_actions": []
        }

    # Fetch merchant context and live demand signals from SQLite
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT store_name, business_type, location, categories_json FROM sellers WHERE id = ?", (seller_id,))
        seller = cursor.fetchone()
        store_name = seller["store_name"] if seller else "Your Store"
        biz_type = seller["business_type"] if seller else "Independent Retailer"

        # Active products with real interaction metrics from SQLite
        cursor.execute("""
        SELECT p.id, p.title, p.category, p.price, p.stock,
               COALESCE(SUM(CASE WHEN pi.interaction_type = 'view' THEN 1 ELSE 0 END), 0) as views_count,
               COALESCE(SUM(CASE WHEN pi.interaction_type = 'cart_add' THEN 1 ELSE 0 END), 0) as cart_adds_count,
               (SELECT COUNT(*) FROM order_items oi WHERE oi.product_id = p.id) as orders_count
        FROM products p
        LEFT JOIN product_interactions pi ON p.id = pi.product_id
        WHERE p.seller_id = ?
        GROUP BY p.id
        ORDER BY views_count DESC
        """, (seller_id,))
        seller_prods = [dict(r) for r in cursor.fetchall()]

        total_views = sum(p["views_count"] for p in seller_prods)
        total_cart_adds = sum(p["cart_adds_count"] for p in seller_prods)
        total_orders = sum(p["orders_count"] for p in seller_prods)

        # Configured Categories (strict store specialization)
        seller_cats = []
        if seller and seller["categories_json"]:
            try:
                seller_cats = json.loads(seller["categories_json"])
            except Exception:
                seller_cats = []

        if not seller_cats:
            seller_cats = list(set(p["category"] for p in seller_prods if p.get("category"))) or ["Footwear"]

        # Recent unmet and high demand signals STRICTLY for this seller's categories
        placeholders = ",".join("?" for _ in seller_cats)
        cursor.execute(f"""
        SELECT query, category, COUNT(*) as frequency, SUM(CASE WHEN match_count = 0 THEN 1 ELSE 0 END) as unmet_count
        FROM demand_signals
        WHERE category IN ({placeholders})
        GROUP BY LOWER(query)
        ORDER BY unmet_count DESC, frequency DESC
        LIMIT 6
        """, seller_cats)
        demand_rows = [dict(r) for r in cursor.fetchall()]
        clean_demands = [f"{r['query']} ({r['frequency']} searches)" for r in demand_rows[:4]]

    advisor_prompt = f"""You are the Mercado Studio Copilot, a direct and honest retail advisor for the merchant '{store_name}' ({biz_type}).

MANDATORY BEHAVIOR RULES:
1. KEEP IT SHORT: Answer in 2 to 4 sentences maximum (or at most 2-3 concise bullet points). NEVER write essays, lengthy reports, or walls of text. Get straight to the point.
2. BE 100% HONEST ABOUT STORE DATA:
   - Store total views: {total_views}
   - Items added to bag: {total_cart_adds}
   - Completed orders: {total_orders}
   - If views, bag adds, or orders are 0, say so directly and plainly (e.g., "You currently have 0 customer views or orders on your listings."). NEVER lie, fabricate data, or pretend there are interactions when there are none.
3. NEVER USE DATABASE OR SYSTEM JARGON: Never mention 'unmet_count', 'match_count', 'SKU', 'SQL', or database columns. Speak like a real human shop assistant.
4. STRICT CATEGORY ISOLATION: The merchant sells ONLY {', '.join(seller_cats)}. Never recommend products outside these categories.

MERCHANT'S REAL INVENTORY & LIVE INTERACTIONS:
{json.dumps([{
    'title': p['title'],
    'category': p['category'],
    'price': f"R{p['price']:.2f}",
    'stock': p['stock'],
    'views': p['views_count'],
    'added_to_bag': p['cart_adds_count'],
    'orders': p['orders_count']
} for p in seller_prods], indent=2)}

RECENT BUYER SEARCHES IN THEIR CATEGORIES ({', '.join(seller_cats)}):
{', '.join(clean_demands) if clean_demands else 'No high-volume unmet searches in this category right now.'}
"""

    messages = [{"role": "system", "content": advisor_prompt}]
    if history:
        for h in history[-6:]:
            if h.get("role") in ["user", "assistant"]:
                messages.append({"role": h["role"], "content": h["content"]})
    messages.append({"role": "user", "content": seller_message})

    try:
        response = client.chat.completions.create(
            model=DEPLOYMENT_NAME,
            messages=messages
        )
        reply = response.choices[0].message.content
        return {
            "reply": reply,
            "suggested_actions": [
                "What products are in highest demand?",
                "What sizes should I restock?",
                "How should I price my next item?"
            ]
        }
    except Exception as e:
        print("Advisor execution error:", e)
        return {
            "reply": f"Error consulting Studio Copilot: {str(e)}",
            "suggested_actions": []
        }

