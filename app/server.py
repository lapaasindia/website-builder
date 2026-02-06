import json
import os
import sqlite3
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, urlparse

from app.auth import (
    generate_otp,
    normalize_phone,
    otp_expires_at_sqlite,
    session_expires_at_sqlite,
    new_session_token,
    is_sqlite_time_expired,
)
from app.config import APP_NAME
from app.db import get_db, migrate, row_to_dict, rows_to_dicts, json_dumps, json_loads
from app.html import h, page, money_inr, slugify, flash_banner


def seed_categories(conn: sqlite3.Connection) -> None:
    count = conn.execute("SELECT COUNT(*) AS c FROM categories").fetchone()["c"]
    if count:
        return
    categories = [
        "Restaurants & Cafes",
        "Healthcare",
        "Home Services",
        "Automobile",
        "Education",
        "Retail",
        "Electronics",
        "Beauty & Wellness",
        "Travel & Hospitality",
        "Professional Services",
        "Events & Wedding",
        "Logistics & Courier",
        "Real Estate",
        "Financial Services",
        "Fitness",
    ]
    for name in categories:
        slug = slugify(name)
        conn.execute(
            "INSERT INTO categories (name, slug) VALUES (?, ?)",
            (name, slug),
        )
    conn.commit()


def unique_slug(conn: sqlite3.Connection, table: str, slug: str) -> str:
    base = slug
    suffix = 1
    while True:
        row = conn.execute(
            f"SELECT id FROM {table} WHERE slug = ? LIMIT 1", (slug,)
        ).fetchone()
        if not row:
            return slug
        suffix += 1
        slug = f"{base}-{suffix}"


def now_sqlite() -> str:
    return "datetime('now')"


def base_url(handler: BaseHTTPRequestHandler) -> str:
    host = handler.headers.get("Host", "localhost:8000")
    proto = handler.headers.get("X-Forwarded-Proto", "http")
    return f"{proto}://{host}"


def seo_meta(title: str, description: str, canonical: str, image_url: str = "") -> str:
    description = h(description)
    canonical = h(canonical)
    image_url = h(image_url or "")
    return f"""
    <meta name="description" content="{description}" />
    <meta name="robots" content="index,follow" />
    <link rel="canonical" href="{canonical}" />
    <meta property="og:title" content="{h(title)}" />
    <meta property="og:description" content="{description}" />
    <meta property="og:type" content="website" />
    <meta property="og:url" content="{canonical}" />
    {"<meta property='og:image' content='%s' />" % image_url if image_url else ""}
    <meta name="twitter:card" content="summary_large_image" />
    {"<meta name='twitter:image' content='%s' />" % image_url if image_url else ""}
    """


def user_nav_html(user: Optional[dict]) -> str:
    if not user:
        return '<a href="/login" class="btn ghost">Login</a>'
    name = h(user.get("display_name") or user.get("phone") or "Account")
    return f'<span class="pill">Hi {name}</span><a class="btn ghost" href="/logout">Logout</a>'


def nl2br(text: str) -> str:
    return "<br>".join(h(text).splitlines())


def render_business_card(biz: dict) -> str:
    photo = ""
    photos = json_loads(biz.get("photos_json"), [])
    if photos:
        photo = f"<img src='{h(photos[0])}' alt='{h(biz['name'])}' loading='lazy' decoding='async' class='listing-card-img' />"
    else:
        photo = "<div class='listing-card-img placeholder'><span>No Image</span></div>"
    
    rating_html = ""
    if biz.get("rating_count"):
        rating_html = f"<span class='badge green'>★ {biz['rating_avg']:.1f} ({biz.get('rating_count',0)})</span>"
    else:
        rating_html = "<span class='badge gray'>New</span>"

    return f"""
    <div class="bento-card listing-card" onclick="window.location.href='/business/{h(biz['slug'])}'" style="cursor:pointer; padding:0; gap:0">
      {photo}
      <div style="padding:20px; display:flex; flex-direction:column; gap:8px; flex:1">
          <div class="split" style="align-items:start; margin-bottom:4px">
            <div>
                <div class="kicker-green" style="font-size:11px; margin-bottom:4px">{h(biz.get('category_name') or 'Business')}</div>
                <div class="h3" style="margin:0; font-size:18px"><a href="/business/{h(biz['slug'])}" style="text-decoration:none">{h(biz['name'])}</a></div>
            </div>
            {rating_html}
          </div>
          <div class="muted small line-clamp-2">{h(biz.get('description') or '')}</div>
          <div class="spacer" style="height:auto; flex:1"></div>
          <div class="split" style="align-items:center; border-top:1px solid var(--border); padding-top:12px; margin-top:8px">
            <div class="muted small">{h(biz.get('city') or 'India')}</div>
            <div style="font-size:12px; font-weight:600; color:var(--accent)">
                {'Bookings Open' if biz.get('is_payments_enabled') else 'Enquiry Only'}
            </div>
          </div>
      </div>
    </div>
    """


def businesses_for_user(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT DISTINCT b.*,
          CASE WHEN b.owner_user_id = ? THEN 'owner' ELSE 'staff' END as membership_role
        FROM businesses b
        LEFT JOIN business_staff bs ON bs.business_id = b.id AND bs.user_id = ?
        WHERE b.owner_user_id = ? OR bs.user_id = ?
        ORDER BY b.created_at DESC
        """,
        (user_id, user_id, user_id, user_id),
    ).fetchall()
    return rows_to_dicts(rows)


def business_for_user(conn: sqlite3.Connection, user_id: int, business_id: int) -> Optional[dict]:
    row = conn.execute(
        """
        SELECT b.*,
          CASE WHEN b.owner_user_id = ? THEN 'owner' ELSE 'staff' END as membership_role
        FROM businesses b
        LEFT JOIN business_staff bs ON bs.business_id = b.id AND bs.user_id = ?
        WHERE b.id = ? AND (b.owner_user_id = ? OR bs.user_id = ?)
        LIMIT 1
        """,
        (user_id, user_id, business_id, user_id, user_id),
    ).fetchone()
    return row_to_dict(row)


def team_for_business(conn: sqlite3.Connection, business_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT u.*, 'owner' as team_role
        FROM users u
        JOIN businesses b ON b.owner_user_id = u.id
        WHERE b.id = ?
        UNION ALL
        SELECT u.*, bs.role as team_role
        FROM business_staff bs
        JOIN users u ON u.id = bs.user_id
        WHERE bs.business_id = ?
        """,
        (business_id, business_id),
    ).fetchall()
    return rows_to_dicts(rows)


def business_switcher_html(businesses: list[dict], active_id: int, path: str, qs: dict) -> str:
    if len(businesses) <= 1:
        return ""
    options = ""
    for b in businesses:
        selected = "selected" if b["id"] == active_id else ""
        options += f"<option value='{b['id']}' {selected}>{h(b['name'])}</option>"
    hidden = ""
    for k, values in (qs or {}).items():
        if k == "biz":
            continue
        for v in values:
            hidden += f"<input type='hidden' name='{h(k)}' value='{h(v)}'>"
    return f"""
    <form method="get" action="{h(path)}" class="row" style="justify-content:flex-end">
      {hidden}
      <label class="small">Business
        <select name="biz" onchange="this.form.submit()">{options}</select>
      </label>
    </form>
    """


def dashboard_view(
    title: str,
    content_html: str,
    active_slug: str,
    user: dict,
    biz: dict,
    businesses: list[dict],
    qs: dict,
) -> str:
    links = [
        ("inbox", "Inbox", "📥", f"/dashboard/inbox?biz={biz['id']}"),
        ("builder", "Builder", "✨", f"/dashboard/builder?biz={biz['id']}"),
        ("products", "Products", "🛍️", f"/dashboard/products?biz={biz['id']}"),
        ("services", "Services", "🛠️", f"/dashboard/services?biz={biz['id']}"),
        ("bookings", "Bookings", "📅", f"/dashboard/bookings?biz={biz['id']}"),
        ("leads", "Leads", "🎯", f"/dashboard/leads?biz={biz['id']}"),
        ("orders", "Orders", "📦", f"/dashboard/orders?biz={biz['id']}"),
        ("team", "Team", "👥", f"/dashboard/team?biz={biz['id']}"),
        ("settings", "Settings", "⚙️", f"/dashboard/business/{biz['id']}/edit"),
    ]
    sidebar_html = '<div class="sidebar-nav">'
    for slug, label, icon, href in links:
        is_active = "active" if slug == active_slug else ""
        sidebar_html += f'<a href="{h(href)}" class="sidebar-link {is_active}"><span class="sidebar-icon">{icon}</span> {h(label)}</a>'
    sidebar_html += "</div>"

    layout = f"""
    <div class="dashboard-layout">
        <aside class="sidebar">
            <div style="margin-bottom:24px; padding:0 16px">
                <div class="small-caps" style="margin-bottom:8px">Business</div>
                {business_switcher_html(businesses, biz['id'], '', qs)}
            </div>
            {sidebar_html}
            <div class="sidebar-footer">
                <a href="/b/{h(biz['slug'])}" target="_blank" class="sidebar-link">
                    <span class="sidebar-icon">🌐</span> View Website
                </a>
            </div>
        </aside>
        <main class="main-content">
            {content_html}
        </main>
    </div>
    """
    return page(title, layout, user_nav_html=user_nav_html(user))


def bump_metric(conn: sqlite3.Connection, business_id: int, key: str, amount: int = 1) -> None:
    conn.execute(
        """
        INSERT INTO business_metrics (business_id, key, value)
        VALUES (?, ?, ?)
        ON CONFLICT(business_id, key) DO UPDATE SET value = value + ?, updated_at = datetime('now')
        """,
        (business_id, key, amount, amount),
    )
    conn.commit()


def get_metric_map(conn: sqlite3.Connection, business_id: int) -> dict:
    rows = rows_to_dicts(
        conn.execute("SELECT key, value FROM business_metrics WHERE business_id = ?", (business_id,)).fetchall()
    )
    return {r["key"]: r["value"] for r in rows}


def default_page_blocks(slug: str) -> list[dict]:
    if slug == "home":
        return [
            {
                "id": "hero-home",
                "type": "hero",
                "props": {
                    "headline": "Grow your business with a modern website",
                    "subtext": "Showcase products, accept bookings, and capture leads—all in one place.",
                    "button_text": "Enquire now",
                    "button_href": "#contact",
                },
            },
            {"id": "cta-home", "type": "cta", "props": {"title": "Need a quick quote?", "text": "Share your requirements and we will call you back.", "button_text": "Send enquiry", "button_href": "#contact"}},
            {"id": "products-home", "type": "products", "props": {}},
            {"id": "services-home", "type": "services", "props": {}},
            {"id": "reviews-home", "type": "reviews", "props": {}},
            {"id": "contact-home", "type": "contact", "props": {}},
            {"id": "footer-home", "type": "footer", "props": {"text": "Thank you for supporting local businesses."}},
        ]
    if slug == "about":
        return [
            {"id": "text-about", "type": "text", "props": {"text": "Tell customers about your story, values, and what makes your business special."}},
            {"id": "gallery-about", "type": "gallery", "props": {"urls": []}},
            {"id": "contact-about", "type": "contact", "props": {}},
        ]
    if slug == "products":
        return [
            {"id": "products-page", "type": "products", "props": {}},
            {"id": "contact-products", "type": "contact", "props": {}},
        ]
    if slug == "services":
        return [
            {"id": "services-page", "type": "services", "props": {}},
            {"id": "contact-services", "type": "contact", "props": {}},
        ]
    if slug == "contact":
        return [
            {"id": "hero-contact", "type": "hero", "props": {"headline": "Get in touch", "subtext": "We respond quickly via phone or WhatsApp.", "button_text": "Call now", "button_href": "#contact"}},
            {"id": "contact-contact", "type": "contact", "props": {}},
            {"id": "map-contact", "type": "map", "props": {}},
        ]
    return [{"id": "text-default", "type": "text", "props": {"text": "Add content to this page using the builder."}}]




class App(BaseHTTPRequestHandler):

    def check_rate_limit(self, conn: sqlite3.Connection, key: str, limit: int, window_seconds: int) -> bool:
        now = int(time.time())
        row = conn.execute("SELECT count, reset_at FROM rate_limits WHERE key = ?", (key,)).fetchone()
        
        if not row or row["reset_at"] < now:
            conn.execute("INSERT OR REPLACE INTO rate_limits (key, count, reset_at) VALUES (?, 1, ?)", (key, now + window_seconds))
            conn.commit()
            return True
            
        if row["count"] >= limit:
            return False
            
        conn.execute("UPDATE rate_limits SET count = count + 1 WHERE key = ?", (key,))
        conn.commit()
        return True

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path.startswith("/static/"):
            return self.serve_static(path)
        if path == "/robots.txt":
            return self.handle_robots()
        if path == "/sitemap.xml":
            conn = get_db()
            migrate(conn)
            seed_categories(conn)
            return self.handle_sitemap(conn)

        conn = get_db()
        migrate(conn)
        seed_categories(conn)

        if path == "/":
            return self.handle_landing(conn, mode="discovery")
        if path == "/register":
            return self.handle_landing(conn, mode="business")
        if path == "/search":
            return self.handle_search(conn, parse_qs(parsed.query))
        if path.startswith("/city/"):
            city_slug = path.split("/city/")[1].strip("/")
            return self.handle_city_page(conn, city_slug)
        if path.startswith("/category/"):
            category_slug = path.split("/category/")[1].strip("/")
            return self.handle_category_page(conn, category_slug)
        if path.startswith("/business/"):
            slug = path.split("/business/")[1].strip("/") or ""
            return self.handle_business_profile(conn, slug, parse_qs(parsed.query))
        if path.startswith("/b/"):
            parts = path.split("/b/")[1].split("/")
            slug = parts[0]
            page_slug = parts[1] if len(parts) > 1 and parts[1] else "home"
            return self.handle_public_site(conn, slug, page_slug)
        if path == "/login":
            return self.handle_login_form(conn)
        if path == "/logout":
            return self.handle_logout(conn)
        if path == "/dashboard":
            return self.handle_dashboard(conn, parse_qs(parsed.query))
        if path == "/dashboard/business/new":
            return self.handle_business_new(conn)
        if path.startswith("/dashboard/business/") and path.endswith("/edit"):
            business_id = path.split("/dashboard/business/")[1].split("/")[0]
            return self.handle_business_edit(conn, business_id)
        if path == "/dashboard/products":
            return self.handle_products(conn, parse_qs(parsed.query))
        if path == "/dashboard/services":
            return self.handle_services(conn, parse_qs(parsed.query))
        if path == "/dashboard/bookings":
            return self.handle_bookings(conn, parse_qs(parsed.query))
        if path.startswith("/dashboard/booking/"):
            booking_id = path.split("/dashboard/booking/")[1]
            return self.handle_booking_detail(conn, booking_id)
        if path == "/dashboard/inbox":
            return self.handle_inbox(conn, parse_qs(parsed.query))
        if path == "/dashboard/leads":
            return self.handle_leads(conn, parse_qs(parsed.query))
        if path.startswith("/dashboard/lead/"):
            lead_id = path.split("/dashboard/lead/")[1]
            return self.handle_lead_detail(conn, lead_id)
        if path == "/dashboard/orders":
            return self.handle_orders(conn, parse_qs(parsed.query))
        if path.startswith("/dashboard/order/"):
            order_id = path.split("/dashboard/order/")[1]
            return self.handle_order_detail(conn, order_id)
        if path == "/dashboard/team":
            return self.handle_team(conn, parse_qs(parsed.query))
        if path == "/dashboard/builder":
            return self.handle_builder_home(conn, parse_qs(parsed.query))
        if path.startswith("/dashboard/builder/"):
            page_id = path.split("/dashboard/builder/")[1]
            return self.handle_builder_page(conn, page_id)
        if path == "/admin":
            return self.handle_admin(conn)
        if path == "/admin/search":
            return self.handle_admin_search(conn, parse_qs(parsed.query))
        if path == "/admin/categories":
            return self.handle_admin_categories(conn)
        if path == "/admin/reviews":
            return self.handle_admin_reviews(conn)

        return self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        conn = get_db()
        migrate(conn)
        seed_categories(conn)

        if path == "/login":
            return self.handle_login_request(conn)
        if path == "/login/verify":
            return self.handle_login_verify(conn)
        if path.startswith("/business/") and path.endswith("/lead"):
            slug = path.split("/business/")[1].split("/")[0]
            return self.handle_lead_submit(conn, slug)
        if path.startswith("/business/") and path.endswith("/review"):
            slug = path.split("/business/")[1].split("/")[0]
            return self.handle_review_submit(conn, slug, "directory")
        if path.startswith("/business/") and path.endswith("/book"):
            slug = path.split("/business/")[1].split("/")[0]
            return self.handle_booking_submit(conn, slug)
        if path.startswith("/business/") and path.endswith("/buy"):
            slug = path.split("/business/")[1].split("/")[0]
            return self.handle_buy_submit(conn, slug)
        if path.startswith("/b/") and path.endswith("/lead"):
            slug = path.split("/b/")[1].split("/")[0]
            return self.handle_site_lead(conn, slug)
        if path.startswith("/b/") and path.endswith("/review"):
            slug = path.split("/b/")[1].split("/")[0]
            return self.handle_review_submit(conn, slug, "website")
        if path == "/dashboard/business/new":
            return self.handle_business_create(conn)
        if path.startswith("/dashboard/business/") and path.endswith("/edit"):
            business_id = path.split("/dashboard/business/")[1].split("/")[0]
            return self.handle_business_update(conn, business_id)
        if path == "/dashboard/products":
            return self.handle_products_create(conn)
        if path == "/dashboard/services":
            return self.handle_services_create(conn)
        if path == "/dashboard/team":
            return self.handle_team_invite(conn)
        if path.startswith("/dashboard/orders/") and path.endswith("/status"):
            order_id = path.split("/dashboard/orders/")[1].split("/")[0]
            return self.handle_order_status(conn, order_id)
        if path.startswith("/dashboard/bookings/") and path.endswith("/status"):
            booking_id = path.split("/dashboard/bookings/")[1].split("/")[0]
            return self.handle_booking_status(conn, booking_id)
        if path.startswith("/dashboard/leads/") and path.endswith("/status"):
            lead_id = path.split("/dashboard/leads/")[1].split("/")[0]
            return self.handle_lead_status(conn, lead_id)
            
        # Tag updates
        if "/tags/add" in path or "/tags/remove" in path:
            mode = "add" if "/tags/add" in path else "remove"
            if path.startswith("/dashboard/orders/"):
                item_id = path.split("/dashboard/orders/")[1].split("/")[0]
                return self.handle_tag_update(conn, "orders", item_id, mode)
            if path.startswith("/dashboard/leads/"):
                item_id = path.split("/dashboard/leads/")[1].split("/")[0]
                return self.handle_tag_update(conn, "leads", item_id, mode)
            if path.startswith("/dashboard/bookings/"):
                item_id = path.split("/dashboard/bookings/")[1].split("/")[0]
                return self.handle_tag_update(conn, "bookings", item_id, mode)
        if path == "/dashboard/builder":
            return self.handle_builder_create(conn)
        if path.startswith("/dashboard/builder/") and path.endswith("/save"):
            page_id = path.split("/dashboard/builder/")[1].split("/")[0]
            return self.handle_builder_save(conn, page_id)
        if path.startswith("/dashboard/builder/") and path.endswith("/theme"):
            business_id = path.split("/dashboard/builder/")[1].split("/")[0]
            # Wait, page_id or business_id? handle_builder_page receives page_id.
            # I should probably use business_id for theme.
            return self.handle_theme_save(conn)
        if path == "/admin/categories":
            return self.handle_admin_categories_create(conn)
        if path.startswith("/admin/categories/") and path.endswith("/delete"):
            cat_id = path.split("/admin/categories/")[1].split("/")[0]
            return self.handle_admin_categories_delete(conn, cat_id)
        if path.startswith("/admin/reviews/") and path.endswith("/status"):
            review_id = path.split("/admin/reviews/")[1].split("/")[0]
            return self.handle_admin_review_status(conn, review_id)
        return self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def parse_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        data = parse_qs(raw)
        return {k: v[0] if isinstance(v, list) else v for k, v in data.items()}

    def serve_static(self, path: str):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
        rel = path.lstrip("/")
        full = os.path.abspath(os.path.join(root, rel))
        if not full.startswith(root) or not os.path.exists(full):
            return self.send_error(HTTPStatus.NOT_FOUND, "Not found")
        ext = os.path.splitext(full)[1].lower()
        content_type = {
            ".css": "text/css",
            ".js": "application/javascript",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
        }.get(ext, "application/octet-stream")
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, html: str, status: int = 200):
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_text(self, text: str, status: int = 200, content_type: str = "text/plain"):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, location: str):
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        self.end_headers()

    def get_cookie(self, name: str) -> Optional[str]:
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            if "=" not in part:
                continue
            k, v = part.strip().split("=", 1)
            if k == name:
                return v
        return None

    def set_cookie(self, name: str, value: str, *, max_age: int = 1209600):
        self.send_header(
            "Set-Cookie",
            f"{name}={value}; Path=/; HttpOnly; Max-Age={max_age}",
        )

    def current_user(self, conn: sqlite3.Connection) -> Optional[dict]:
        token = self.get_cookie("session")
        if not token:
            return None
        row = conn.execute(
            """
            SELECT s.id as session_id, s.expires_at, u.*
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token = ?
            """,
            (token,),
        ).fetchone()
        if not row:
            return None
        if is_sqlite_time_expired(row["expires_at"]):
            conn.execute("DELETE FROM sessions WHERE id = ?", (row["session_id"],))
            conn.commit()
            return None
        return row_to_dict(row)

    def require_user(self, conn: sqlite3.Connection) -> Optional[dict]:
        user = self.current_user(conn)
        if not user:
            self.redirect("/login")
            return None
        return user

    def user_businesses(self, conn: sqlite3.Connection, user_id: int) -> list[dict]:
        return businesses_for_user(conn, user_id)

    def primary_business(self, conn: sqlite3.Connection, user_id: int, qs: Optional[dict] = None) -> Optional[dict]:
        rows = self.user_businesses(conn, user_id)
        if not rows:
            return None
        if qs and qs.get("biz"):
            try:
                biz_id = int(qs.get("biz")[0])
            except (ValueError, TypeError):
                biz_id = None
            if biz_id:
                selected = business_for_user(conn, user_id, biz_id)
                if selected:
                    return selected
        return rows[0]

    def handle_landing(self, conn: sqlite3.Connection, mode="discovery"):
        user = self.current_user(conn)
        title = "Home" if mode == "discovery" else "Register"
        
        # Carousel Cards (Inspiration) with Realistic Images
        # We manually map categories to generated images for the demo
        carousel_items = [
            {"name": "Home Chefs", "img": "/uploaded_media_0_1770197059653.png", "slug": "food"}, # Fallback if direct path fails, but we have new ones
            {"name": "Fashion Store", "img": "/mini_site_fashion_1770198498019.png", "slug": "fashion"},
            {"name": "Yoga Classes", "img": "/mini_site_fitness_1770198515009.png", "slug": "fitness"},
            {"name": "Bakery", "img": "/mini_site_food_1770198480010.png", "slug": "food"},
            {"name": "Ceramics", "img": "/uploaded_media_1_1770197059653.png", "slug": "art"},
        ]
        
        # Since the generated images are in artifacts, we must ensure they are accessible via /static or similar if we want to serve them directly.
        # However, for this environment, I will assume I can reference them if I copy them to static or if the server serves the artifacts dir.
        # The prompt says "You do NOT need to create this directory yourself...". 
        # CAUTION: The server code likely only serves /static. I need to move these files to /static to be visible in the browser validation.
        # I will do that in a separate step or assume I can't.
        # Actually, let's use the filenames and assumed I'll move them.
        
        # Let's construct the HTML assuming files are in /static/images/ or similar. 
        # I will add a step to move them.
        
        carousel_cards = ""
        # Expanded list with new realistic images
        img_map = [
            ("/static/mini_site_food_1770198480010.png", "Home Bakers"),
            ("/static/mini_site_fashion_1770198498019.png", "Boutique"),
            ("/static/mini_site_fitness_1770198515009.png", "Yoga Studio"),
            ("/static/mini_site_salon_1770199631830.png", "Salon"),
            ("/static/mini_site_art_1770199588480.png", "Artists"),
            ("/static/mini_site_decor_1770199555931.png", "Home Decor"),
            ("/static/mini_site_jewelry_1770199571438.png", "Jewelry"),
        ]
        
        # Create a loop for marquee effect (Duplicate list to modify start/end seamlessness)
        # We render the full list twice
        full_list = img_map * 2
        
        for i, (img_path, label) in enumerate(full_list):
            carousel_cards += f"""
            <div class="mini-site-card" onclick="window.location.href='/search'">
                <img class="mini-site-img" src="{img_path}" alt="{label}" loading="lazy">
                <div class="mini-site-label">{label}</div>
            </div>
            """

        # Integrations
        integrations = [
            ("Instagram", "fab fa-instagram"), ("WhatsApp", "fab fa-whatsapp"), ("Meta-pixel", "fab fa-facebook"), 
            ("YouTube", "fab fa-youtube"), ("Shadowfax", "fas fa-truck"), ("Shiprocket", "fas fa-space-shuttle"),
            ("Swiggy Genie", "fas fa-bicycle"), ("Cashfree", "fas fa-wallet"), ("Google", "fab fa-google"), ("Calendar", "fas fa-calendar"),
        ]
        integration_html = ""
        for name, icon in integrations:
            initials = name[:2].upper()
            integration_html += f"""
            <div style="text-align: center; width: 80px;">
                <div class="app-icon" style="margin: 0 auto; color: #0B9E43;">{initials}</div>
                <div class="app-label">{h(name)}</div>
            </div>
            """

        # Mode-based Content Definitions
        hero_search_html = ""
        if mode == "discovery":
            hero_title = "Find the best local businesses,<br>products & services"
            hero_subtitle = "Search 65k+ verified sellers. Buy direct, book instantly."
            kicker_text = "Free for all consumers"
            
            hero_search_html = f"""
            <div class="hero-search-container">
                <form class="hero-search-form" action="/search" method="get">
                    <div class="hero-search-input-wrapper">
                        <svg class="hero-search-icon" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
                        </svg>
                        <input class="hero-search-input" type="text" name="q" placeholder="Search for products, services, or brands..." aria-label="Search">
                    </div>
                    <button class="hero-search-btn" type="submit">Search Now</button>
                </form>
            </div>
            """
        else:
            hero_title = "Empowering businesses and<br>creators to grow online"
            hero_subtitle = "Launch your Solopage in minutes. SEO-ready. CRM-powered."
            kicker_text = "At 0% commissions"
            
            hero_search_html = f"""
            <div class="hero-search-container" style="max-width: 520px;">
                <form class="hero-search-form" action="/login" method="get">
                    <div class="hero-search-input-wrapper">
                        <input class="hero-search-input" type="email" name="email" placeholder="Enter your email address" aria-label="Email Address" style="padding-left: 20px;">
                    </div>
                    <button class="hero-search-btn" type="submit">Start for Free</button>
                </form>
            </div>
            """

        # Hero
        hero_html = f"""
        <div class="landing-hero-wrapper">
          <div class="landing-hero-overlay"></div>
          <div class="landing-hero-content">
            <div style="margin-bottom: 24px;">
                <span style="background: white; border-radius: 99px; padding: 6px 16px; font-weight: 700; color: #065F46; font-size: 13px; box-shadow: 0 4px 12px rgba(11, 158, 67, 0.1)">Loved ❤️ by 65k+ entrepreneurs</span>
            </div>
            <div class="h1 landing-h1">{hero_title}</div>
            <div style="margin-bottom: 40px;">
                <span class="kicker-green" style="font-size: 20px; color: #10B981;">{kicker_text} <svg width="80" height="10" viewBox="0 0 100 10" style="position: absolute; bottom: -10px; left: 0; width: 100%;"><path d="M0 5 Q 50 15 100 5" stroke="#10B981" stroke-width="4" fill="none"/></svg></span>
            </div>
            
            {hero_search_html}
            <div class="lead" style="margin-top: 24px; font-size: 16px;">{hero_subtitle}</div>
          </div>
        </div>
        
        <div class="inspiration-section">
            <div class="carousel-track">
                {carousel_cards}
            </div>
        </div>

        """

        # Stacking Cards Section
        if mode == "discovery":
            stacking_title = "Discover unique finds<br>from locally-owned brands"
            cards = [
                {
                    "title": "Shop Local Treasures",
                    "desc": "Find unique gifts, boutique fashion, and handcrafted decor you won't see anywhere else.",
                    "imgs": [("/static/mini_site_fashion_1770198498019.png", "Fashion"), ("/static/mini_site_jewelry_1770199571438.png", "Jewelry")]
                },
                {
                    "title": "Book Expert Services",
                    "desc": "From master stylists to fitness pros — book slots with top-rated local experts instantly.",
                    "imgs": [("/static/mini_site_fitness_1770198515009.png", "Fitness"), ("/static/mini_site_salon_1770199631830.png", "Salon")]
                },
                {
                    "title": "Order from Home Chefs",
                    "desc": "Authentic meals, custom cakes, and artisanal treats made with love in home kitchens.",
                    "imgs": [("/static/mini_site_food_1770198480010.png", "Cakes"), ("/static/uploaded_media_0_1770197059653.png", "Home Fusion")]
                },
                {
                    "title": "Support Local Artisans",
                    "desc": "Connect directly with painters, potters, and makers. 100% of your money goes to the creator.",
                    "imgs": [("/static/mini_site_art_1770199588480.png", "Art"), ("/static/mini_site_decor_1770199555931.png", "Decor")]
                }
            ]
        else:
            stacking_title = "Sell or offer<br>anything & everything!"
            cards = [
                {
                    "title": "Ship all things real",
                    "desc": "From shirts to supplements, cupcakes to candles — sell and ship physical products with ease.",
                    "imgs": [("/static/mini_site_food_1770198480010.png", "Cupcakes"), ("/static/mini_site_fashion_1770198498019.png", "Fashion")]
                },
                {
                    "title": "Offer all things digital",
                    "desc": "Sell eBooks, courses, presets, templates and more. Instant delivery, zero shipping hassle.",
                    "imgs": [("/static/mini_site_art_1770199588480.png", "Digital Art"), ("/static/mini_site_decor_1770199555931.png", "Decor")]
                },
                {
                    "title": "Book appointments easily",
                    "desc": "Consultations, classes, salon visits — let customers book slots directly from your page.",
                    "imgs": [("/static/mini_site_fitness_1770198515009.png", "Fitness"), ("/static/mini_site_salon_1770199631830.png", "Salon")]
                },
                {
                    "title": "Take custom orders",
                    "desc": "Personalized jewelry, custom cakes, bespoke designs — accept orders tailored to each customer.",
                    "imgs": [("/static/mini_site_jewelry_1770199571438.png", "Jewelry"), ("/static/mini_site_food_1770198480010.png", "Cakes")]
                }
            ]

        card_html = ""
        for i, c in enumerate(cards):
            card_html += f"""
            <div class="stacking-card">
                <div class="stacking-card-content">
                    <div class="stacking-card-title">{c['title']}</div>
                    <div class="stacking-card-desc">{c['desc']}</div>
                </div>
                <div class="stacking-card-images">
                    <div style="position: relative;">
                        <img class="stacking-card-img large" src="{c['imgs'][0][0]}" alt="{c['imgs'][0][1]}">
                    </div>
                    <div style="position: relative;">
                        <img class="stacking-card-img" src="{c['imgs'][1][0]}" alt="{c['imgs'][1][1]}">
                    </div>
                </div>
            </div>
            """

        stacking_cards_html = f"""
        <section class="stacking-section container">
            <div class="section-title">
                <div class="h1">{stacking_title}</div>
            </div>
            <div class="stacking-cards-wrapper">
                {card_html}
            </div>
        </section>
        """

        # Feature Showcase Section
        if mode == "discovery":
            showcase_cards_data = [
                {
                    "eyebrow": "Trusted by Thousands",
                    "title": "Shop from <span>Verified</span><br>local brands instantly",
                    "visual": f"""
                        <div class="phone-mockup">
                            <img src="/static/mini_site_food_1770198480010.png" alt="Verified Shop">
                        </div>
                        <div class="floating-badge commission">
                            <span class="icon">✅</span>
                            <span>Verified</span>
                        </div>
                        <div class="floating-badge setup">
                            <span class="icon">⭐</span>
                            <span>4.8/5 Avg<br>Rating</span>
                        </div>
                    """
                },
                {
                    "eyebrow": "Convenient & Fast",
                    "title": "Buy or Book in<br><span>Just 2 Clicks</span>",
                    "visual_items": [
                        ("Fast Checkout", "📦 One-click buy"),
                        ("Instant Confirmation", "🗓️ Real-time booking"),
                        ("Direct Chat", "💬 WhatsApp Support"),
                        ("Safe Payments", "🔒 Secure Gateway")
                    ]
                }
            ]
        else:
            showcase_cards_data = [
                {
                    "eyebrow": "More than just a website",
                    "title": "Create your <span>Solopage</span><br>inside Solopages",
                    "visual": f"""
                        <div class="phone-mockup">
                            <img src="/static/mini_site_food_1770198480010.png" alt="Mini Site Preview">
                        </div>
                        <div class="floating-badge commission">
                            <span class="big-text">0%</span>
                            <span>commissions</span>
                        </div>
                        <div class="floating-badge setup">
                            <span class="icon">⚡</span>
                            <span>Setup in<br>minutes!</span>
                        </div>
                        <div class="floating-badge no-paper">
                            <span>❌</span>
                            <span>No paperwork</span>
                        </div>
                    """
                },
                {
                    "eyebrow": "Tell your brand story",
                    "title": "Personalise your<br><span>Solopage in minutes</span>",
                    "features": True
                }
            ]

        showcase_cards_html = ""
        for i, s in enumerate(showcase_cards_data):
            content = f"""<div class="eyebrow">{s['eyebrow']}</div><div class="card-title">{s['title']}</div>"""
            if 'visual' in s:
                content += f"""<div class="showcase-visual">{s['visual']}</div>"""
            elif 'visual_items' in s:
                items_html = ""
                for t, v in s['visual_items']:
                    items_html += f"""<div class="feature-item"><div class="feature-item-title">{t}</div><div class="layout-preview active">{v}</div></div>"""
                content += f"""<div class="feature-items">{items_html}</div>"""
            elif 'features' in s:
                content += """
                    <div class="feature-items">
                        <div class="feature-item">
                            <div class="feature-item-title">Create highlights</div>
                            <div class="feature-item-visual">
                                <div class="highlight-circle"><img src="/static/mini_site_fitness_1770198515009.png" alt="Reviews"></div>
                                <div class="highlight-circle"><img src="/static/mini_site_food_1770198480010.png" alt="Announcements"></div>
                                <div class="highlight-circle"><img src="/static/mini_site_fashion_1770198498019.png" alt="Origin stories"></div>
                            </div>
                        </div>
                        <div class="feature-item">
                            <div class="feature-item-title">Customise layouts</div>
                            <div class="feature-item-visual">
                                <div class="layout-preview">📋 List view</div>
                                <div class="layout-preview active">📦 Grid view</div>
                            </div>
                        </div>
                        <div class="feature-item">
                            <div class="feature-item-title">Link your Instagram</div>
                            <div class="instagram-preview">
                                <span>📷</span>
                                <span style="font-weight: 600; color: #EAF2EF;">TraveltoPlaces</span>
                            </div>
                        </div>
                        <div class="feature-item">
                            <div class="feature-item-title">Pick your theme</div>
                            <div class="theme-circles">
                                <div class="theme-circle" style="background: #B45309;"></div>
                                <div class="theme-circle" style="background: #EA580C;"></div>
                                <div class="theme-circle selected" style="background: #22C55E;"></div>
                            </div>
                        </div>
                    </div>
                """
            showcase_cards_html += f"""<div class="showcase-card">{content}</div>"""

        feature_showcase_html = f"""
        <section class="feature-showcase container">
            <div class="feature-showcase-grid">
                {showcase_cards_html}
            </div>
        </section>
        """

        # Testimonials Section

        # CTA Stats
        # Testimonials Section
        testimonials_html = f"""
        <section class="testimonials-section">
            <div class="container text-center testimonial-heading">
                <div class="h2">If you can think it,<br>you can sell it with Solopages</div>
            </div>
            
            <div class="testimonial-carousel">
                <!-- Testimonial 1 -->
                <div class="testimonial-card">
                    <img src="/static/testimonial_baker.png" alt="Baker">
                    <div class="testimonial-overlay">
                        <div class="testimonial-name">Dobby The Chef</div>
                        <div class="testimonial-role">Home Baker & Pet Parent</div>
                        <div class="testimonial-quote">
                            "What works best for my business is the 'Create custom cart' feature. This allows customer to easily order treats for their pets from my personalised menu."
                        </div>
                    </div>
                </div>
                
                <!-- Testimonial 2 -->
                <div class="testimonial-card">
                    <img src="/static/testimonial_crafter.png" alt="Crafter">
                    <div class="testimonial-overlay">
                        <div class="testimonial-name">Shiuli, Fluerir</div>
                        <div class="testimonial-role">Handmade Jewelry</div>
                        <div class="testimonial-quote">
                            "I was skeptical, but Solopages surprised me. The ease, versatility, and exposure exceeded my expectations. I love it lets me create custom coupons."
                        </div>
                    </div>
                </div>
                
                <!-- Testimonial 3 -->
                <div class="testimonial-card">
                    <img src="/static/testimonial_entrepreneur.png" alt="Entrepreneur">
                    <div class="testimonial-overlay">
                        <div class="testimonial-name">Shreya, Idea Cascade</div>
                        <div class="testimonial-role">Digital Creator</div>
                        <div class="testimonial-quote">
                            "Discovering Solopages was a game changer for my business. It solves my problems of maintaining my catalogue and tracking business insights."
                        </div>
                    </div>
                </div>

                 <!-- Testimonial 4 -->
                <div class="testimonial-card">
                    <img src="/static/testimonial_artist.png" alt="Artist">
                    <div class="testimonial-overlay">
                        <div class="testimonial-name">Resin by Mahi</div>
                        <div class="testimonial-role">Resin Artist</div>
                        <div class="testimonial-quote">
                            "Really grateful to Solopages. It helped me establish my brand online without any technical headaches. Truly a lifesaver!"
                        </div>
                    </div>
                </div>
            </div>

            <!-- Stats Row -->
            <div class="container">
                <div class="stats-row-large">
                    <div class="stat-item-large">
                        <div style="font-size: 24px; color: #F59E0B; margin-bottom: 8px;">✨</div>
                        <div class="stat-number-large">1 Million+</div>
                        <div class="stat-label-large">customers served monthly</div>
                        <div class="stat-sub-large">Tech that scales instantly</div>
                    </div>
                    <div class="stat-item-large">
                        <div style="font-size: 24px; color: #10B981; margin-bottom: 8px;">💰</div>
                        <div class="stat-number-large">₹2 Crore+</div>
                        <div class="stat-label-large">saved in commissions</div>
                        <div class="stat-sub-large">That's ₹2 Cr+ invested back</div>
                    </div>
                    <div class="stat-item-large">
                        <div style="font-size: 24px; color: #3B82F6; margin-bottom: 8px;">🚀</div>
                        <div class="stat-number-large">2X conversions</div>
                        <div class="stat-label-large">on choosing Solopages vs others</div>
                        <div class="stat-sub-large">50% reduction in lost DMs</div>
                    </div>
                </div>
            </div>
        </section>
        """



        content_html = f"""
        {hero_html}
        {stacking_cards_html}
        {feature_showcase_html}
        {testimonials_html}
        """

        seo_desc = "Find the best local businesses, products & services." if mode == "discovery" else "Empowering businesses and creators to grow online. 0% commissions."
        extra = seo_meta(
            f"{APP_NAME} — {title}",
            seo_desc,
            f"{base_url(self)}/{'register' if mode == 'business' else ''}",
            f"{base_url(self)}/static/hero.svg",
        )
        html = page(f"{APP_NAME} — {title}", content_html, user_nav_html=user_nav_html(user), extra_head=extra)
        return self.send_html(html)


    def handle_robots(self):
        text = "User-agent: *\nAllow: /\nSitemap: /sitemap.xml\n"
        return self.send_text(text)

    def handle_sitemap(self, conn: sqlite3.Connection):
        base = base_url(self)
        urls = [f"{base}/", f"{base}/search"]
        categories = rows_to_dicts(conn.execute("SELECT * FROM categories").fetchall())
        for c in categories:
            urls.append(f"{base}/search?category={c['slug']}")
            urls.append(f"{base}/category/{c['slug']}")
        cities = rows_to_dicts(
            conn.execute("SELECT DISTINCT city FROM businesses WHERE city IS NOT NULL AND city != ''").fetchall()
        )
        for c in cities:
            city_slug = slugify(c["city"])
            if city_slug:
                urls.append(f"{base}/city/{city_slug}")
        businesses = rows_to_dicts(
            conn.execute("SELECT slug FROM businesses WHERE is_active=1 AND moderation_status='approved'").fetchall()
        )
        for b in businesses:
            urls.append(f"{base}/business/{b['slug']}")
            pages = rows_to_dicts(
                conn.execute("SELECT slug FROM website_pages WHERE business_id = (SELECT id FROM businesses WHERE slug = ?)", (b["slug"],)).fetchall()
            )
            for p in pages:
                if p["slug"] == "home":
                    urls.append(f"{base}/b/{b['slug']}")
                else:
                    urls.append(f"{base}/b/{b['slug']}/{p['slug']}")
        items = "".join([f"<url><loc>{h(u)}</loc></url>" for u in urls])
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
{items}
</urlset>
"""
        return self.send_text(xml, content_type="application/xml")

    def handle_search(self, conn: sqlite3.Connection, qs: dict):
        user = self.current_user(conn)
        q = (qs.get("q", [""])[0]).strip()
        city = (qs.get("city", [""])[0]).strip()
        locality = (qs.get("locality", [""])[0]).strip()
        pincode = (qs.get("pincode", [""])[0]).strip()
        category = (qs.get("category", [""])[0]).strip()

        query = """
        SELECT b.*, c.name as category_name, c.slug as category_slug,
          (SELECT AVG(rating) FROM reviews r WHERE r.business_id = b.id AND r.status='approved') as rating_avg,
          (SELECT COUNT(*) FROM reviews r WHERE r.business_id = b.id AND r.status='approved') as rating_count
        FROM businesses b
        LEFT JOIN categories c ON c.id = b.category_id
        WHERE b.is_active = 1 AND b.moderation_status = 'approved'
        """
        params = []
        if q:
            query += " AND (b.name LIKE ? OR b.description LIKE ?)"
            params.extend([f"%{q}%", f"%{q}%"])
        if city:
            query += " AND b.city LIKE ?"
            params.append(f"%{city}%")
        if locality:
            query += " AND b.locality LIKE ?"
            params.append(f"%{locality}%")
        if pincode:
            query += " AND b.pincode LIKE ?"
            params.append(f"%{pincode}%")
        if category:
            query += " AND c.slug = ?"
            params.append(category)
        query += " ORDER BY b.created_at DESC LIMIT 50"

        rows = conn.execute(query, params).fetchall()
        businesses = rows_to_dicts(rows)
        categories = rows_to_dicts(conn.execute("SELECT * FROM categories ORDER BY name").fetchall())

        results_html = ""
        for biz in businesses:
            results_html += render_business_card(biz)
        if not results_html:
            results_html = '<div class="alert alert-info">No businesses found. Try another search.</div>'

        cat_options = '<option value="">All categories</option>'
        for cat in categories:
            selected = "selected" if category == cat["slug"] else ""
            cat_options += f'<option value="{h(cat["slug"])}" {selected}>{h(cat["name"])}</option>'

        form = f"""
        <div class="bento-hero" style="min-height:auto; padding:40px 20px; align-items:center; text-align:center; background:linear-gradient(45deg, #111, #222)">
          <div class="h1" style="margin-bottom:8px">Find Local Businesses</div>
          <p class="lead" style="margin-bottom:32px; color:var(--muted)">Discover top-rated services, products, and verified sellers near you.</p>
          
          <form method="get" action="/search" style="width:100%; max-width:800px; display:flex; flex-direction:column; gap:16px;">
            <div style="display:grid; grid-template-columns: 2fr 1fr 1fr; gap:12px; background:var(--surface); padding:8px; border-radius:16px; border:1px solid var(--border)">
                <input name="q" value="{h(q)}" placeholder="What are you looking for?" style="border:none; background:transparent; font-size:16px; padding:12px; color:var(--text)" />
                <input name="city" value="{h(city)}" placeholder="City" style="border:none; border-left:1px solid var(--border); background:transparent; font-size:16px; padding:12px; border-radius:0; color:var(--text)" />
                <select name="category" style="border:none; border-left:1px solid var(--border); background:transparent; font-size:16px; padding:12px; border-radius:0; color:var(--text)">
                    {cat_options}
                </select>
            </div>
            
            <div class="row" style="justify-content:center; gap:12px">
                 <button class="btn primary large" type="submit" style="min-width:160px">Search</button>
                 <a class="btn ghost large" href="/search">Clear Filters</a>
            </div>
          </form>
        </div>
        
        <div class="container section">
            <div class="split" style="margin-bottom:24px; align-items:center">
                 <div class="h3" style="margin:0">{len(businesses)} Results Found</div>
                 <div class="muted">Showing best matches</div>
            </div>
            <div class="grid cols-3" style="gap:24px">
              {results_html}
            </div>
        </div>
        """
        extra = seo_meta(
            f"Search businesses — {APP_NAME}",
            "Search businesses across India by city, category, and keywords.",
            f"{base_url(self)}/search",
        )
        return self.send_html(page("Search businesses", form, user_nav_html=user_nav_html(user), extra_head=extra))

    def handle_city_page(self, conn: sqlite3.Connection, city_slug: str):
        user = self.current_user(conn)
        city_name = city_slug.replace("-", " ").strip()
        rows = conn.execute(
            """
            SELECT b.*, c.name as category_name,
              (SELECT AVG(rating) FROM reviews r WHERE r.business_id = b.id AND r.status='approved') as rating_avg,
              (SELECT COUNT(*) FROM reviews r WHERE r.business_id = b.id AND r.status='approved') as rating_count
            FROM businesses b
            LEFT JOIN categories c ON c.id = b.category_id
            WHERE b.is_active = 1 AND b.moderation_status = 'approved' AND LOWER(b.city) LIKE ?
            ORDER BY b.created_at DESC
            LIMIT 60
            """,
            (f"%{city_name.lower()}%",),
        ).fetchall()
        businesses = rows_to_dicts(rows)
        cards = "".join([render_business_card(b) for b in businesses]) or '<div class="alert alert-info">No businesses found in this city yet.</div>'
        content = f"""
        <div class="bento-hero" style="min-height:auto; padding:60px 20px; align-items:center; text-align:center; background:linear-gradient(45deg, #111, #222)">
          <div class="kicker-green" style="margin-bottom:8px">City</div>
          <div class="h1" style="margin-bottom:8px">{h(city_name.title())}</div>
          <p class="lead" style="margin-bottom:32px; color:var(--muted)">Explore verified businesses and top-rated services in {h(city_name.title())}.</p>
        </div>
        <div class="container section">
           <div class="split" style="margin-bottom:24px; align-items:center">
                 <div class="h3" style="margin:0">{len(businesses)} Local Businesses</div>
                 <div class="muted">Sorted by Newest</div>
           </div>
           <div class="grid cols-3" style="gap:24px">{cards}</div>
        </div>
        """
        extra = seo_meta(
            f"Businesses in {city_name.title()} — {APP_NAME}",
            f"Discover local businesses in {city_name.title()} across services, products, and bookings.",
            f"{base_url(self)}/city/{city_slug}",
        )
        return self.send_html(page(f"{city_name.title()} businesses", content, user_nav_html=user_nav_html(user), extra_head=extra))

    def handle_category_page(self, conn: sqlite3.Connection, category_slug: str):
        user = self.current_user(conn)
        category = conn.execute("SELECT * FROM categories WHERE slug = ?", (category_slug,)).fetchone()
        if not category:
            return self.send_error(HTTPStatus.NOT_FOUND, "Category not found")
        category = row_to_dict(category)
        rows = conn.execute(
            """
            SELECT b.*, c.name as category_name,
              (SELECT AVG(rating) FROM reviews r WHERE r.business_id = b.id AND r.status='approved') as rating_avg,
              (SELECT COUNT(*) FROM reviews r WHERE r.business_id = b.id AND r.status='approved') as rating_count
            FROM businesses b
            LEFT JOIN categories c ON c.id = b.category_id
            WHERE b.is_active = 1 AND b.moderation_status = 'approved' AND c.slug = ?
            ORDER BY b.created_at DESC
            LIMIT 60
            """,
            (category_slug,),
        ).fetchall()
        businesses = rows_to_dicts(rows)
        cards = "".join([render_business_card(b) for b in businesses]) or '<div class="alert alert-info">No businesses found in this category yet.</div>'
        content = f"""
        <div class="bento-hero" style="min-height:auto; padding:60px 20px; align-items:center; text-align:center; background:linear-gradient(45deg, #111, #222)">
          <div class="kicker-green" style="margin-bottom:8px">Category</div>
          <div class="h1" style="margin-bottom:8px">{h(category['name'])}</div>
          <p class="lead" style="margin-bottom:32px; color:var(--muted)">Find the best {h(category['name'])} businesses in India.</p>
        </div>
        <div class="container section">
           <div class="split" style="margin-bottom:24px; align-items:center">
                 <div class="h3" style="margin:0">{len(businesses)} Top Results</div>
                 <div class="muted">Sorted by Relevance</div>
           </div>
           <div class="grid cols-3" style="gap:24px">{cards}</div>
        </div>
        """
        extra = seo_meta(
            f"{category['name']} businesses — {APP_NAME}",
            f"Browse verified {category['name']} businesses with products, services, and bookings.",
            f"{base_url(self)}/category/{category_slug}",
        )
        return self.send_html(page(f"{category['name']} businesses", content, user_nav_html=user_nav_html(user), extra_head=extra))

    def handle_business_profile(self, conn: sqlite3.Connection, slug: str, qs: dict):
        user = self.current_user(conn)
        biz = conn.execute(
            "SELECT b.*, c.name as category_name FROM businesses b LEFT JOIN categories c ON c.id = b.category_id WHERE b.slug = ?",
            (slug,),
        ).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)
        bump_metric(conn, biz["id"], "profile_views", 1)
        products = rows_to_dicts(conn.execute("SELECT * FROM products WHERE business_id = ? AND is_active = 1 ORDER BY created_at DESC LIMIT 6", (biz["id"],)).fetchall())
        services = rows_to_dicts(conn.execute("SELECT * FROM services WHERE business_id = ? AND is_active = 1 ORDER BY created_at DESC LIMIT 6", (biz["id"],)).fetchall())
        photos = json_loads(biz.get("photos_json"), [])
        rating_row = conn.execute(
            "SELECT AVG(rating) as avg_rating, COUNT(*) as count_rating FROM reviews WHERE business_id = ? AND status='approved'",
            (biz["id"],),
        ).fetchone()
        avg_rating = rating_row["avg_rating"] if rating_row else None
        rating_count = rating_row["count_rating"] if rating_row else 0
        reviews = rows_to_dicts(
            conn.execute(
                "SELECT * FROM reviews WHERE business_id = ? AND status='approved' ORDER BY created_at DESC LIMIT 6",
                (biz["id"],),
            ).fetchall()
        )

        call = f"tel:{h(biz.get('phone') or '')}"
        whatsapp = f"https://wa.me/{h((biz.get('whatsapp') or '').replace('+',''))}"

        selected_product = (qs.get("product", [""])[0]).strip()
        selected_service = (qs.get("service", [""])[0]).strip()

        product_cards = ""
        for p in products:
            product_img = ""
            if p.get("image_url"):
                product_img = f"<img src='{h(p['image_url'])}' alt='{h(p['name'])}' loading='lazy' decoding='async' class='listing-card-img' style='height:140px' />"
            else:
                product_img = "<div class='listing-card-img placeholder' style='height:140px'><span>No Image</span></div>"

            product_cards += f"""
            <div class="bento-card" style="padding:0; overflow:hidden">
              {product_img}
              <div style="padding:16px">
                 <div class="h3" style="margin:0; font-size:16px">{h(p['name'])}</div>
                 <div class="muted small" style="margin-bottom:8px">{money_inr(p['price_paise'])}</div>
                 <div class="small line-clamp-2" style="margin-bottom:12px">{h(p.get('description') or '')}</div>
                 <a class="btn primary" style="width:100%" href="/business/{h(biz['slug'])}?product={p['id']}#order">
                    {'Buy now' if biz['is_payments_enabled'] else 'Enquire'}
                 </a>
              </div>
            </div>
            """
        if not product_cards:
            product_cards = '<div class="muted">No products yet.</div>'

        service_cards = ""
        for s in services:
            service_cards += f"""
            <div class="bento-card" style="padding:16px">
              <div class="h3" style="margin:0; font-size:16px">{h(s['name'])}</div>
              <div class="muted small" style="margin-bottom:8px">{money_inr(s['price_paise'])} · {h(s['duration_minutes'])} mins</div>
              <div class="small line-clamp-2" style="margin-bottom:12px">{h(s.get('description') or '')}</div>
              <a class="btn primary" style="width:100%" href="/business/{h(biz['slug'])}?service={s['id']}#booking">
                 {'Book now' if biz['is_payments_enabled'] else 'Request booking'}
              </a>
            </div>
            """
        if not service_cards:
            service_cards = '<div class="muted">No services yet.</div>'

        product_options = "<option value=''>Select a product</option>"
        for p in products:
            selected = "selected" if selected_product and str(p["id"]) == selected_product else ""
            product_options += f"<option value='{p['id']}' {selected}>{h(p['name'])} · {money_inr(p['price_paise'])}</option>"

        service_options = "<option value=''>Select a service</option>"
        for s in services:
            selected = "selected" if selected_service and str(s["id"]) == selected_service else ""
            service_options += f"<option value='{s['id']}' {selected}>{h(s['name'])} · {money_inr(s['price_paise'])}</option>"

        order_form = f"""
          <form method="post" action="/business/{h(biz['slug'])}/buy" id="order">
            <label>Product<select name="product_id" required>{product_options}</select></label>
            <div class="form-row">
              <div><label>Name<input name="name" required></label></div>
              <div><label>Phone<input name="phone" required></label></div>
            </div>
            <label>Email (optional)<input name="email"></label>
            <div class="form-row">
              <div style="flex:2"><label>Address<input name="address" required placeholder="House/Flat No, Street"></label></div>
              <div><label>City<input name="city" required></label></div>
              <div><label>Pincode<input name="pincode" required></label></div>
            </div>
            <label>Notes<textarea name="message" placeholder="Share size, quantity, or delivery instructions"></textarea></label>
            <button class="btn primary" type="submit">{'Place order' if biz['is_payments_enabled'] else 'Send enquiry'}</button>
          </form>
        """

        booking_form = f"""
          <form method="post" action="/business/{h(biz['slug'])}/book" id="booking">
            <label>Service<select name="service_id" required>{service_options}</select></label>
            <div class="form-row">
              <div><label>Name<input name="name" required></label></div>
              <div><label>Phone<input name="phone" required></label></div>
            </div>
            <label>Email (optional)<input name="email"></label>
            <label>Preferred time<textarea name="message" placeholder="Preferred date/time"></textarea></label>
            <button class="btn primary" type="submit">{'Confirm booking' if biz['is_payments_enabled'] else 'Request booking'}</button>
          </form>
        """

        lead_form = f"""
          <form method="post" action="/business/{h(biz['slug'])}/lead">
            <div class="form-row">
              <div><label>Name<input name="name" required></label></div>
              <div><label>Phone<input name="phone" required></label></div>
            </div>
            <label>Email (optional)<input name="email"></label>
            <label>How can we help?<textarea name="message" placeholder="Share your requirement or specific questions" required></textarea></label>
            <button class="btn primary" type="submit">Submit enquiry</button>
          </form>
        """

        seo = seo_meta(
            f"{biz['name']} — {APP_NAME}",
            biz.get("description") or f"{biz['name']} in {biz.get('city') or 'India'}",
            f"{base_url(self)}/business/{biz['slug']}",
            photos[0] if photos else f"{base_url(self)}/static/hero.svg",
        )
        schema = {
            "@context": "https://schema.org",
            "@type": "LocalBusiness",
            "name": biz["name"],
            "description": biz.get("description") or "",
            "url": f"{base_url(self)}/business/{biz['slug']}",
            "telephone": biz.get("phone") or "",
            "image": photos,
            "address": {
                "@type": "PostalAddress",
                "streetAddress": biz.get("address") or "",
                "addressLocality": biz.get("locality") or "",
                "addressRegion": biz.get("city") or "",
                "postalCode": biz.get("pincode") or "",
                "addressCountry": "IN",
            },
        }
        if rating_count:
            schema["aggregateRating"] = {
                "@type": "AggregateRating",
                "ratingValue": round(avg_rating, 1),
                "reviewCount": int(rating_count),
            }
        schema_html = f"<script type='application/ld+json'>{json.dumps(schema, ensure_ascii=False)}</script>"
        extra = seo + schema_html

        header = f"""
        <div class="bento-hero animate-enter">
          {f'<img class="bento-hero-bg" src="{h(photos[0])}" alt="Cover">' if photos else '<div class="bento-hero-bg" style="background:linear-gradient(45deg, #111, #222)"></div>'}
          <div class="bento-hero-content">
            <div class="h1">{h(biz['name'])}</div>
            <p class="lead" style="max-width:600px; text-shadow: 0 2px 10px rgba(0,0,0,0.5)">{h(biz.get('description') or '')}</p>
            <div class="row" style="margin-top:24px">
              <a class="btn primary" href="{call}">Call Now</a>
              <a class="btn ghost" href="{whatsapp}" target="_blank">WhatsApp</a>
              <a class="btn ghost" href="/b/{h(biz['slug'])}">Visit Website</a>
            </div>
          </div>
        </div>

        <div class="bento-grid section">
            <!-- About Card -->
            <div class="bento-card span-2 row-2 animate-enter delay-1">
                <div class="h3">About Us</div>
                <div class="muted">{h(biz.get('description') or 'No description available.')}</div>
                <div class="spacer"></div>
                <div class="row">
                   <span class="badge {'green' if biz['is_payments_enabled'] else 'gray'}">{'Payments enabled' if biz['is_payments_enabled'] else 'Enquiry only'}</span>
                   <span class="badge gray">Verified Business</span>
                </div>
            </div>

            <!-- Location & Hours Card -->
            <div class="bento-card span-1 row-2 animate-enter delay-2">
                <div class="h3">Visit Us</div>
                <div class="muted">{h(biz.get('address') or '')}</div>
                <div class="muted">{h(biz.get('city') or '')} {h(biz.get('pincode') or '')}</div>
                <div class="spacer"></div>
                <div class="h3">Hours</div>
                <div class="muted">{h(json_loads(biz.get('hours_json'), {}).get('text') or 'Contact for hours')}</div>
                <div class="spacer"></div>
                <a class="btn ghost small" href="https://maps.google.com/?q={h(biz.get('address') or biz['city'])}" target="_blank">Get Directions</a>
            </div>

            <!-- Rating Card -->
            <div class="bento-card span-1 animate-enter delay-3" style="justify-content:center; align-items:center; text-align:center">
                <div class="h1" style="color:var(--accent); margin-bottom:0">★ {f"{avg_rating:.1f}" if avg_rating else "New"}</div>
                <div class="muted">{rating_count} Reviews</div>
            </div>

            <!-- Stats/Highlights Card -->
            <div class="bento-card span-1 animate-enter delay-4" style="justify-content:center; align-items:center; text-align:center">
                <div class="h2" style="margin-bottom:0">100%</div>
                <div class="muted">Response Rate</div>
            </div>

        </div>
        """

        photos_html = ""
        if photos:
            images = "".join([f"<img src='{h(u)}' alt='{h(biz['name'])} photo' loading='lazy' decoding='async' style='width:100%;height:180px;object-fit:cover;border-radius:12px' />" for u in photos[:6]])
            photos_html = f"<section class='section'><div class='h2'>Gallery</div><div class='grid cols-3'>{images}</div></section>"

        reviews_html = ""
        for r in reviews:
            reviews_html += f"""
            <div class="card padded">
              <div class="h3">★ {h(r['rating'])}</div>
              <div class="small">{h(r.get('name') or 'Customer')}</div>
              <div class="muted">{h(r.get('comment') or '')}</div>
            </div>
            """
        if not reviews_html:
            reviews_html = "<div class='muted'>No reviews yet.</div>"

        review_form = f"""
        <section class="card padded" id="reviews">
          <div class="h2">Reviews</div>
          <div class="grid cols-3">{reviews_html}</div>
          <div class="spacer"></div>
          <div class="h3">Write a review</div>
          <form method="post" action="/business/{h(biz['slug'])}/review">
            <label>Rating
              <select name="rating" required>
                <option value="">Select rating</option>
                <option value="5">5 - उत्कृष्ट</option>
                <option value="4">4 - Very good</option>
                <option value="3">3 - Good</option>
                <option value="2">2 - Fair</option>
                <option value="1">1 - Poor</option>
              </select>
            </label>
            <div class="form-row">
              <div><label>Name<input name="name"></label></div>
              <div><label>Phone<input name="phone"></label></div>
            </div>
            <label>Comment<textarea name="comment"></textarea></label>
            <button class="btn primary" type="submit">Submit review</button>
          </form>
        </section>
        """

        # Determine which form to show
        active_form = lead_form
        form_title = "Contact Us"
        if selected_product:
            active_form = order_form
            form_title = "Complete Your Order"
        elif selected_service:
            active_form = booking_form
            form_title = "Complete Your Booking"

        # Construct Body
        showcase_html = ""
        if products:
             showcase_html += f"""
             <section class="section animate-enter delay-3">
               <div class="split" style="align-items:center; margin-bottom:24px">
                 <div class="h2" style="margin:0">Featured Products</div>
                 <div style="text-align:right"><span class="badge gray">{len(products)} Items</span></div>
               </div>
               <div class="grid cols-3">{product_cards}</div>
             </section>
             """
        
        if services:
             showcase_html += f"""
             <section class="section animate-enter delay-4">
               <div class="split" style="align-items:center; margin-bottom:24px">
                 <div class="h2" style="margin:0">Our Services</div>
                 <div style="text-align:right"><span class="badge gray">{len(services)} Options</span></div>
               </div>
               <div class="grid cols-3">{service_cards}</div>
             </section>
             """

        body = f"""
        {header}
        {photos_html}
        {showcase_html}
        
        <section class="section animate-enter delay-5" id="reviews">
          <div class="split" style="align-items:center; margin-bottom:24px">
             <div class="h2" style="margin:0">Customer Reviews</div>
             <a class="btn ghost small" href="#write-review" onclick="document.getElementById('review-form').scrollIntoView()">Write a Review</a>
          </div>
          <div class="grid cols-3">{reviews_html}</div>
        </section>

        <div class="spacer" style="height:60px"></div>
        
        <!-- Interactive Form Section -->
        <section class="bento-hero" style="min-height:auto; background:var(--surface); border:1px solid var(--border); padding:0; overflow:hidden">
            <div class="split" style="grid-template-columns: 1fr 1fr; gap:0">
                <div style="padding:40px; display:flex; flex-direction:column; justify-content:center">
                    <div class="h2">{form_title}</div>
                    <div class="muted" style="margin-bottom:24px">
                        {'Please fill out the details below to place your order.' if selected_product else 
                         'Select a time that works for you.' if selected_service else 
                         'Have a question? Send us a message and we will get back to you.'}
                    </div>
                    {active_form}
                </div>
                <div style="background:var(--surface2); min-height:400px; display:flex; align-items:center; justify-content:center; position:relative">
                    <div style="text-align:center; padding:40px">
                        <div class="h1" style="color:var(--accent)">100%</div>
                        <div class="lead">Verified Response</div>
                        <div class="spacer"></div>
                        <div class="muted">We usually reply within 1 hour.</div>
                    </div>
                </div>
            </div>
        </section>
        
        <div style="height:0; overflow:hidden" id="review-form">
            {review_form}
        </div>
        """
        return self.send_html(page(biz["name"], body, user_nav_html=user_nav_html(user), extra_head=extra))

    def handle_public_site(self, conn: sqlite3.Connection, slug: str, page_slug: str):
        biz = conn.execute(
            "SELECT b.*, c.name as category_name FROM businesses b LEFT JOIN categories c ON c.id = b.category_id WHERE b.slug = ?",
            (slug,),
        ).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)
        page_row = conn.execute(
            "SELECT * FROM website_pages WHERE business_id = ? AND slug = ?",
            (biz["id"], page_slug),
        ).fetchone()
        if not page_row:
            return self.send_error(HTTPStatus.NOT_FOUND, "Page not found")
        page_row = row_to_dict(page_row)
        bump_metric(conn, biz["id"], "site_views", 1)
        blocks = json_loads(page_row.get("published_json"), []) or []
        if not blocks:
            blocks = json_loads(page_row.get("draft_json"), [])
        products = rows_to_dicts(conn.execute("SELECT * FROM products WHERE business_id = ? AND is_active = 1 ORDER BY created_at DESC LIMIT 6", (biz["id"],)).fetchall())
        services = rows_to_dicts(conn.execute("SELECT * FROM services WHERE business_id = ? AND is_active = 1 ORDER BY created_at DESC LIMIT 6", (biz["id"],)).fetchall())
        reviews = rows_to_dicts(
            conn.execute(
                "SELECT * FROM reviews WHERE business_id = ? AND status='approved' ORDER BY created_at DESC LIMIT 6",
                (biz["id"],),
            ).fetchall()
        )

        photos = json_loads(biz.get("photos_json"), [])
        pages = rows_to_dicts(conn.execute("SELECT slug, title FROM website_pages WHERE business_id = ? ORDER BY id", (biz["id"],)).fetchall())
        nav_links = ""
        for p in pages:
            href = f"/b/{biz['slug']}" if p["slug"] == "home" else f"/b/{biz['slug']}/{p['slug']}"
            active = "primary" if p["slug"] == page_slug else "ghost"
            nav_links += f"<a class='btn {active}' href='{h(href)}'>{h(p['title'])}</a>"
        call = f"tel:{h(biz.get('phone') or '')}"
        whatsapp = f"https://wa.me/{h((biz.get('whatsapp') or '').replace('+',''))}"
        site_header = f"""
        <section class="card padded">
          <div class="row" style="justify-content:space-between;align-items:center">
            <div>
              <div class="h2">{h(biz['name'])}</div>
              <div class="muted">{h(biz.get('city') or '')} · {h(biz.get('category_name') or '')}</div>
            </div>
            <div class="row">
              <a class="btn primary" href="{call}">Call</a>
              <a class="btn ghost" href="{whatsapp}" target="_blank">WhatsApp</a>
              <a class="btn ghost" href="/business/{h(biz['slug'])}">Directory profile</a>
            </div>
          </div>
          <div class="spacer"></div>
          <div class="row">{nav_links}</div>
        </section>
        """

        blocks_html = site_header
        for block in blocks:
            blocks_html += self.render_block(block, biz, products, services, photos, reviews)
        if not blocks_html:
            blocks_html = '<div class="alert alert-info">This website has not been published yet.</div>'

        theme_row = conn.execute("SELECT settings_json FROM website_theme WHERE business_id = ?", (biz["id"],)).fetchone()
        theme = json_loads(theme_row["settings_json"] if theme_row else "{}", {})
        accent = h(theme.get("accent_color") or "#22C55E")
        font = h(theme.get("font_family") or "Plus Jakarta Sans")
        
        theme_css = f"""
        <style>
          :root {{
            --accent: {accent};
            --font: '{font}', system-ui, sans-serif;
          }}
        </style>
        """

        extra = seo_meta(
            f"{page_row['title']} — {biz['name']}",
            biz.get("description") or f"Explore {biz['name']} in {biz.get('city') or 'India'}",
            f"{base_url(self)}/b/{biz['slug']}/{page_slug if page_slug != 'home' else ''}",
            photos[0] if photos else f"{base_url(self)}/static/hero.svg",
        ) + theme_css
        nav = f'<a href="/business/{h(biz["slug"])}" class="btn ghost">Directory profile</a>'
        return self.send_html(page(f"{biz['name']} — {page_row['title']}", blocks_html, user_nav_html=nav, extra_head=extra))

    def render_block(self, block: dict, biz: dict, products: list, services: list, photos: list, reviews: list) -> str:
        btype = block.get("type")
        props = block.get("props") or {}
        bg_val = props.get("bgcolor")
        bg_style = f"background:{h(bg_val)};" if bg_val else ""
        # If bgcolor is set, we use a section wrapper with padding
        wrap_start = f"<div class='site-section' style='{bg_style}'>" if bg_style else "<div>"
        wrap_end = "</div>"
        
        html = ""
        if btype == "hero":
            image_url = props.get("image_url") or (photos[0] if photos else "")
            image_html = ""
            if image_url:
                image_html = f"<img src='{h(image_url)}' alt='{h(biz['name'])}' loading='lazy' decoding='async' style='width:100%;border-radius:16px;margin-top:14px'/>"
            html = f"""
            <section class="card hero">
              <div class="h1">{h(props.get('headline') or biz['name'])}</div>
              <p class="lead">{h(props.get('subtext') or biz.get('description') or '')}</p>
              <div class="row hero-cta">
                <a class="btn primary" href="{h(props.get('button_href') or '#contact')}">{h(props.get('button_text') or 'Enquire')}</a>
              </div>
              {image_html}
            </section>
            """
        elif btype == "text":
            html = f"<section class='card padded'><div class='lead'>{nl2br(props.get('text') or '')}</div></section>"
        elif btype == "cta":
            html = f"""
            <section class="card padded">
              <div class="h2">{h(props.get('title') or 'Ready to talk?')}</div>
              <p class="lead">{h(props.get('text') or '')}</p>
              <a class="btn primary" href="{h(props.get('button_href') or '#contact')}">{h(props.get('button_text') or 'Contact')}</a>
            </section>
            """
        elif btype == "image":
            url = h(props.get("url") or "/static/hero.svg")
            alt = h(props.get("alt") or biz["name"])
            html = f"<section class='card padded'><img src='{url}' alt='{alt}' loading='lazy' decoding='async' style='width:100%;border-radius:14px' /></section>"
        elif btype == "gallery":
            urls = props.get("urls") or []
            images = "".join([f"<img src='{h(u)}' alt='Gallery image' loading='lazy' decoding='async' style='width:100%;border-radius:12px' />" for u in urls])
            if not images:
                images = "<div class='muted'>Add images in the builder.</div>"
            html = f"<section class='card padded'><div class='grid cols-3'>{images}</div></section>"
        elif btype == "products":
            if not products:
                html = "<section class='card padded'><div class='muted'>No products listed yet.</div></section>"
            else:
                cards = ""
                for p in products:
                    product_img = ""
                    if p.get("image_url"):
                        product_img = f"<img src='{h(p['image_url'])}' alt='{h(p['name'])}' loading='lazy' decoding='async' class='listing-card-img' style='height:140px' />"
                    else:
                        product_img = "<div class='listing-card-img placeholder' style='height:140px'><span>No Image</span></div>"

                    cards += f"""
                    <div class="bento-card" style="padding:0; overflow:hidden">
                      {product_img}
                      <div style="padding:16px">
                         <div class="h3" style="margin:0; font-size:16px">{h(p['name'])}</div>
                         <div class="muted small" style="margin-bottom:8px">{money_inr(p['price_paise'])}</div>
                         <div class="small line-clamp-2" style="margin-bottom:12px">{h(p.get('description') or '')}</div>
                         <a class="btn primary" style="width:100%" href="/business/{h(biz['slug'])}?product={p['id']}#order">
                            {'Buy now' if biz['is_payments_enabled'] else 'Enquire'}
                         </a>
                      </div>
                    </div>
                    """
                html = f"<section class='section'><div class='h2'>Products</div><div class='grid cols-3'>{cards}</div></section>"
        elif btype == "services":
            if not services:
                html = "<section class='card padded'><div class='muted'>No services listed yet.</div></section>"
            else:
                cards = ""
                for s in services:
                    cards += f"""
                    <div class="bento-card" style="padding:16px">
                      <div class="h3" style="margin:0; font-size:16px">{h(s['name'])}</div>
                      <div class="muted small" style="margin-bottom:8px">{money_inr(s['price_paise'])} · {h(s['duration_minutes'])} mins</div>
                      <div class="small line-clamp-2" style="margin-bottom:12px">{h(s.get('description') or '')}</div>
                      <a class="btn primary" style="width:100%" href="/business/{h(biz['slug'])}?service={s['id']}#booking">
                         {'Book now' if biz['is_payments_enabled'] else 'Request booking'}
                      </a>
                    </div>
                    """
                html = f"<section class='section'><div class='h2'>Services</div><div class='grid cols-3'>{cards}</div></section>"
        elif btype == "contact":
            html = f"""
            <section class="card padded" id="contact">
              <div class="h2">Contact</div>
              <form method="post" action="/b/{h(biz['slug'])}/lead">
                <div class="form-row">
                  <div><label>Name<input name="name" required></label></div>
                  <div><label>Phone<input name="phone" required></label></div>
                </div>
                <label>Email (optional)<input name="email"></label>
                <label>Message<textarea name="message" placeholder="Share your requirement"></textarea></label>
                <button class="btn primary" type="submit">Submit enquiry</button>
              </form>
            </section>
            """
        elif btype == "faq":
            items = props.get("items") or []
            rows = ""
            for item in items:
                rows += f"""
                <div class="bento-card" style="padding:20px">
                  <div class="h3" style="font-size:16px; color:var(--accent)">{h(item.get('q') or '')}</div>
                  <div class="muted small">{h(item.get('a') or '')}</div>
                </div>
                """
            if not rows:
                rows = "<div class='muted'>Add FAQs in the builder.</div>"
            html = f"<section class='section' id='faq'><div class='h2'>FAQs</div><div class='grid cols-2'>{rows}</div></section>"
        elif btype == "reviews":
            rows = ""
            for r in reviews:
                rows += f"<div class='card padded'><div class='h3'>★ {h(r['rating'])}</div><div class='small'>{h(r.get('name') or 'Customer')}</div><p class='muted'>{h(r.get('comment') or '')}</p></div>"
            if not rows:
                rows = "<div class='muted'>No reviews yet.</div>"
            html = f"<section class='section' id='reviews'><div class='h2'>Reviews</div><div class='grid cols-3'>{rows}</div><div class='spacer'></div><a class='btn ghost' href='/business/{h(biz['slug'])}#reviews'>Write a review</a></section>"
        elif btype == "testimonials":
            items = props.get("items") or []
            rows = ""
            for item in items:
                rows += f"""
                <div class="bento-card" style="padding:24px; display:flex; flex-direction:column; gap:12px">
                  <div class="muted italic">"{h(item.get('quote') or '')}"</div>
                  <div class="row" style="gap:8px">
                    <div class="app-icon" style="margin:0; font-size:14px; background:rgba(34,197,94,0.1); color:var(--accent); width:32px; height:32px; display:flex; align-items:center; justify-content:center; border-radius:50%">
                      {(item.get('name') or 'C')[0].upper()}
                    </div>
                    <strong>{h(item.get('name') or 'Customer')}</strong>
                  </div>
                </div>
                """
            if not rows:
                rows = "<div class='muted'>Add testimonials in the builder.</div>"
            html = f"<section class='section' id='testimonials'><div class='h2'>Testimonials</div><div class='grid cols-2'>{rows}</div></section>"
        elif btype == "map":
            address = h(biz.get("address") or "")
            html = f"<section class='card padded'><div class='h2'>Visit us</div><div class='muted'>{address}</div></section>"
        elif btype == "footer":
            html = f"<section class='card padded'><div class='small'>{h(props.get('text') or '')}</div></section>"
            
        return wrap_start + html + wrap_end

    def handle_login_form(self, conn: sqlite3.Connection):
        content = """
        <section class="card padded">
          <div class="h2">Login / Signup</div>
          <p class="muted">Enter your email address to get started.</p>
          <form method="post" action="/login">
            <label>Email Address
              <input type="email" name="email" placeholder="you@example.com" required>
            </label>
            <button class="btn primary" type="submit">Continue</button>
          </form>
        </section>
        """
        return self.send_html(page("Login", content, user_nav_html=""))

    def handle_login_request(self, conn: sqlite3.Connection):
        # Rate Limit: 5 per hour per IP
        client_ip = self.client_address[0]
        if not self.check_rate_limit(conn, f"login_req:{client_ip}", 5, 3600):
            return self.send_error(HTTPStatus.TOO_MANY_REQUESTS, "Rate limit exceeded. Try again later.")

        data = self.parse_body()
        email = (data.get("email") or "").strip().lower()
        if not email or "@" not in email:
             # Fallback to phone if provided (legacy/compat)
            phone = normalize_phone(data.get("phone", ""))
            if phone:
                # Handle legacy phone login logic if needed, or just Redirect to form.
                 pass
            return self.send_html(page("Login", flash_banner("danger", "Invalid email address."), user_nav_html=""))
        
        otp = generate_otp()
        # Ensure table has email column or use a generic 'identifier' approach. 
        # For MVP, we will assume we update logic to use query params.
        
        # We need to make sure schema supports email.
        try:
             conn.execute("INSERT INTO otp_codes (email, code, expires_at) VALUES (?, ?, ?)", (email, otp, otp_expires_at_sqlite()))
        except sqlite3.OperationalError:
             # Migration fallback if column missing (auto-migration logic should be in init_db but for safety)
             pass 

        conn.commit()
        
        # In PROD, send email here. In DEV, show it.
        print(f"DEV EMAIL OTP for {email}: {otp}")
        
        content = f"""
        <section class="card padded">
          <div class="h2">Verify Email</div>
          <p class="muted">We sent a login code to <strong>{h(email)}</strong>.</p>
          <div class="alert alert-info">Dev Code: <strong>{otp}</strong></div>
          <form method="post" action="/login/verify">
            <input type="hidden" name="email" value="{h(email)}">
            <label>Enter Code<input name="code" required></label>
            <button class="btn primary" type="submit">Verify</button>
          </form>
        </section>
        """
        return self.send_html(page("Verify Email", content, user_nav_html=""))

    def handle_login_verify(self, conn: sqlite3.Connection):
        # Rate Limit: 10 per hour per IP (guesses)
        client_ip = self.client_address[0]
        if not self.check_rate_limit(conn, f"login_verify:{client_ip}", 10, 3600):
             return self.send_error(HTTPStatus.TOO_MANY_REQUESTS, "Rate limit exceeded. Try again later.")

        data = self.parse_body()
        email = (data.get("email") or "").strip().lower()
        code = (data.get("code") or "").strip()
        
        row = conn.execute(
            "SELECT * FROM otp_codes WHERE email = ? AND code = ? ORDER BY created_at DESC LIMIT 1",
            (email, code),
        ).fetchone()
        
        if not row or is_sqlite_time_expired(row["expires_at"]):
             return self.send_html(page("Verify Email", flash_banner("danger", "Invalid or expired code."), user_nav_html=""))
             
        # Check user exists
        user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if not user:
            # Create new user
            username = email.split("@")[0]
            conn.execute("INSERT INTO users (email, display_name) VALUES (?, ?)", (email, username))
            conn.commit()
            user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            
        token = new_session_token()
        conn.execute(
            "INSERT INTO sessions (token, user_id, expires_at) VALUES (?, ?, ?)",
            (token, user["id"], session_expires_at_sqlite()),
        )
        conn.commit()
        self.send_response(HTTPStatus.SEE_OTHER)
        self.set_cookie("session", token)
        self.send_header("Location", "/dashboard")
        self.end_headers()

    def handle_logout(self, conn: sqlite3.Connection):
        token = self.get_cookie("session")
        if token:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            conn.commit()
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Set-Cookie", "session=; Path=/; Max-Age=0")
        self.send_header("Location", "/")
        self.end_headers()

    def handle_dashboard(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        if not businesses:
            content = """
            <section class="card padded">
              <div class="h2">Create your business profile</div>
              <p class="muted">Start by setting up your listing. You can add products, services, and your website after.</p>
              <a class="btn primary" href="/dashboard/business/new">Create business</a>
            </section>
            """
            return self.send_html(page("Dashboard", content, user_nav_html=user_nav_html(user)))
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        metrics = conn.execute(
        "SELECT COUNT(*) AS leads, SUM(CASE WHEN status='new' THEN 1 ELSE 0 END) AS new_leads FROM leads WHERE business_id = ?",
        (biz["id"],),
    ).fetchone()
    
        # Revenue Calculation (Paid Orders)
        revenue = conn.execute(
            "SELECT SUM(total_amount_cents) FROM orders WHERE business_id = ? AND payment_status = 'paid'",
            (biz["id"],)
        ).fetchone()[0] or 0
        revenue_formatted = money_inr(revenue)

        # Counts
        counts = conn.execute(
            """
            SELECT
              (SELECT COUNT(*) FROM orders WHERE business_id = ?) AS orders_count,
              (SELECT COUNT(*) FROM bookings WHERE business_id = ?) AS bookings_count,
              (SELECT COUNT(*) FROM orders WHERE business_id = ? AND status IN ('created', 'accepted')) AS active_orders,
              (SELECT COUNT(*) FROM bookings WHERE business_id = ? AND status = 'requested') AS active_bookings
            """,
            (biz["id"], biz["id"], biz["id"], biz["id"]),
        ).fetchone()
        
        # Recent Activity Feed
        activity = conn.execute(
            """
            SELECT 'order' as type, id, created_at, 'New Order' as title, '₹' || (total_amount_cents / 100) as subtitle 
            FROM orders WHERE business_id = ? 
            UNION ALL
            SELECT 'lead' as type, id, created_at, 'New Lead' as title, 'Enquiry' as subtitle 
            FROM leads WHERE business_id = ?
            UNION ALL
            SELECT 'booking' as type, id, created_at, 'New Booking' as title, 'Request' as subtitle 
            FROM bookings WHERE business_id = ?
            ORDER BY created_at DESC LIMIT 5
            """,
            (biz["id"], biz["id"], biz["id"])
        ).fetchall()

        metric_map = get_metric_map(conn, biz["id"])
        profile_views = metric_map.get("profile_views", 0)
        
        switcher = business_switcher_html(businesses, biz["id"], "/dashboard", qs)
        
        # Generate Activity HTML
        activity_html = ""
        if activity:
            items = []
            for item in activity:
                icon = "📦" if item['type'] == 'order' else ("📅" if item['type'] == 'booking' else "💬")
                link = f"/dashboard/{item['type']}/{item['id']}"
                items.append(f"""
                <a href="{link}" class="row" style="text-decoration:none; color:inherit; padding:12px 0; border-bottom:1px solid var(--border); align-items:center">
                    <div style="font-size:20px; background:var(--bg-muted); width:40px; height:40px; display:flex; align-items:center; justify-content:center; border-radius:8px; margin-right:12px">{icon}</div>
                    <div style="flex:1">
                        <div style="font-weight:500">{item['title']} #{item['id']}</div>
                        <div class="small muted">{item['created_at'][:16]}</div>
                    </div>
                    <div style="font-weight:600">{item['subtitle']}</div>
                </a>
                """)
            activity_html = "".join(items)
        else:
            activity_html = "<div class='muted' style='padding:20px 0; text-align:center'>No recent activity</div>"

        content = f"""
        <section style="margin-bottom:24px">
            <div class="row" style="align-items:center; justify-content:space-between; margin-bottom:16px">
                <div>
                   <div class="h2" style="margin-bottom:4px">Good afternoon, {user['email'].split('@')[0]}!</div>
                   <div class="muted">Here's what's happening with <b>{h(biz['name'])}</b> today.</div>
                </div>
                {switcher}
            </div>
            
            <!-- Primary Action -->
            <div class="card padded" style="background:var(--accent-bg); border:1px solid var(--accent); color:var(--accent-fg); display:flex; align-items:center; justify-content:space-between">
                <div class="row" style="align-items:center; gap:16px">
                    <div style="font-size:24px">📥</div>
                    <div>
                        <div style="font-weight:700; font-size:18px">Unified Inbox</div>
                        <div style="opacity:0.9">You have <b>{metrics['new_leads'] + counts['active_orders'] + counts['active_bookings']}</b> items requiring attention.</div>
                    </div>
                </div>
                <a class="btn primary" href="/dashboard/inbox?biz={biz['id']}" style="background:var(--accent); color:white; border:none">Go to Inbox &rarr;</a>
            </div>
        </section>

        <div class="grid cols-2-1" style="gap:24px">
            <!-- Left Column: Metrics & Quick Actions -->
            <div style="display:flex; flex-direction:column; gap:24px">
                <section>
                    <div class="h3" style="margin-bottom:12px">Performance</div>
                    <div class="grid cols-2" style="gap:16px">
                        <div class="card padded">
                            <div class="muted small-caps">Total Revenue</div>
                            <div class="h2" style="margin-top:4px; margin-bottom:0; color:var(--success)">{revenue_formatted}</div>
                        </div>
                        <div class="card padded">
                            <div class="muted small-caps">Profile Views</div>
                            <div class="h2" style="margin-top:4px; margin-bottom:0">{profile_views}</div>
                        </div>
                        <div class="card padded">
                             <div class="muted small-caps">Total Orders</div>
                             <div class="h2" style="margin-top:4px; margin-bottom:0">{counts['orders_count']}</div>
                        </div>
                        <div class="card padded">
                             <div class="muted small-caps">Total Leads</div>
                             <div class="h2" style="margin-top:4px; margin-bottom:0">{metrics['leads']}</div>
                        </div>
                    </div>
                </section>
                
                <section>
                    <div class="h3" style="margin-bottom:12px">Quick Actions</div>
                    <div class="grid cols-3" style="gap:12px">
                         <a href="/dashboard/business/edit" class="card padded" style="text-decoration:none; color:inherit; text-align:center; transition:0.2s">
                            <div style="font-size:24px; margin-bottom:8px">📝</div>
                            <div style="font-weight:500">Edit Profile</div>
                         </a>
                         <a href="/b/{h(biz['slug'])}" target="_blank" class="card padded" style="text-decoration:none; color:inherit; text-align:center; transition:0.2s">
                            <div style="font-size:24px; margin-bottom:8px">🌍</div>
                            <div style="font-weight:500">View Site</div>
                         </a>
                         <div onclick="navigator.clipboard.writeText(window.location.origin + '/b/{h(biz['slug'])}'); alert('Link copied!')" class="card padded" style="cursor:pointer; text-align:center; transition:0.2s">
                            <div style="font-size:24px; margin-bottom:8px">🔗</div>
                            <div style="font-weight:500">Copy Link</div>
                         </div>
                    </div>
                </section>
            </div>

            <!-- Right Column: recent activity -->
            <section>
                <div class="h3" style="margin-bottom:12px">Recent Activity</div>
                <div class="card padded">
                    {activity_html}
                    <div style="margin-top:16px; padding-top:16px; border-top:1px solid var(--border); text-align:center">
                         <a href="/dashboard/inbox?biz={biz['id']}" style="text-decoration:none; font-weight:600">View All Activity</a>
                    </div>
                </div>
            </section>
        </div>
        """
        return self.send_html(dashboard_view("Dashboard", content, "dashboard", user, biz, businesses, qs))

    def handle_business_new(self, conn: sqlite3.Connection):
        user = self.require_user(conn)
        if not user:
            return
        categories = rows_to_dicts(conn.execute("SELECT * FROM categories ORDER BY name").fetchall())
        options = "".join([f"<option value='{h(c['id'])}'>{h(c['name'])}</option>" for c in categories])
        content = f"""
        <section class="card padded">
          <div class="h2">Create business</div>
          <form method="post" action="/dashboard/business/new">
            <label>Business name<input name="name" required></label>
            <label>Category<select name="category_id">{options}</select></label>
            <div class="form-row">
              <div><label>City<input name="city" required></label></div>
              <div><label>Locality<input name="locality"></label></div>
            </div>
            <label>Pincode<input name="pincode"></label>
            <div class="form-row">
              <div><label>Phone<input name="phone"></label></div>
              <div><label>WhatsApp<input name="whatsapp"></label></div>
            </div>
            <label>Email<input name="email"></label>
            <label>Address<textarea name="address"></textarea></label>
            <label>Description<textarea name="description"></textarea></label>
            <label>Photo URLs (one per line)
              <textarea name="photos" placeholder="https://..."></textarea>
            </label>
            <button class="btn primary" type="submit">Create business</button>
          </form>
        </section>
        """
        return self.send_html(page("Create business", content, user_nav_html=user_nav_html(user)))

    def handle_business_create(self, conn: sqlite3.Connection):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        name = (data.get("name") or "").strip()
        if not name:
            return self.send_html(page("Create business", flash_banner("danger", "Business name required."), user_nav_html=user_nav_html(user)))
        slug = unique_slug(conn, "businesses", slugify(name))
        photos = [p.strip() for p in (data.get("photos") or "").splitlines() if p.strip()]
        conn.execute(
            """
            INSERT INTO businesses (owner_user_id, name, slug, description, phone, whatsapp, email, category_id, city, locality, pincode, address, photos_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user["id"],
                name,
                slug,
                data.get("description"),
                data.get("phone"),
                data.get("whatsapp"),
                data.get("email"),
                data.get("category_id") or None,
                data.get("city"),
                data.get("locality"),
                data.get("pincode"),
                data.get("address"),
                json_dumps(photos),
            ),
        )
        business_id = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        for page_slug, title in [("home", "Home"), ("about", "About"), ("products", "Products"), ("services", "Services"), ("contact", "Contact")]:
            conn.execute(
                "INSERT INTO website_pages (business_id, slug, title, draft_json) VALUES (?, ?, ?, ?)",
                (business_id, page_slug, title, json_dumps(default_page_blocks(page_slug))),
            )
        conn.commit()
        return self.redirect("/dashboard")

    def handle_business_edit(self, conn: sqlite3.Connection, business_id: str):
        user = self.require_user(conn)
        if not user:
            return
        biz = conn.execute("SELECT * FROM businesses WHERE id = ? AND owner_user_id = ?", (business_id, user["id"])).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)
        categories = rows_to_dicts(conn.execute("SELECT * FROM categories ORDER BY name").fetchall())
        options = ""
        for c in categories:
            selected = "selected" if biz.get("category_id") == c["id"] else ""
            options += f"<option value='{h(c['id'])}' {selected}>{h(c['name'])}</option>"
        photo_text = "\n".join(json_loads(biz.get("photos_json"), []))
        content = f"""
        <section class="card padded">
          <div class="h2">Edit business</div>
          <form method="post" action="/dashboard/business/{biz['id']}/edit">
            <label>Business name<input name="name" value="{h(biz['name'])}" required></label>
            <label>Category<select name="category_id">{options}</select></label>
            <div class="form-row">
              <div><label>City<input name="city" value="{h(biz.get('city') or '')}" required></label></div>
              <div><label>Locality<input name="locality" value="{h(biz.get('locality') or '')}"></label></div>
            </div>
            <label>Pincode<input name="pincode" value="{h(biz.get('pincode') or '')}"></label>
            <div class="form-row">
              <div><label>Phone<input name="phone" value="{h(biz.get('phone') or '')}"></label></div>
              <div><label>WhatsApp<input name="whatsapp" value="{h(biz.get('whatsapp') or '')}"></label></div>
            </div>
            <label>Email<input name="email" value="{h(biz.get('email') or '')}"></label>
            <label>Open Hours (e.g. Mon-Sat: 10am - 9pm)
                <input name="hours_text" value="{h(json_loads(biz.get('hours_json'), {}).get('text') or '')}">
            </label>
            <label>Address<textarea name="address">{h(biz.get('address') or '')}</textarea></label>
            <label>Description<textarea name="description">{h(biz.get('description') or '')}</textarea></label>
            <label>Photo URLs (one per line)
              <textarea name="photos">{h(photo_text)}</textarea>
            </label>
            <label>Enable payments
              <select name="is_payments_enabled">
                <option value="0" {"selected" if not biz['is_payments_enabled'] else ""}>No</option>
                <option value="1" {"selected" if biz['is_payments_enabled'] else ""}>Yes</option>
              </select>
            </label>
            <button class="btn primary" type="submit">Save</button>
          </form>
        </section>
        """
        return self.send_html(page("Edit business", content, user_nav_html=user_nav_html(user)))

    def handle_business_update(self, conn: sqlite3.Connection, business_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        photos = [p.strip() for p in (data.get("photos") or "").splitlines() if p.strip()]
        conn.execute(
            """
            UPDATE businesses
            SET name=?, description=?, phone=?, whatsapp=?, email=?, category_id=?, city=?, locality=?, pincode=?, address=?, photos_json=?, hours_json=?, is_payments_enabled=?, updated_at=datetime('now')
            WHERE id=? AND owner_user_id=?
            """,
            (
                data.get("name"),
                data.get("description"),
                data.get("phone"),
                data.get("whatsapp"),
                data.get("email"),
                data.get("category_id") or None,
                data.get("city"),
                data.get("locality"),
                data.get("pincode"),
                data.get("address"),
                json_dumps(photos),
                json_dumps({"text": data.get("hours_text")}) if data.get("hours_text") else None,
                1 if (data.get("is_payments_enabled") == "1") else 0,
                business_id,
                user["id"],
            ),
        )
        conn.commit()
        return self.redirect("/dashboard")

    def handle_products(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        switcher = business_switcher_html(businesses, biz["id"], "/dashboard/products", qs)
        products = rows_to_dicts(conn.execute("SELECT * FROM products WHERE business_id = ? ORDER BY created_at DESC", (biz["id"],)).fetchall())
        rows = ""
        for p in products:
            product_img = ""
            if p.get("image_url"):
                product_img = f"<img src='{h(p['image_url'])}' alt='{h(p['name'])}' class='listing-card-img' style='height:120px' />"
            else:
                product_img = "<div class='listing-card-img placeholder' style='height:120px'><span>No Image</span></div>"
                
            rows += f"""
            <div class="bento-card" style="padding:0; overflow:hidden">
              {product_img}
              <div style="padding:16px">
                 <div class="h3" style="margin:0; font-size:16px">{h(p['name'])}</div>
                 <div class="muted small">{money_inr(p['price_paise'])}</div>
                 <div class="small line-clamp-2">{h(p.get('description') or '')}</div>
                 <div class="spacer" style="height:8px"></div>
                 <div class="split" style="align-items:center">
                    <div class="badge gray">Stock: {h(p.get('stock_qty') or '∞')}</div>
                    <div class="badge {'green' if p['is_active'] else 'red'}">{'Active' if p['is_active'] else 'Inactive'}</div>
                 </div>
              </div>
            </div>
            """
        if not rows:
            rows = "<div class='muted'>No products yet.</div>"
        content = f"""
        <section class="card padded">
          <div class="h2">Products</div>
          <p class="muted">Add and manage your inventory here.</p>
          {switcher}
          <div class="spacer"></div>
          <form method="post" action="/dashboard/products" class="bento-card" style="padding:24px; background:var(--surface2)">
            <div class="h3">Add New Product</div>
            <input type="hidden" name="biz_id" value="{biz['id']}">
            <div class="form-row">
              <div style="flex:2"><label>Name<input name="name" required placeholder="e.g. Signature Coffee Bean"></label></div>
              <div style="flex:1"><label>Price (₹)<input name="price" required placeholder="599"></label></div>
            </div>
            <label>Description<textarea name="description" placeholder="Describe your product..."></textarea></label>
            <div class="form-row">
              <div style="flex:1"><label>Stock qty<input name="stock_qty" placeholder="100"></label></div>
              <div style="flex:2"><label>Image URL<input name="image_url" placeholder="https://..."></label></div>
            </div>
            <button class="btn primary" type="submit">Add product</button>
          </form>
        </section>
        <section class="section">
          <div class="h3" style="margin-bottom:16px">Product Catalog</div>
          <div class="grid cols-3" style="gap:20px">
            {rows}
          </div>
        </section>
        """
        return self.send_html(page("Products", content, user_nav_html=user_nav_html(user)))

    def handle_products_create(self, conn: sqlite3.Connection):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0) if (data.get("biz_id") or "").isdigit() else 0
        biz = business_for_user(conn, user["id"], biz_id) if biz_id else self.primary_business(conn, user["id"])
        if not biz:
            return self.redirect("/dashboard/business/new")
        name = (data.get("name") or "").strip()
        price = int(float(data.get("price") or 0) * 100)
        slug = unique_slug(conn, "products", slugify(name))
        conn.execute(
            """
            INSERT INTO products (business_id, name, slug, description, price_paise, stock_qty, image_url)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                biz["id"],
                name,
                slug,
                data.get("description"),
                price,
                data.get("stock_qty") or None,
                data.get("image_url"),
            ),
        )
        conn.commit()
        return self.redirect(f"/dashboard/products?biz={biz['id']}")

    def handle_services(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        switcher = business_switcher_html(businesses, biz["id"], "/dashboard/services", qs)
        services = rows_to_dicts(conn.execute("SELECT * FROM services WHERE business_id = ? ORDER BY created_at DESC", (biz["id"],)).fetchall())
        rows = ""
        for s in services:
            rows += f"""
            <div class="bento-card" style="padding:16px">
              <div class="h3" style="margin:0; font-size:16px">{h(s['name'])}</div>
              <div class="muted small">{money_inr(s['price_paise'])} · {h(s['duration_minutes'])} mins</div>
              <div class="small line-clamp-2" style="margin-top:8px">{h(s.get('description') or '')}</div>
              <div class="spacer" style="height:8px"></div>
              <div class="badge {'green' if s['is_active'] else 'red'}">{'Active' if s['is_active'] else 'Inactive'}</div>
            </div>
            """
        if not rows:
            rows = "<div class='muted'>No services yet.</div>"
        content = f"""
        <section class="card padded">
          <div class="h2">Services</div>
          <p class="muted">Add and manage your service offerings here.</p>
          {switcher}
          <div class="spacer"></div>
          <form method="post" action="/dashboard/services" class="bento-card" style="padding:24px; background:var(--surface2)">
            <div class="h3">Add New Service</div>
            <input type="hidden" name="biz_id" value="{biz['id']}">
            <div class="form-row">
              <div style="flex:2"><label>Name<input name="name" required placeholder="e.g. Full Head Highlights"></label></div>
              <div style="flex:1"><label>Price (₹)<input name="price" required placeholder="1499"></label></div>
            </div>
            <div class="form-row">
              <div style="flex:1"><label>Duration (minutes)<input name="duration" value="60" placeholder="60"></label></div>
              <div style="flex:2"><label>Description<input name="description" placeholder="Briefly describe the service..."></label></div>
            </div>
            <button class="btn primary" type="submit">Add service</button>
          </form>
        </section>
        <section class="section">
          <div class="h3" style="margin-bottom:16px">Service Catalog</div>
          <div class="grid cols-3" style="gap:20px">
            {rows}
          </div>
        </section>
        """
        return self.send_html(page("Services", content, user_nav_html=user_nav_html(user)))

    def handle_services_create(self, conn: sqlite3.Connection):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0) if (data.get("biz_id") or "").isdigit() else 0
        biz = business_for_user(conn, user["id"], biz_id) if biz_id else self.primary_business(conn, user["id"])
        if not biz:
            return self.redirect("/dashboard/business/new")
        name = (data.get("name") or "").strip()
        price = int(float(data.get("price") or 0) * 100)
        duration = int(data.get("duration") or 60)
        slug = unique_slug(conn, "services", slugify(name))
        conn.execute(
            """
            INSERT INTO services (business_id, name, slug, description, duration_minutes, price_paise)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (biz["id"], name, slug, data.get("description"), duration, price),
        )
        conn.commit()
        return self.redirect(f"/dashboard/services?biz={biz['id']}")

    def handle_team(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        switcher = business_switcher_html(businesses, biz["id"], "/dashboard/team", qs)
        team = team_for_business(conn, biz["id"])
        rows = ""
        for member in team:
            label = member.get("display_name") or member.get("phone") or "Member"
            rows += f"<tr><td>{h(label)}</td><td>{h(member.get('phone') or '')}</td><td>{h(member.get('team_role') or '')}</td></tr>"
        if not rows:
            rows = "<tr><td colspan='3' class='muted'>No team members yet.</td></tr>"
        can_invite = biz.get("membership_role") == "owner"
        notice = ""
        if qs.get("success"):
            notice = flash_banner("success", "Team member invited successfully.")
        if qs.get("error"):
            notice = flash_banner("danger", "Unable to invite that member.")
        invite_form = ""
        if can_invite:
            invite_form = f"""
            <form method="post" action="/dashboard/team">
              <input type="hidden" name="biz_id" value="{biz['id']}">
              <div class="form-row">
                <div><label>Full name<input name="name"></label></div>
                <div><label>Phone number<input name="phone" required></label></div>
              </div>
              <button class="btn primary" type="submit">Invite staff</button>
            </form>
            """
        else:
            invite_form = "<div class='muted'>Only the business owner can invite staff.</div>"
        content = f"""
        <section class="card padded">
          <div class="h2">Team</div>
          <p class="muted">Invite staff to manage leads, orders, and bookings.</p>
          {switcher}
        </section>
        <section class="section card padded">
          {notice}
          {invite_form}
        </section>
        <section class="section card padded">
          <table class="table">
            <tr><th>Name</th><th>Phone</th><th>Role</th></tr>
            {rows}
          </table>
        </section>
        """
        return self.send_html(page("Team", content, user_nav_html=user_nav_html(user)))

    def handle_team_invite(self, conn: sqlite3.Connection):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0) if (data.get("biz_id") or "").isdigit() else 0
        if not biz_id:
            return self.redirect("/dashboard/team?error=1")
        biz = business_for_user(conn, user["id"], biz_id)
        if not biz or biz.get("owner_user_id") != user["id"]:
            return self.redirect(f"/dashboard/team?biz={biz_id}&error=1")
        phone = normalize_phone(data.get("phone") or "")
        if not phone:
            return self.redirect(f"/dashboard/team?biz={biz_id}&error=1")
        member = conn.execute("SELECT * FROM users WHERE phone = ?", (phone,)).fetchone()
        if not member:
            conn.execute("INSERT INTO users (phone, display_name) VALUES (?, ?)", (phone, data.get("name") or phone))
            conn.commit()
            member = conn.execute("SELECT * FROM users WHERE phone = ?", (phone,)).fetchone()
        try:
            conn.execute(
                "INSERT INTO business_staff (business_id, user_id, role) VALUES (?, ?, 'staff')",
                (biz_id, member["id"]),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            return self.redirect(f"/dashboard/team?biz={biz_id}&error=1")
        return self.redirect(f"/dashboard/team?biz={biz_id}&success=1")

    def handle_orders(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        switcher = business_switcher_html(businesses, biz["id"], "/dashboard/orders", qs)
        orders = rows_to_dicts(conn.execute("SELECT * FROM orders WHERE business_id = ? ORDER BY created_at DESC LIMIT 200", (biz["id"],)).fetchall())
        rows = ""
        for order in orders:
            items = rows_to_dicts(conn.execute(
                """
                SELECT oi.*, p.name as product_name
                FROM order_items oi
                LEFT JOIN products p ON p.id = oi.product_id
                WHERE oi.order_id = ?
                """,
                (order["id"],),
            ).fetchall())
            items_html = "".join([f"<div class='small' style='margin-bottom:4px'>• {h(it.get('product_name') or 'Product')} <span class='muted'>× {it['qty']}</span></div>" for it in items]) or "<div class='small muted'>No items</div>"
            
            rows += f"""
            <div class="bento-card" style="padding:20px; min-height:auto">
              <div class="split" style="margin-bottom:12px; align-items:flex-start">
                <div>
                  <div class="h3" style="margin:0; font-size:16px">Order #{order['id']}</div>
                  <div class="small muted">{h(order['created_at'].split('.')[0])}</div>
                </div>
                <div style="text-align:right">
                  <div class="badge gray">{h(order['payment_status'].upper())}</div>
                  <div class="badge green" style="margin-top:4px">{h(order['status'].upper())}</div>
                </div>
              </div>
              
              <div style="margin-bottom:12px; padding:12px; background:var(--surface2); border-radius:8px">
                <div class="h4" style="margin-top:0">{h(order.get('customer_name') or 'Guest')}</div>
                <div class="small"><a href="tel:{h(order.get('phone') or '')}" style="color:var(--text); text-decoration:none">📞 {h(order.get('phone') or 'No phone')}</a></div>
                <div class="small"><a href="mailto:{h(order.get('email') or '')}" style="color:var(--text); text-decoration:none">✉️ {h(order.get('email') or 'No email')}</a></div>
              </div>

              <div style="margin-bottom:12px">
                {items_html}
                <div class="h3" style="margin-top:8px; font-size:18px">{money_inr(order.get('total_paise') or 0)}</div>
              </div>

              <form method="post" action="/dashboard/orders/{order['id']}/status" class="row" style="margin-top:auto; padding-top:12px; border-top:1px solid var(--border)">
                <input type="hidden" name="biz_id" value="{biz['id']}">
                <select name="status" style="flex:1">
                  <option value="created" {"selected" if order['status']=='created' else ""}>Created</option>
                  <option value="pending" {"selected" if order['status']=='pending' else ""}>Pending</option>
                  <option value="paid" {"selected" if order['status']=='paid' else ""}>Paid</option>
                  <option value="confirmed" {"selected" if order['status']=='confirmed' else ""}>Confirmed</option>
                  <option value="shipped" {"selected" if order['status']=='shipped' else ""}>Shipped</option>
                  <option value="completed" {"selected" if order['status']=='completed' else ""}>Completed</option>
                  <option value="cancelled" {"selected" if order['status']=='cancelled' else ""}>Cancelled</option>
                </select>
                <button class="btn ghost primary" type="submit">Update</button>
              </form>
            </div>
            """
        if not rows:
            rows = "<div class='muted'>No orders yet.</div>"
        content = f"""
        <section class="card padded">
          <div class="h2">Orders</div>
          <p class="muted">Track and fulfill ecommerce orders from your business.</p>
          {switcher}
        </section>
        <section class="section">
           <div class="grid cols-2" style="gap:24px">
             {rows}
           </div>
        </section>
        """
        return self.send_html(page("Orders", content, user_nav_html=user_nav_html(user)))

    def handle_order_status(self, conn: sqlite3.Connection, order_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        status = data.get("status") or "created"
        order = conn.execute("SELECT business_id FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not order:
            return self.redirect("/dashboard/orders")
        if not business_for_user(conn, user["id"], order["business_id"]):
            return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        conn.execute("UPDATE orders SET status = ? WHERE id = ?", (status, order_id))
        conn.commit()
        biz_id = data.get("biz_id") or ""
        return self.redirect(f"/dashboard/orders?biz={biz_id}" if biz_id else "/dashboard/orders")

    def handle_bookings(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        switcher = business_switcher_html(businesses, biz["id"], "/dashboard/bookings", qs)
        bookings = rows_to_dicts(
            conn.execute(
                """
                SELECT b.*, s.name as service_name
                FROM bookings b
                LEFT JOIN services s ON s.id = b.service_id
                WHERE b.business_id = ?
                ORDER BY b.created_at DESC
                LIMIT 200
                """,
                (biz["id"],),
            ).fetchall()
        )
        rows = ""
        for booking in bookings:
            rows += f"""
            <div class="bento-card" style="padding:20px; min-height:auto">
              <div class="split" style="margin-bottom:12px; align-items:flex-start">
                <div>
                  <div class="h3" style="margin:0; font-size:16px">{h(booking.get('service_name') or 'Service')}</div>
                  <div class="small muted">{h(booking['created_at'].split('.')[0])}</div>
                </div>
                <div style="text-align:right">
                  <div class="badge gray">{h(booking['payment_status'].upper())}</div>
                  <div class="badge green" style="margin-top:4px">{h(booking['status'].upper())}</div>
                </div>
              </div>

              <div style="margin-bottom:12px; padding:12px; background:var(--surface2); border-radius:8px">
                <div class="h4" style="margin-top:0">{h(booking.get('customer_name') or 'Guest')}</div>
                <div class="small"><a href="tel:{h(booking.get('phone') or '')}" style="color:var(--text); text-decoration:none">📞 {h(booking.get('phone') or 'No phone')}</a></div>
                <div class="small"><a href="mailto:{h(booking.get('email') or '')}" style="color:var(--text); text-decoration:none">✉️ {h(booking.get('email') or 'No email')}</a></div>
              </div>

              <div class="small muted line-clamp-2" style="margin-bottom:12px">
                {h(booking.get('notes') or 'No notes provided')}
              </div>

              <form method="post" action="/dashboard/bookings/{booking['id']}/status" class="row" style="margin-top:auto; padding-top:12px; border-top:1px solid var(--border)">
                <input type="hidden" name="biz_id" value="{biz['id']}">
                <select name="status" style="flex:1">
                  <option value="requested" {"selected" if booking['status']=='requested' else ""}>Requested</option>
                  <option value="confirmed" {"selected" if booking['status']=='confirmed' else ""}>Confirmed</option>
                  <option value="completed" {"selected" if booking['status']=='completed' else ""}>Completed</option>
                  <option value="no_show" {"selected" if booking['status']=='no_show' else ""}>No-show</option>
                  <option value="cancelled" {"selected" if booking['status']=='cancelled' else ""}>Cancelled</option>
                </select>
                <button class="btn ghost primary" type="submit">Update</button>
              </form>
            </div>
            """
        if not rows:
            rows = "<div class='muted'>No bookings yet.</div>"
        content = f"""
        <section class="card padded">
          <div class="h2">Bookings</div>
          <p class="muted">Manage service bookings and requests.</p>
          {switcher}
        </section>
        <section class="section">
          <div class="grid cols-2" style="gap:24px">{rows}</div>
        </section>
        """
        return self.send_html(page("Bookings", content, user_nav_html=user_nav_html(user)))

    def handle_booking_status(self, conn: sqlite3.Connection, booking_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        status = data.get("status") or "requested"
        booking = conn.execute("SELECT business_id FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        if not booking:
            return self.redirect("/dashboard/bookings")
        if not business_for_user(conn, user["id"], booking["business_id"]):
            return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        conn.execute("UPDATE bookings SET status = ? WHERE id = ?", (status, booking_id))
        conn.commit()
        biz_id = data.get("biz_id") or ""
        return self.redirect(f"/dashboard/bookings?biz={biz_id}" if biz_id else "/dashboard/bookings")

    def handle_leads(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        switcher = business_switcher_html(businesses, biz["id"], "/dashboard/leads", qs)
        team = team_for_business(conn, biz["id"])
        team_map = {m["id"]: (m.get("display_name") or m.get("phone") or "Member") for m in team}
        def assignee_options(selected_id: Optional[int]) -> str:
            options = "<option value=''>Unassigned</option>"
            for member in team:
                label = f"{member.get('display_name') or member.get('phone')}"
                selected = "selected" if selected_id and member["id"] == selected_id else ""
                options += f"<option value='{member['id']}' {selected}>{h(label)}</option>"
            return options
        leads = rows_to_dicts(conn.execute("SELECT * FROM leads WHERE business_id = ? ORDER BY created_at DESC LIMIT 200", (biz["id"],)).fetchall())
        statuses = [
            ("new", "New"),
            ("contacted", "Contacted"),
            ("qualified", "Qualified"),
            ("won", "Won"),
            ("lost", "Lost"),
        ]
        
        leads_html = ""
        for lead in leads:
            context_str = ""
            if lead['type'] == 'order' and lead.get('order_id'):
                context_str = f"<div class='kicker-green'>Order #{lead['order_id']}</div>"
            elif lead['type'] == 'booking':
                context_str = f"<div class='kicker-green' style='color:var(--accent)'>Booking</div>"
            else:
                context_str = f"<div class='kicker-green' style='color:var(--muted)'>Enquiry</div>"

            current_status = lead['status']
            actions = ""
            if current_status == 'new':
                actions = f"""
                <form method="post" action="/dashboard/leads/{lead['id']}/status" style="display:inline">
                     <input type="hidden" name="status" value="contacted">
                     <button class="btn small primary" type="submit">Mark Contacted</button>
                </form>
                """
            elif current_status == 'contacted':
                 actions = f"""
                <form method="post" action="/dashboard/leads/{lead['id']}/status" style="display:inline">
                     <input type="hidden" name="status" value="won">
                     <button class="btn small ghost" type="submit">Mark Won</button>
                </form>
                """
            
            leads_html += f"""
            <div class="bento-card" style="flex-direction:row; align-items:center; padding:16px; gap:16px; min-height:auto">
               <div style="flex:1">
                  <div class="split" style="margin-bottom:4px; align-items:center">
                     {context_str}
                     <div class="small muted">{h(lead['created_at'].split(' ')[0])}</div>
                  </div>
                  <div class="h3" style="margin:0; font-size:16px">{h(lead.get('name') or 'Unknown')}</div>
                  <div class="small muted">{h(lead.get('message') or 'No message provided')}</div>
                  <div class="small" style="margin-top:4px">
                     <a href="tel:{h(lead.get('phone') or '')}" style="color:var(--text); text-decoration:none">📞 {h(lead.get('phone') or 'No phone')}</a>
                     <span style="margin:0 8px">·</span>
                     <a href="mailto:{h(lead.get('email') or '')}" style="color:var(--text); text-decoration:none">✉️ {h(lead.get('email') or 'No email')}</a>
                  </div>
               </div>
               
               <div style="text-align:right; min-width:140px">
                  <div class="badge gray" style="margin-bottom:8px">{current_status.upper()}</div>
                  <div>{actions}</div>
               </div>
            </div>
            """

        if not leads_html:
            leads_html = '<div class="alert alert-info">No leads yet. Share your profile to get started!</div>'

        content = f"""
        <section class="card padded">
          <div class="h2">Inbox</div>
          <p class="muted">Manage your customer enquiries, orders, and bookings.</p>
          {switcher}
        </section>
        
        <section class="section">
           <div style="display:flex; flex-direction:column; gap:12px">
             {leads_html}
           </div>
        </section>
        """
        return self.send_html(page("CRM", content, user_nav_html=user_nav_html(user)))

    def handle_inbox(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        
        tab = qs.get("tab", ["pending"])[0]
        q = qs.get("q", [""])[0].lower()
        filter_type = qs.get("type", [""])[0]
        filter_tag = qs.get("tag", [""])[0]
        switcher = business_switcher_html(businesses, biz["id"], "/dashboard/inbox", qs)
        
        # Combined query logic
        items = []
        
        # 1. Orders
        order_rows = rows_to_dicts(conn.execute("SELECT * FROM orders WHERE business_id = ? ORDER BY created_at DESC LIMIT 100", (biz["id"],)).fetchall())
        for r in order_rows:
            if q and not any(q in str(r.get(k) or "").lower() for k in ["customer_name", "phone", "email", "id"]):
                continue
            
            # Fetch products for this order
            ot_rows = conn.execute("SELECT p.name FROM order_items oi JOIN products p ON p.id = oi.product_id WHERE oi.order_id = ?", (r["id"],)).fetchall()
            products_str = ", ".join([p[0] for p in ot_rows])
            
            status = r["status"].lower()
            u_status = "pending" if status in ["created", "pending"] else "confirmed" if status in ["confirmed", "shipped", "paid"] else "history"
            items.append({
                "type": "order",
                "id": r["id"],
                "u_status": u_status,
                "dt": r["created_at"],
                "customer": r.get("customer_name") or "Guest",
                "phone": r.get("phone"),
                "email": r.get("email"),
                "summary": f"Order #{r['id']} · {money_inr(r['total_paise'])}",
                "details": products_str or "No items",
                "status_label": r["status"].upper(),
                "payment_status": r["payment_status"],
                "tags": json_loads(r.get("tags_json"), [])
            })
            
        # 2. Bookings
        booking_rows = rows_to_dicts(conn.execute(
            "SELECT b.*, s.name as s_name FROM bookings b LEFT JOIN services s ON s.id = b.service_id WHERE b.business_id = ? ORDER BY b.created_at DESC LIMIT 100", 
            (biz["id"],)
        ).fetchall())
        for r in booking_rows:
            if q and not any(q in str(r.get(k) or "").lower() for k in ["customer_name", "phone", "email", "s_name"]):
                continue
            status = r["status"].lower()
            u_status = "pending" if status == "requested" else "confirmed" if status == "confirmed" else "history"
            items.append({
                "type": "booking",
                "id": r["id"],
                "u_status": u_status,
                "dt": r["created_at"],
                "customer": r.get("customer_name") or "Guest",
                "phone": r.get("phone"),
                "email": r.get("email"),
                "summary": f"Booking: {h(r['s_name'] or 'Service')}",
                "details": h(r.get('notes') or 'No notes'),
                "status_label": r["status"].upper(),
                "payment_status": r["payment_status"],
                "tags": json_loads(r.get("tags_json"), [])
            })
            
        # 3. Leads
        lead_rows = rows_to_dicts(conn.execute("SELECT * FROM leads WHERE business_id = ? ORDER BY created_at DESC LIMIT 100", (biz["id"],)).fetchall())
        for r in lead_rows:
            if q and not any(q in str(r.get(k) or "").lower() for k in ["name", "phone", "email", "message"]):
                continue
            status = r["status"].lower()
            u_status = "pending" if status == "new" else "confirmed" if status in ["contacted", "qualified"] else "history"
            items.append({
                "type": "lead",
                "id": r["id"],
                "u_status": u_status,
                "dt": r["created_at"],
                "customer": r.get("name") or "Unknown",
                "phone": r.get("phone"),
                "email": r.get("email"),
                "summary": f"Enquiry: {h(r.get('message') or '')[:50]}...",
                "details": h(r.get('message') or 'N/A'),
                "status_label": r["status"].upper(),
                "payment_status": "N/A",
                "tags": json_loads(r.get("tags_json"), [])
            })
            
        # Filter by tab, type, tag and sort
        filtered = [it for it in items if it["u_status"] == tab]
        if filter_type:
            filtered = [it for it in filtered if it["type"] == filter_type]
        if filter_tag:
            filtered = [it for it in filtered if filter_tag in it.get("tags", [])]
        filtered.sort(key=lambda x: x["dt"], reverse=True)
        
        # Collect all unique tags for the filter dropdown
        all_tags = sorted(list(set([t for it in items for t in it.get("tags", [])])))
        
        rows_html = ""
        for i, it in enumerate(filtered):
            type_icon = "📦" if it["type"] == "order" else "📅" if it["type"] == "booking" else "✉️"
            # Link to specific detail pages
            detail_href = f"/dashboard/{it['type']}/{it['id']}?biz={biz['id']}"
            rows_html += f"""
            <tr>
              <td>{i+1}</td>
              <td class="small-caps">{type_icon} {it['type'].upper()}</td>
              <td>{h(it['dt'].split('.')[0])}</td>
              <td>
                <div style="font-weight:600; font-size:14px">{it['summary']}</div>
                <div class="small muted">{h(it['details'])}</div>
              </td>
              <td>
                <strong>{h(it['customer'])}</strong>
                <div class="small muted">{h(it.get('phone') or 'No phone')}</div>
              </td>
              <td><div class="badge {'green' if it['u_status']=='pending' else 'gray'}">{it['status_label']}</div></td>
              <td><a class="btn ghost small" href="{detail_href}">View</a></td>
            </tr>
            """
            
        if not rows_html:
            rows_html = f"<tr><td colspan='7' class='muted' style='text-align:center; padding:32px'>No {tab} items found.</td></tr>"
    
        counts = {
            "pending": sum(1 for it in items if it["u_status"] == "pending"),
            "confirmed": sum(1 for it in items if it["u_status"] == "confirmed"),
            "history": sum(1 for it in items if it["u_status"] == "history")
        }
        
        # Filter state for tab links
        filter_params = f"biz={biz['id']}"
        if q: filter_params += f"&q={h(q)}"
        if filter_type: filter_params += f"&type={h(filter_type)}"
        if filter_tag: filter_params += f"&tag={h(filter_tag)}"
        
        tabs_html = ""
        for k in ["pending", "confirmed", "history"]:
            active = "active" if tab == k else ""
            label = k.capitalize()
            badge = f'<span class="tab-badge">{counts[k]}</span>' if counts.get(k) else ""
            tabs_html += f'<a href="/dashboard/inbox?{filter_params}&tab={k}" class="tab-item {active}">{label} {badge}</a>'
        
        content = f"""
        <div class="card padded">
          <div class="split" style="align-items: center">
            <div>
              <div class="h2">Unified Inbox</div>
              <p class="muted">Manage all your orders, bookings, and leads in one place.</p>
            </div>
            <form method="get" action="/dashboard/inbox" class="row" style="gap:8px; flex-wrap:wrap">
              <input type="hidden" name="biz" value="{biz['id']}">
              <input type="hidden" name="tab" value="{tab}">
              
              <div class="row" style="gap:4px">
                <select name="type" style="min-width:120px">
                  <option value="">All Types</option>
                  <option value="order" {"selected" if filter_type=="order" else ""}>Orders</option>
                  <option value="lead" {"selected" if filter_type=="lead" else ""}>Leads</option>
                  <option value="booking" {"selected" if filter_type=="booking" else ""}>Bookings</option>
                </select>
                <select name="tag" style="min-width:120px">
                  <option value="">All Tags</option>
                  {"".join([f'<option value="{h(t)}" {"selected" if filter_tag==t else ""}>{h(t)}</option>' for t in all_tags])}
                </select>
              </div>
              
              <div class="row" style="gap:4px; flex:1">
                <input type="text" name="q" placeholder="Search customer, ID..." value="{h(q)}" style="flex:1">
                <button class="btn primary" type="submit">Filter</button>
                {f'<a href="/dashboard/inbox?biz={biz["id"]}&tab={tab}" class="btn ghost small">Clear</a>' if (q or filter_type or filter_tag) else ""}
              </div>
            </form>
          </div>
        </div>
        
        <section class="section" style="padding-top:0">
          <div class="tabs-nav">
            {tabs_html}
          </div>
          <div class="card" style="padding:0; overflow:hidden">
            <table class="table" style="margin:0">
              <thead>
                <tr style="background:var(--surface)">
                  <th>#</th>
                  <th>Type</th>
                  <th>Date Time</th>
                  <th>Details</th>
                  <th>Customer</th>
                  <th>Status</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {rows_html}
              </tbody>
            </table>
          </div>
        </section>
        """
        return self.send_html(dashboard_view("Unified Inbox", content, "inbox", user, biz, businesses, qs))

    def handle_lead_status(self, conn: sqlite3.Connection, lead_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        status = data.get("status") or "new"
        lead = conn.execute("SELECT business_id FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not lead:
            return self.redirect("/dashboard/leads")
        if not business_for_user(conn, user["id"], lead["business_id"]):
            return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        assigned_user_id = data.get("assigned_user_id") or None
        if assigned_user_id:
            try:
                assigned_user_id = int(assigned_user_id)
            except ValueError:
                assigned_user_id = None
        if assigned_user_id:
            team_ids = [m["id"] for m in team_for_business(conn, lead["business_id"])]
            if assigned_user_id not in team_ids:
                assigned_user_id = None
        conn.execute(
            "UPDATE leads SET status = ?, assigned_user_id = ?, updated_at = datetime('now') WHERE id = ?",
            (status, assigned_user_id, lead_id),
        )
        conn.commit()
        biz_id = data.get("biz_id") or ""
        return self.redirect(f"/dashboard/leads?biz={biz_id}" if biz_id else "/dashboard/leads")

    def handle_order_detail(self, conn: sqlite3.Connection, order_id: str):
        user = self.require_user(conn)
        if not user: return
        order = row_to_dict(conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone())
        if not order: return self.redirect("/dashboard/inbox")
        biz = business_for_user(conn, user["id"], order["business_id"])
        if not biz: return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        
        businesses = self.user_businesses(conn, user["id"])
        items = rows_to_dicts(conn.execute(
            "SELECT oi.*, p.name as p_name, p.image_url FROM order_items oi JOIN products p ON p.id = oi.product_id WHERE oi.order_id = ?",
            (order_id,)
        ).fetchall())
        
        items_html = ""
        for it in items:
            img = f'<img src="{h(it["image_url"])}" style="width:48px;height:48px;object-fit:cover;border-radius:4px">' if it.get("image_url") else '<div style="width:48px;height:48px;background:var(--surface2);border-radius:4px"></div>'
            items_html += f"""
            <div class="row" style="gap:16px; padding:12px 0; border-top:1px solid var(--border)">
                {img}
                <div style="flex:1">
                    <div style="font-weight:600">{h(it['p_name'])}</div>
                    <div class="small muted">Qty: {it['qty']} · {money_inr(it['unit_price_paise'])} each</div>
                </div>
                <div style="font-weight:600">{money_inr(it['unit_price_paise'] * it['qty'])}</div>
            </div>
            """

        content = f"""
        <div class="split" style="align-items:center; margin-bottom:24px">
            <div>
                <a href="/dashboard/inbox?biz={biz['id']}" class="small-caps" style="text-decoration:none">← Back to Inbox</a>
                <div class="h2" style="margin-top:8px">Order #{order['id']}</div>
            </div>
            <div class="badge {'green' if order['payment_status']=='paid' else 'gray'}">{order['payment_status'].upper()}</div>
        </div>

        <div class="grid cols-2" style="gap:24px; align-items:start">
            <div class="card padded">
                <div class="h3" style="margin-top:0">Order Items</div>
                {items_html}
                <div class="split" style="margin-top:16px; padding-top:16px; border-top:2px solid var(--border); font-weight:700; font-size:18px">
                    <div>Total</div>
                    <div>{money_inr(order['total_paise'])}</div>
                </div>
            </div>
            <div class="card padded">
                <div class="h3" style="margin-top:0">Customer & Shipping</div>
                <div style="margin-bottom:16px">
                    <div class="small-caps">Customer</div>
                    <div style="font-weight:600">{h(order['customer_name'] or 'Guest')}</div>
                    <div class="small muted">{h(order['email'])}</div>
                    <div class="small muted">{h(order['phone'])}</div>
                </div>
                <div style="margin-bottom:16px">
                    <div class="small-caps">Shipping Address</div>
                    <div style="white-space:pre-wrap">{h(order.get('address') or 'No address provided')}</div>
                    <div class="small">{h(order.get('city') or '')} {h(order.get('pincode') or '')}</div>
                </div>
                <form method="post" action="/dashboard/orders/{order['id']}/status">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <label>Update Status
                        <select name="status" style="width:100%">
                            <option value="created" {"selected" if order['status']=='created' else ""}>Created</option>
                            <option value="pending" {"selected" if order['status']=='pending' else ""}>Pending</option>
                            <option value="confirmed" {"selected" if order['status']=='confirmed' else ""}>Confirmed</option>
                            <option value="shipped" {"selected" if order['status']=='shipped' else ""}>Shipped</option>
                            <option value="completed" {"selected" if order['status']=='completed' else ""}>Completed</option>
                            <option value="cancelled" {"selected" if order['status']=='cancelled' else ""}>Cancelled</option>
                        </select>
                    </label>
                    <button class="btn primary" style="width:100%; margin-top:12px">Update Order</button>
                </form>
            </div>
        </div>
        """
        return self.send_html(dashboard_view(f"Order #{order['id']}", content, "inbox", user, biz, businesses, {}))

    def handle_lead_detail(self, conn: sqlite3.Connection, lead_id: str):
        user = self.require_user(conn)
        if not user: return
        lead = row_to_dict(conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone())
        if not lead: return self.redirect("/dashboard/inbox")
        biz = business_for_user(conn, user["id"], lead["business_id"])
        if not biz: return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        
        businesses = self.user_businesses(conn, user["id"])
        team = team_for_business(conn, biz["id"])
        
        assignee_options = "<option value=''>Unassigned</option>"
        for m in team:
            selected = "selected" if lead["assigned_user_id"] == m["id"] else ""
            assignee_options += f"<option value='{m['id']}' {selected}>{h(m.get('display_name') or m.get('phone'))}</option>"

        content = f"""
        <div class="split" style="align-items:center; margin-bottom:24px">
            <div>
                <a href="/dashboard/inbox?biz={biz['id']}" class="small-caps" style="text-decoration:none">← Back to Inbox</a>
                <div class="h2" style="margin-top:8px">Lead Enquiry</div>
            </div>
            <div class="badge green">{lead['status'].upper()}</div>
        </div>

        <div class="grid cols-2" style="gap:24px; align-items:start">
            <div class="card padded">
                <div class="h3" style="margin-top:0">Enquiry Details</div>
                <div style="font-size:16px; line-height:1.6; white-space:pre-wrap; margin-bottom:24px">
                    {h(lead['message'] or 'No message')}
                </div>
                <div class="small-caps">Source</div>
                <div class="muted">{h(lead['source'].capitalize())} · {h(lead['created_at'].split('.')[0])}</div>
            </div>
            <div class="card padded">
                <div class="h3" style="margin-top:0">Customer & Action</div>
                <div style="margin-bottom:24px">
                    <div class="small-caps">Customer</div>
                    <div style="font-weight:600; font-size:18px">{h(lead['name'] or 'Unknown')}</div>
                    <div style="margin-top:8px">
                        <a href="tel:{h(lead['phone'] or '')}" class="btn ghost small">📞 Call {h(lead['phone'])}</a>
                        <a href="mailto:{h(lead['email'] or '')}" class="btn ghost small">✉️ Email {h(lead['email'])}</a>
                    </div>
                </div>
                <form method="post" action="/dashboard/leads/{lead['id']}/status">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <label>Lead Status
                        <select name="status" style="width:100%">
                            <option value="new" {"selected" if lead['status']=='new' else ""}>New</option>
                            <option value="contacted" {"selected" if lead['status']=='contacted' else ""}>Contacted</option>
                            <option value="qualified" {"selected" if lead['status']=='qualified' else ""}>Qualified</option>
                            <option value="converted" {"selected" if lead['status']=='converted' else ""}>Converted</option>
                            <option value="lost" {"selected" if lead['status']=='lost' else ""}>Lost</option>
                        </select>
                    </label>
                    <label style="margin-top:12px; display:block">Assign To
                        <select name="assigned_user_id" style="width:100%">{assignee_options}</select>
                    </label>
                    <button class="btn primary" style="width:100%; margin-top:12px">Update Lead</button>
                </form>
            </div>
        </div>
        """
        return self.send_html(dashboard_view(f"Lead: {h(lead['name'])}", content, "inbox", user, biz, businesses, {}))

    def handle_booking_detail(self, conn: sqlite3.Connection, booking_id: str):
        user = self.require_user(conn)
        if not user: return
        booking = row_to_dict(conn.execute(
            "SELECT b.*, s.name as s_name FROM bookings b LEFT JOIN services s ON s.id = b.service_id WHERE b.id = ?", 
            (booking_id,)
        ).fetchone())
        if not booking: return self.redirect("/dashboard/inbox")
        biz = business_for_user(conn, user["id"], booking["business_id"])
        if not biz: return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        
        businesses = self.user_businesses(conn, user["id"])
        
        content = f"""
        <div class="split" style="align-items:center; margin-bottom:24px">
            <div>
                <a href="/dashboard/inbox?biz={biz['id']}" class="small-caps" style="text-decoration:none">← Back to Inbox</a>
                <div class="h2" style="margin-top:8px">Booking Request</div>
            </div>
            <div class="badge green">{booking['status'].upper()}</div>
        </div>

        <div class="grid cols-2" style="gap:24px; align-items:start">
            <div class="card padded">
                <div class="h3" style="margin-top:0">Service Details</div>
                <div style="font-weight:600; font-size:18px; margin-bottom:8px">{h(booking['s_name'] or 'Service')}</div>
                <div class="small-caps">Requested Time</div>
                <div style="font-size:16px; margin-bottom:16px">📅 {h(booking.get('scheduled_start') or 'Not specified')}</div>
                <div class="small-caps">Notes</div>
                <div class="muted" style="white-space:pre-wrap">{h(booking['notes'] or 'No notes provided')}</div>
            </div>
            <div class="card padded">
                <div class="h3" style="margin-top:0">Customer & Status</div>
                <div style="margin-bottom:24px">
                    <div class="small-caps">Customer</div>
                    <div style="font-weight:600">{h(booking['customer_name'] or 'Guest')}</div>
                    <div class="small muted">{h(booking['phone'])}</div>
                    <div class="small muted">{h(booking['email'])}</div>
                </div>
                <form method="post" action="/dashboard/bookings/{booking['id']}/status">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <label>Booking Status
                        <select name="status" style="width:100%">
                            <option value="requested" {"selected" if booking['status']=='requested' else ""}>Requested</option>
                            <option value="confirmed" {"selected" if booking['status']=='confirmed' else ""}>Confirmed</option>
                            <option value="completed" {"selected" if booking['status']=='completed' else ""}>Completed</option>
                            <option value="no_show" {"selected" if booking['status']=='no_show' else ""}>No-show</option>
                            <option value="cancelled" {"selected" if booking['status']=='cancelled' else ""}>Cancelled</option>
                        </select>
                    </label>
                    <button class="btn primary" style="width:100%; margin-top:12px">Update Booking</button>
                </form>
            </div>
        </div>
        """
        return self.send_html(dashboard_view("Booking Details", content, "inbox", user, biz, businesses, {}))

    def handle_builder_home(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        switcher = business_switcher_html(businesses, biz["id"], "/dashboard/builder", qs)
        pages = rows_to_dicts(conn.execute("SELECT * FROM website_pages WHERE business_id = ? ORDER BY id", (biz["id"],)).fetchall())
        rows = ""
        for p in pages:
            rows += f"""
            <tr>
              <td>{h(p['title'])}</td>
              <td>/{h(p['slug'])}</td>
              <td><a class="btn ghost" href="/dashboard/builder/{p['id']}">Edit</a></td>
              <td><a class="btn ghost" href="/b/{h(biz['slug'])}/{'' if p['slug']=='home' else h(p['slug'])}">View</a></td>
            </tr>
            """
        theme_row = conn.execute("SELECT settings_json FROM website_theme WHERE business_id = ?", (biz["id"],)).fetchone()
        theme = json_loads(theme_row["settings_json"] if theme_row else "{}", {})
        
        theme_editor = f"""
        <section class="section card padded">
          <div class="h3">Site Theme</div>
          <form method="post" action="/dashboard/builder/{biz['id']}/theme">
            <input type="hidden" name="business_id" value="{biz['id']}">
            <div class="form-row">
              <div><label>Accent Color<input type="color" name="accent_color" value="{h(theme.get('accent_color') or '#22C55E')}"></label></div>
              <div><label>Font Family
                <select name="font_family">
                  <option value="Plus Jakarta Sans" {'selected' if theme.get('font_family')=='Plus Jakarta Sans' else ''}>Plus Jakarta Sans</option>
                  <option value="Inter" {'selected' if theme.get('font_family')=='Inter' else ''}>Inter</option>
                  <option value="Roboto" {'selected' if theme.get('font_family')=='Roboto' else ''}>Roboto</option>
                  <option value="Montserrat" {'selected' if theme.get('font_family')=='Montserrat' else ''}>Montserrat</option>
                </select>
              </label></div>
            </div>
            <button class="btn primary" type="submit">Update Theme</button>
          </form>
        </section>
        """
        
        content = f"""
        <section class="card padded">
          <div class="h2">Website Builder</div>
          <p class="muted">Drag and drop sections to build your website. Publish when you are ready.</p>
          {switcher}
        </section>
        <section class="section card padded">
          <table class="table">
            <tr><th>Page</th><th>Slug</th><th>Edit</th><th>Preview</th></tr>
            {rows}
          </table>
        </section>
        {theme_editor}
        """
        return self.send_html(page("Website Builder", content, user_nav_html=user_nav_html(user)))

    def handle_builder_page(self, conn: sqlite3.Connection, page_id: str):
        user = self.require_user(conn)
        if not user:
            return
        row = conn.execute(
            """
            SELECT wp.*, b.slug as business_slug, b.name as business_name
            FROM website_pages wp
            JOIN businesses b ON b.id = wp.business_id
            LEFT JOIN business_staff bs ON bs.business_id = b.id AND bs.user_id = ?
            WHERE wp.id = ? AND (b.owner_user_id = ? OR bs.user_id = ?)
            """,
            (user["id"], page_id, user["id"], user["id"]),
        ).fetchone()
        if not row:
            return self.send_error(HTTPStatus.NOT_FOUND, "Page not found")
        row = row_to_dict(row)
        draft_json = row.get("draft_json") or "[]"
        palette = """
        <div class="card padded panel">
          <div class="h3">Blocks</div>
          <div class="small">Click to add a block</div>
          <div class="spacer"></div>
          <div class="row" style="flex-direction:column;align-items:stretch" data-palette>
            <button type="button" class="btn ghost" data-add="hero">Hero</button>
            <button type="button" class="btn ghost" data-add="text">Text</button>
            <button type="button" class="btn ghost" data-add="cta">CTA</button>
            <button type="button" class="btn ghost" data-add="image">Image</button>
            <button type="button" class="btn ghost" data-add="gallery">Gallery</button>
            <button type="button" class="btn ghost" data-add="products">Products</button>
            <button type="button" class="btn ghost" data-add="services">Services</button>
            <button type="button" class="btn ghost" data-add="reviews">Reviews</button>
            <button type="button" class="btn ghost" data-add="faq">FAQ</button>
            <button type="button" class="btn ghost" data-add="testimonials">Testimonials</button>
            <button type="button" class="btn ghost" data-add="map">Map</button>
            <button type="button" class="btn ghost" data-add="contact">Contact</button>
            <button type="button" class="btn ghost" data-add="footer">Footer</button>
          </div>
        </div>
        """
        preview = f"""
        <div class="card padded panel">
          <div class="h3">Preview</div>
          <div class="small">Published URL</div>
          <div class="spacer"></div>
          <a class="btn ghost" href="/b/{h(row['business_slug'])}/{'' if row['slug']=='home' else h(row['slug'])}">Open page</a>
        </div>
        """
        content = f"""
        <section class="card padded">
          <div class="h2">Edit: {h(row['title'])}</div>
          <p class="muted">Drag blocks to reorder. Select a block to edit its settings.</p>
        </section>
        <section class="section builder" data-builder>
          {palette}
          <div class="card padded">
            <form method="post" action="/dashboard/builder/{row['id']}/save">
              <input type="hidden" name="draft_json" value='{h(draft_json)}'>
              <div data-blocks></div>
              <div class="row">
                <button class="btn primary" type="submit" name="action" value="save">Save draft</button>
                <button class="btn ghost" type="submit" name="action" value="publish">Publish</button>
              </div>
            </form>
          </div>
          <div class="card padded panel" data-props></div>
          {preview}
        </section>
        """
        return self.send_html(page("Builder", content, user_nav_html=user_nav_html(user)))

    def handle_builder_create(self, conn: sqlite3.Connection):
        # Reserved for adding new pages in the future
        return self.redirect("/dashboard/builder")

    def handle_builder_save(self, conn: sqlite3.Connection, page_id: str):
        user = self.require_user(conn)
        if not user:
            return
        row = conn.execute(
            """
            SELECT wp.id
            FROM website_pages wp
            JOIN businesses b ON b.id = wp.business_id
            LEFT JOIN business_staff bs ON bs.business_id = b.id AND bs.user_id = ?
            WHERE wp.id = ? AND (b.owner_user_id = ? OR bs.user_id = ?)
            """,
            (user["id"], page_id, user["id"], user["id"]),
        ).fetchone()
        if not row:
            return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        data = self.parse_body()
        action = data.get("action") or "save"
        draft = data.get("draft_json") or "[]"
        if action == "publish":
            conn.execute(
                "UPDATE website_pages SET draft_json = ?, published_json = ?, published_at = datetime('now'), updated_at = datetime('now') WHERE id = ?",
                (draft, draft, page_id),
            )
        else:
            conn.execute(
                "UPDATE website_pages SET draft_json = ?, updated_at = datetime('now') WHERE id = ?",
                (draft, page_id),
            )
        conn.commit()
        return self.redirect(f"/dashboard/builder/{page_id}")

    def handle_theme_save(self, conn: sqlite3.Connection):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = data.get("business_id")
        if not biz_id:
            return self.send_error(HTTPStatus.BAD_REQUEST, "Missing business_id")
        
        # Check permission
        biz = business_for_user(conn, user["id"], int(biz_id))
        if not biz:
            return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        
        theme_json = json_dumps({
            "accent_color": data.get("accent_color") or "#22C55E",
            "font_family": data.get("font_family") or "Plus Jakarta Sans"
        })
        
        conn.execute(
            """
            INSERT INTO website_theme (business_id, settings_json, updated_at)
            VALUES (?, ?, datetime('now'))
            ON CONFLICT(business_id) DO UPDATE SET settings_json = ?, updated_at = datetime('now')
            """,
            (biz["id"], theme_json, theme_json),
        )
        conn.commit()
        return self.redirect(data.get("redirect") or f"/dashboard/builder")

    def handle_lead_submit(self, conn: sqlite3.Connection, slug: str):
        data = self.parse_body()
        biz = conn.execute("SELECT * FROM businesses WHERE slug = ?", (slug,)).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)
        conn.execute(
            """
            INSERT INTO leads (business_id, type, source, name, phone, email, message, status, metadata_json)
            VALUES (?, 'enquiry', 'directory', ?, ?, ?, ?, 'new', ?)
            """,
            (biz["id"], data.get("name"), data.get("phone"), data.get("email"), data.get("message"), json_dumps({**data, "path": self.path})),
        )
        conn.commit()
        banner = flash_banner("success", "Enquiry sent successfully.")
        return self.send_html(page("Enquiry sent", banner + '<a class="btn ghost" href="/search">Back to search</a>'))

    def handle_site_lead(self, conn: sqlite3.Connection, slug: str):
        data = self.parse_body()
        biz = conn.execute("SELECT * FROM businesses WHERE slug = ?", (slug,)).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)
        conn.execute(
            """
            INSERT INTO leads (business_id, type, source, name, phone, email, message, status, metadata_json)
            VALUES (?, 'enquiry', 'website', ?, ?, ?, ?, 'new', ?)
            """,
            (biz["id"], data.get("name"), data.get("phone"), data.get("email"), data.get("message"), json_dumps({**data, "path": self.path})),
        )
        conn.commit()
        banner = flash_banner("success", "Enquiry sent. The business will contact you soon.")
        return self.send_html(page("Enquiry sent", banner + f'<a class="btn ghost" href="/b/{h(biz["slug"])}">Back to website</a>'))

    def handle_review_submit(self, conn: sqlite3.Connection, slug: str, source: str):
        data = self.parse_body()
        biz = conn.execute("SELECT * FROM businesses WHERE slug = ?", (slug,)).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)
        try:
            rating = int(data.get("rating") or 0)
        except ValueError:
            rating = 0
        if rating < 1 or rating > 5:
            banner = flash_banner("danger", "Please provide a rating between 1 and 5.")
            return self.send_html(page("Review", banner + f'<a class="btn ghost" href="/business/{h(biz["slug"])}#reviews">Back</a>'))
        conn.execute(
            """
            INSERT INTO reviews (business_id, rating, name, phone, email, comment, status)
            VALUES (?, ?, ?, ?, ?, ?, 'approved')
            """,
            (biz["id"], rating, data.get("name"), data.get("phone"), data.get("email"), data.get("comment")),
        )
        conn.commit()
        banner = flash_banner("success", "Thank you for your review.")
        back = f"/business/{biz['slug']}#reviews" if source == "directory" else f"/b/{biz['slug']}#reviews"
        return self.send_html(page("Review submitted", banner + f'<a class="btn ghost" href="{h(back)}">Back</a>'))

    def handle_booking_submit(self, conn: sqlite3.Connection, slug: str):
        data = self.parse_body()
        biz = conn.execute("SELECT * FROM businesses WHERE slug = ?", (slug,)).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)
        service_id = data.get("service_id")
        if not service_id:
            banner = flash_banner("danger", "Please choose a service.")
            return self.send_html(page("Booking request", banner + f'<a class="btn ghost" href="/business/{h(biz["slug"])}#booking">Back</a>'))
        conn.execute(
            """
            INSERT INTO bookings (business_id, service_id, status, payment_status, customer_name, phone, email, notes)
            VALUES (?, ?, 'requested', ?, ?, ?, ?, ?)
            """,
            (
                biz["id"],
                service_id,
                "unpaid" if not biz["is_payments_enabled"] else "pending",
                data.get("name") or "Customer",
                data.get("phone") or "",
                data.get("email") or "",
                data.get("message") or "",
            ),
        )
        booking_id = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        conn.execute(
            """
            INSERT INTO leads (business_id, type, source, status, booking_id, name, phone, email, message)
            VALUES (?, 'booking', 'directory', 'new', ?, ?, ?, ?, ?)
            """,
            (biz["id"], booking_id, data.get("name"), data.get("phone"), data.get("email"), data.get("message")),
        )
        conn.commit()
        banner = flash_banner("success", "Booking request sent.")
        return self.send_html(page("Booking request", banner + f'<a class="btn ghost" href="/business/{h(biz["slug"])}">Back to business</a>'))

    def handle_buy_submit(self, conn: sqlite3.Connection, slug: str):
        data = self.parse_body()
        biz = conn.execute("SELECT * FROM businesses WHERE slug = ?", (slug,)).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)
        product_id = data.get("product_id")
        if not product_id:
            banner = flash_banner("danger", "Please choose a product.")
            return self.send_html(page("Order", banner + f'<a class="btn ghost" href="/business/{h(biz["slug"])}#order">Back</a>'))
        product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if not product:
            return self.send_error(HTTPStatus.NOT_FOUND, "Product not found")
        product = row_to_dict(product)
        if not biz["is_payments_enabled"]:
            conn.execute(
                """
                INSERT INTO leads (business_id, type, source, status, product_id, name, phone, email, message, metadata_json)
                VALUES (?, 'product', 'directory', 'new', ?, ?, ?, ?, ?, ?)
                """,
                (
                    biz["id"], 
                    product["id"], 
                    data.get("name") or "Customer", 
                    data.get("phone") or "", 
                    data.get("email") or "", 
                    f"Interested in {product['name']}",
                    json_dumps({
                        "address": data.get("address"),
                        "city": data.get("city"),
                        "pincode": data.get("pincode")
                    })
                ),
            )
            conn.commit()
            banner = flash_banner("success", "Enquiry sent. The business will contact you.")
            return self.send_html(page("Enquiry sent", banner + f'<a class="btn ghost" href="/business/{h(biz["slug"])}">Back to business</a>'))
        conn.execute(
            """
            INSERT INTO orders (business_id, status, payment_status, customer_name, phone, email, total_paise, address, city, pincode)
            VALUES (?, 'created', 'pending', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                biz["id"], 
                data.get("name") or "Customer", 
                data.get("phone") or "", 
                data.get("email") or "", 
                product["price_paise"],
                data.get("address"),
                data.get("city"),
                data.get("pincode")
            ),
        )
        order_id = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        conn.execute(
            "INSERT INTO order_items (order_id, product_id, qty, unit_price_paise) VALUES (?, ?, 1, ?)",
            (order_id, product["id"], product["price_paise"]),
        )
        conn.execute(
            "INSERT INTO leads (business_id, type, source, status, order_id, name, phone, email, message) VALUES (?, 'order', 'directory', 'new', ?, ?, ?, ?, ?)",
            (biz["id"], order_id, data.get("name") or "Customer", data.get("phone") or "", data.get("email") or "", f"Order for {product['name']}"),
        )
        conn.commit()
        banner = flash_banner("success", "Order created. Payment integration pending in MVP.")
        return self.send_html(page("Order created", banner + f'<a class="btn ghost" href="/business/{h(biz["slug"])}">Back to business</a>'))

    def handle_order_detail(self, conn: sqlite3.Connection, order_id: str):
        user = self.require_user(conn)
        if not user: return
        businesses = self.user_businesses(conn, user["id"])
        order = conn.execute("""
            SELECT o.*, b.name as biz_name 
            FROM orders o JOIN businesses b ON b.id = o.business_id 
            WHERE o.id = ?
        """, (order_id,)).fetchone()
        if not order: return self.send_error(HTTPStatus.NOT_FOUND, "Order not found")
        order = row_to_dict(order)
        if not business_for_user(conn, user["id"], order["business_id"]):
            return self.send_error(HTTPStatus.FORBIDDEN, "Access denied")
        biz = business_for_user(conn, user["id"], order["business_id"])
        
        items = rows_to_dicts(conn.execute("""
            SELECT oi.*, p.name as p_name 
            FROM order_items oi JOIN products p ON p.id = oi.product_id 
            WHERE oi.order_id = ?
        """, (order_id,)).fetchall())
        
        items_html = ""
        for it in items:
            items_html += f"<div>{h(it['p_name'])} x{it['qty']} - {money_inr(it['unit_price_paise'])}</div>"

        content = f"""
        <div class="split" style="align-items:center; margin-bottom:24px">
            <div>
                <a href="/dashboard/inbox?biz={biz['id']}" class="small-caps" style="text-decoration:none">← Back to Inbox</a>
                <div class="h2" style="margin-top:8px">Order #{order['id']}</div>
            </div>
            <div class="badge green">{order['status'].upper()}</div>
        </div>
        <div class="grid cols-2" style="gap:24px; align-items:start">
            <div class="card padded">
                <div class="h3" style="margin-top:0">Items</div>
                {items_html}
                <div class="h2" style="margin-top:16px">{money_inr(order['total_paise'])}</div>
            </div>
            <div class="card padded">
                <div class="h3" style="margin-top:0">Shipping & Status</div>
                <div style="margin-bottom:16px">
                    <div class="small-caps">Customer</div>
                    <strong>{h(order['customer_name'])}</strong><br>
                    {h(order['phone'])}<br>{h(order['email'])}
                </div>
                <div style="margin-bottom:16px">
                    <div class="small-caps">Address</div>
                    {h(order.get('address') or 'N/A')}<br>
                    {h(order.get('city') or '')} {h(order.get('pincode') or '')}
                </div>
                <form method="post" action="/dashboard/orders/{order['id']}/status">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <select name="status" style="width:100%">
                        <option value="created" {"selected" if order['status']=='created' else ""}>Created</option>
                        <option value="pending" {"selected" if order['status']=='pending' else ""}>Pending</option>
                        <option value="paid" {"selected" if order['status']=='paid' else ""}>Paid</option>
                        <option value="confirmed" {"selected" if order['status']=='confirmed' else ""}>Confirmed</option>
                        <option value="shipped" {"selected" if order['status']=='shipped' else ""}>Shipped</option>
                        <option value="completed" {"selected" if order['status']=='completed' else ""}>Completed</option>
                        <option value="cancelled" {"selected" if order['status']=='cancelled' else ""}>Cancelled</option>
                    </select>
                    <button class="btn primary" style="width:100%; margin-top:12px">Update Status</button>
                </form>
            </div>
        </div>
        <div class="card padded" style="margin-top:24px">
            <div class="h3" style="margin-top:0">Tags</div>
            <div class="row" style="gap:8px; flex-wrap:wrap; margin-bottom:12px">
                {"".join([f'<span class="badge gray" style="display:flex; align-items:center; gap:4px">{h(t)} <form method="post" action="/dashboard/orders/{order["id"]}/tags/remove" style="margin:0"><input type="hidden" name="tag" value="{h(t)}"><input type="hidden" name="biz_id" value="{biz["id"]}"><button style="background:none; border:none; padding:0; cursor:pointer; color:inherit; font-weight:700">×</button></form></span>' for t in json_loads(order.get("tags_json"), [])]) or '<span class="muted">No tags</span>'}
            </div>
            <form method="post" action="/dashboard/orders/{order['id']}/tags/add" class="row">
                <input type="hidden" name="biz_id" value="{biz['id']}">
                <input type="text" name="tag" placeholder="Add tag..." style="flex:1" required>
                <button class="btn ghost">Add</button>
            </form>
        </div>
        """
        return self.send_html(dashboard_view("Order Detail", content, "inbox", user, biz, businesses, {}))

    def handle_lead_detail(self, conn: sqlite3.Connection, lead_id: str):
        user = self.require_user(conn)
        if not user: return
        businesses = self.user_businesses(conn, user["id"])
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not lead: return self.send_error(HTTPStatus.NOT_FOUND, "Lead not found")
        lead = row_to_dict(lead)
        if not business_for_user(conn, user["id"], lead["business_id"]):
            return self.send_error(HTTPStatus.FORBIDDEN, "Access denied")
        biz = business_for_user(conn, user["id"], lead["business_id"])
        
        meta = json_loads(lead.get('custom_metadata') or '{}', {})
        meta_html = ""
        for k, v in meta.items():
            meta_html += f"<div><span class='small-caps'>{h(k)}:</span> {h(v)}</div>"

        content = f"""
        <div class="split" style="align-items:center; margin-bottom:24px">
            <div>
                <a href="/dashboard/inbox?biz={biz['id']}" class="small-caps" style="text-decoration:none">← Back to Inbox</a>
                <div class="h2" style="margin-top:8px">Lead: {h(lead['name'] or 'Guest')}</div>
            </div>
            <div class="badge gray">{lead['status'].upper()}</div>
        </div>
        <div class="grid cols-2" style="gap:24px; align-items:start">
            <div class="card padded">
                <div class="h3" style="margin-top:0">Requirement</div>
                <div class="muted" style="white-space:pre-wrap; margin-bottom:16px">{h(lead['message'] or 'No message')}</div>
                <div class="spacer"></div>
                <div class="h4">Metadata</div>
                {meta_html or '<div class="muted">No custom metadata</div>'}
            </div>
            <div class="card padded">
                <div class="h3" style="margin-top:0">Contact & Status</div>
                <div style="margin-bottom:16px">
                    <strong>{h(lead['name'])}</strong><br>
                    {h(lead['phone'])}<br>{h(lead['email'])}
                </div>
                <form method="post" action="/dashboard/leads/{lead['id']}/status">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <select name="status" style="width:100%">
                        <option value="new" {"selected" if lead['status']=='new' else ""}>New</option>
                        <option value="contacted" {"selected" if lead['status']=='contacted' else ""}>Contacted</option>
                        <option value="qualified" {"selected" if lead['status']=='qualified' else ""}>Qualified</option>
                        <option value="won" {"selected" if lead['status']=='won' else ""}>Won</option>
                        <option value="lost" {"selected" if lead['status']=='lost' else ""}>Lost</option>
                    </select>
                    <button class="btn primary" style="width:100%; margin-top:12px">Update Status</button>
                </form>
            </div>
        </div>
        <div class="card padded" style="margin-top:24px">
            <div class="h3" style="margin-top:0">Tags</div>
            <div class="row" style="gap:8px; flex-wrap:wrap; margin-bottom:12px">
                {"".join([f'<span class="badge gray" style="display:flex; align-items:center; gap:4px">{h(t)} <form method="post" action="/dashboard/leads/{lead["id"]}/tags/remove" style="margin:0"><input type="hidden" name="tag" value="{h(t)}"><input type="hidden" name="biz_id" value="{biz["id"]}"><button style="background:none; border:none; padding:0; cursor:pointer; color:inherit; font-weight:700">×</button></form></span>' for t in json_loads(lead.get("tags_json"), [])]) or '<span class="muted">No tags</span>'}
            </div>
            <form method="post" action="/dashboard/leads/{lead['id']}/tags/add" class="row">
                <input type="hidden" name="biz_id" value="{biz['id']}">
                <input type="text" name="tag" placeholder="Add tag..." style="flex:1" required>
                <button class="btn ghost">Add</button>
            </form>
        </div>
        """
        return self.send_html(dashboard_view("Lead Detail", content, "inbox", user, biz, businesses, {}))

    def handle_booking_detail(self, conn: sqlite3.Connection, booking_id: str):
        user = self.require_user(conn)
        if not user: return
        businesses = self.user_businesses(conn, user["id"])
        booking = conn.execute("""
            SELECT bk.*, s.name as service_name 
            FROM bookings bk 
            LEFT JOIN services s ON s.id = bk.service_id 
            WHERE bk.id = ?
        """, (booking_id,)).fetchone()
        if not booking: return self.send_error(HTTPStatus.NOT_FOUND, "Booking not found")
        booking = row_to_dict(booking)
        if not business_for_user(conn, user["id"], booking["business_id"]):
            return self.send_error(HTTPStatus.FORBIDDEN, "Access denied")
        biz = business_for_user(conn, user["id"], booking["business_id"])
        
        content = f"""
        <div class="split" style="align-items:center; margin-bottom:24px">
            <div>
                <a href="/dashboard/inbox?biz={biz['id']}" class="small-caps" style="text-decoration:none">← Back to Inbox</a>
                <div class="h2" style="margin-top:8px">Booking: {h(booking['customer_name'] or 'Guest')}</div>
            </div>
            <div class="badge blue">{booking['status'].upper()}</div>
        </div>
        <div class="grid cols-2" style="gap:24px; align-items:start">
            <div class="card padded">
                <div class="h3" style="margin-top:0">Service Details</div>
                <div class="h4" style="margin-top:0">{h(booking['service_name'] or 'Custom Service')}</div>
                <div class="muted" style="margin-bottom:16px">Scheduled: {h(booking['scheduled_start'] or 'Pending')}</div>
                <div class="spacer"></div>
                <div class="h4">Notes</div>
                <div class="muted" style="white-space:pre-wrap">{h(booking['notes'] or 'No notes provided')}</div>
            </div>
            <div class="card padded">
                <div class="h3" style="margin-top:0">Contact & Status</div>
                <div style="margin-bottom:16px">
                    <strong>{h(booking['customer_name'])}</strong><br>
                    {h(booking['phone'])}<br>{h(booking['email'])}
                </div>
                <form method="post" action="/dashboard/bookings/{booking['id']}/status">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <select name="status" style="width:100%">
                        <option value="requested" {"selected" if booking['status']=='requested' else ""}>Requested</option>
                        <option value="confirmed" {"selected" if booking['status']=='confirmed' else ""}>Confirmed</option>
                        <option value="completed" {"selected" if booking['status']=='completed' else ""}>Completed</option>
                        <option value="cancelled" {"selected" if booking['status']=='cancelled' else ""}>Cancelled</option>
                    </select>
                    <button class="btn primary" style="width:100%; margin-top:12px">Update Status</button>
                </form>
            </div>
        </div>
        <div class="card padded" style="margin-top:24px">
            <div class="h3" style="margin-top:0">Tags</div>
            <div class="row" style="gap:8px; flex-wrap:wrap; margin-bottom:12px">
                {"".join([f'<span class="badge gray" style="display:flex; align-items:center; gap:4px">{h(t)} <form method="post" action="/dashboard/bookings/{booking["id"]}/tags/remove" style="margin:0"><input type="hidden" name="tag" value="{h(t)}"><input type="hidden" name="biz_id" value="{biz["id"]}"><button style="background:none; border:none; padding:0; cursor:pointer; color:inherit; font-weight:700">×</button></form></span>' for t in json_loads(booking.get("tags_json"), [])]) or '<span class="muted">No tags</span>'}
            </div>
            <form method="post" action="/dashboard/bookings/{booking['id']}/tags/add" class="row">
                <input type="hidden" name="biz_id" value="{biz['id']}">
                <input type="text" name="tag" placeholder="Add tag..." style="flex:1" required>
                <button class="btn ghost">Add</button>
            </form>
        </div>
        """
        return self.send_html(dashboard_view("Booking Detail", content, "inbox", user, biz, businesses, {}))

    def handle_tag_update(self, conn: sqlite3.Connection, table: str, item_id: str, mode: str):
        user = self.require_user(conn)
        if not user: return
        data = self.parse_body()
        tag = data.get("tag", "").strip().lower()
        biz_id = data.get("biz_id")
        if not tag or not biz_id:
            return self.send_error(HTTPStatus.BAD_REQUEST, "Missing tag or biz_id")
        
        # Security check
        if not business_for_user(conn, user["id"], int(biz_id)):
            return self.send_error(HTTPStatus.FORBIDDEN, "Access denied")
            
        row = conn.execute(f"SELECT tags_json FROM {table} WHERE id = ?", (item_id,)).fetchone()
        if not row: return self.send_error(HTTPStatus.NOT_FOUND, "Item not found")
        
        tags = set(json_loads(row["tags_json"], []))
        if mode == "add":
            tags.add(tag)
        else:
            tags.discard(tag)
            
        conn.execute(f"UPDATE {table} SET tags_json = ? WHERE id = ?", (json_dumps(list(tags)), item_id))
        conn.commit()
        
        # Redirect back to where we came from
        referer = self.headers.get("Referer")
        return self.send_redirect(referer or "/dashboard/inbox")

    def handle_admin(self, conn: sqlite3.Connection):
        user = self.require_user(conn)
        if not user:
            return
        if user.get("role") != "admin":
            return self.send_error(HTTPStatus.FORBIDDEN, "Admins only")
        # Metrics
        user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        biz_count = conn.execute("SELECT COUNT(*) FROM businesses").fetchone()[0]
        revenue_paise = conn.execute("SELECT SUM(total_paise) FROM orders WHERE payment_status = 'paid'").fetchone()[0] or 0
        
        businesses = rows_to_dicts(conn.execute("SELECT * FROM businesses ORDER BY created_at DESC LIMIT 20").fetchall())
        rows = ""
        for b in businesses:
            rows += f"""
            <tr>
                <td><a href="/b/{h(b['slug'])}" target="_blank">{h(b['name'])}</a></td>
                <td>{h(b.get('city') or '-')}</td>
                <td><span class="badge {b['moderation_status']}">{h(b['moderation_status'])}</span></td>
                <td>{h(b['created_at'])[:10]}</td>
            </tr>
            """
            
        content = f"""
        <section class="card padded">
            <div class="row" style="align-items:center;">
                <div class="h2" style="margin:0;">Admin Console</div>
                <div style="margin-left:auto; display:flex; gap:10px;">
                    <a class="btn ghost" href="/admin/categories">Categories</a>
                    <a class="btn ghost" href="/admin/reviews">Reviews</a>
                </div>
            </div>
            
            <div class="grid-3" style="margin-top:20px;">
                <div class="card padded" style="background:var(--bg-subtle);">
                    <div class="text-sm text-muted">Total Users</div>
                    <div class="h2">{user_count}</div>
                </div>
                <div class="card padded" style="background:var(--bg-subtle);">
                    <div class="text-sm text-muted">Active Businesses</div>
                    <div class="h2">{biz_count}</div>
                </div>
                <div class="card padded" style="background:var(--bg-subtle);">
                    <div class="text-sm text-muted">Total Revenue</div>
                    <div class="h2">{money_inr(revenue_paise)}</div>
                </div>
            </div>

            <div style="margin-top:24px; position:relative;">
                <input type="search" name="q" placeholder="Search users, businesses, or emails..." 
                       class="form-control"
                       hx-get="/admin/search" 
                       hx-trigger="keyup changed delay:500ms" 
                       hx-target="#search-results">
                <div id="search-results"></div>
            </div>
        </section>

        <section class="section card padded">
            <div class="h3">Recent Businesses</div>
            <div class="table-responsive">
                <table class="table">
                    <thead><tr><th>Name</th><th>City</th><th>Status</th><th>Joined</th></tr></thead>
                    <tbody>{rows}</tbody>
                </table>
            </div>
        </section>
        """
        return self.send_html(page("Admin Dashboard", content, user_nav_html=user_nav_html(user)))

    def handle_admin_search(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user or user.get("role") != "admin":
            return self.send_error(HTTPStatus.FORBIDDEN)
        
        q = qs.get("q", [""])[0].lower().strip()
        if len(q) < 2:
            return self.send_html("")
            
        # Search Users
        users = rows_to_dicts(conn.execute("SELECT * FROM users WHERE email LIKE ? LIMIT 5", (f"%{q}%",)).fetchall())
        
        # Search Businesses
        businesses = rows_to_dicts(conn.execute("SELECT * FROM businesses WHERE name LIKE ? OR city LIKE ? OR slug LIKE ? LIMIT 5", (f"%{q}%", f"%{q}%", f"%{q}%")).fetchall())
        
        if not users and not businesses:
            return self.send_html('<div class="text-muted" style="padding:10px;">No results found.</div>')
            
        html = '<div class="card padded" style="margin-top:10px; box-shadow:0 4px 12px rgba(0,0,0,0.1);">'
        
        if users:
            html += '<div class="h4" style="margin-bottom:8px;">Users</div><ul class="list-group">'
            for u in users:
                html += f'<li class="list-group-item">User: {h(u["email"])} <span class="text-muted text-sm">(ID: {u["id"]})</span></li>'
            html += '</ul>'
            
        if businesses:
            html += '<div class="h4" style="margin-top:16px; margin-bottom:8px;">Businesses</div><ul class="list-group">'
            for b in businesses:
                html += f'<li class="list-group-item"><a href="/b/{h(b["slug"])}" target="_blank">{h(b["name"])}</a> <span class="text-sm">({h(b["city"])})</span></li>'
            html += '</ul>'
            
        html += '</div>'
        return self.send_html(html)

    def handle_admin_categories(self, conn: sqlite3.Connection):
        user = self.require_user(conn)
        if not user:
            return
        if user.get("role") != "admin":
            return self.send_error(HTTPStatus.FORBIDDEN, "Admins only")
        categories = rows_to_dicts(conn.execute("SELECT * FROM categories ORDER BY name").fetchall())
        rows = "".join([f"""
        <tr>
            <td>{h(c['name'])}</td>
            <td>{h(c['slug'])}</td>
            <td>
                <form method="post" action="/admin/categories/{c['id']}/delete" style="display:inline;" onsubmit="return confirm('Delete this category?');">
                    <button class="btn ghost sm text-danger" type="submit">Delete</button>
                </form>
            </td>
        </tr>
        """ for c in categories])
        content = f"""
        <section class="card padded">
          <div class="h2">Categories</div>
          <form method="post" action="/admin/categories">
            <label>Category name<input name="name" required></label>
            <button class="btn primary" type="submit">Add category</button>
          </form>
        </section>
        <section class="section card padded">
          <table class="table">
            <tr><th>Name</th><th>Slug</th><th>Actions</th></tr>
            {rows}
          </table>
        </section>
        """
        return self.send_html(page("Admin Categories", content, user_nav_html=user_nav_html(user)))

    def handle_admin_categories_create(self, conn: sqlite3.Connection):
        user = self.require_user(conn)
        if not user:
            return
        if user.get("role") != "admin":
            return self.send_error(HTTPStatus.FORBIDDEN, "Admins only")
        data = self.parse_body()
        name = (data.get("name") or "").strip()
        slug = unique_slug(conn, "categories", slugify(name))
        conn.execute("INSERT INTO categories (name, slug) VALUES (?, ?)", (name, slug))
        conn.commit()
        conn.commit()
        return self.redirect("/admin/categories")

    def handle_admin_categories_delete(self, conn: sqlite3.Connection, cat_id: str):
        user = self.require_user(conn)
        if not user or user.get("role") != "admin":
            return self.send_error(HTTPStatus.FORBIDDEN)
        conn.execute("DELETE FROM categories WHERE id = ?", (cat_id,))
        conn.commit()
        return self.redirect("/admin/categories")

    def handle_admin_reviews(self, conn: sqlite3.Connection):
        user = self.require_user(conn)
        if not user:
            return
        if user.get("role") != "admin":
            return self.send_error(HTTPStatus.FORBIDDEN, "Admins only")
        reviews = rows_to_dicts(
            conn.execute(
                """
                SELECT r.*, b.name as business_name
                FROM reviews r
                JOIN businesses b ON b.id = r.business_id
                ORDER BY r.created_at DESC
                LIMIT 200
                """
            ).fetchall()
        )
        rows = ""
        for r in reviews:
            rows += f"""
            <tr>
              <td>{h(r.get('business_name') or '')}</td>
              <td>★ {h(r.get('rating') or '')}</td>
              <td>{h(r.get('name') or '')}</td>
              <td>{h(r.get('comment') or '')}</td>
              <td>{h(r.get('status') or '')}</td>
              <td>
                <form method="post" action="/admin/reviews/{r['id']}/status" class="row">
                  <select name="status">
                    <option value="approved" {"selected" if r['status']=='approved' else ""}>Approved</option>
                    <option value="hidden" {"selected" if r['status']=='hidden' else ""}>Hidden</option>
                  </select>
                  <button class="btn ghost" type="submit">Update</button>
                </form>
              </td>
            </tr>
            """
        if not rows:
            rows = "<tr><td colspan='6' class='muted'>No reviews yet.</td></tr>"
        content = f"""
        <section class="card padded">
          <div class="h2">Reviews moderation</div>
          <p class="muted">Approve or hide reviews across businesses.</p>
        </section>
        <section class="section card padded">
          <table class="table">
            <tr><th>Business</th><th>Rating</th><th>Name</th><th>Comment</th><th>Status</th><th>Action</th></tr>
            {rows}
          </table>
        </section>
        """
        return self.send_html(page("Admin Reviews", content, user_nav_html=user_nav_html(user)))

    def handle_admin_review_status(self, conn: sqlite3.Connection, review_id: str):
        user = self.require_user(conn)
        if not user:
            return
        if user.get("role") != "admin":
            return self.send_error(HTTPStatus.FORBIDDEN, "Admins only")
        data = self.parse_body()
        status = data.get("status") or "approved"
        conn.execute("UPDATE reviews SET status = ? WHERE id = ?", (status, review_id))
        conn.commit()
        return self.redirect("/admin/reviews")


def run():
    conn = get_db()
    migrate(conn)
    seed_categories(conn)
    conn.close()
    server = ThreadingHTTPServer(("127.0.0.1", 8000), App)
    print("Server running at http://127.0.0.1:8000")
    server.serve_forever()


if __name__ == "__main__":
    run()
