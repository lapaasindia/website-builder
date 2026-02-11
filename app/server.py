import datetime
import json
import os
import sqlite3
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, quote as url_quote, urlparse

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
from app.seed_data import seed_demo_businesses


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
        ("dashboard", "Home", "🏠", f"/dashboard?biz={biz['id']}"),
        ("analytics", "Analytics", "📊", f"/dashboard/analytics?biz={biz['id']}"),
        ("inbox", "Inbox", "📥", f"/dashboard/inbox?biz={biz['id']}"),
        ("builder", "Builder", "✨", f"/dashboard/builder?biz={biz['id']}"),
        ("products", "Products", "🛍️", f"/dashboard/products?biz={biz['id']}"),
        ("services", "Services", "🛠️", f"/dashboard/services?biz={biz['id']}"),
        ("bookings", "Bookings", "📅", f"/dashboard/bookings?biz={biz['id']}"),
        ("leads", "Leads", "🎯", f"/dashboard/leads?biz={biz['id']}"),
        ("orders", "Orders", "📦", f"/dashboard/orders?biz={biz['id']}"),
        ("team", "Team", "👥", f"/dashboard/team?biz={biz['id']}"),
        ("profile", "Profile", "🎨", f"/dashboard/profile?biz={biz['id']}"),
        ("templates", "Templates", "📐", f"/dashboard/templates?biz={biz['id']}"),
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
                <a href="/business/{h(biz['slug'])}" target="_blank" class="sidebar-link">
                    <span class="sidebar-icon">🌐</span> View Store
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


# ── Theme definitions ──────────────────────────────────────────────────────
THEMES = {
    "default":  {"name": "Dark Green",    "icon": "🌲", "desc": "Dark background with green accents"},
    "minimal":  {"name": "Clean Light",   "icon": "🤍", "desc": "Light cards, ample whitespace, airy feel"},
    "elegant":  {"name": "Warm Elegant",  "icon": "✨", "desc": "Warm amber tones, refined serif accents"},
    "vibrant":  {"name": "SoloPages",     "icon": "🔥", "desc": "Inspired by the SoloPages homepage — pastel cards, bold type, green glow"},
    "ocean":    {"name": "Ocean Blue",    "icon": "🌊", "desc": "Cool blue tones, calm and professional"},
    "bento":    {"name": "Bento Grid",    "icon": "🍱", "desc": "Mixed-size cards in grid layout"},
}

# ── Section variant definitions (layout variations per module) ─────────────
SECTION_VARIANTS = {
    'hero': [
        ('centered', 'Centered', 'full'),
        ('split', 'Split', 'split'),
        ('minimal', 'Minimal', 'center'),
        ('banner', 'Banner', 'banner'),
        ('cards', 'Card Hero', 'cards'),
        ('gradient', 'Gradient', 'full'),
    ],
    'products_catalog': [
        ('grid-3', '3 Column', 'g3'),
        ('grid-2', '2 Column', 'g2'),
        ('list', 'List', 'list'),
        ('compact', 'Compact', 'g4'),
        ('cards-lg', 'Large Cards', 'g2'),
    ],
    'services_catalog': [
        ('cards', 'Cards', 'g3'),
        ('list', 'List', 'list'),
        ('compact', 'Compact', 'g4'),
        ('featured', 'Featured', 'cards'),
        ('minimal', 'Minimal', 'list'),
    ],
    'reviews_showcase': [
        ('carousel', 'Carousel', 'scroll'),
        ('grid', 'Grid', 'g2'),
        ('featured', 'Featured', 'cards'),
        ('minimal', 'Minimal', 'list'),
        ('wall', 'Wall', 'g3'),
    ],
    'trust_banner': [
        ('cards', 'Cards', 'g2'),
        ('strip', 'Strip', 'banner'),
        ('badges', 'Badges', 'g4'),
        ('banner', 'Banner', 'full'),
        ('minimal', 'Minimal', 'center'),
    ],
    'about': [
        ('sidebar', 'Sidebar', 'split'),
        ('centered', 'Centered', 'center'),
        ('split', 'Split', 'split'),
        ('cards', 'Cards', 'g3'),
        ('minimal', 'Minimal', 'center'),
    ],
    'gallery': [
        ('grid', 'Grid', 'g4'),
        ('masonry', 'Masonry', 'cards'),
        ('carousel', 'Carousel', 'scroll'),
        ('large', 'Large', 'g2'),
        ('featured', 'Featured', 'cards'),
    ],
    'faq': [
        ('accordion', 'Accordion', 'list'),
        ('grid-2', '2 Column', 'g2'),
        ('cards', 'Cards', 'g2'),
        ('flat', 'Expanded', 'list'),
        ('compact', 'Compact', 'list'),
    ],
    'featured_products': [
        ('scroll', 'Scroll', 'scroll'),
        ('grid', 'Grid', 'g3'),
        ('spotlight', 'Spotlight', 'cards'),
        ('list', 'List', 'list'),
        ('cards', 'Cards', 'scroll'),
    ],
    'cta_banner': [
        ('centered', 'Centered', 'center'),
        ('split', 'Split', 'split'),
        ('gradient', 'Gradient', 'full'),
        ('minimal', 'Minimal', 'banner'),
        ('card', 'Card', 'cards'),
    ],
    'offers': [
        ('scroll', 'Scroll', 'scroll'),
        ('grid', 'Grid', 'g2'),
        ('banner', 'Banner', 'full'),
        ('badges', 'Badges', 'g4'),
        ('cards-lg', 'Large Cards', 'g2'),
    ],
    'discover': [
        ('cards', 'Cards', 'g3'),
        ('grid', 'Grid', 'g2'),
        ('list', 'List', 'list'),
        ('featured', 'Featured', 'cards'),
        ('minimal', 'Minimal', 'list'),
    ],
    'features': [
        ('grid-3', '3 Column', 'g3'),
        ('grid-2', '2 Column', 'g2'),
        ('list', 'List', 'list'),
        ('cards', 'Cards', 'g2'),
        ('horizontal', 'Horizontal', 'scroll'),
    ],
    'stats': [
        ('strip', 'Strip', 'banner'),
        ('cards', 'Cards', 'g3'),
        ('large', 'Large', 'center'),
        ('minimal', 'Minimal', 'banner'),
        ('grid', 'Grid', 'g4'),
    ],
    'testimonial_highlight': [
        ('centered', 'Centered', 'center'),
        ('card', 'Card', 'cards'),
        ('large', 'Large', 'full'),
        ('split', 'Split', 'split'),
        ('minimal', 'Minimal', 'center'),
    ],
    'hours_location': [
        ('grid', 'Grid', 'g3'),
        ('split', 'Split', 'split'),
        ('list', 'List', 'list'),
        ('compact', 'Compact', 'banner'),
        ('centered', 'Centered', 'center'),
    ],
    'custom_text': [
        ('default', 'Default', 'list'),
        ('centered', 'Centered', 'center'),
        ('quote', 'Quote', 'cards'),
        ('card', 'Card', 'cards'),
        ('highlight', 'Highlight', 'full'),
    ],
    'video': [
        ('default', 'Default', 'full'),
        ('fullwidth', 'Full Width', 'full'),
        ('card', 'Card', 'cards'),
        ('cinematic', 'Cinematic', 'banner'),
        ('minimal', 'Minimal', 'center'),
    ],
}


# ── Template definitions ───────────────────────────────────────────────────
def _s(sid, stype, title=None, **extra):
    """Shorthand to build a section dict."""
    p = {}
    if title:
        p["title"] = title
    p.update(extra)
    return {"id": sid, "type": stype, "enabled": True, "props": p}


TEMPLATES = {
    # ── Starter / General ─────────────────────────────────────────────────
    "starter": {
        "name": "Starter",
        "icon": "🚀",
        "category": "General",
        "theme": "default",
        "desc": "Balanced default template with all key sections. Works for any business.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "1000+", "label": "Happy Customers"},
                {"value": "4.8★", "label": "Average Rating"},
                {"value": "50+", "label": "Cities Served"},
                {"value": "24/7", "label": "Customer Support"},
            ]),
            *([_s("featured", "featured_products", "⭐ Bestsellers — Loved by Our Customers")] if hp else []),
            *([_s("products", "products_catalog", "🛍️ Explore Our Complete Collection")] if hp else []),
            *([_s("services", "services_catalog", "🛠️ Professional Services")] if hs else []),
            _s("features", "features", "Why Thousands Choose Us", variant="grid-3", items=[
                {"icon": "✅", "title": "Premium Quality", "text": "Every product is carefully curated and quality-tested before it reaches you. We never compromise on standards."},
                {"icon": "🚚", "title": "Fast & Free Delivery", "text": "Get your order delivered within 2-3 business days. Free shipping on all orders above ₹499."},
                {"icon": "🔒", "title": "Secure Checkout", "text": "Your payment information is encrypted and protected with industry-standard SSL security."},
                {"icon": "💬", "title": "24/7 WhatsApp Support", "text": "Have a question? Message us anytime on WhatsApp. Our team responds within minutes."},
                {"icon": "🔄", "title": "Easy Returns & Exchanges", "text": "Not satisfied? Return or exchange within 7 days, no questions asked. Hassle-free process."},
                {"icon": "🎁", "title": "Exclusive Member Rewards", "text": "Earn points on every purchase. Unlock special discounts, early access, and birthday surprises."},
            ]),
            _s("offers", "offers", "🏷️ Limited Time Offers — Don't Miss Out"),
            _s("discover", "discover"),
            _s("reviews", "reviews_showcase", "⭐ Real Reviews from Real Customers", variant="grid"),
            _s("trust", "trust_banner"),
            _s("custom1", "custom_text", "Our Promise to You", variant="highlight", text="We started with a simple belief: everyone deserves access to quality products at fair prices, backed by genuine customer service. Every item in our store is handpicked, every order is carefully packed, and every customer is treated like family. That is not just marketing — it is how we have built a community of thousands of loyal customers across India."),
            _s("about", "about", "📍 About Us — Our Story"),
            *([_s("faq", "faq", "❓ Frequently Asked Questions")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="Ready to Experience the Difference?", subtext="Join 1000+ happy customers. Shop now and get 10% off your first order with code WELCOME10.", button_text="🛍️ Start Shopping"),
        ],
    },
    # ── Single Product Focus ──────────────────────────────────────────────
    "single-product": {
        "name": "Product Spotlight",
        "icon": "🎯",
        "category": "Single Product",
        "theme": "minimal",
        "desc": "Showcase one hero product with features, testimonials, and a strong CTA.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="centered"),
            *([_s("featured", "featured_products", "🌟 Our Flagship Product — The One Everyone's Talking About")] if hp else []),
            _s("custom1", "custom_text", "Why This Product Exists", variant="centered", text="We spent over 18 months developing, testing, and perfecting this product. Every detail — from the ingredients to the packaging — was designed with one goal: to deliver real, measurable results. Thousands of customers have already made the switch. Here is why they stay."),
            _s("features", "features", "What Makes It Different", variant="grid-2", items=[
                {"icon": "🔬", "title": "Scientifically Formulated", "text": "Developed with input from industry experts. Each ingredient is backed by research and chosen for maximum effectiveness."},
                {"icon": "🌿", "title": "100% Natural Ingredients", "text": "No artificial colors, preservatives, or fillers. Just pure, clean ingredients sourced directly from trusted suppliers."},
                {"icon": "⚡", "title": "Visible Results in 14 Days", "text": "Clinical trials showed 89% of users experienced noticeable improvement within the first two weeks of regular use."},
                {"icon": "🛡️", "title": "30-Day Money-Back Guarantee", "text": "Try it completely risk-free. If you are not 100% satisfied, we will refund your full purchase — no questions asked."},
                {"icon": "📦", "title": "Free Express Shipping", "text": "Every order ships free via express delivery. Track your package in real-time from our warehouse to your doorstep."},
                {"icon": "🏆", "title": "Award-Winning Formula", "text": "Recognized by leading industry publications. Featured in Vogue, Healthline, and The Times of India."},
            ]),
            _s("stats", "stats", variant="cards", items=[
                {"value": "50,000+", "label": "Units Sold"},
                {"value": "4.9★", "label": "Customer Rating"},
                {"value": "89%", "label": "Saw Results in 14 Days"},
                {"value": "30-Day", "label": "Money-Back Guarantee"},
            ]),
            _s("testimonial", "testimonial_highlight", variant="large"),
            _s("reviews", "reviews_showcase", "⭐ Verified Customer Reviews", variant="wall"),
            *([_s("products", "products_catalog", "Complete Product Range")] if hp else []),
            _s("trust", "trust_banner", variant="badges"),
            *([_s("faq", "faq", "❓ Common Questions About Our Product")] if hf else []),
            _s("about", "about", "Our Story — From Kitchen Table to Nationwide Brand"),
            _s("cta", "cta_banner", variant="card", heading="Try It Completely Risk-Free", subtext="Order today and get free shipping + a 30-day money-back guarantee. Use code FIRST15 for 15% off.", button_text="🛒 Add to Cart — Limited Stock"),
        ],
    },
    "product-launch": {
        "name": "Product Launch",
        "icon": "🎬",
        "category": "Single Product",
        "theme": "vibrant",
        "desc": "High-energy launch page with video, features, and urgency CTA.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="gradient"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "25,000+", "label": "Pre-Orders"},
                {"value": "4.9★", "label": "Beta Tester Rating"},
                {"value": "100+", "label": "Cities Ready"},
                {"value": "#1", "label": "In Category"},
            ]),
            _s("custom1", "custom_text", "🚀 Introducing a New Standard", variant="centered", text="After two years of development, countless prototypes, and feedback from 500+ beta testers — we are finally ready to launch. This is not just another product. This is the one that changes everything in its category. Built from the ground up with cutting-edge technology and premium materials."),
            *([_s("products", "products_catalog", "The Product — Now Available")] if hp else []),
            _s("features", "features", "What Makes It Revolutionary", variant="cards", items=[
                {"icon": "🧪", "title": "Breakthrough Innovation", "text": "Patent-pending technology that outperforms everything else on the market. Verified in independent lab tests."},
                {"icon": "🌿", "title": "Clean & Sustainable", "text": "100% natural ingredients. Eco-friendly packaging. Carbon-neutral shipping. Good for you, good for the planet."},
                {"icon": "⏱️", "title": "Results from Day One", "text": "No waiting weeks to see a difference. Our fast-acting formula delivers noticeable results within the first use."},
                {"icon": "🔒", "title": "Clinically Proven Safe", "text": "Tested and certified by independent labs. Dermatologist recommended. Suitable for all skin types and ages."},
                {"icon": "🏅", "title": "Award-Winning Design", "text": "Winner of the 2025 Product Design Award. Featured in TechCrunch, ProductHunt #1, and 50+ media outlets."},
                {"icon": "💎", "title": "Premium Limited Edition", "text": "First batch limited to 5,000 units. Each product comes with a unique serial number and certificate of authenticity."},
            ]),
            _s("offers", "offers", "🔥 Launch Week Exclusive Offers"),
            _s("reviews", "reviews_showcase", "What Beta Testers Are Saying", variant="featured"),
            _s("testimonial", "testimonial_highlight", variant="card"),
            _s("trust", "trust_banner", variant="banner"),
            *([_s("faq", "faq", "❓ Everything You Need to Know")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="🔥 Launch Offer — Only 48 Hours Left!", subtext="Get 25% off + free premium shipping. Limited to first 500 orders. Once they are gone, they are gone.", button_text="⚡ Claim Your Launch Discount"),
        ],
    },
    "product-minimal": {
        "name": "Minimal Product",
        "icon": "🪶",
        "category": "Single Product",
        "theme": "minimal",
        "desc": "Clean and distraction-free. Let the product speak for itself.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="minimal"),
            *([_s("products", "products_catalog", "Our Product")] if hp else []),
            _s("features", "features", "Built with Care", variant="list", items=[
                {"icon": "✨", "title": "Thoughtfully Designed", "text": "Every detail has been considered — from materials to packaging to the unboxing experience."},
                {"icon": "🌱", "title": "Sustainably Made", "text": "Ethically sourced ingredients. Recyclable packaging. Zero waste manufacturing process."},
                {"icon": "🤝", "title": "Satisfaction Promised", "text": "Love it or your money back. Simple as that. We stand behind everything we make."},
            ]),
            _s("trust", "trust_banner", variant="minimal"),
            _s("reviews", "reviews_showcase", "What People Say", variant="minimal"),
            _s("about", "about", "About", variant="minimal"),
            _s("cta", "cta_banner", variant="minimal", heading="Simple. Effective. Yours.", subtext="Free shipping on all orders.", button_text="Shop Now"),
        ],
    },
    # ── Single Service Focus ──────────────────────────────────────────────
    "single-service": {
        "name": "Service Landing",
        "icon": "📋",
        "category": "Single Service",
        "theme": "default",
        "desc": "Focused landing page for a single service with booking and social proof.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "5,000+", "label": "Sessions Completed"},
                {"value": "4.9★", "label": "Client Satisfaction"},
                {"value": "98%", "label": "Rebooking Rate"},
            ]),
            *([_s("services", "services_catalog", "📋 Choose Your Service Package")] if hs else []),
            _s("features", "features", "How It Works — Simple as 1-2-3", variant="grid-3", items=[
                {"icon": "1️⃣", "title": "Book Your Slot Online", "text": "Browse available time slots and pick the one that fits your schedule. Instant confirmation via WhatsApp and email."},
                {"icon": "2️⃣", "title": "We Come to You (or You Visit Us)", "text": "Flexible delivery — at your location or ours. Our professionals arrive fully equipped and on time, every time."},
                {"icon": "3️⃣", "title": "Sit Back & Enjoy", "text": "Relax while our certified experts deliver an exceptional experience. Not satisfied? We will redo it free of charge."},
            ]),
            _s("custom1", "custom_text", "Why Our Clients Keep Coming Back", variant="quote", text="We do not just deliver a service — we deliver an experience. From the moment you book to the follow-up check-in, every touchpoint is designed to make you feel valued. Our team undergoes 200+ hours of training, uses premium products and equipment, and follows strict quality protocols. That is why 98% of our clients rebook."),
            _s("testimonial", "testimonial_highlight", variant="large"),
            _s("reviews", "reviews_showcase", "⭐ Client Reviews", variant="grid"),
            _s("trust", "trust_banner"),
            _s("about", "about", "About Us — Our Mission"),
            *([_s("faq", "faq", "❓ Frequently Asked Questions")] if hf else []),
            _s("cta", "cta_banner", variant="split", heading="Ready to Book Your Session?", subtext="Slots fill up fast — over 200 bookings this week alone. Reserve your preferred time now.", button_text="📅 Book Now — Free Cancellation"),
        ],
    },
    "service-pro": {
        "name": "Professional",
        "icon": "💼",
        "category": "Single Service",
        "theme": "ocean",
        "desc": "For consultants, lawyers, doctors — trust and credentials first.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="centered"),
            _s("stats", "stats", variant="cards", items=[
                {"value": "15+", "label": "Years of Experience"},
                {"value": "5,000+", "label": "Clients Served"},
                {"value": "4.9★", "label": "Client Rating"},
                {"value": "98%", "label": "Success Rate"},
            ]),
            *([_s("services", "services_catalog", "Our Professional Services")] if hs else []),
            _s("features", "features", "What Sets Us Apart", variant="grid-2", items=[
                {"icon": "🎓", "title": "Industry-Leading Expertise", "text": "Our team holds advanced certifications from top institutions. Over 15 years of hands-on experience across complex cases."},
                {"icon": "🤝", "title": "Personalized Approach", "text": "No cookie-cutter solutions. Every engagement starts with a deep-dive consultation to understand your unique situation."},
                {"icon": "📊", "title": "Data-Driven Results", "text": "We track every metric that matters. Our clients see an average 340% ROI within the first 6 months of engagement."},
                {"icon": "🔐", "title": "Complete Confidentiality", "text": "Your information is protected by strict NDAs and enterprise-grade security. Full compliance with industry regulations."},
                {"icon": "⚡", "title": "Rapid Response Time", "text": "Initial consultation within 24 hours. Dedicated point of contact for every client. No waiting, no runaround."},
                {"icon": "🏆", "title": "Proven Track Record", "text": "Recognized as a top-rated professional on Google, Justdial, and industry platforms. 200+ five-star reviews."},
            ]),
            _s("custom1", "custom_text", "Our Approach", variant="card", text="We believe great professional services are built on three pillars: deep expertise, transparent communication, and measurable outcomes. From your first consultation to ongoing support, we are committed to delivering results that exceed expectations. Every client receives a detailed action plan, regular progress updates, and direct access to their lead advisor."),
            _s("testimonial", "testimonial_highlight", variant="card"),
            _s("reviews", "reviews_showcase", "⭐ Client Testimonials", variant="featured"),
            _s("trust", "trust_banner", variant="banner"),
            _s("about", "about", "About Our Practice"),
            *([_s("faq", "faq", "❓ Common Questions")] if hf else []),
            _s("cta", "cta_banner", variant="split", heading="Schedule Your Free Consultation", subtext="No obligation. No pressure. Just a conversation about how we can help you achieve your goals.", button_text="📞 Book a Free 30-Min Call"),
        ],
    },
    "service-creative": {
        "name": "Creative Studio",
        "icon": "🎨",
        "category": "Single Service",
        "theme": "vibrant",
        "desc": "Visual portfolio-style for photographers, designers, artists.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="gradient"),
            *([_s("gallery", "gallery", "✨ Our Work — Selected Projects", variant="masonry")] if hph else []),
            _s("stats", "stats", variant="strip", items=[
                {"value": "500+", "label": "Projects Delivered"},
                {"value": "200+", "label": "Happy Clients"},
                {"value": "8+", "label": "Years in Business"},
                {"value": "15+", "label": "Awards Won"},
            ]),
            *([_s("services", "services_catalog", "Services & Packages")] if hs else []),
            _s("features", "features", "Our Creative Process", variant="list", items=[
                {"icon": "💡", "title": "Discovery & Brief", "text": "We start by understanding your vision, brand, audience, and goals. A detailed creative brief ensures we are perfectly aligned."},
                {"icon": "🎨", "title": "Concept & Design", "text": "Our team develops 2-3 unique concepts for your review. We refine based on your feedback until it feels just right."},
                {"icon": "🔧", "title": "Production & Delivery", "text": "High-resolution files delivered on time, in all formats you need. Includes 2 rounds of revisions at no extra cost."},
                {"icon": "🤝", "title": "Ongoing Partnership", "text": "We do not disappear after delivery. Ongoing retainer packages available for brands that need consistent creative support."},
            ]),
            _s("custom1", "custom_text", "Why Clients Choose Our Studio", variant="highlight", text="We are not just designers — we are storytellers. Every project we take on is a chance to create something that connects, inspires, and delivers real business results. Our work has been featured in Communication Arts, Behance Top 100, and Awwwards. But the metric we care most about? 94% of our clients come back for a second project."),
            _s("reviews", "reviews_showcase", "💬 Client Love", variant="wall"),
            _s("about", "about", "The Studio — Our Story"),
            _s("cta", "cta_banner", variant="gradient", heading="Let's Create Something Extraordinary", subtext="Share your project details and we will get back to you within 24 hours with a custom proposal.", button_text="🎨 Start Your Project"),
        ],
    },
    # ── Service Catalog ───────────────────────────────────────────────────
    "services-grid": {
        "name": "Services Grid",
        "icon": "🔧",
        "category": "Service Catalog",
        "theme": "default",
        "desc": "Clean grid of multiple services with booking and reviews.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "10,000+", "label": "Jobs Completed"},
                {"value": "4.8★", "label": "Customer Rating"},
                {"value": "Same Day", "label": "Service Available"},
                {"value": "100%", "label": "Satisfaction Guaranteed"},
            ]),
            *([_s("services", "services_catalog", "🛠️ Our Full Range of Services")] if hs else []),
            _s("features", "features", "The Way We Work", variant="grid-3", items=[
                {"icon": "📱", "title": "Easy Online Booking", "text": "Select your service, pick a time, and book in under 60 seconds. Instant confirmation on WhatsApp."},
                {"icon": "👨‍🔧", "title": "Vetted Professionals", "text": "Every team member is background-checked, certified, and undergoes regular skill assessments."},
                {"icon": "💰", "title": "Upfront Pricing", "text": "See the exact price before you book. No surprises, no hidden fees. What you see is what you pay."},
                {"icon": "🛡️", "title": "Service Warranty", "text": "Every job comes with a 30-day service warranty. If something is not right, we fix it free of charge."},
                {"icon": "⏰", "title": "On-Time Every Time", "text": "We value your time. Our professionals arrive within the scheduled window or the visit is free."},
                {"icon": "🌟", "title": "Premium Products Used", "text": "We only use top-quality, branded products and materials. No shortcuts, no compromises on quality."},
            ]),
            _s("offers", "offers", "🏷️ Current Deals & Packages"),
            _s("reviews", "reviews_showcase", "⭐ What Our Customers Say", variant="grid"),
            _s("trust", "trust_banner"),
            _s("about", "about", "About Our Company"),
            *([_s("faq", "faq", "❓ Frequently Asked Questions")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="Need a Service Today?", subtext="Book now and get a 10% first-time customer discount. Same-day slots available.", button_text="📅 Book a Service Now"),
        ],
    },
    "spa-wellness": {
        "name": "Spa & Wellness",
        "icon": "🧖",
        "category": "Service Catalog",
        "theme": "elegant",
        "desc": "Elegant layout for spas, salons, and wellness centers.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="minimal"),
            _s("custom1", "custom_text", "A Sanctuary for Your Mind, Body & Soul", variant="centered", text="Step into a world of tranquility. Our spa combines ancient healing traditions with modern wellness science to deliver an experience that rejuvenates you from the inside out. Every treatment is performed by certified therapists using organic, cruelty-free products in private, aromatherapy-infused treatment rooms."),
            *([_s("services", "services_catalog", "✨ Our Treatments & Rituals")] if hs else []),
            _s("features", "features", "The Experience", variant="grid-2", items=[
                {"icon": "🌿", "title": "100% Organic Products", "text": "We use only certified organic, cruelty-free products. No parabens, sulfates, or synthetic fragrances."},
                {"icon": "👩‍⚕️", "title": "Certified Therapists", "text": "Each therapist has 500+ hours of training and international certification. Your body is in expert hands."},
                {"icon": "🕯️", "title": "Private Treatment Rooms", "text": "Enjoy complete privacy in our aromatherapy-infused rooms with temperature control and ambient lighting."},
                {"icon": "💆", "title": "Customized Treatments", "text": "Every session begins with a consultation. We tailor pressure, products, and techniques to your specific needs."},
                {"icon": "🎵", "title": "Curated Ambiance", "text": "From the music to the lighting to the herbal tea served upon arrival — every detail is designed for total relaxation."},
                {"icon": "🎁", "title": "Spa Packages & Gift Cards", "text": "Treat yourself or a loved one. Our signature packages combine multiple treatments at special bundled prices."},
            ]),
            *([_s("gallery", "gallery", "📷 Our Space & Ambiance", variant="large")] if hph else []),
            _s("offers", "offers", "🌸 Seasonal Spa Specials"),
            _s("hours_loc", "hours_location", "📍 Visit Our Spa"),
            _s("reviews", "reviews_showcase", "💬 Guest Experiences", variant="featured"),
            _s("testimonial", "testimonial_highlight", variant="large"),
            _s("about", "about", "Our Philosophy — Rooted in Wellness"),
            _s("cta", "cta_banner", variant="card", heading="Your Relaxation Journey Starts Here", subtext="Book any treatment today and receive a complimentary aromatherapy upgrade worth ₹500.", button_text="🧖 Book Your Treatment"),
        ],
    },
    "home-services": {
        "name": "Home Services",
        "icon": "🏠",
        "category": "Service Catalog",
        "theme": "default",
        "desc": "For plumbers, electricians, cleaners — trust and quick booking.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "25,000+", "label": "Homes Serviced"},
                {"value": "4.8★", "label": "Google Rating"},
                {"value": "45 Min", "label": "Avg. Response Time"},
                {"value": "100%", "label": "Satisfaction Rate"},
            ]),
            *([_s("services", "services_catalog", "🔧 Our Home Services")] if hs else []),
            _s("features", "features", "Why 25,000+ Homes Trust Us", variant="grid-3", items=[
                {"icon": "⚡", "title": "Same-Day Service", "text": "Emergency or scheduled — we arrive the same day in most areas. No long waits, no endless rescheduling."},
                {"icon": "💰", "title": "Transparent Pricing", "text": "Get an instant quote before we start. No hidden charges, no surprise bills. Price lock guarantee on every job."},
                {"icon": "🛡️", "title": "Licensed & Insured", "text": "Every technician is government-licensed, background-verified, and carries full liability insurance."},
                {"icon": "⭐", "title": "90-Day Work Warranty", "text": "Not satisfied with the work? We will come back and fix it free within 90 days. That is our promise."},
                {"icon": "🧰", "title": "Professional Equipment", "text": "We bring industrial-grade tools and branded materials. No makeshift solutions — only professional results."},
                {"icon": "📱", "title": "Real-Time Tracking", "text": "Track your technician live on the map. Know exactly when they will arrive. Get WhatsApp updates at every step."},
            ]),
            _s("offers", "offers", "🏷️ This Week's Special Offers"),
            _s("reviews", "reviews_showcase", "⭐ What Homeowners Say", variant="grid"),
            _s("trust", "trust_banner"),
            _s("about", "about", "About Us — Serving Homes Since 2015"),
            *([_s("faq", "faq", "❓ Common Questions")] if hf else []),
            _s("cta", "cta_banner", variant="split", heading="Need a Repair or Service Today?", subtext="Book in 60 seconds. Same-day slots available in your area. First service 15% off.", button_text="🔧 Get an Instant Quote"),
        ],
    },
    # ── Ecommerce — Small ─────────────────────────────────────────────────
    "shop-boutique": {
        "name": "Boutique Shop",
        "icon": "🛍️",
        "category": "Small Store",
        "theme": "elegant",
        "desc": "Curated collection with a story. Perfect for handmade, artisan, or niche products.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="centered"),
            _s("custom1", "custom_text", "Curated with Love, Crafted with Purpose", variant="centered", text="Every piece in our collection tells a story. We partner directly with artisans and small-batch makers who share our passion for quality, sustainability, and beautiful design. No mass production. No fast fashion. Just thoughtfully made pieces that you will treasure for years."),
            *([_s("featured", "featured_products", "⭐ Editor's Picks — This Season's Must-Haves")] if hp else []),
            *([_s("products", "products_catalog", "🛍️ Shop the Full Collection")] if hp else []),
            _s("features", "features", "The Boutique Difference", variant="grid-2", items=[
                {"icon": "🧵", "title": "Handpicked & Curated", "text": "Every item is personally selected by our founders. We reject 90% of products to ensure only the best makes it to our shelves."},
                {"icon": "🌿", "title": "Sustainable & Ethical", "text": "Fair wages for artisans. Eco-friendly packaging. Carbon-neutral shipping. Shopping that feels good."},
                {"icon": "🎁", "title": "Beautiful Gift Packaging", "text": "Every order arrives in our signature gift box with hand-tied ribbon and a personalized note card — free of charge."},
                {"icon": "💎", "title": "Limited Edition Pieces", "text": "Most items are made in batches of 50 or less. When they sell out, they are gone. Exclusivity guaranteed."},
                {"icon": "🔄", "title": "Hassle-Free Returns", "text": "Changed your mind? Return within 14 days for a full refund. We even cover return shipping."},
                {"icon": "💬", "title": "Personal Styling Help", "text": "Not sure what to choose? Chat with our style team on WhatsApp for personalized recommendations."},
            ]),
            _s("offers", "offers", "🏷️ Exclusive Member Offers"),
            _s("discover", "discover"),
            _s("reviews", "reviews_showcase", "💬 What Our Customers Say", variant="wall"),
            _s("trust", "trust_banner", variant="badges"),
            _s("about", "about", "Our Story — Born from a Love of Beautiful Things"),
            _s("cta", "cta_banner", variant="card", heading="Join Our Inner Circle", subtext="Subscribe for early access to new collections, exclusive discounts, and styling tips from our founders.", button_text="✨ Shop the Collection"),
        ],
    },
    "shop-cafe": {
        "name": "Café & Menu",
        "icon": "☕",
        "category": "Small Store",
        "theme": "default",
        "desc": "Menu-style layout for cafés, restaurants, bakeries with hours and location.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "Since 2018", "label": "Serving the Community"},
                {"value": "4.8★", "label": "Google & Zomato"},
                {"value": "50+", "label": "Menu Items"},
                {"value": "100%", "label": "Fresh Daily"},
            ]),
            *([_s("products", "products_catalog", "☕ Our Menu — Freshly Made Daily")] if hp else []),
            _s("features", "features", "What Makes Us Special", variant="grid-3", items=[
                {"icon": "🫘", "title": "Single-Origin Beans", "text": "We source our coffee beans directly from estates in Coorg and Chikmagalur. Roasted in-house every morning."},
                {"icon": "🧁", "title": "Baked Fresh Every Morning", "text": "Our pastries, breads, and cakes are made from scratch daily. No preservatives, no day-old inventory."},
                {"icon": "🌿", "title": "Local & Organic Ingredients", "text": "We partner with local farms for seasonal produce. Organic milk, free-range eggs, and artisan butter."},
                {"icon": "🍽️", "title": "Something for Everyone", "text": "Vegan, gluten-free, keto-friendly options clearly marked. Allergy information available for every item."},
                {"icon": "📶", "title": "Work-Friendly Space", "text": "High-speed WiFi, plenty of outlets, and comfortable seating. Perfect for remote workers and students."},
                {"icon": "🎉", "title": "Events & Catering", "text": "Host your next birthday, meeting, or workshop with us. Custom menus and private area available."},
            ]),
            _s("offers", "offers", "🏷️ Today's Specials & Combos"),
            _s("hours_loc", "hours_location", "📍 Find Us & Visit"),
            *([_s("gallery", "gallery", "📷 Our Space & Vibes", variant="carousel")] if hph else []),
            _s("reviews", "reviews_showcase", "⭐ What Foodies Say", variant="grid"),
            _s("about", "about", "Our Café — Where Every Cup Tells a Story"),
            _s("cta", "cta_banner", variant="gradient", heading="Come In for Your First Cup on Us!", subtext="Show this page at the counter and get a free house-blend coffee with any food order. First visit only.", button_text="📍 Get Directions"),
        ],
    },
    "shop-artisan": {
        "name": "Artisan Maker",
        "icon": "🎭",
        "category": "Small Store",
        "theme": "minimal",
        "desc": "Story-driven template for handmade goods and artisan makers.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="minimal"),
            _s("custom1", "custom_text", "Made by Hand. Made with Heart.", variant="centered", text="I started making these in my home workshop 6 years ago, driven by a simple belief: in a world of mass production, there is still a place for things made slowly, carefully, and with love. Every piece takes 3-5 days to complete. Every piece is unique. And every piece carries a little bit of my story."),
            _s("about", "about", "Meet the Maker"),
            *([_s("products", "products_catalog", "🎨 The Handcrafted Collection")] if hp else []),
            _s("features", "features", "What Goes Into Every Piece", variant="list", items=[
                {"icon": "🪵", "title": "Premium Raw Materials", "text": "Locally sourced hardwoods, full-grain leather, organic cotton. I personally inspect and select every material."},
                {"icon": "✋", "title": "100% Handmade", "text": "No machines, no assembly lines. Each piece is crafted entirely by hand using traditional techniques passed down through generations."},
                {"icon": "🏷️", "title": "Signed & Numbered", "text": "Every item comes with a hand-signed certificate of authenticity and a unique production number."},
                {"icon": "📦", "title": "Artisan Gift Packaging", "text": "Wrapped in recycled kraft paper with dried flowers and a handwritten note. Ready to gift the moment it arrives."},
                {"icon": "🔄", "title": "Custom Orders Welcome", "text": "Want a custom size, color, or engraving? I love creating one-of-a-kind pieces. Message me to discuss your idea."},
            ]),
            *([_s("gallery", "gallery", "📷 Behind the Scenes — In the Workshop", variant="masonry")] if hph else []),
            _s("testimonial", "testimonial_highlight", variant="large"),
            _s("reviews", "reviews_showcase", "💬 From Customers Who Treasure Handmade", variant="minimal"),
            _s("trust", "trust_banner", variant="minimal"),
            _s("cta", "cta_banner", variant="card", heading="Own a Piece of Handmade Art", subtext="Each piece takes 3-5 days to craft. Order now and I will personally update you at every stage.", button_text="🎨 Browse the Collection"),
        ],
    },
    # ── Ecommerce — Medium ────────────────────────────────────────────────
    "store-modern": {
        "name": "Modern Store",
        "icon": "🏪",
        "category": "Full Store",
        "theme": "default",
        "desc": "Full-featured ecommerce with products, services, offers, and cart.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "50,000+", "label": "Orders Delivered"},
                {"value": "4.7★", "label": "Customer Rating"},
                {"value": "500+", "label": "Products Available"},
                {"value": "24hr", "label": "Dispatch Time"},
            ]),
            *([_s("featured", "featured_products", "🔥 Trending Now — This Week's Bestsellers")] if hp else []),
            *([_s("products", "products_catalog", "🛍️ Shop All Products")] if hp else []),
            *([_s("services", "services_catalog", "🛠️ Our Services")] if hs else []),
            _s("features", "features", "Why Shop With Us", variant="grid-3", items=[
                {"icon": "✅", "title": "Genuine Products Only", "text": "100% authentic products sourced directly from brands and authorized distributors. Every item comes with a certificate."},
                {"icon": "🚚", "title": "Express Delivery", "text": "Order before 2 PM and get same-day dispatch. Free delivery on orders over ₹499. Real-time tracking included."},
                {"icon": "🔒", "title": "Secure Payments", "text": "Pay with UPI, cards, net banking, or COD. All transactions are SSL-encrypted and 100% secure."},
                {"icon": "🔄", "title": "7-Day Easy Returns", "text": "Changed your mind? No problem. Initiate a return within 7 days and get a full refund. We even cover pickup."},
                {"icon": "💬", "title": "Chat Support on WhatsApp", "text": "Have a question about sizing, compatibility, or availability? Our team responds within 5 minutes on WhatsApp."},
                {"icon": "🎁", "title": "Loyalty Rewards Program", "text": "Earn 5% cashback as store credits on every purchase. Redeem on your next order. The more you shop, the more you save."},
            ]),
            _s("offers", "offers", "🏷️ Deals & Offers — Save Big Today"),
            _s("discover", "discover"),
            _s("reviews", "reviews_showcase", "⭐ Trusted by 50,000+ Customers", variant="grid"),
            _s("trust", "trust_banner"),
            _s("about", "about", "About Our Store"),
            *([_s("faq", "faq", "❓ Frequently Asked Questions")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="New Here? Get 10% Off Your First Order!", subtext="Use code WELCOME10 at checkout. Free shipping included. No minimum order value.", button_text="🛍️ Start Shopping Now"),
        ],
    },
    "store-fashion": {
        "name": "Fashion Store",
        "icon": "👗",
        "category": "Full Store",
        "theme": "elegant",
        "desc": "Lookbook-style with featured picks, trending items, and offers.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="banner"),
            _s("custom1", "custom_text", "Where Style Meets Substance", variant="centered", text="We believe fashion should be accessible, sustainable, and effortlessly stylish. Our collections are designed in-house, ethically manufactured, and made to last. From everyday essentials to statement pieces — find your next favorite outfit."),
            *([_s("featured", "featured_products", "🔥 Trending This Week")] if hp else []),
            *([_s("products", "products_catalog", "👗 Shop the Full Collection")] if hp else []),
            _s("features", "features", "The Brand Promise", variant="grid-2", items=[
                {"icon": "✂️", "title": "Designed In-House", "text": "Every piece is sketched, sampled, and perfected by our in-house design team. Original designs you will not find anywhere else."},
                {"icon": "🌍", "title": "Ethically Made", "text": "Fair wages. Safe factories. Sustainable fabrics. We are transparent about our entire supply chain."},
                {"icon": "📏", "title": "True-to-Size Fit", "text": "Our detailed size guide with model measurements ensures you get the perfect fit every time. 95% accuracy rate."},
                {"icon": "🚚", "title": "Free Shipping & Returns", "text": "Free standard shipping on all orders. Easy returns within 14 days. We even cover return shipping costs."},
                {"icon": "📸", "title": "Real Model Photos", "text": "No stock photos. Every product is photographed on real people in natural lighting so you know exactly what to expect."},
                {"icon": "💜", "title": "Style Consultation", "text": "Not sure what suits you? Our stylists offer free WhatsApp consultations to help you build the perfect wardrobe."},
            ]),
            _s("offers", "offers", "🏷️ Sale & Seasonal Promotions"),
            *([_s("gallery", "gallery", "📷 Lookbook — Style Inspiration", variant="masonry")] if hph else []),
            _s("reviews", "reviews_showcase", "💬 Style Reviews from Real Customers", variant="wall"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "100K+", "label": "Outfits Delivered"},
                {"value": "4.8★", "label": "Style Rating"},
                {"value": "XS-4XL", "label": "Size Range"},
                {"value": "14 Days", "label": "Free Returns"},
            ]),
            _s("about", "about", "Our Brand Story"),
            _s("cta", "cta_banner", variant="gradient", heading="Your New Wardrobe Awaits", subtext="Get 20% off your first purchase with code STYLE20. Free shipping on every order.", button_text="👗 Shop New Arrivals"),
        ],
    },
    "store-food": {
        "name": "Food & Delivery",
        "icon": "🍕",
        "category": "Full Store",
        "theme": "vibrant",
        "desc": "Menu categories, delivery info, offers — perfect for cloud kitchens and food delivery.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="banner"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "30 Min", "label": "Average Delivery"},
                {"value": "4.6★", "label": "Zomato & Swiggy"},
                {"value": "10,000+", "label": "Orders This Month"},
                {"value": "100%", "label": "Hygiene Certified"},
            ]),
            *([_s("featured", "featured_products", "🔥 Today's Most Ordered")] if hp else []),
            *([_s("products", "products_catalog", "🍕 Full Menu — Order Online")] if hp else []),
            _s("offers", "offers", "🏷️ Combos, Deals & Free Delivery"),
            _s("features", "features", "Why 10,000+ People Order From Us Monthly", variant="grid-3", items=[
                {"icon": "🧑‍🍳", "title": "Chef-Crafted Recipes", "text": "Our head chef brings 15 years of experience from top restaurants. Every recipe is perfected through 50+ iterations."},
                {"icon": "🥬", "title": "Fresh Ingredients Daily", "text": "We source vegetables, meat, and dairy fresh every morning from local markets. No frozen ingredients, ever."},
                {"icon": "🚀", "title": "30-Minute Delivery Promise", "text": "Your food delivered hot in 30 minutes or your next order is on us. GPS-tracked riders for real-time updates."},
                {"icon": "🧼", "title": "FSSAI Certified Kitchen", "text": "Our cloud kitchen passes monthly hygiene audits. Temperature-controlled prep. Sealed tamper-proof packaging."},
                {"icon": "🌱", "title": "Diet-Friendly Options", "text": "Vegan, keto, gluten-free, and high-protein options clearly labeled. Calorie counts listed on every item."},
                {"icon": "💰", "title": "No Hidden Charges", "text": "The price you see is the price you pay. No surge pricing, no sneaky packaging fees. Transparent billing always."},
            ]),
            _s("reviews", "reviews_showcase", "⭐ What Food Lovers Say", variant="grid"),
            _s("hours_loc", "hours_location", "📍 Our Kitchen & Delivery Area"),
            _s("about", "about", "Our Story — From Home Kitchen to City Favorite"),
            *([_s("faq", "faq", "❓ Delivery & Order FAQ")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="Hungry? Your Food Is 30 Minutes Away 🍕", subtext="Order now and get free delivery on your first order. Use code FIRSTBITE at checkout.", button_text="🛒 Order Now"),
        ],
    },
    # ── Ecommerce — Large ─────────────────────────────────────────────────
    "mega-catalog": {
        "name": "Mega Catalog",
        "icon": "📦",
        "category": "Large Store",
        "theme": "bento",
        "desc": "Search-first design for 500+ products. Category browsing and filters.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "5,000+", "label": "Products Listed"},
                {"value": "200+", "label": "Brands Available"},
                {"value": "1 Lakh+", "label": "Orders Delivered"},
                {"value": "4.7★", "label": "Customer Rating"},
            ]),
            *([_s("featured", "featured_products", "🔥 Top Picks — Handpicked for You")] if hp else []),
            *([_s("products", "products_catalog", "📦 Browse Our Complete Catalog")] if hp else []),
            _s("features", "features", "The Warehouse Advantage", variant="grid-3", items=[
                {"icon": "📦", "title": "5,000+ Products", "text": "One of the largest selections online. Whatever you need, we probably have it. New products added every week."},
                {"icon": "✅", "title": "100% Genuine Products", "text": "Sourced directly from brands and authorized distributors. Every product carries a genuineness guarantee."},
                {"icon": "🚚", "title": "Pan-India Delivery", "text": "We deliver to 25,000+ pincodes across India. Standard, express, and same-day delivery options available."},
                {"icon": "💰", "title": "Wholesale Prices", "text": "Direct sourcing means lower prices. Save 20-40% compared to MRP. Bulk order discounts available for businesses."},
                {"icon": "🔄", "title": "Easy Returns & Refunds", "text": "Not what you expected? Return within 7 days for a full refund. Pickup arranged at your doorstep."},
                {"icon": "📱", "title": "Order Tracking & Alerts", "text": "Real-time order tracking via WhatsApp. Get notified at every stage — packed, shipped, out for delivery, delivered."},
            ]),
            _s("offers", "offers", "🏷️ Today's Deals & Discounts"),
            _s("trust", "trust_banner", variant="banner"),
            _s("reviews", "reviews_showcase", "⭐ Trusted by 1 Lakh+ Customers", variant="grid"),
            _s("about", "about", "About Us — India's Growing Online Marketplace"),
            *([_s("faq", "faq", "❓ Shopping FAQ")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="Start Shopping — 5,000+ Products Await", subtext="New customer? Get flat ₹200 off on your first order. Use code MEGA200. Free delivery on orders above ₹999.", button_text="🛍️ Explore the Catalog"),
        ],
    },
    "catalog-pro": {
        "name": "Catalog Pro",
        "icon": "🗂️",
        "category": "Large Store",
        "theme": "default",
        "desc": "Department store style with featured items, brands, and big catalog.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "2,500+", "label": "Products"},
                {"value": "100+", "label": "Top Brands"},
                {"value": "50K+", "label": "Happy Customers"},
                {"value": "4.8★", "label": "Trust Rating"},
            ]),
            *([_s("featured", "featured_products", "⭐ Staff Picks — Our Recommendations")] if hp else []),
            *([_s("products", "products_catalog", "🛍️ Shop by Category")] if hp else []),
            *([_s("services", "services_catalog", "🛠️ Professional Services")] if hs else []),
            _s("features", "features", "Why Customers Stay With Us", variant="grid-2", items=[
                {"icon": "🏷️", "title": "Best Price Guarantee", "text": "Found it cheaper elsewhere? We will match the price and give you an extra 5% off. Guaranteed lowest prices."},
                {"icon": "📦", "title": "Next-Day Delivery", "text": "Order before 6 PM and receive your package the next business day. Express slots available for urgent orders."},
                {"icon": "🛡️", "title": "Buyer Protection", "text": "Every purchase is covered by our buyer protection program. Get a full refund if the product does not match the listing."},
                {"icon": "👥", "title": "Dedicated Account Managers", "text": "Business customers get a dedicated account manager for bulk orders, custom quotes, and priority support."},
                {"icon": "🏅", "title": "Loyalty Tiers & Rewards", "text": "Bronze, Silver, Gold, Platinum tiers. Earn points on every purchase. Higher tiers unlock bigger discounts."},
                {"icon": "📞", "title": "Expert Product Advice", "text": "Not sure which product is right? Our product experts are available for free phone consultations."},
            ]),
            _s("offers", "offers", "🏷️ Current Promotions & Bundles"),
            _s("discover", "discover"),
            _s("trust", "trust_banner"),
            _s("reviews", "reviews_showcase", "⭐ What Our Customers Say", variant="wall"),
            _s("about", "about", "About Us — Your Trusted Online Department Store"),
            *([_s("faq", "faq", "❓ Shopping & Delivery FAQ")] if hf else []),
            _s("cta", "cta_banner", variant="split", heading="Join 50,000+ Happy Shoppers", subtext="Create an account today and unlock exclusive member prices, early access to sales, and free express shipping.", button_text="🛍️ Create Free Account"),
        ],
    },
    # ── Special Purpose ───────────────────────────────────────────────────
    "portfolio": {
        "name": "Portfolio",
        "icon": "📸",
        "category": "Special",
        "theme": "minimal",
        "desc": "Showcase your work. Great for photographers, designers, agencies.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="minimal"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "300+", "label": "Projects Completed"},
                {"value": "150+", "label": "Happy Clients"},
                {"value": "10+", "label": "Years Experience"},
                {"value": "25+", "label": "Awards & Features"},
            ]),
            *([_s("gallery", "gallery", "📷 Selected Work — Our Best Projects", variant="masonry")] if hph else []),
            *([_s("services", "services_catalog", "📋 Services & Pricing")] if hs else []),
            _s("features", "features", "How We Work Together", variant="list", items=[
                {"icon": "☎️", "title": "Free Discovery Call", "text": "We start with a 30-minute call to understand your vision, timeline, and budget. No strings attached."},
                {"icon": "📝", "title": "Custom Proposal & Timeline", "text": "Within 48 hours, you receive a detailed proposal with scope, deliverables, timeline, and transparent pricing."},
                {"icon": "🎨", "title": "Design, Review & Refine", "text": "We present concepts for your feedback. Collaborative revisions ensure the final output matches your vision perfectly."},
                {"icon": "🚀", "title": "Delivery & Ongoing Support", "text": "All files delivered in required formats with full usage rights. Need changes later? We offer priority support for past clients."},
            ]),
            _s("custom1", "custom_text", "A Note from the Founder", variant="quote", text="I have spent the last decade helping brands tell their stories through design. My work has been featured in Communication Arts, Behance, and Awwwards. But the achievement I am most proud of is that 80% of my work comes from repeat clients and referrals. I do not just create designs — I build lasting creative partnerships."),
            _s("reviews", "reviews_showcase", "💬 Client Testimonials", variant="featured"),
            _s("about", "about", "About — Background & Experience"),
            _s("cta", "cta_banner", variant="card", heading="Let's Create Something Remarkable", subtext="Currently accepting new projects for Q2 2026. Limited availability — book your discovery call today.", button_text="📞 Schedule a Free Call"),
        ],
    },
    "healthcare": {
        "name": "Healthcare",
        "icon": "🏥",
        "category": "Special",
        "theme": "ocean",
        "desc": "For clinics, doctors, therapists — trust, credentials, and easy booking.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="centered"),
            _s("stats", "stats", variant="cards", items=[
                {"value": "20+", "label": "Years of Practice"},
                {"value": "50,000+", "label": "Patients Treated"},
                {"value": "4.9★", "label": "Patient Rating"},
                {"value": "15+", "label": "Specialists on Team"},
            ]),
            *([_s("services", "services_catalog", "🏥 Our Medical Services & Treatments")] if hs else []),
            _s("features", "features", "Why Patients Trust Us", variant="grid-3", items=[
                {"icon": "🎓", "title": "Board-Certified Specialists", "text": "Our doctors hold advanced degrees from AIIMS, CMC Vellore, and top international medical schools. 20+ years of combined experience."},
                {"icon": "🏥", "title": "State-of-the-Art Facility", "text": "Latest diagnostic equipment, fully equipped operation theaters, and a modern pharmacy. NABH-accreditation in process."},
                {"icon": "❤️", "title": "Patient-Centered Care", "text": "We listen first, diagnose carefully, and explain everything in simple terms. No unnecessary tests or procedures."},
                {"icon": "⏰", "title": "Minimal Wait Times", "text": "Online appointments ensure you are seen within 10 minutes of your scheduled time. No crowded waiting rooms."},
                {"icon": "💊", "title": "In-House Pharmacy", "text": "Get your prescriptions filled on-site at discounted rates. We stock all major brands and quality generic alternatives."},
                {"icon": "📱", "title": "Tele-Consultation Available", "text": "Can not visit in person? Book a video consultation from the comfort of your home. Same-day appointments available."},
            ]),
            _s("custom1", "custom_text", "Our Approach to Healthcare", variant="card", text="We believe healthcare should be accessible, transparent, and compassionate. Every patient receives a detailed treatment plan with clear explanations, estimated costs, and expected outcomes. We encourage questions, provide written instructions, and follow up after every visit. Our mission is to make quality healthcare available to every family in our community."),
            _s("trust", "trust_banner", variant="banner"),
            _s("reviews", "reviews_showcase", "⭐ Patient Reviews & Experiences", variant="featured"),
            _s("testimonial", "testimonial_highlight", variant="card"),
            _s("hours_loc", "hours_location", "📍 Clinic Location & Consultation Hours"),
            _s("about", "about", "About Our Practice — Healing with Compassion"),
            *([_s("faq", "faq", "❓ Patient FAQ — Insurance, Costs & Preparation")] if hf else []),
            _s("cta", "cta_banner", variant="split", heading="Book Your Appointment Today", subtext="Same-day appointments available. Call, WhatsApp, or book online in 30 seconds. Most insurance accepted.", button_text="📅 Book an Appointment"),
        ],
    },
    "freelancer": {
        "name": "Freelancer",
        "icon": "💻",
        "category": "Special",
        "theme": "bento",
        "desc": "Personal brand page with services, pricing, and client reviews.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="centered"),
            _s("stats", "stats", variant="cards", items=[
                {"value": "200+", "label": "Projects Delivered"},
                {"value": "80+", "label": "Happy Clients"},
                {"value": "7+", "label": "Years Experience"},
                {"value": "4.9★", "label": "Client Rating"},
            ]),
            _s("about", "about", "Hi, I am a Freelance Professional"),
            *([_s("services", "services_catalog", "💼 Services & Pricing")] if hs else []),
            _s("features", "features", "Why Clients Choose Me", variant="grid-2", items=[
                {"icon": "🎯", "title": "Specialized Expertise", "text": "I focus on what I do best. Deep specialization means better results, faster turnaround, and fewer revisions."},
                {"icon": "💬", "title": "Clear Communication", "text": "Daily updates, weekly reports, and instant responses on WhatsApp. You are never left wondering about project status."},
                {"icon": "⏰", "title": "Deadline Guaranteed", "text": "In 7 years and 200+ projects, I have never missed a deadline. Your timeline is my priority. Period."},
                {"icon": "💰", "title": "Transparent Pricing", "text": "Detailed quotes before we start. No scope creep surprises. Fixed-price packages available for common project types."},
                {"icon": "🔄", "title": "Unlimited Revisions", "text": "I iterate until you are 100% happy. Most clients approve within 2 rounds, but I will keep going until it is perfect."},
                {"icon": "🤝", "title": "Long-Term Partnership", "text": "65% of my revenue comes from repeat clients. I do not just deliver projects — I become a trusted part of your team."},
            ]),
            _s("custom1", "custom_text", "My Process — How Every Project Runs", variant="highlight", text="Step 1: Discovery call to understand your goals and requirements. Step 2: Detailed proposal with timeline, milestones, and fixed pricing. Step 3: I get to work — you get daily progress updates. Step 4: Review, feedback, and revisions until you are 100% satisfied. Step 5: Final delivery with all source files and documentation. Every project includes 30 days of free post-delivery support."),
            _s("reviews", "reviews_showcase", "⭐ What Clients Say About Working With Me", variant="wall"),
            _s("testimonial", "testimonial_highlight", variant="large"),
            *([_s("faq", "faq", "❓ Common Questions")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="Let's Build Something Great Together", subtext="Currently accepting 2-3 new projects per month. Share your requirements and I will get back within 24 hours.", button_text="💬 Start a Conversation"),
        ],
    },

    # ─── NEW TEMPLATES ───────────────────────────────────────────

    "education": {
        "name": "Education & Coaching",
        "icon": "🎓",
        "category": "Education",
        "theme": "ocean",
        "desc": "For coaching centers, tutors, online courses, and training institutes.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="centered"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "10,000+", "label": "Students Taught"},
                {"value": "95%", "label": "Success Rate"},
                {"value": "50+", "label": "Courses Offered"},
                {"value": "4.8★", "label": "Student Rating"},
            ]),
            *([_s("services", "services_catalog", "📚 Our Courses & Programs")] if hs else []),
            _s("features", "features", "Why Students Choose Us", variant="grid-3", items=[
                {"icon": "🎓", "title": "Expert Faculty", "text": "Learn from IIT/NIT alumni and industry veterans with 10+ years of teaching experience. Personalized attention in small batch sizes."},
                {"icon": "📱", "title": "Online + Offline", "text": "Attend classes from anywhere. Live interactive sessions, recorded lectures for revision, and in-person weekend batches available."},
                {"icon": "📝", "title": "Study Material Included", "text": "Comprehensive notes, practice papers, previous year solutions, and formula sheets. Everything you need in one place."},
                {"icon": "📊", "title": "Regular Assessments", "text": "Weekly tests, monthly mock exams, and detailed performance reports. Track your progress and identify weak areas instantly."},
                {"icon": "💬", "title": "Doubt Resolution 24/7", "text": "Post your doubts anytime on our WhatsApp group. Faculty responds within hours. One-on-one doubt sessions available on weekends."},
                {"icon": "🏆", "title": "Proven Track Record", "text": "95% of our students clear their target exams. 500+ selections in IIT-JEE, NEET, and UPSC in the last 5 years."},
            ]),
            *([_s("products", "products_catalog", "📖 Study Materials & Books")] if hp else []),
            _s("offers", "offers", "🎉 Admission Offers — Limited Seats", items=[
                {"label": "🎓 Early Bird", "text": "Enroll before month-end and get 20% off on any course", "code": "EARLY20"},
                {"label": "👫 Refer a Friend", "text": "Both you and your friend get ₹2,000 off", "code": "REFER2K"},
                {"label": "📦 Complete Package", "text": "All subjects bundle at 40% discount", "code": "BUNDLE40"},
            ]),
            _s("custom1", "custom_text", "Our Teaching Philosophy", variant="card", text="We believe every student can excel with the right guidance. Our approach combines conceptual clarity with extensive practice. We do not believe in rote learning — we teach students to think, analyze, and solve problems from first principles. Small batch sizes ensure every student gets individual attention. Regular parent-teacher meetings keep families informed about progress."),
            _s("reviews", "reviews_showcase", "⭐ Student & Parent Reviews", variant="grid"),
            _s("trust", "trust_banner", variant="banner"),
            _s("hours", "hours_location", "📍 Visit Our Center"),
            _s("about", "about", "About Our Institute"),
            *([_s("faq", "faq", "❓ Admission FAQ")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="Start Your Learning Journey Today", subtext="New batches starting soon. Limited seats available. Book a free demo class and experience our teaching methodology firsthand.", button_text="📚 Book Free Demo Class"),
        ],
    },

    "real-estate": {
        "name": "Real Estate",
        "icon": "🏠",
        "category": "Real Estate",
        "theme": "elegant",
        "desc": "For property dealers, builders, and real estate agents. Showcase listings.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="split"),
            _s("stats", "stats", variant="large", items=[
                {"value": "500+", "label": "Properties Sold"},
                {"value": "₹200Cr+", "label": "Total Value Transacted"},
                {"value": "15+", "label": "Years in Real Estate"},
                {"value": "4.9★", "label": "Client Rating"},
            ]),
            *([_s("featured", "featured_products", "🔥 Hot Properties — Just Listed")] if hp else []),
            *([_s("products", "products_catalog", "🏠 Browse All Properties")] if hp else []),
            *([_s("services", "services_catalog", "🤝 Our Services")] if hs else []),
            _s("features", "features", "Why Choose Us as Your Property Partner", variant="grid-2", items=[
                {"icon": "🏠", "title": "500+ Properties Sold", "text": "From 1BHK apartments to luxury villas — we have helped 500+ families find their dream home in the last 15 years."},
                {"icon": "📋", "title": "End-to-End Assistance", "text": "From property search to registration and possession — we handle documentation, legal verification, bank loans, and everything in between."},
                {"icon": "✅", "title": "Verified Listings Only", "text": "Every property on our list is personally inspected and legally verified. RERA registered. No fraudulent listings, ever."},
                {"icon": "💰", "title": "Best Price Guarantee", "text": "Our market knowledge ensures you get the best deal. We negotiate hard on your behalf and have saved clients an average of 8-12% on purchases."},
                {"icon": "🏦", "title": "Home Loan Assistance", "text": "Partnerships with 15+ banks and NBFCs. We get you pre-approved loans at the best interest rates. 90% loan approval rate for our clients."},
                {"icon": "📞", "title": "Post-Sale Support", "text": "Our relationship does not end at possession. Interior design referrals, rental management, and resale assistance — we are always here for you."},
            ]),
            _s("custom1", "custom_text", "Invest in Your Future — Real Estate Done Right", variant="highlight", text="Real estate is not just about buying property — it is about making the right investment at the right time. With 15+ years of market experience, we guide you through every step. Whether you are a first-time buyer, an investor looking for rental yield, or a family upgrading to a bigger home — we have the expertise to match you with the perfect property."),
            _s("gallery", "gallery", "📸 Recent Property Photos"),
            _s("reviews", "reviews_showcase", "⭐ What Our Clients Say", variant="featured"),
            _s("trust", "trust_banner", variant="badges"),
            _s("about", "about", "About Our Agency"),
            *([_s("faq", "faq", "❓ Property Buying FAQ")] if hf else []),
            _s("cta", "cta_banner", variant="split", heading="Find Your Dream Property Today", subtext="Tell us your requirements — budget, location, size — and we will shortlist the best options for you within 24 hours. Free consultation, zero obligation.", button_text="🏠 Get Free Property Advice"),
        ],
    },

    "restaurant": {
        "name": "Restaurant & Diner",
        "icon": "🍽️",
        "category": "Food & Dining",
        "theme": "elegant",
        "desc": "Full restaurant page with menu, ambiance photos, reservations, and reviews.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="banner"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "5,000+", "label": "Diners Served Monthly"},
                {"value": "150+", "label": "Menu Items"},
                {"value": "4.7★", "label": "Zomato/Google Rating"},
                {"value": "12+", "label": "Years Serving"},
            ]),
            *([_s("featured", "featured_products", "🔥 Chef's Specials — Must Try")] if hp else []),
            *([_s("products", "products_catalog", "🍽️ Our Full Menu")] if hp else []),
            _s("features", "features", "The Dining Experience", variant="cards", items=[
                {"icon": "👨‍🍳", "title": "Master Chef Kitchen", "text": "Our head chef brings 20 years of culinary experience from 5-star hotels. Every dish is crafted with passion and premium ingredients."},
                {"icon": "🌿", "title": "Farm-Fresh Ingredients", "text": "We source vegetables from local organic farms, spices from Kerala, and seafood fresh from the coast. Quality you can taste in every bite."},
                {"icon": "🍷", "title": "Curated Beverage Menu", "text": "Handpicked wines, craft cocktails, fresh juices, and artisanal coffees. Our mixologist creates seasonal specials every month."},
                {"icon": "🎵", "title": "Perfect Ambiance", "text": "Warm lighting, curated music, and elegant decor. Whether it is a romantic dinner or a family celebration — the vibe is always right."},
                {"icon": "🎉", "title": "Private Dining & Events", "text": "Host birthdays, anniversaries, corporate dinners, and kitty parties. Dedicated event space for up to 80 guests with customized menus."},
                {"icon": "🚗", "title": "Delivery & Takeaway", "text": "Cannot dine in? Order online for delivery or quick takeaway. Available on Zomato, Swiggy, and direct order with 10% off."},
            ]),
            _s("offers", "offers", "🎉 Today's Specials & Deals", items=[
                {"label": "🍕 Weekday Lunch", "text": "Unlimited thali at ₹299 — Mon to Fri, 12-3 PM", "code": ""},
                {"label": "🥂 Happy Hours", "text": "Buy 1 Get 1 on all cocktails — 5 PM to 8 PM daily", "code": ""},
                {"label": "👨‍👩‍👧‍👦 Family Sunday", "text": "Kids eat free on Sundays with every adult meal", "code": "SUNDAYFAM"},
            ]),
            _s("gallery", "gallery", "📸 Ambiance & Food Gallery"),
            *([_s("services", "services_catalog", "🎉 Catering & Event Services")] if hs else []),
            _s("reviews", "reviews_showcase", "⭐ Guest Reviews", variant="carousel"),
            _s("testimonial", "testimonial_highlight", variant="large"),
            _s("hours", "hours_location", "📍 Reservations & Location"),
            _s("about", "about", "Our Story — From Kitchen to Table"),
            *([_s("faq", "faq", "❓ Dining FAQ")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="Reserve Your Table Tonight", subtext="Walk-ins welcome, but we recommend reservations for weekends and special occasions. Call us or book online instantly.", button_text="📞 Book a Table Now"),
        ],
    },

    "gym-fitness": {
        "name": "Gym & Fitness",
        "icon": "💪",
        "category": "Fitness",
        "theme": "vibrant",
        "desc": "For gyms, yoga studios, personal trainers, and fitness centers.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="banner"),
            _s("stats", "stats", variant="large", items=[
                {"value": "2,000+", "label": "Active Members"},
                {"value": "50+", "label": "Classes per Week"},
                {"value": "15+", "label": "Expert Trainers"},
                {"value": "4.8★", "label": "Member Rating"},
            ]),
            *([_s("services", "services_catalog", "🏋️ Membership Plans & Classes")] if hs else []),
            _s("features", "features", "Why Train With Us", variant="grid-3", items=[
                {"icon": "🏋️", "title": "World-Class Equipment", "text": "Imported machines from Technogym, Hammer Strength, and Life Fitness. 10,000 sq ft of training space with dedicated zones for cardio, strength, and functional training."},
                {"icon": "👨‍🏫", "title": "Certified Personal Trainers", "text": "ACE and ISSA certified trainers who create personalized workout plans based on your goals. Free fitness assessment for every new member."},
                {"icon": "🧘", "title": "Group Classes Included", "text": "Yoga, Zumba, HIIT, CrossFit, Kickboxing, and Spinning — 50+ classes per week included with every membership. No extra charges."},
                {"icon": "🥗", "title": "Nutrition Guidance", "text": "In-house nutritionist provides customized diet plans. Protein shakes and healthy meals available at our juice bar. Track macros with our app."},
                {"icon": "🚿", "title": "Premium Facilities", "text": "Steam room, sauna, locker rooms with hot showers, and towel service. Free parking for all members. Open 5 AM to 11 PM, 365 days."},
                {"icon": "📱", "title": "Track Your Progress", "text": "Monthly body composition analysis, progress photos, and performance tracking. Our app logs every workout and celebrates your milestones."},
            ]),
            *([_s("products", "products_catalog", "🛍️ Supplements & Gear")] if hp else []),
            _s("offers", "offers", "💥 Membership Offers", items=[
                {"label": "🔥 New Year Special", "text": "Annual membership at ₹12,999 (save ₹6,000)", "code": "FIT2025"},
                {"label": "👫 Couple Plan", "text": "Join as a couple — get 30% off on both memberships", "code": "COUPLE30"},
                {"label": "🎓 Student Discount", "text": "Valid student ID gets you 25% off any plan", "code": "STUDENT25"},
            ]),
            _s("custom1", "custom_text", "Your Fitness Journey Starts Here", variant="highlight", text="Whether your goal is weight loss, muscle building, marathon training, or just staying active — we have the expertise, equipment, and community to help you succeed. Every member gets a free fitness assessment, a customized workout plan, and ongoing support from our team. Join 2,000+ members who have transformed their lives with us."),
            _s("gallery", "gallery", "📸 Our Gym & Facilities"),
            _s("reviews", "reviews_showcase", "⭐ Member Transformations & Reviews", variant="grid"),
            _s("trust", "trust_banner", variant="strip"),
            _s("hours", "hours_location", "📍 Location & Timings"),
            _s("about", "about", "About Our Fitness Center"),
            *([_s("faq", "faq", "❓ Membership FAQ")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="Get Fit — Start Your Free Trial Today", subtext="Walk in for a free 3-day trial. No commitment, no credit card. Experience our gym, attend any class, and decide if we are the right fit for you.", button_text="💪 Claim Free Trial"),
        ],
    },

    "event-wedding": {
        "name": "Event & Wedding",
        "icon": "💍",
        "category": "Events",
        "theme": "elegant",
        "desc": "For event planners, wedding venues, decorators, and caterers.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="gradient"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "1,000+", "label": "Events Organized"},
                {"value": "500+", "label": "Weddings Planned"},
                {"value": "50+", "label": "Venue Partners"},
                {"value": "4.9★", "label": "Client Rating"},
            ]),
            *([_s("services", "services_catalog", "💍 Our Event Services")] if hs else []),
            _s("features", "features", "Why Couples & Hosts Trust Us", variant="grid-2", items=[
                {"icon": "🎨", "title": "Bespoke Design & Decor", "text": "Every event is unique. Our in-house design team creates custom themes, floral arrangements, and stage setups that reflect your personality and vision."},
                {"icon": "📋", "title": "End-to-End Planning", "text": "From venue selection to day-of coordination — we handle everything. Vendor management, timelines, guest logistics, and emergency backup plans included."},
                {"icon": "📸", "title": "Premium Vendor Network", "text": "Partnerships with 200+ top photographers, caterers, DJs, and makeup artists. We negotiate the best rates and quality for every vendor."},
                {"icon": "🍽️", "title": "Exquisite Catering", "text": "Multi-cuisine menus designed by award-winning chefs. Live counters, themed food stations, and dietary accommodations for every guest."},
                {"icon": "💰", "title": "Budget-Friendly Packages", "text": "Weddings starting at ₹5 lakhs. Transparent pricing with detailed breakdowns. No hidden costs. Payment plans available for large events."},
                {"icon": "🌟", "title": "Day-of Coordination", "text": "A dedicated event manager ensures everything runs on time. Guest management, vendor coordination, and crisis handling — you just enjoy your special day."},
            ]),
            _s("gallery", "gallery", "📸 Our Work — Recent Events"),
            *([_s("products", "products_catalog", "🎁 Event Packages & Add-ons")] if hp else []),
            _s("offers", "offers", "🎉 Booking Offers", items=[
                {"label": "💍 Early Booking", "text": "Book 6+ months in advance — get 15% off entire package", "code": "EARLY15"},
                {"label": "📸 Photo Upgrade", "text": "Free drone photography with any wedding package", "code": ""},
                {"label": "🎶 Entertainment", "text": "Complimentary DJ for 3 hours with premium packages", "code": ""},
            ]),
            _s("custom1", "custom_text", "Your Dream Event, Our Expertise", variant="quote", text="We have planned intimate 50-guest celebrations and grand 2,000-guest weddings. From beachside ceremonies in Goa to palace weddings in Rajasthan — our team has done it all. Every event we plan is a reflection of our client's dreams. We listen carefully, plan meticulously, and execute flawlessly. Your special day deserves nothing less than perfection."),
            _s("reviews", "reviews_showcase", "⭐ Client Love Stories", variant="featured"),
            _s("testimonial", "testimonial_highlight", variant="large"),
            _s("trust", "trust_banner", variant="banner"),
            _s("about", "about", "About Our Event Planning Company"),
            *([_s("faq", "faq", "❓ Event Planning FAQ")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="Let's Plan Your Perfect Event", subtext="Share your vision — date, budget, guest count — and we will create a customized proposal within 48 hours. Free initial consultation.", button_text="💍 Get a Free Quote"),
        ],
    },

    "coaching": {
        "name": "Life & Business Coach",
        "icon": "🧠",
        "category": "Coaching",
        "theme": "minimal",
        "desc": "For life coaches, business consultants, motivational speakers, and mentors.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="centered"),
            _s("stats", "stats", variant="cards", items=[
                {"value": "5,000+", "label": "Lives Transformed"},
                {"value": "300+", "label": "Corporate Workshops"},
                {"value": "15+", "label": "Years Coaching"},
                {"value": "4.9★", "label": "Client Rating"},
            ]),
            _s("about", "about", "Meet Your Coach"),
            *([_s("services", "services_catalog", "💼 Coaching Programs")] if hs else []),
            _s("features", "features", "What Makes My Coaching Different", variant="grid-2", items=[
                {"icon": "🎯", "title": "Results-Driven Methodology", "text": "Every coaching engagement starts with clear, measurable goals. We track progress with weekly check-ins and data-driven insights. No vague promises — just real results."},
                {"icon": "🧠", "title": "Certified & Experienced", "text": "ICF-certified coach with 15 years of corporate and entrepreneurial experience. MBA from a top B-school. Coached C-suite executives at Fortune 500 companies."},
                {"icon": "🔒", "title": "Completely Confidential", "text": "What happens in coaching stays in coaching. A safe, judgment-free space where you can be honest about challenges, fears, and aspirations."},
                {"icon": "📱", "title": "Flexible Sessions", "text": "In-person, video call, or phone — choose what works for you. Early morning and late evening slots available. Reschedule anytime with 24-hour notice."},
                {"icon": "📚", "title": "Resources & Frameworks", "text": "Access to proprietary worksheets, goal-setting templates, decision matrices, and self-assessment tools. Continue growing between sessions."},
                {"icon": "🤝", "title": "Ongoing Support", "text": "WhatsApp access for quick questions between sessions. Monthly group mastermind calls. Alumni community of 500+ professionals."},
            ]),
            *([_s("products", "products_catalog", "📚 Books, Courses & Resources")] if hp else []),
            _s("custom1", "custom_text", "My Coaching Philosophy", variant="quote", text="I believe every person has the potential to achieve extraordinary things — they just need the right framework, accountability, and someone who believes in them unconditionally. My role is not to give you answers, but to ask the right questions that unlock your own wisdom. In 15 years of coaching, I have seen CEOs double their revenue, professionals land dream jobs, and individuals overcome limiting beliefs that held them back for decades."),
            _s("testimonial", "testimonial_highlight", variant="large"),
            _s("reviews", "reviews_showcase", "⭐ Client Transformations", variant="wall"),
            _s("trust", "trust_banner", variant="badges"),
            *([_s("faq", "faq", "❓ Coaching FAQ")] if hf else []),
            _s("cta", "cta_banner", variant="card", heading="Ready to Transform Your Life?", subtext="Book a free 30-minute discovery call. No sales pitch — just an honest conversation about where you are, where you want to be, and how coaching can bridge that gap.", button_text="📞 Book Free Discovery Call"),
        ],
    },

    "auto-dealer": {
        "name": "Auto & Car Dealer",
        "icon": "🚗",
        "category": "Automotive",
        "theme": "bento",
        "desc": "For car dealers, bike showrooms, auto service centers, and garages.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="banner"),
            _s("stats", "stats", variant="strip", items=[
                {"value": "10,000+", "label": "Vehicles Sold"},
                {"value": "25+", "label": "Brands Available"},
                {"value": "20+", "label": "Years in Business"},
                {"value": "4.7★", "label": "Customer Rating"},
            ]),
            *([_s("featured", "featured_products", "🔥 Hot Deals — Just Arrived")] if hp else []),
            *([_s("products", "products_catalog", "🚗 Browse All Vehicles")] if hp else []),
            *([_s("services", "services_catalog", "🔧 Service & Maintenance")] if hs else []),
            _s("features", "features", "Why Buy From Us", variant="grid-3", items=[
                {"icon": "✅", "title": "Certified Pre-Owned", "text": "Every used vehicle goes through a 150-point inspection. Full service history, accident check, and ownership verification. Buy with total confidence."},
                {"icon": "💰", "title": "Best Price Guarantee", "text": "Compare our prices with any dealer in the city. If you find a lower price, we will match it and offer an additional ₹5,000 off."},
                {"icon": "🏦", "title": "Easy Financing", "text": "Tie-ups with 10+ banks and NBFCs. Get on-the-spot loan approval at competitive interest rates. Zero down-payment options available."},
                {"icon": "🔄", "title": "Exchange & Upgrade", "text": "Trading in your old vehicle? We offer the best exchange value. Get instant valuation and use it as down payment for your new ride."},
                {"icon": "🛡️", "title": "Warranty Included", "text": "All vehicles come with minimum 1-year warranty on engine and transmission. Extended warranty options available up to 3 years."},
                {"icon": "🚚", "title": "Home Delivery", "text": "Cannot visit the showroom? We will bring the car to your doorstep for a test drive. Delivery across the state with doorstep registration."},
            ]),
            _s("offers", "offers", "🏷️ Special Offers This Month", items=[
                {"label": "🚗 Exchange Bonus", "text": "Get ₹25,000 extra on your old car exchange", "code": ""},
                {"label": "💰 Zero EMI", "text": "0% interest on select models for 12 months", "code": "ZEROINT"},
                {"label": "🛡️ Free Insurance", "text": "Complimentary 1-year comprehensive insurance on new cars", "code": ""},
            ]),
            _s("gallery", "gallery", "📸 Showroom & Inventory"),
            _s("custom1", "custom_text", "Your Trusted Automotive Partner", variant="card", text="For over 20 years, we have been the go-to destination for car buyers in the region. Whether you are looking for a brand-new sedan, a family SUV, a pre-owned hatchback, or regular servicing — we have got you covered. Our team of automotive experts helps you find the perfect vehicle that matches your needs, lifestyle, and budget."),
            _s("reviews", "reviews_showcase", "⭐ Customer Reviews", variant="grid"),
            _s("trust", "trust_banner", variant="strip"),
            _s("hours", "hours_location", "📍 Showroom Location & Hours"),
            _s("about", "about", "About Our Dealership"),
            *([_s("faq", "faq", "❓ Buying FAQ")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="Find Your Perfect Ride Today", subtext="Browse our inventory online or visit the showroom for a test drive. Our sales team is ready to help you find the best deal.", button_text="🚗 Browse Inventory"),
        ],
    },

    "pet-care": {
        "name": "Pet Care & Vet",
        "icon": "🐾",
        "category": "Pet Care",
        "theme": "minimal",
        "desc": "For pet shops, veterinary clinics, grooming salons, and pet boarding.",
        "sections": lambda hp, hs, hr, hph, hf: [
            _s("hero", "hero", variant="centered"),
            _s("stats", "stats", variant="cards", items=[
                {"value": "15,000+", "label": "Pets Treated"},
                {"value": "10+", "label": "Specialist Vets"},
                {"value": "24/7", "label": "Emergency Care"},
                {"value": "4.9★", "label": "Pet Parent Rating"},
            ]),
            *([_s("services", "services_catalog", "🐾 Our Pet Services")] if hs else []),
            *([_s("products", "products_catalog", "🛍️ Pet Food & Supplies")] if hp else []),
            _s("features", "features", "Why Pet Parents Trust Us", variant="grid-3", items=[
                {"icon": "👨‍⚕️", "title": "Experienced Veterinarians", "text": "Our team of 10+ vets includes specialists in surgery, dermatology, and orthopedics. Collectively 50+ years of experience treating dogs, cats, birds, and exotic pets."},
                {"icon": "🏥", "title": "Modern Clinic & Lab", "text": "In-house X-ray, ultrasound, blood testing, and dental equipment. Most test results available within 30 minutes. No need for external lab visits."},
                {"icon": "🚑", "title": "24/7 Emergency Care", "text": "Pet emergencies do not wait for business hours. Our emergency vet is available round the clock. Call our helpline anytime — we will guide you immediately."},
                {"icon": "✂️", "title": "Professional Grooming", "text": "Full grooming services — bath, haircut, nail trimming, ear cleaning, and teeth brushing. Use only pet-safe, premium grooming products."},
                {"icon": "🏠", "title": "Boarding & Daycare", "text": "Going on vacation? Leave your fur baby with us. Individual kennels, daily walks, playtime, and 24/7 CCTV monitoring. Daily photo updates on WhatsApp."},
                {"icon": "💊", "title": "In-House Pharmacy", "text": "All pet medications, supplements, and special diets available on-site. Our vets prescribe and you can pick up immediately. Home delivery available too."},
            ]),
            _s("offers", "offers", "🎉 Pet Parent Specials", items=[
                {"label": "🐶 New Pet Parent", "text": "First health checkup + vaccination at ₹499 only", "code": "NEWPET"},
                {"label": "✂️ Grooming Combo", "text": "Full grooming + spa bath at 30% off", "code": "GROOM30"},
                {"label": "💊 Wellness Plan", "text": "Annual health plan — all checkups at flat ₹2,999/year", "code": "WELL2999"},
            ]),
            _s("gallery", "gallery", "📸 Happy Pets & Our Clinic"),
            _s("custom1", "custom_text", "Every Pet Deserves the Best Care", variant="card", text="We treat every pet like our own. From routine vaccinations to complex surgeries, our team provides compassionate, evidence-based veterinary care. We believe in preventive medicine — regular checkups, proper nutrition, and early detection can add years of happy life to your furry companion. Our clinic is designed to be stress-free for pets and convenient for pet parents."),
            _s("reviews", "reviews_showcase", "⭐ What Pet Parents Say", variant="grid"),
            _s("testimonial", "testimonial_highlight", variant="card"),
            _s("trust", "trust_banner", variant="banner"),
            _s("hours", "hours_location", "📍 Clinic Location & Hours"),
            _s("about", "about", "About Our Pet Care Center"),
            *([_s("faq", "faq", "❓ Pet Care FAQ")] if hf else []),
            _s("cta", "cta_banner", variant="gradient", heading="Your Pet's Health is Our Priority", subtext="Book an appointment online or walk in anytime. For emergencies, call our 24/7 helpline. First consultation for new pet parents at just ₹499.", button_text="🐾 Book Appointment"),
        ],
    },
}


def get_template_sections(template_id: str, has_products: bool, has_services: bool, has_reviews: bool, has_photos: bool, has_faqs: bool) -> list:
    """Return section list for a given template, or starter default."""
    tpl = TEMPLATES.get(template_id, TEMPLATES["starter"])
    return tpl["sections"](has_products, has_services, has_reviews, has_photos, has_faqs)


def default_profile_sections(has_products: bool, has_services: bool, has_reviews: bool, has_photos: bool, has_faqs: bool, template_id: str = "starter") -> list:
    """Generate smart default section config based on template and data."""
    return get_template_sections(template_id, has_products, has_services, has_reviews, has_photos, has_faqs)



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
        if path.startswith("/business/") and "/product/" in path:
            parts = path.split("/business/")[1].split("/")
            slug = parts[0]
            product_id = parts[2] if len(parts) > 2 else ""
            return self.handle_product_detail(conn, slug, product_id)
        if path.startswith("/business/") and "/service/" in path:
            parts = path.split("/business/")[1].split("/")
            slug = parts[0]
            service_id = parts[2] if len(parts) > 2 else ""
            return self.handle_service_detail(conn, slug, service_id)
        if path.startswith("/business/") and path.endswith("/checkout"):
            slug = path.split("/business/")[1].split("/")[0]
            return self.handle_checkout(conn, slug)
        if path.startswith("/business/") and "/thank-you/" in path:
            parts = path.split("/business/")[1].split("/")
            slug = parts[0]
            order_id = parts[2] if len(parts) > 2 else ""
            return self.handle_thankyou(conn, slug, order_id)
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
            return self.handle_business_edit(conn, business_id, parse_qs(parsed.query))
        if path == "/dashboard/products":
            return self.handle_products(conn, parse_qs(parsed.query))
        if path.startswith("/dashboard/products/") and path.endswith("/detail"):
            product_id = path.split("/dashboard/products/")[1].split("/")[0]
            return self.handle_product_detail_builder(conn, product_id, parse_qs(parsed.query))
        if path.startswith("/dashboard/services/") and path.endswith("/detail"):
            service_id = path.split("/dashboard/services/")[1].split("/")[0]
            return self.handle_service_detail_builder(conn, service_id, parse_qs(parsed.query))
        if path == "/dashboard/services":
            return self.handle_services(conn, parse_qs(parsed.query))
        if path == "/dashboard/bookings":
            return self.handle_bookings(conn, parse_qs(parsed.query))
        if path.startswith("/dashboard/booking/"):
            booking_id = path.split("/dashboard/booking/")[1]
            return self.handle_booking_detail(conn, booking_id)
        if path == "/dashboard/analytics":
            return self.handle_analytics(conn, parse_qs(parsed.query))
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
        if path == "/dashboard/profile":
            return self.handle_profile_editor(conn, parse_qs(parsed.query))
        if path == "/dashboard/templates":
            return self.handle_template_picker(conn, parse_qs(parsed.query))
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
        if path.startswith("/business/") and path.endswith("/checkout"):
            slug = path.split("/business/")[1].split("/")[0]
            return self.handle_checkout_submit(conn, slug)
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
        if path.startswith("/dashboard/products/") and path.endswith("/edit"):
            product_id = path.split("/dashboard/products/")[1].split("/")[0]
            return self.handle_product_edit(conn, product_id)
        if path.startswith("/dashboard/products/") and path.endswith("/toggle"):
            product_id = path.split("/dashboard/products/")[1].split("/")[0]
            return self.handle_product_toggle(conn, product_id)
        if path.startswith("/dashboard/products/") and path.endswith("/detail"):
            product_id = path.split("/dashboard/products/")[1].split("/")[0]
            return self.handle_product_detail_save(conn, product_id)
        if path.startswith("/dashboard/products/") and path.endswith("/delete"):
            product_id = path.split("/dashboard/products/")[1].split("/")[0]
            return self.handle_product_delete(conn, product_id)
        if path == "/dashboard/services":
            return self.handle_services_create(conn)
        if path.startswith("/dashboard/services/") and path.endswith("/edit"):
            service_id = path.split("/dashboard/services/")[1].split("/")[0]
            return self.handle_service_edit(conn, service_id)
        if path.startswith("/dashboard/services/") and path.endswith("/toggle"):
            service_id = path.split("/dashboard/services/")[1].split("/")[0]
            return self.handle_service_toggle(conn, service_id)
        if path.startswith("/dashboard/services/") and path.endswith("/detail"):
            service_id = path.split("/dashboard/services/")[1].split("/")[0]
            return self.handle_service_detail_save(conn, service_id)
        if path.startswith("/dashboard/services/") and path.endswith("/delete"):
            service_id = path.split("/dashboard/services/")[1].split("/")[0]
            return self.handle_service_delete(conn, service_id)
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
        if path.startswith("/dashboard/lead/") and path.endswith("/notes/add"):
            lead_id = path.split("/dashboard/lead/")[1].split("/")[0]
            return self.handle_lead_note_add(conn, lead_id)
        if path.startswith("/dashboard/lead/") and path.endswith("/tasks/add"):
            lead_id = path.split("/dashboard/lead/")[1].split("/")[0]
            return self.handle_lead_task_add(conn, lead_id)
        if path.startswith("/dashboard/lead/") and "/tasks/" in path and path.endswith("/toggle"):
            parts = path.split("/")
            lead_id = parts[3]
            task_id = parts[5]
            return self.handle_lead_task_toggle(conn, lead_id, task_id)
        if path.startswith("/dashboard/lead/") and "/tasks/" in path and path.endswith("/delete"):
            parts = path.split("/")
            lead_id = parts[3]
            task_id = parts[5]
            return self.handle_lead_task_delete(conn, lead_id, task_id)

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
        if path == "/dashboard/profile":
            return self.handle_profile_save(conn)
        if path == "/dashboard/templates":
            return self.handle_template_apply(conn)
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
        if path == "/api/track":
            return self.handle_analytics_track(conn)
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

        products = rows_to_dicts(conn.execute("SELECT * FROM products WHERE business_id = ? AND is_active = 1 ORDER BY created_at DESC LIMIT 20", (biz["id"],)).fetchall())
        services = rows_to_dicts(conn.execute("SELECT * FROM services WHERE business_id = ? AND is_active = 1 ORDER BY created_at DESC LIMIT 20", (biz["id"],)).fetchall())
        photos = json_loads(biz.get("photos_json"), [])
        rating_row = conn.execute("SELECT AVG(rating) as avg_rating, COUNT(*) as count_rating FROM reviews WHERE business_id = ? AND status='approved'", (biz["id"],)).fetchone()
        avg_rating = rating_row["avg_rating"] if rating_row else None
        rating_count = rating_row["count_rating"] if rating_row else 0
        reviews = rows_to_dicts(conn.execute("SELECT * FROM reviews WHERE business_id = ? AND status='approved' ORDER BY created_at DESC LIMIT 10", (biz["id"],)).fetchall())
        faqs = rows_to_dicts(conn.execute("SELECT * FROM business_faqs WHERE business_id = ? ORDER BY sort_order, id", (biz["id"],)).fetchall())
        order_count = conn.execute("SELECT COUNT(*) as c FROM orders WHERE business_id = ?", (biz["id"],)).fetchone()["c"]

        call = f"tel:{h(biz.get('phone') or '')}"
        wa_num = (biz.get('whatsapp') or biz.get('phone') or '').replace('+', '').replace(' ', '')
        whatsapp = f"https://wa.me/{h(wa_num)}"
        location_parts = [biz.get('locality'), biz.get('city'), biz.get('pincode')]
        location_str = ", ".join([p for p in location_parts if p])
        hours_text = json_loads(biz.get('hours_json'), {}).get('text') or 'Contact for hours'
        has_products = bool(products)
        has_services = bool(services)
        tagline = biz.get('tagline') or (biz.get('description') or '')[:120]

        def stars_html(rv):
            full = int(rv) if rv else 0
            return '★' * full + '☆' * (5 - full)

        seo = seo_meta(f"{biz['name']} — {APP_NAME}", biz.get("description") or f"{biz['name']} in {biz.get('city') or 'India'}", f"{base_url(self)}/business/{biz['slug']}", photos[0] if photos else f"{base_url(self)}/static/hero.svg")
        schema = {"@context": "https://schema.org", "@type": "LocalBusiness", "name": biz["name"], "description": biz.get("description") or "", "url": f"{base_url(self)}/business/{biz['slug']}", "telephone": biz.get("phone") or "", "image": photos, "address": {"@type": "PostalAddress", "streetAddress": biz.get("address") or "", "addressLocality": biz.get("locality") or "", "addressRegion": biz.get("city") or "", "postalCode": biz.get("pincode") or "", "addressCountry": "IN"}}
        if rating_count:
            schema["aggregateRating"] = {"@type": "AggregateRating", "ratingValue": round(avg_rating, 1), "reviewCount": int(rating_count)}
        extra = seo + f"<script type='application/ld+json'>{json.dumps(schema, ensure_ascii=False)}</script>"

        biz_template = biz.get('template_id') or 'starter'
        biz_theme = biz.get('theme') or TEMPLATES.get(biz_template, {}).get('theme', 'default')

        sections_config = json_loads(biz.get('profile_sections_json'), None)
        if not sections_config:
            sections_config = default_profile_sections(has_products, has_services, bool(reviews), bool(photos), bool(faqs), template_id=biz_template)

        hero_html = ""
        sections_html = ""
        nav_items = []

        for sec in sections_config:
            if not sec.get('enabled', True):
                continue
            props = sec.get('props', {})
            sec_type = sec['type']
            sec_id = sec['id']
            sec_html = ""

            if sec_type == 'hero':
                primary_cta = ('🛍️ Shop Now', '#products') if has_products else (('📅 Book Now', '#services') if has_services else ('✉️ Contact Us', 'javascript:openEnquiry()'))
                hero_meta = [h(biz.get('category_name') or 'Business')]
                if avg_rating:
                    hero_meta.append(f'⭐ {avg_rating:.1f} ({rating_count})')
                hero_meta.append('✅ Verified')
                # Image slider
                slides_html = ""
                slide_photos = photos[:6] if photos else []
                if slide_photos:
                    for si, sp in enumerate(slide_photos):
                        slides_html += f'<div class="hero-slide{" active" if si == 0 else ""}" style="background-image:url({h(sp)})"></div>'
                    dots_html = "".join([f'<button class="hero-dot{" active" if si == 0 else ""}" onclick="goSlide({si})"></button>' for si in range(len(slide_photos))])
                else:
                    slides_html = '<div class="hero-slide active hero-slide-default"></div>'
                    dots_html = ""
                hero_variant = props.get('variant', 'centered')
                meta_badges = " · ".join(hero_meta)
                loc_line = f'📍 {h(location_str)}' if location_str else ''
                hero_html = f"""
                <div class="store-hero-slider sv-hero--{hero_variant}">
                  <div class="hero-slides">{slides_html}</div>
                  <div class="hero-slider-overlay"></div>
                  <div class="hero-slider-content">
                    <div class="store-hero-meta">{meta_badges}</div>
                    <h1 class="store-hero-name">{h(biz['name'])}</h1>
                    {f'<p class="store-hero-tagline">{h(tagline)}</p>' if tagline else ''}
                    {f'<div class="store-hero-location">{loc_line}</div>' if loc_line else ''}
                    <div class="store-hero-ctas">
                      <a class="store-btn store-btn-primary" href="{primary_cta[1]}">{primary_cta[0]}</a>
                      <a class="store-btn store-btn-ghost" href="javascript:openEnquiry()">✉️ Enquire</a>
                    </div>
                  </div>
                  {f'<div class="hero-dots">{dots_html}</div>' if dots_html else ''}
                  {f'<button class="hero-arrow hero-prev" onclick="advSlide(-1)">‹</button><button class="hero-arrow hero-next" onclick="advSlide(1)">›</button>' if len(slide_photos) > 1 else ''}
                </div>"""
                continue

            elif sec_type == 'products_catalog' and has_products:
                title = h(props.get('title', 'Our Products'))
                pcards = ""
                for p in products:
                    pimg = f"<img src='{h(p['image_url'])}' alt='{h(p['name'])}' loading='lazy' decoding='async'>" if p.get("image_url") else "<div class='store-card-noimg'>📦</div>"
                    if biz['is_payments_enabled']:
                        pbtn = f"""<button class="store-btn store-btn-primary store-btn-sm" onclick="addToCart('{h(biz['slug'])}',{p['id']},'{h(p['name']).replace(chr(39),'')}',{p['price_paise']},'{h(p.get('image_url') or '')}')">Add to Cart</button>"""
                    else:
                        pbtn = f"""<a class="store-btn store-btn-primary store-btn-sm" href="/business/{h(biz['slug'])}/product/{p['id']}">View Details</a>"""
                    mrp = f"<span class='store-product-mrp'>{money_inr(p['compare_at_price_paise'])}</span>" if p.get('compare_at_price_paise') and p['compare_at_price_paise'] > p['price_paise'] else ''
                    cat_badge = f"<span class='store-product-cat'>{h(p['category'])}</span>" if p.get('category') else ''
                    pcards += f"""
                    <div class="store-product-card" data-name="{h(p['name']).lower()}">
                      <a href="/business/{h(biz['slug'])}/product/{p['id']}" class="store-product-link">
                        <div class="store-product-img">{pimg}</div>
                        <div class="store-product-body">
                          <div class="store-product-name">{h(p['name'])}</div>
                          <div class="store-product-price">{money_inr(p['price_paise'])} {mrp}</div>
                          {cat_badge}
                          <div class="store-product-desc">{h((p.get('description') or '')[:80])}</div>
                        </div>
                      </a>
                      <div class="store-product-actions">{pbtn}</div>
                    </div>"""
                sec_html = f"""
                <div class="store-section" id="{sec_id}">
                  <div class="store-section-head"><h2>{title}</h2><span class="store-section-count">{len(products)} items</span></div>
                  <div class="store-filter-bar" data-filter-target="store-product-grid">
                    <input type="text" placeholder="Search products..." class="store-search-input">
                  </div>
                  <div class="store-product-grid" id="store-product-grid">{pcards}</div>
                </div>"""
                nav_items.append((sec_id, title))

            elif sec_type == 'services_catalog' and has_services:
                title = h(props.get('title', 'Our Services'))
                scards = ""
                svc_icons = ['🔧', '✂️', '📐', '🎨', '💡', '🛠️']
                for i, s in enumerate(services):
                    scards += f"""
                    <div class="store-service-card" data-name="{h(s['name']).lower()}">
                      <a href="/business/{h(biz['slug'])}/service/{s['id']}" class="store-service-link">
                        <div class="store-service-icon">{svc_icons[i % len(svc_icons)]}</div>
                        <div class="store-service-name">{h(s['name'])}</div>
                        <div class="store-service-meta">
                          <span class="store-service-price">{money_inr(s['price_paise'])}</span>
                          <span class="store-service-duration">{s['duration_minutes']} min</span>
                        </div>
                        <div class="store-service-desc">{h((s.get('description') or '')[:100])}</div>
                      </a>
                      <a class="store-btn store-btn-primary store-btn-sm" href="/business/{h(biz['slug'])}/service/{s['id']}">{'Book Now' if biz['is_payments_enabled'] else 'View Details'}</a>
                    </div>"""
                sec_html = f"""
                <div class="store-section" id="{sec_id}">
                  <div class="store-section-head"><h2>{title}</h2><span class="store-section-count">{len(services)} options</span></div>
                  <div class="store-filter-bar" data-filter-target="store-service-grid">
                    <input type="text" placeholder="Search services..." class="store-search-input">
                  </div>
                  <div class="store-service-grid" id="store-service-grid">{scards}</div>
                </div>"""
                nav_items.append((sec_id, title))

            elif sec_type == 'reviews_showcase':
                title = h(props.get('title', 'What Our Customers Say'))
                rcards = ""
                for r in reviews:
                    initial = (r.get('name') or 'C')[0].upper()
                    rcards += f"""
                    <div class="store-review-card">
                      <div class="store-review-stars">{stars_html(r['rating'])}</div>
                      <div class="store-review-quote">"{h(r.get('comment') or 'Great experience!')}"</div>
                      <div class="store-review-author">
                        <div class="store-review-avatar">{initial}</div>
                        <div class="store-review-name">{h(r.get('name') or 'Customer')}</div>
                      </div>
                    </div>"""
                carousel_html = f'<div class="store-review-carousel">{rcards}</div>' if rcards else '<div class="store-reviews-empty"><div style="font-size:40px;opacity:0.3;margin-bottom:8px">★</div><div class="muted">No reviews yet. Be the first to share your experience!</div></div>'
                summary_html = f"""<div class="store-reviews-summary">
                    <div class="store-reviews-big">{f'{avg_rating:.1f}' if avg_rating else '—'}</div>
                    <div><div class="store-reviews-stars">{stars_html(avg_rating)}</div><div class="store-reviews-count">Based on {rating_count} review{'s' if rating_count != 1 else ''}</div></div>
                    <a class="store-btn store-btn-outline store-btn-sm" onclick="document.getElementById('review-form').style.display='block';this.style.display='none';">Write a Review</a>
                  </div>""" if reviews else ''
                form_visible = 'block' if not reviews else 'none'
                sec_html = f"""
                <div class="store-section store-reviews-section" id="{sec_id}">
                  <div class="store-section-head center"><h2>{title}</h2></div>
                  {carousel_html}
                  {summary_html}
                  <div class="store-review-form-wrap" id="review-form" style="display:{form_visible}">
                    <div class="store-review-form-title">Share Your Experience</div>
                    <form method="post" action="/business/{h(biz['slug'])}/review" class="store-form">
                      <div class="form-row"><div><label>Name<input name="name" placeholder="Your name"></label></div><div><label>Rating<select name="rating" required><option value="">Select</option><option value="5">★★★★★</option><option value="4">★★★★☆</option><option value="3">★★★☆☆</option><option value="2">★★☆☆☆</option><option value="1">★☆☆☆☆</option></select></label></div></div>
                      <label>Your Review<textarea name="comment" placeholder="Tell others about your experience..."></textarea></label>
                      <label>Phone<input name="phone" placeholder="Your phone"></label>
                      <button class="store-btn store-btn-primary" type="submit" style="width:100%;margin-top:8px">Submit Review</button>
                    </form>
                  </div>
                </div>"""
                nav_items.append((sec_id, 'Reviews'))

            elif sec_type == 'trust_banner':
                trust_badges = []
                if avg_rating:
                    trust_badges.append(f'⭐ {avg_rating:.1f} Rating')
                if rating_count:
                    trust_badges.append(f'💬 {rating_count} Reviews')
                trust_badges.append('✅ Verified')
                if order_count:
                    trust_badges.append(f'🛒 {order_count}+ Orders')
                features = []
                if has_products and biz['is_payments_enabled']:
                    features.append(('📦', 'Easy Checkout', 'Add to cart & order'))
                if wa_num:
                    features.append(('💬', 'WhatsApp Support', 'Chat directly'))
                features.append(('🔒', 'Secure & Safe', 'Your data is protected'))
                if biz.get('phone'):
                    features.append(('📞', 'Call Anytime', 'Instant connect'))
                feats_html = "".join([f'<div class="store-trust-feat"><div class="store-trust-feat-icon">{ic}</div><div><strong>{ft}</strong><div class="muted small">{fd}</div></div></div>' for ic, ft, fd in features[:4]])
                sec_html = f"""
                <div class="store-trust-section">
                  <div class="store-trust-grid">
                    <div class="store-trust-card">
                      <div class="store-trust-label">Trusted & Verified</div>
                      <div class="store-trust-headline">Shop with confidence</div>
                      <div class="store-trust-badges">{''.join(f'<span class="store-badge">{b}</span>' for b in trust_badges)}</div>
                    </div>
                    <div class="store-trust-card store-trust-features-card">
                      <div class="store-trust-label">Quick & Easy</div>
                      <div class="store-trust-headline">{'Buy or book in just 2 clicks' if has_products or has_services else 'Get in touch easily'}</div>
                      <div class="store-trust-feats">{feats_html}</div>
                    </div>
                  </div>
                </div>"""

            elif sec_type == 'about':
                title = h(props.get('title', 'About Us'))
                desc = biz.get('description') or 'No description available.'
                # Contact items for the about section
                about_contact = ""
                if biz.get('phone'):
                    about_contact += f'<a class="store-about-contact-item" href="{call}"><span class="store-about-ci-icon">📞</span><span class="store-about-ci-label">Call Us</span><span class="store-about-ci-val">{h(biz["phone"])}</span></a>'
                if wa_num:
                    about_contact += f'<a class="store-about-contact-item" href="{whatsapp}" target="_blank"><span class="store-about-ci-icon">💬</span><span class="store-about-ci-label">WhatsApp</span><span class="store-about-ci-val">{h(biz.get("whatsapp") or biz.get("phone") or "")}</span></a>'
                if biz.get('email'):
                    about_contact += f'<a class="store-about-contact-item" href="mailto:{h(biz["email"])}"><span class="store-about-ci-icon">📧</span><span class="store-about-ci-label">Email</span><span class="store-about-ci-val">{h(biz["email"])}</span></a>'
                sec_html = f"""
                <div class="store-section" id="{sec_id}">
                  <div class="store-section-head"><h2>{title}</h2></div>
                  <div class="store-about-layout">
                    <div class="store-about-text">{h(desc)}</div>
                    <div class="store-about-sidebar">
                      <div class="store-info-card">
                        <div class="store-info-icon">📍</div>
                        <div class="store-info-label">Location</div>
                        <div class="store-info-value">{h(biz.get('address') or '')} {h(location_str)}</div>
                        <a class="store-btn store-btn-ghost store-btn-sm" href="https://maps.google.com/?q={h(biz.get('address') or biz.get('city') or '')}" target="_blank" style="margin-top:8px">Get Directions →</a>
                      </div>
                      <div class="store-info-card">
                        <div class="store-info-icon">🕐</div>
                        <div class="store-info-label">Business Hours</div>
                        <div class="store-info-value">{h(hours_text)}</div>
                      </div>
                      <div class="store-info-card">
                        <div class="store-info-icon">ℹ️</div>
                        <div class="store-info-label">Quick Info</div>
                        <div class="store-info-badges">
                          <span class="store-badge">{'💳 Payments' if biz['is_payments_enabled'] else '📝 Enquiry Only'}</span>
                          <span class="store-badge">✅ Verified</span>
                        </div>
                      </div>
                    </div>
                  </div>
                  <div class="store-about-contact-row">{about_contact}</div>
                  <div style="text-align:center;margin-top:24px">
                    <a class="store-btn store-btn-primary" href="javascript:openEnquiry()">✉️ Send an Enquiry</a>
                  </div>
                </div>"""
                nav_items.append((sec_id, title))

            elif sec_type == 'gallery' and photos:
                title = h(props.get('title', 'Gallery'))
                imgs = "".join([f"<img src='{h(u)}' alt='{h(biz['name'])}' loading='lazy' decoding='async'>" for u in photos[:8]])
                sec_html = f"""
                <div class="store-section" id="{sec_id}">
                  <div class="store-section-head"><h2>{title}</h2><span class="store-section-count">{len(photos[:8])} photos</span></div>
                  <div class="store-gallery">{imgs}</div>
                </div>"""
                nav_items.append((sec_id, title))

            elif sec_type == 'faq' and faqs:
                title = h(props.get('title', 'FAQ'))
                fitems = ""
                for fi in faqs:
                    fitems += f"""<div class="store-faq-item"><div class="store-faq-q" onclick="this.parentElement.classList.toggle('open')">{h(fi['question'])}<span class="store-faq-toggle">+</span></div><div class="store-faq-a">{h(fi['answer'])}</div></div>"""
                sec_html = f"""
                <div class="store-section" id="{sec_id}">
                  <div class="store-section-head"><h2>{title}</h2></div>
                  <div class="store-faq-list">{fitems}</div>
                </div>"""
                nav_items.append((sec_id, 'FAQ'))

            elif sec_type == 'contact':
                title = h(props.get('title', 'Get in Touch'))
                citems = ""
                if biz.get('phone'):
                    citems += f'<div class="store-contact-item"><div class="store-contact-icon">📞</div><div><div class="store-contact-label">Phone</div><a href="{call}">{h(biz["phone"])}</a></div></div>'
                if wa_num:
                    citems += f'<div class="store-contact-item"><div class="store-contact-icon">💬</div><div><div class="store-contact-label">WhatsApp</div><a href="{whatsapp}" target="_blank">{h(biz.get("whatsapp") or biz.get("phone") or "")}</a></div></div>'
                if biz.get('email'):
                    citems += f'<div class="store-contact-item"><div class="store-contact-icon">📧</div><div><div class="store-contact-label">Email</div><a href="mailto:{h(biz["email"])}">{h(biz["email"])}</a></div></div>'
                if biz.get('address') or location_str:
                    citems += f'<div class="store-contact-item"><div class="store-contact-icon">📍</div><div><div class="store-contact-label">Address</div><div>{h(biz.get("address") or "")} {h(location_str)}</div></div></div>'
                sec_html = f"""
                <div class="store-section store-contact-section" id="{sec_id}">
                  <div class="store-contact-info-center">
                    <h2>{title}</h2>
                    <p class="muted" style="margin-bottom:20px">Have a question? Reach out and we'll get back to you.</p>
                    <div class="store-contact-items-row">{citems}</div>
                    <a class="store-btn store-btn-primary" href="javascript:openEnquiry()" style="margin-top:24px">✉️ Send an Enquiry</a>
                  </div>
                </div>"""
                nav_items.append((sec_id, title))

            elif sec_type == 'featured_products' and has_products:
                title = h(props.get('title', 'Featured'))
                featured_ids = props.get('product_ids', [])
                featured = [p for p in products if p['id'] in featured_ids] if featured_ids else products[:4]
                fcards = ""
                for p in featured:
                    pimg = f"<img src='{h(p['image_url'])}' alt='{h(p['name'])}' loading='lazy' decoding='async'>" if p.get("image_url") else "<div class='store-card-noimg'>📦</div>"
                    fmrp = f"<span class='store-product-mrp'>{money_inr(p['compare_at_price_paise'])}</span>" if p.get('compare_at_price_paise') and p['compare_at_price_paise'] > p['price_paise'] else ''
                    fcards += f"""
                    <div class="store-featured-card">
                      <a href="/business/{h(biz['slug'])}/product/{p['id']}" class="store-featured-link">
                        <div class="store-featured-img">{pimg}</div>
                        <div class="store-featured-body">
                          <div class="store-featured-name">{h(p['name'])}</div>
                          <div class="store-featured-price">{money_inr(p['price_paise'])} {fmrp}</div>
                        </div>
                      </a>
                    </div>"""
                sec_html = f"""
                <div class="store-section" id="{sec_id}">
                  <div class="store-section-head"><h2>{title}</h2></div>
                  <div class="store-featured-scroll">{fcards}</div>
                </div>"""
                nav_items.append((sec_id, title))

            elif sec_type == 'cta_banner':
                cta_heading = h(props.get('heading', 'Ready to get started?'))
                cta_subtext = h(props.get('subtext', 'Send us an enquiry and we will get back to you.'))
                cta_btn_text = h(props.get('button_text', 'Get in Touch'))
                cta_btn_href = props.get('button_href', '#contact')
                if cta_btn_href == '#contact':
                    cta_btn_href = 'javascript:openEnquiry()'
                sec_html = f"""
                <div class="store-cta-banner">
                  <div class="store-cta-inner">
                    <h2 class="store-cta-heading">{cta_heading}</h2>
                    <p class="store-cta-subtext">{cta_subtext}</p>
                    <a class="store-btn store-btn-primary" href="{h(cta_btn_href)}">{cta_btn_text}</a>
                  </div>
                </div>"""

            elif sec_type == 'offers':
                title = h(props.get('title', 'Special Offers'))
                offer_items = props.get('items', [])
                if not offer_items:
                    offer_items = [
                        {'label': '🎉 New Customer', 'text': 'Get 10% off on your first order', 'code': 'NEW10'},
                        {'label': '🔥 Limited Time', 'text': 'Free delivery on orders above ₹500', 'code': ''},
                    ]
                ocards = ""
                for oi in offer_items:
                    code_html = f'<div class="store-offer-code">{h(oi.get("code", ""))}</div>' if oi.get('code') else ''
                    ocards += f"""
                    <div class="store-offer-card">
                      <div class="store-offer-label">{h(oi.get('label', '🏷️ Offer'))}</div>
                      <div class="store-offer-text">{h(oi.get('text', ''))}</div>
                      {code_html}
                    </div>"""
                sec_html = f"""
                <div class="store-section" id="{sec_id}">
                  <div class="store-section-head center"><h2>{title}</h2></div>
                  <div class="store-offers-scroll">{ocards}</div>
                </div>"""
                nav_items.append((sec_id, title))

            elif sec_type == 'discover':
                dt = h(props.get('title', f'Discover what {biz["name"]} has to offer'))
                dcards_data = []
                if has_products:
                    pimgs = [p.get('image_url') for p in products[:2] if p.get('image_url')]
                    dcards_data.append(('Shop Our Collection', f'Browse {len(products)} handpicked products from {h(biz["name"])}.', pimgs, '#products'))
                if has_services:
                    dcards_data.append(('Book Our Services', f'Expert services — book your slot instantly.', [], '#services'))
                if reviews:
                    dcards_data.append(('Loved by Customers', f'Rated {avg_rating:.1f}★ by {rating_count} happy customers.', [], '#reviews'))
                if not dcards_data:
                    dcards_data.append(('Get in Touch', f'Have a question? We\'d love to hear from you.', [], 'javascript:openEnquiry()'))
                dcards_html = ""
                for dci, (dtitle, ddesc, dimgs, dhref) in enumerate(dcards_data):
                    imgs_html = ""
                    for dimg in dimgs[:2]:
                        imgs_html += f'<img class="store-stack-img" src="{h(dimg)}" alt="" loading="lazy">'
                    dcards_html += f"""
                    <a class="store-stack-card" href="{h(dhref)}">
                      <div class="store-stack-body">
                        <div class="store-stack-title">{h(dtitle)}</div>
                        <div class="store-stack-desc">{ddesc}</div>
                      </div>
                      {f'<div class="store-stack-imgs">{imgs_html}</div>' if imgs_html else ''}
                    </a>"""
                sec_html = f"""
                <div class="store-section store-discover-section" id="{sec_id}">
                  <div class="store-section-head center"><h2>{dt}</h2></div>
                  <div class="store-stack-cards">{dcards_html}</div>
                </div>"""
                nav_items.append((sec_id, 'Discover'))

            elif sec_type == 'custom_text':
                ct_title = props.get('title', '')
                ct_text = props.get('text', '')
                if ct_text:
                    sec_html = f"""
                    <div class="store-section" id="{sec_id}">
                      {f'<div class="store-section-head"><h2>{h(ct_title)}</h2></div>' if ct_title else ''}
                      <div class="store-custom-text">{h(ct_text)}</div>
                    </div>"""
                    if ct_title:
                        nav_items.append((sec_id, h(ct_title)))

            elif sec_type == 'video':
                video_url = props.get('url', '')
                vt_title = props.get('title', '')
                if video_url:
                    yt_id = ''
                    if 'youtube.com/watch' in video_url:
                        yt_id = video_url.split('v=')[1].split('&')[0] if 'v=' in video_url else ''
                    elif 'youtu.be/' in video_url:
                        yt_id = video_url.split('youtu.be/')[1].split('?')[0]
                    if yt_id:
                        embed = f'<iframe src="https://www.youtube.com/embed/{h(yt_id)}" frameborder="0" allowfullscreen loading="lazy" style="width:100%;aspect-ratio:16/9;border-radius:14px"></iframe>'
                    else:
                        embed = f'<video src="{h(video_url)}" controls style="width:100%;border-radius:14px"></video>'
                    sec_html = f"""
                    <div class="store-section" id="{sec_id}">
                      {f'<div class="store-section-head"><h2>{h(vt_title)}</h2></div>' if vt_title else ''}
                      <div class="store-video-wrap">{embed}</div>
                    </div>"""
                    if vt_title:
                        nav_items.append((sec_id, h(vt_title)))

            elif sec_type == 'features':
                ft_title = h(props.get('title', 'Why Choose Us'))
                ft_items = props.get('items', [])
                if not ft_items:
                    ft_items = [
                        {"icon": "⚡", "title": "Fast & Reliable", "text": "We deliver on our promises"},
                        {"icon": "🛡️", "title": "Trusted", "text": "Verified and reviewed by customers"},
                        {"icon": "💬", "title": "Great Support", "text": "We are always here to help"},
                    ]
                fcards = ""
                for fi in ft_items:
                    fcards += f'<div class="store-feature-card"><div class="store-feature-icon">{fi.get("icon", "✨")}</div><div class="store-feature-title">{h(fi.get("title", ""))}</div><div class="store-feature-text">{h(fi.get("text", ""))}</div></div>'
                sec_html = f"""
                <div class="store-section" id="{sec_id}">
                  <div class="store-section-head center"><h2>{ft_title}</h2></div>
                  <div class="store-features-grid">{fcards}</div>
                </div>"""
                nav_items.append((sec_id, ft_title))

            elif sec_type == 'stats':
                st_items = props.get('items', [])
                if not st_items:
                    st_items = []
                    if avg_rating:
                        st_items.append({"value": f"{avg_rating:.1f}★", "label": "Rating"})
                    if order_count:
                        st_items.append({"value": f"{order_count}+", "label": "Orders"})
                    if has_products:
                        st_items.append({"value": str(len(products)), "label": "Products"})
                    if has_services:
                        st_items.append({"value": str(len(services)), "label": "Services"})
                if st_items:
                    scards = ""
                    for si in st_items:
                        scards += f'<div class="store-stat-card"><div class="store-stat-value">{h(si.get("value", ""))}</div><div class="store-stat-label">{h(si.get("label", ""))}</div></div>'
                    sec_html = f"""
                    <div class="store-stats-strip" id="{sec_id}">
                      {scards}
                    </div>"""

            elif sec_type == 'testimonial_highlight':
                if reviews:
                    tr = reviews[0]
                    sec_html = f"""
                    <div class="store-section store-testimonial-hl" id="{sec_id}">
                      <div class="store-testimonial-quote">&ldquo;{h(tr.get('comment', ''))}&rdquo;</div>
                      <div class="store-testimonial-stars">{stars_html(tr.get('rating', 5))}</div>
                      <div class="store-testimonial-author">— {h(tr.get('name', 'Customer'))}</div>
                    </div>"""

            elif sec_type == 'hours_location':
                hl_title = h(props.get('title', 'Visit Us'))
                addr_full = h(biz.get('address') or '') + (' ' + h(location_str) if location_str else '')
                map_q = url_quote(biz.get('address') or biz.get('city') or biz.get('name') or '')
                sec_html = f"""
                <div class="store-section" id="{sec_id}">
                  <div class="store-section-head center"><h2>{hl_title}</h2></div>
                  <div class="store-hl-grid">
                    <div class="store-info-card">
                      <div class="store-info-icon">🕐</div>
                      <div class="store-info-label">Business Hours</div>
                      <div class="store-info-value">{h(hours_text)}</div>
                    </div>
                    <div class="store-info-card">
                      <div class="store-info-icon">📍</div>
                      <div class="store-info-label">Location</div>
                      <div class="store-info-value">{addr_full}</div>
                      <a class="store-btn store-btn-ghost store-btn-sm" href="https://maps.google.com/?q={map_q}" target="_blank" style="margin-top:8px">Get Directions →</a>
                    </div>
                    {f'<div class="store-info-card"><div class="store-info-icon">📞</div><div class="store-info-label">Phone</div><div class="store-info-value">{h(biz["phone"])}</div></div>' if biz.get('phone') else ''}
                  </div>
                </div>"""
                nav_items.append((sec_id, hl_title))

            if sec_html:
                variant = props.get('variant', '')
                if variant:
                    sections_html += f'<div class="sv-{sec_type}--{variant}">{sec_html}</div>'
                else:
                    sections_html += sec_html

        nav_links = "".join([f'<a href="#{nid}" class="store-nav-link">{nt}</a>' for nid, nt in nav_items])
        cart_btn_html = ""
        if has_products and biz['is_payments_enabled']:
            cart_btn_html = '<button class="store-cart-btn" onclick="toggleCart()" id="cart-toggle-btn">🛒 Cart <span class="cart-badge" id="cart-count" style="display:none">0</span></button>'

        theme_class = f' theme-{biz_theme}' if biz_theme != 'default' else ''
        body = f"""
        <div class="store-page{theme_class}">
        {hero_html}
        {sections_html}
        </div>
        <!-- Enquiry Modal -->
        <div class="enq-overlay" id="enq-overlay" onclick="closeEnquiry()"></div>
        <div class="enq-modal" id="enq-modal">
          <div class="enq-modal-head">
            <div class="enq-modal-title">✉️ Send an Enquiry</div>
            <button class="enq-modal-close" onclick="closeEnquiry()">✕</button>
          </div>
          <form method="post" action="/business/{h(biz['slug'])}/lead" class="store-form">
            <label>Name<input name="name" required placeholder="Your name"></label>
            <label>Phone<input name="phone" required placeholder="Your phone number"></label>
            <label>How can we help?<textarea name="message" placeholder="Share your requirement..." required></textarea></label>
            <label>Email (optional)<input name="email" placeholder="your@email.com"></label>
            <button class="store-btn store-btn-primary" type="submit" style="width:100%;margin-top:8px">Submit Enquiry</button>
          </form>
        </div>
        <!-- Cart Drawer -->
        <div class="cart-overlay" id="cart-overlay" onclick="toggleCart()"></div>
        <div class="cart-drawer" id="cart-drawer">
          <div class="cart-header"><div class="cart-header-title">🛒 Your Cart</div><button class="cart-close" onclick="toggleCart()">✕</button></div>
          <div class="cart-items" id="cart-items"><div class="cart-empty"><span class="cart-empty-icon">🛒</span>Your cart is empty</div></div>
          <div class="cart-footer" id="cart-footer" style="display:none"><div class="cart-total"><span>Total</span><span class="cart-total-amount" id="cart-total">₹0</span></div><button class="cart-checkout-btn" onclick="window.location.href='/business/{h(biz['slug'])}/checkout'">Proceed to Checkout</button></div>
        </div>
        {f'<a class="whatsapp-float" href="{whatsapp}" target="_blank" title="Chat on WhatsApp">💬</a>' if wa_num else ''}
        <div class="store-mobile-cta"><div class="store-mobile-cta-inner">
          <div><div class="store-mobile-cta-name">{h(biz['name'])}</div><div class="store-mobile-cta-sub">{'⭐ ' + f"{avg_rating:.1f}" if avg_rating else '✅ Verified'}</div></div>
          <a class="store-btn store-btn-primary store-btn-sm" href="javascript:openEnquiry()">Enquire</a>
          {f'<a class="store-btn store-btn-ghost store-btn-sm" href="{call}">📞</a>' if biz.get('phone') else ''}
        </div></div>
        <div class="store-footer">{h(biz['name'])} · {h(location_str or 'India')} · Powered by <a href="/">{APP_NAME}</a></div>
        <script>
        // Enquiry modal
        function openEnquiry(){{document.getElementById('enq-modal').classList.add('open');document.getElementById('enq-overlay').classList.add('open');document.body.style.overflow='hidden';}}
        function closeEnquiry(){{document.getElementById('enq-modal').classList.remove('open');document.getElementById('enq-overlay').classList.remove('open');document.body.style.overflow='';}}
        // Image slider
        var _si=0,_slides=document.querySelectorAll('.hero-slide'),_dots=document.querySelectorAll('.hero-dot'),_st;
        function goSlide(n){{_si=n;_slides.forEach(function(s,i){{s.classList.toggle('active',i===n);}});_dots.forEach(function(d,i){{d.classList.toggle('active',i===n);}});clearInterval(_st);_st=setInterval(function(){{advSlide(1);}},5000);}}
        function advSlide(d){{if(_slides.length<2)return;goSlide((_si+d+_slides.length)%_slides.length);}}
        if(_slides.length>1)_st=setInterval(function(){{advSlide(1);}},5000);
        // Cart
        var CART_SLUG='{h(biz["slug"])}';
        function getCart(){{try{{return JSON.parse(localStorage.getItem('cart_'+CART_SLUG)||'[]');}}catch{{return[];}}}}
        function saveCart(c){{localStorage.setItem('cart_'+CART_SLUG,JSON.stringify(c));updateCartUI();}}
        function addToCart(slug,pid,name,paise,img){{var c=getCart();var ex=c.find(function(i){{return i.pid===pid;}});if(ex){{ex.qty++;}}else{{c.push({{pid:pid,name:name,paise:paise,img:img,qty:1}});}}saveCart(c);toggleCart(true);trackEvent('add_to_cart',{{product_id:pid,name:name,price:paise}});}}
        function removeFromCart(pid){{saveCart(getCart().filter(function(i){{return i.pid!==pid;}}));}}
        function updateQty(pid,d){{var c=getCart();var it=c.find(function(i){{return i.pid===pid;}});if(it){{it.qty=Math.max(1,it.qty+d);}}saveCart(c);}}
        function toggleCart(fo){{var d=document.getElementById('cart-drawer'),o=document.getElementById('cart-overlay');if(!d)return;if(fo===true||!d.classList.contains('open')){{d.classList.add('open');o.classList.add('open');}}else{{d.classList.remove('open');o.classList.remove('open');}}}}
        function updateCartUI(){{var c=getCart(),el=document.getElementById('cart-items'),ft=document.getElementById('cart-footer'),cn=document.getElementById('cart-count'),ct=document.getElementById('cart-total');if(!el)return;if(c.length===0){{el.innerHTML='<div class="cart-empty"><span class="cart-empty-icon">🛒</span>Your cart is empty</div>';ft.style.display='none';if(cn)cn.style.display='none';return;}}var t=0,html='';c.forEach(function(it){{t+=it.paise*it.qty;var im=it.img?'<img class="cart-item-img" src="'+it.img+'" alt="">':'<div class="cart-item-img" style="display:flex;align-items:center;justify-content:center;font-size:20px">📦</div>';html+='<div class="cart-item">'+im+'<div class="cart-item-info"><div class="cart-item-name">'+it.name+'</div><div class="cart-item-price">₹'+(it.paise/100).toLocaleString("en-IN")+'</div><div class="cart-item-qty"><button class="cart-qty-btn" onclick="updateQty('+it.pid+',-1)">−</button><span class="cart-qty-val">'+it.qty+'</span><button class="cart-qty-btn" onclick="updateQty('+it.pid+',1)">+</button></div></div><button class="cart-item-remove" onclick="removeFromCart('+it.pid+')">✕</button></div>';}});el.innerHTML=html;ft.style.display='block';ct.textContent='₹'+(t/100).toLocaleString("en-IN");if(cn){{cn.textContent=c.reduce(function(s,i){{return s+i.qty;}},0);cn.style.display='flex';}}}}
        document.querySelectorAll('.store-filter-bar').forEach(function(bar){{var input=bar.querySelector('.store-search-input');if(!input)return;input.addEventListener('input',function(){{var q=this.value.toLowerCase(),tid=bar.getAttribute('data-filter-target'),grid=document.getElementById(tid);if(!grid)return;grid.querySelectorAll('[data-name]').forEach(function(card){{card.style.display=card.getAttribute('data-name').indexOf(q)!==-1?'':'none';}});}});}});
        var BIZ_ID='{biz["id"]}';var SID=(function(){{try{{var s=sessionStorage.getItem('sp_sid');if(s)return s;s=Math.random().toString(36).slice(2);sessionStorage.setItem('sp_sid',s);return s;}}catch{{return'';}}}})();
        function trackEvent(n,d){{try{{navigator.sendBeacon('/api/track','business_id='+BIZ_ID+'&event='+encodeURIComponent(n)+'&data='+encodeURIComponent(JSON.stringify(d||{{}}))+'&session_id='+SID+'&referrer='+encodeURIComponent(document.referrer||'')+'&page_path='+encodeURIComponent(location.pathname));}}catch{{}}}}
        trackEvent('page_view',{{page:'business_profile',slug:CART_SLUG}});
        document.addEventListener('DOMContentLoaded',function(){{updateCartUI();}});
        </script>
        """
        return self.send_html(page(biz["name"], body, user_nav_html=user_nav_html(user), extra_head=extra))

    @staticmethod
    def _render_detail_sections(sections: list) -> str:
        out = ""
        for sec in sections:
            t = sec.get("type", "")
            if t == "highlights":
                items_h = ""
                for it in sec.get("items", []):
                    items_h += f'<div class="pds-hl-item"><span class="pds-hl-icon">{h(it.get("icon","✅"))}</span><div><div class="pds-hl-title">{h(it.get("title",""))}</div><div class="pds-hl-text">{h(it.get("text",""))}</div></div></div>'
                out += f'<div class="pds-section pds-highlights"><h2 class="pds-heading">{h(sec.get("title","Key Benefits"))}</h2><div class="pds-hl-grid">{items_h}</div></div>'
            elif t == "how_to_use":
                steps_h = ""
                for i, st in enumerate(sec.get("steps", []), 1):
                    steps_h += f'<div class="pds-step"><span class="pds-step-num">{i}</span><span class="pds-step-text">{h(st)}</span></div>'
                out += f'<div class="pds-section pds-how-to-use"><h2 class="pds-heading">{h(sec.get("title","How to Use"))}</h2><div class="pds-steps">{steps_h}</div></div>'
            elif t == "specifications":
                rows_h = ""
                for it in sec.get("items", []):
                    rows_h += f'<div class="pds-spec-row"><span class="pds-spec-label">{h(it.get("label",""))}</span><span class="pds-spec-value">{h(it.get("value",""))}</span></div>'
                out += f'<div class="pds-section pds-specifications"><h2 class="pds-heading">{h(sec.get("title","Specifications"))}</h2><div class="pds-spec-table">{rows_h}</div></div>'
            elif t == "faq":
                faq_h = ""
                for it in sec.get("items", []):
                    faq_h += f'<details class="pds-faq-item"><summary class="pds-faq-q">{h(it.get("q",""))}</summary><div class="pds-faq-a">{h(it.get("a",""))}</div></details>'
                out += f'<div class="pds-section pds-faq"><h2 class="pds-heading">{h(sec.get("title","FAQ"))}</h2>{faq_h}</div>'
            elif t == "gallery":
                imgs_h = ""
                for url in sec.get("images", []):
                    if url:
                        imgs_h += f'<img class="pds-gal-img" src="{h(url)}" alt="" loading="lazy" decoding="async">'
                out += f'<div class="pds-section pds-gallery"><h2 class="pds-heading">{h(sec.get("title","Gallery"))}</h2><div class="pds-gal-grid">{imgs_h}</div></div>'
            elif t == "video":
                url = sec.get("url", "")
                if url:
                    vid_id = ""
                    if "youtube.com/watch" in url:
                        vid_id = url.split("v=")[-1].split("&")[0]
                    elif "youtu.be/" in url:
                        vid_id = url.split("youtu.be/")[-1].split("?")[0]
                    if vid_id:
                        embed = f'<iframe class="pds-video-iframe" src="https://www.youtube.com/embed/{h(vid_id)}" frameborder="0" allowfullscreen loading="lazy"></iframe>'
                    else:
                        embed = f'<video class="pds-video-player" src="{h(url)}" controls preload="metadata"></video>'
                    out += f'<div class="pds-section pds-video"><h2 class="pds-heading">{h(sec.get("title","Watch"))}</h2><div class="pds-video-wrap">{embed}</div></div>'
            elif t == "video_slider":
                cards_h = ""
                for v in sec.get("videos", []):
                    thumb = v.get("thumbnail", "")
                    link = v.get("url", "")
                    label = v.get("label", "")
                    label_h = f'<span class="pds-vs-label">{h(label)}</span>' if label else ''
                    cards_h += f'<a class="pds-vs-card" href="{h(link)}" target="_blank"><img class="pds-vs-thumb" src="{h(thumb)}" alt="" loading="lazy">{label_h}<span class="pds-vs-play">▶</span></a>'
                out += f'<div class="pds-section pds-video-slider"><h2 class="pds-heading">{h(sec.get("title","Videos"))}</h2><div class="pds-vs-scroll">{cards_h}</div></div>'
            elif t == "banner":
                bg_style = ""
                if sec.get("image_url"):
                    bg_style = f'background-image:url({h(sec["image_url"])});background-size:cover;background-position:center;'
                elif sec.get("bg_color"):
                    bg_style = f'background:{h(sec["bg_color"])};'
                out += f'<div class="pds-section pds-banner" style="{bg_style}"><div class="pds-banner-content"><h2 class="pds-banner-heading">{h(sec.get("heading",""))}</h2><p class="pds-banner-text">{h(sec.get("text",""))}</p></div></div>'
            elif t == "large_image":
                url = sec.get("image_url", "")
                if url:
                    caption = f'<p class="pds-li-caption">{h(sec["caption"])}</p>' if sec.get("caption") else ''
                    out += f'<div class="pds-section pds-large-image"><img class="pds-li-img" src="{h(url)}" alt="{h(sec.get("caption",""))}" loading="lazy" decoding="async">{caption}</div>'
            elif t == "description":
                content = sec.get("content", "")
                if content:
                    paragraphs = "".join(f"<p>{h(p)}</p>" for p in content.split("\n") if p.strip())
                    out += f'<div class="pds-section pds-description"><h2 class="pds-heading">{h(sec.get("title","Details"))}</h2><div class="pds-desc-content">{paragraphs}</div></div>'
        return out

    def handle_product_detail(self, conn: sqlite3.Connection, slug: str, product_id: str):
        user = self.current_user(conn)
        biz = conn.execute("SELECT b.*, c.name as category_name FROM businesses b LEFT JOIN categories c ON c.id = b.category_id WHERE b.slug = ?", (slug,)).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)
        product = conn.execute("SELECT * FROM products WHERE id = ? AND business_id = ? AND is_active = 1", (product_id, biz["id"])).fetchone()
        if not product:
            return self.send_error(HTTPStatus.NOT_FOUND, "Product not found")
        product = row_to_dict(product)
        photos = json_loads(biz.get("photos_json"), [])
        detail_sections = json_loads(product.get("detail_json"), [])
        sections_html = self._render_detail_sections(detail_sections)
        related = rows_to_dicts(conn.execute("SELECT * FROM products WHERE business_id = ? AND is_active = 1 AND id != ? ORDER BY created_at DESC LIMIT 4", (biz["id"], product_id)).fetchall())
        wa_num = (biz.get('whatsapp') or biz.get('phone') or '').replace('+','').replace(' ','')
        whatsapp = f"https://wa.me/{h(wa_num)}?text=Hi%2C+I%27m+interested+in+{h(product['name'])}"

        stock_html = ""
        if product.get("stock_qty") is not None:
            if product["stock_qty"] > 0:
                stock_html = f'<div class="pd-stock in-stock">✓ In Stock ({product["stock_qty"]} left)</div>'
            else:
                stock_html = '<div class="pd-stock out-of-stock">✕ Out of Stock</div>'

        img_html = f'<img class="pd-image" src="{h(product["image_url"])}" alt="{h(product["name"])}" loading="lazy">' if product.get("image_url") else '<div class="pd-image-placeholder">📦</div>'

        cart_btn = f"""<button class="btn primary" onclick="addToCart('{h(slug)}',{product['id']},'{h(product['name']).replace(chr(39),'')}',{product['price_paise']},'{h(product.get('image_url') or '')}')">🛒 Add to Cart</button>""" if biz['is_payments_enabled'] else f"""<a class="btn primary" href="/business/{h(slug)}?product={product['id']}#contact">✉️ Enquire Now</a>"""

        related_html = ""
        if related:
            cards = ""
            for r in related:
                r_img = f"<img src='{h(r['image_url'])}' alt='{h(r['name'])}' loading='lazy' class='bp-product-img' />" if r.get("image_url") else "<div class='bp-product-img-placeholder'>No Image</div>"
                cards += f"""<div class="bp-product-card"><a href="/business/{h(slug)}/product/{r['id']}" style="text-decoration:none;color:inherit">{r_img}<div class="bp-product-body"><div class="bp-product-name">{h(r['name'])}</div><div class="bp-product-price">{money_inr(r['price_paise'])}</div></div></a></div>"""
            related_html = f'<div class="pd-related"><div class="pd-related-title">You May Also Like</div><div class="bp-product-grid">{cards}</div></div>'

        body = f"""
        <div class="pd-layout">
          <div class="pd-image-wrap">{img_html}</div>
          <div class="pd-info">
            <div class="pd-breadcrumb">
              <a href="/business/{h(slug)}">{h(biz['name'])}</a> <span>›</span> <span>Products</span> <span>›</span> <span>{h(product['name'])}</span>
            </div>
            <h1 class="pd-name">{h(product['name'])}</h1>
            <div class="pd-price">{money_inr(product['price_paise'])} {f'<span class="pd-mrp">{money_inr(product["compare_at_price_paise"])}</span> <span class="pd-discount">{int(100 - product["price_paise"] * 100 / product["compare_at_price_paise"])}% off</span>' if product.get('compare_at_price_paise') and product['compare_at_price_paise'] > product['price_paise'] else ''}</div>
            {stock_html}
            <div class="pd-desc">{h(product.get('description') or 'No description available.')}</div>
            <div class="pd-actions">
              {cart_btn}
              <a class="btn ghost" href="{whatsapp}" target="_blank">💬 WhatsApp</a>
            </div>
            <div class="pd-meta-grid">
              <div class="pd-meta-item"><div class="pd-meta-label">Category</div><div class="pd-meta-value">{h(product.get('category') or biz.get('category_name') or 'General')}</div></div>
              <div class="pd-meta-item"><div class="pd-meta-label">Seller</div><div class="pd-meta-value">{h(biz['name'])}</div></div>
              {f'<div class="pd-meta-item"><div class="pd-meta-label">SKU</div><div class="pd-meta-value">{h(product["sku"])}</div></div>' if product.get('sku') else ''}
            </div>
          </div>
        </div>
        {sections_html}
        {related_html}
        {f'<a class="whatsapp-float" href="{whatsapp}" target="_blank" title="Chat on WhatsApp">💬</a>' if wa_num else ''}

        <!-- Cart Drawer -->
        <div class="cart-overlay" id="cart-overlay" onclick="toggleCart()"></div>
        <div class="cart-drawer" id="cart-drawer">
          <div class="cart-header"><div class="cart-header-title">🛒 Your Cart</div><button class="cart-close" onclick="toggleCart()">✕</button></div>
          <div class="cart-items" id="cart-items"><div class="cart-empty"><span class="cart-empty-icon">🛒</span>Your cart is empty</div></div>
          <div class="cart-footer" id="cart-footer" style="display:none">
            <div class="cart-total"><span>Total</span><span class="cart-total-amount" id="cart-total">₹0</span></div>
            <button class="cart-checkout-btn" onclick="window.location.href='/business/{h(slug)}/checkout'">Proceed to Checkout</button>
          </div>
        </div>

        <script>
        var CART_SLUG='{h(slug)}';
        function getCart(){{try{{return JSON.parse(localStorage.getItem('cart_'+CART_SLUG)||'[]');}}catch{{return[];}}}}
        function saveCart(c){{localStorage.setItem('cart_'+CART_SLUG,JSON.stringify(c));updateCartUI();}}
        function addToCart(slug,pid,name,paise,img){{var c=getCart();var e=c.find(function(i){{return i.pid===pid;}});if(e){{e.qty++;}}else{{c.push({{pid:pid,name:name,paise:paise,img:img,qty:1}});}}saveCart(c);toggleCart(true);}}
        function removeFromCart(pid){{saveCart(getCart().filter(function(i){{return i.pid!==pid;}}));}}
        function updateQty(pid,delta){{var c=getCart();var item=c.find(function(i){{return i.pid===pid;}});if(item){{item.qty=Math.max(1,item.qty+delta);}}saveCart(c);}}
        function toggleCart(forceOpen){{var d=document.getElementById('cart-drawer');var o=document.getElementById('cart-overlay');var isOpen=d.classList.contains('open');if(forceOpen===true||!isOpen){{d.classList.add('open');o.classList.add('open');}}else{{d.classList.remove('open');o.classList.remove('open');}}}}
        function updateCartUI(){{var c=getCart();var itemsEl=document.getElementById('cart-items');var footerEl=document.getElementById('cart-footer');var totalEl=document.getElementById('cart-total');if(!itemsEl)return;if(c.length===0){{itemsEl.innerHTML='<div class="cart-empty"><span class="cart-empty-icon">🛒</span>Your cart is empty</div>';footerEl.style.display='none';return;}}var total=0;var html='';c.forEach(function(it){{total+=it.paise*it.qty;var imgH=it.img?'<img class="cart-item-img" src="'+it.img+'" alt="">':'<div class="cart-item-img" style="display:flex;align-items:center;justify-content:center;font-size:20px">📦</div>';html+='<div class="cart-item">'+imgH+'<div class="cart-item-info"><div class="cart-item-name">'+it.name+'</div><div class="cart-item-price">₹'+(it.paise/100).toLocaleString('en-IN')+'</div><div class="cart-item-qty"><button class="cart-qty-btn" onclick="updateQty('+it.pid+',-1)">−</button><span class="cart-qty-val">'+it.qty+'</span><button class="cart-qty-btn" onclick="updateQty('+it.pid+',1)">+</button></div></div><button class="cart-item-remove" onclick="removeFromCart('+it.pid+')">✕</button></div>';}});itemsEl.innerHTML=html;footerEl.style.display='block';totalEl.textContent='₹'+(total/100).toLocaleString('en-IN');}}
        document.addEventListener('DOMContentLoaded',function(){{updateCartUI();}});
        var BIZ_ID='{biz["id"]}';var SID=(function(){{try{{var s=sessionStorage.getItem('sp_sid');if(s)return s;s=Math.random().toString(36).slice(2);sessionStorage.setItem('sp_sid',s);return s;}}catch{{return'';}}}})();
        function trackEvent(n,d){{try{{navigator.sendBeacon('/api/track','business_id='+BIZ_ID+'&event='+encodeURIComponent(n)+'&data='+encodeURIComponent(JSON.stringify(d||{{}}))+'&session_id='+SID+'&referrer='+encodeURIComponent(document.referrer||'')+'&page_path='+encodeURIComponent(location.pathname));}}catch{{}}}}
        trackEvent('page_view',{{page:'product_detail',product_id:{product['id']}}});
        </script>
        """
        extra = seo_meta(f"{product['name']} — {biz['name']}", product.get('description') or f"Buy {product['name']} from {biz['name']}", f"{base_url(self)}/business/{slug}/product/{product_id}", product.get('image_url') or '')
        return self.send_html(page(f"{product['name']} — {biz['name']}", body, user_nav_html=user_nav_html(user), extra_head=extra))

    def handle_service_detail(self, conn: sqlite3.Connection, slug: str, service_id: str):
        user = self.current_user(conn)
        biz = conn.execute("SELECT b.*, c.name as category_name FROM businesses b LEFT JOIN categories c ON c.id = b.category_id WHERE b.slug = ?", (slug,)).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)
        service = conn.execute("SELECT * FROM services WHERE id = ? AND business_id = ? AND is_active = 1", (service_id, biz["id"])).fetchone()
        if not service:
            return self.send_error(HTTPStatus.NOT_FOUND, "Service not found")
        service = row_to_dict(service)
        detail_sections = json_loads(service.get("detail_json"), [])
        sections_html = self._render_detail_sections(detail_sections)
        wa_num = (biz.get('whatsapp') or biz.get('phone') or '').replace('+','').replace(' ','')
        whatsapp = f"https://wa.me/{h(wa_num)}?text=Hi%2C+I%27d+like+to+book+{h(service['name'])}"
        call = f"tel:{h(biz.get('phone') or '')}"
        related = rows_to_dicts(conn.execute("SELECT * FROM services WHERE business_id = ? AND is_active = 1 AND id != ? ORDER BY created_at DESC LIMIT 4", (biz["id"], service_id)).fetchall())
        svc_icons = ['🔧', '✂️', '📐', '🎨', '💡', '🛠️']

        booking_form = f"""
        <div class="checkout-card" style="margin-top:32px">
          <div class="checkout-title">Book This Service</div>
          <form method="post" action="/business/{h(slug)}/book">
            <input type="hidden" name="service_id" value="{service['id']}">
            <div class="form-row">
              <div><label>Name<input name="name" required placeholder="Your name"></label></div>
              <div><label>Phone<input name="phone" required placeholder="Your phone"></label></div>
            </div>
            <label>Email (optional)<input name="email" placeholder="your@email.com"></label>
            <label>Preferred Date & Time<textarea name="message" placeholder="E.g. Monday 3pm, or any weekday morning"></textarea></label>
            <button class="btn primary" type="submit" style="width:100%; margin-top:8px">{'Confirm Booking' if biz['is_payments_enabled'] else 'Request Booking'}</button>
          </form>
        </div>"""

        related_html = ""
        if related:
            cards = ""
            for i, r in enumerate(related):
                cards += f"""<div class="bp-service-card"><a href="/business/{h(slug)}/service/{r['id']}" style="text-decoration:none;color:inherit;flex:1;display:flex;flex-direction:column"><div class="bp-service-icon">{svc_icons[i % len(svc_icons)]}</div><div class="bp-service-name">{h(r['name'])}</div><div class="bp-service-meta"><span class="bp-service-price">{money_inr(r['price_paise'])}</span><span class="bp-service-duration">{h(r['duration_minutes'])} min</span></div></a></div>"""
            related_html = f'<div class="pd-related"><div class="pd-related-title">Other Services</div><div class="bp-service-grid">{cards}</div></div>'

        body = f"""
        <div class="pd-layout">
          <div class="pd-image-wrap">
            <div class="pd-image-placeholder" style="font-size:80px">🔧</div>
            {booking_form}
          </div>
          <div class="pd-info">
            <div class="pd-breadcrumb">
              <a href="/business/{h(slug)}">{h(biz['name'])}</a> <span>›</span> <span>Services</span> <span>›</span> <span>{h(service['name'])}</span>
            </div>
            <h1 class="pd-name">{h(service['name'])}</h1>
            <div style="display:flex;align-items:center;gap:16px">
              <div class="pd-price">{money_inr(service['price_paise'])}</div>
              <div class="pd-stock in-stock">⏱️ {service['duration_minutes']} minutes</div>
            </div>
            <div class="pd-desc">{h(service.get('description') or 'No description available.')}</div>
            <div class="pd-actions">
              <a class="btn primary" href="#book">📅 Book Now</a>
              <a class="btn ghost" href="{whatsapp}" target="_blank">💬 WhatsApp</a>
              <a class="btn ghost" href="{call}">📞 Call</a>
            </div>
            <div class="pd-meta-grid">
              <div class="pd-meta-item"><div class="pd-meta-label">Duration</div><div class="pd-meta-value">{service['duration_minutes']} min</div></div>
              <div class="pd-meta-item"><div class="pd-meta-label">Provider</div><div class="pd-meta-value">{h(biz['name'])}</div></div>
              <div class="pd-meta-item"><div class="pd-meta-label">Category</div><div class="pd-meta-value">{h(biz.get('category_name') or 'General')}</div></div>
              <div class="pd-meta-item"><div class="pd-meta-label">Location</div><div class="pd-meta-value">{h(biz.get('city') or 'India')}</div></div>
            </div>
          </div>
        </div>
        {sections_html}
        {related_html}
        {f'<a class="whatsapp-float" href="{whatsapp}" target="_blank" title="Chat on WhatsApp">💬</a>' if wa_num else ''}
        <script>
        var BIZ_ID='{biz["id"]}';var SID=(function(){{try{{var s=sessionStorage.getItem('sp_sid');if(s)return s;s=Math.random().toString(36).slice(2);sessionStorage.setItem('sp_sid',s);return s;}}catch{{return'';}}}})();
        function trackEvent(n,d){{try{{navigator.sendBeacon('/api/track','business_id='+BIZ_ID+'&event='+encodeURIComponent(n)+'&data='+encodeURIComponent(JSON.stringify(d||{{}}))+'&session_id='+SID+'&referrer='+encodeURIComponent(document.referrer||'')+'&page_path='+encodeURIComponent(location.pathname));}}catch{{}}}}
        trackEvent('page_view',{{page:'service_detail',service_id:{service['id']}}});
        </script>
        """
        extra = seo_meta(f"{service['name']} — {biz['name']}", service.get('description') or f"Book {service['name']} from {biz['name']}", f"{base_url(self)}/business/{slug}/service/{service_id}")
        return self.send_html(page(f"{service['name']} — {biz['name']}", body, user_nav_html=user_nav_html(user), extra_head=extra))

    def handle_checkout(self, conn: sqlite3.Connection, slug: str):
        user = self.current_user(conn)
        biz = conn.execute("SELECT * FROM businesses WHERE slug = ?", (slug,)).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)

        body = f"""
        <div class="checkout-layout" id="checkout-page" data-slug="{h(slug)}">
          <div>
            <div class="pd-breadcrumb" style="margin-bottom:24px">
              <a href="/business/{h(slug)}">{h(biz['name'])}</a> <span>›</span> <span>Checkout</span>
            </div>
            <div class="checkout-card">
              <div class="checkout-title">Delivery Details</div>
              <form method="post" action="/business/{h(slug)}/checkout" id="checkout-form">
                <input type="hidden" name="cart_json" id="checkout-cart-json" value="[]">
                <div class="form-row">
                  <div><label>Full Name<input name="name" required placeholder="Your full name"></label></div>
                  <div><label>Phone<input name="phone" required placeholder="Phone number"></label></div>
                </div>
                <label>Email (optional)<input name="email" placeholder="your@email.com"></label>
                <label>Delivery Address<input name="address" required placeholder="House/Flat No, Street, Landmark"></label>
                <div class="form-row">
                  <div><label>City<input name="city" required placeholder="City"></label></div>
                  <div><label>Pincode<input name="pincode" required placeholder="PIN Code"></label></div>
                </div>
                <label>Order Notes (optional)<textarea name="notes" placeholder="Special instructions, size preferences, etc." style="min-height:80px"></textarea></label>
                <button class="btn primary" type="submit" style="width:100%; margin-top:16px; padding:16px">Place Order</button>
              </form>
            </div>
          </div>
          <div>
            <div class="checkout-card" style="position:sticky;top:80px">
              <div class="checkout-title">Order Summary</div>
              <div id="checkout-items"></div>
              <div class="checkout-summary-total">
                <span>Total</span>
                <span class="amount" id="checkout-total">₹0</span>
              </div>
            </div>
          </div>
        </div>
        <script>
        (function(){{
          var slug='{h(slug)}';
          var cart;
          try{{ cart=JSON.parse(localStorage.getItem('cart_'+slug)||'[]'); }}catch{{ cart=[]; }}
          if(cart.length===0){{ window.location.href='/business/'+slug; return; }}
          document.getElementById('checkout-cart-json').value=JSON.stringify(cart);
          var itemsEl=document.getElementById('checkout-items');
          var totalEl=document.getElementById('checkout-total');
          var total=0;
          var html='';
          cart.forEach(function(it){{
            var sub=it.paise*it.qty;
            total+=sub;
            html+='<div class="checkout-summary-item"><span>'+it.name+' × '+it.qty+'</span><span>₹'+(sub/100).toLocaleString('en-IN')+'</span></div>';
          }});
          itemsEl.innerHTML=html;
          totalEl.textContent='₹'+(total/100).toLocaleString('en-IN');
          try{{var sid=sessionStorage.getItem('sp_sid')||'';navigator.sendBeacon('/api/track','business_id={biz["id"]}&event=checkout_start&data='+encodeURIComponent(JSON.stringify({{items:cart.length,total:total}}))+'&session_id='+sid+'&referrer='+encodeURIComponent(document.referrer||'')+'&page_path='+encodeURIComponent(location.pathname));}}catch{{}}
        }})();
        </script>
        """
        return self.send_html(page(f"Checkout — {biz['name']}", body, user_nav_html=user_nav_html(user)))

    def handle_checkout_submit(self, conn: sqlite3.Connection, slug: str):
        biz = conn.execute("SELECT * FROM businesses WHERE slug = ?", (slug,)).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)
        data = self.parse_body()
        name = data.get("name", "")
        phone = data.get("phone", "")
        email = data.get("email", "")
        address = data.get("address", "")
        city = data.get("city", "")
        pincode = data.get("pincode", "")
        notes = data.get("notes", "")
        cart_json = data.get("cart_json", "[]")

        try:
            cart = json.loads(cart_json)
        except Exception:
            cart = []

        if not cart or not name or not phone:
            return self.redirect(f"/business/{slug}/checkout")

        total_paise = 0
        for item in cart:
            total_paise += int(item.get("paise", 0)) * int(item.get("qty", 1))

        cur = conn.execute(
            "INSERT INTO orders (business_id, status, payment_status, customer_name, phone, email, address, city, pincode, shipping_notes, total_paise) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (biz["id"], "created", "unpaid", name, phone, email, address, city, pincode, notes, total_paise),
        )
        order_id = cur.lastrowid

        for item in cart:
            pid = int(item.get("pid", 0))
            qty = int(item.get("qty", 1))
            paise = int(item.get("paise", 0))
            conn.execute("INSERT INTO order_items (order_id, product_id, qty, unit_price_paise) VALUES (?,?,?,?)", (order_id, pid, qty, paise))

        conn.execute(
            "INSERT INTO leads (business_id, type, source, status, name, phone, email, message, order_id) VALUES (?,?,?,?,?,?,?,?,?)",
            (biz["id"], "order", "checkout", "new", name, phone, email, f"Order #{order_id} — {notes}", order_id),
        )
        bump_metric(conn, biz["id"], "orders_count", 1)
        conn.commit()
        return self.redirect(f"/business/{slug}/thank-you/{order_id}")

    def handle_thankyou(self, conn: sqlite3.Connection, slug: str, order_id: str):
        user = self.current_user(conn)
        biz = conn.execute("SELECT * FROM businesses WHERE slug = ?", (slug,)).fetchone()
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        biz = row_to_dict(biz)
        order = conn.execute("SELECT * FROM orders WHERE id = ? AND business_id = ?", (order_id, biz["id"])).fetchone()
        wa_num = (biz.get('whatsapp') or biz.get('phone') or '').replace('+','').replace(' ','')

        order_total = ""
        items_html = ""
        wa_lines = [f"🧾 *Order #{order_id}*", f"📍 *{biz['name']}*", ""]
        if order:
            order = row_to_dict(order)
            order_total = f'<div style="font-size:20px;font-weight:800;color:var(--accent);margin-bottom:16px">{money_inr(order["total_paise"])}</div>'
            # Fetch order items with product names
            oi_rows = conn.execute(
                "SELECT oi.qty, oi.unit_price_paise, COALESCE(p.name, 'Item') as product_name "
                "FROM order_items oi LEFT JOIN products p ON p.id = oi.product_id "
                "WHERE oi.order_id = ?", (order_id,)
            ).fetchall()
            if oi_rows:
                items_html_parts = []
                wa_lines.append("*Items:*")
                for oi in oi_rows:
                    oi = row_to_dict(oi)
                    pname = oi['product_name']
                    qty = oi['qty']
                    unit = oi['unit_price_paise']
                    line_total = qty * unit
                    items_html_parts.append(
                        f'<div class="thankyou-item"><span class="thankyou-item-name">{h(pname)} × {qty}</span>'
                        f'<span class="thankyou-item-price">{money_inr(line_total)}</span></div>'
                    )
                    wa_lines.append(f"  • {pname} × {qty} — {money_inr(line_total)}")
                items_html = '<div class="thankyou-items">' + "".join(items_html_parts) + '</div>'
            wa_lines.append("")
            wa_lines.append(f"*Total: {money_inr(order['total_paise'])}*")
            wa_lines.append("")
            # Customer info
            if order.get('customer_name'):
                wa_lines.append(f"👤 {order['customer_name']}")
            if order.get('phone'):
                wa_lines.append(f"📱 {order['phone']}")
            if order.get('address'):
                addr_parts = [order['address']]
                if order.get('city'):
                    addr_parts.append(order['city'])
                if order.get('pincode'):
                    addr_parts.append(order['pincode'])
                wa_lines.append(f"🏠 {', '.join(addr_parts)}")
            if order.get('shipping_notes'):
                wa_lines.append(f"📝 {order['shipping_notes']}")
        else:
            wa_lines.append(f"Order total: N/A")

        wa_text = url_quote("\n".join(wa_lines))
        whatsapp = f"https://wa.me/{h(wa_num)}?text={wa_text}"

        body = f"""
        <div class="thankyou-wrap">
          <div class="thankyou-card">
            <span class="thankyou-icon">🎉</span>
            <div class="thankyou-title">Order Placed Successfully!</div>
            <div class="thankyou-desc">Thank you for your order. {h(biz['name'])} will review and confirm it shortly.</div>
            <div class="thankyou-order-id">Order #{h(str(order_id))}</div>
            {items_html}
            {order_total}
            <div class="thankyou-actions">
              <a class="btn primary" href="{whatsapp}" target="_blank">💬 Share on WhatsApp</a>
              <a class="btn ghost" href="/business/{h(slug)}">← Back to Store</a>
            </div>
          </div>
        </div>
        <script>
        // Clear cart after successful order
        try{{ localStorage.removeItem('cart_{h(slug)}'); }}catch{{}}
        </script>
        """
        return self.send_html(page(f"Order Confirmed — {biz['name']}", body, user_nav_html=user_nav_html(user)))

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
    
        # Revenue Calculation (All non-cancelled orders)
        revenue = conn.execute(
            "SELECT SUM(total_paise) FROM orders WHERE business_id = ? AND status != 'cancelled'",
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
            SELECT 'order' as type, id, created_at, 'New Order' as title, '₹' || (total_paise / 100) as subtitle 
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
            for item in activity:
                icon = "📦" if item['type'] == 'order' else ("📅" if item['type'] == 'booking' else "💬")
                link = f"/dashboard/{item['type']}/{item['id']}?biz={biz['id']}"
                activity_html += f"""
                <a href="{link}" class="dash-activity-item">
                    <div class="dash-activity-icon">{icon}</div>
                    <div class="dash-activity-info">
                        <div class="dash-activity-title">{item['title']} #{item['id']}</div>
                        <div class="dash-activity-time">{item['created_at'][:16]}</div>
                    </div>
                    <div class="dash-activity-badge">{item['subtitle']}</div>
                </a>"""
        else:
            activity_html = """<div class="dash-empty">
              <div class="dash-empty-icon">📭</div>
              <div class="dash-empty-text">No recent activity yet</div>
            </div>"""

        hour = datetime.datetime.now().hour
        greeting = "Good morning" if hour < 12 else ("Good afternoon" if hour < 17 else "Good evening")
        username = user.get('display_name') or user['email'].split('@')[0]
        inbox_count = (metrics['new_leads'] or 0) + (counts['active_orders'] or 0) + (counts['active_bookings'] or 0)

        content = f"""
        <!-- Welcome -->
        <div class="dash-welcome">
            <div class="dash-welcome-title">{greeting}, {h(username)}!</div>
            <div class="dash-welcome-sub">Here's what's happening with <b>{h(biz['name'])}</b> today.</div>
        </div>

        <!-- Inbox Banner -->
        <div class="dash-inbox-banner">
            <div class="dash-inbox-left">
                <div class="dash-inbox-icon">📥</div>
                <div>
                    <div class="dash-inbox-title">Unified Inbox</div>
                    <div class="dash-inbox-subtitle">{'You have <b>' + str(inbox_count) + '</b> items requiring attention.' if inbox_count else 'All caught up! No pending items.'}</div>
                </div>
            </div>
            <a class="btn primary" href="/dashboard/inbox?biz={biz['id']}">Go to Inbox →</a>
        </div>

        <!-- Metrics -->
        <div class="dash-metric-grid" style="margin-bottom:24px">
            <div class="dash-metric-card">
                <div class="dash-metric-icon green">💰</div>
                <div>
                    <div class="dash-metric-label">Revenue</div>
                    <div class="dash-metric-value">{revenue_formatted}</div>
                </div>
            </div>
            <div class="dash-metric-card">
                <div class="dash-metric-icon blue">👁️</div>
                <div>
                    <div class="dash-metric-label">Profile Views</div>
                    <div class="dash-metric-value">{profile_views}</div>
                </div>
            </div>
            <div class="dash-metric-card">
                <div class="dash-metric-icon purple">📦</div>
                <div>
                    <div class="dash-metric-label">Orders</div>
                    <div class="dash-metric-value">{counts['orders_count']}</div>
                </div>
            </div>
            <div class="dash-metric-card">
                <div class="dash-metric-icon orange">🎯</div>
                <div>
                    <div class="dash-metric-label">Leads</div>
                    <div class="dash-metric-value">{metrics['leads'] or 0}</div>
                </div>
            </div>
        </div>

        <div class="dash-grid-main">
            <!-- Left Column -->
            <div style="display:flex; flex-direction:column; gap:24px">
                <!-- Quick Actions -->
                <section>
                    <div class="dash-section-title">Quick Actions</div>
                    <div class="dash-actions-grid">
                        <a href="/dashboard/business/{biz['id']}/edit" class="dash-action-card">
                            <div class="dash-action-icon">📝</div>
                            <div class="dash-action-label">Edit Profile</div>
                        </a>
                        <a href="/business/{h(biz['slug'])}" target="_blank" class="dash-action-card">
                            <div class="dash-action-icon">🌍</div>
                            <div class="dash-action-label">View Store</div>
                        </a>
                        <a href="/dashboard/builder?biz={biz['id']}" class="dash-action-card">
                            <div class="dash-action-icon">✨</div>
                            <div class="dash-action-label">Website Builder</div>
                        </a>
                        <div onclick="navigator.clipboard.writeText(window.location.origin + '/business/{h(biz['slug'])}'); this.querySelector('.dash-action-label').textContent='Copied!'; setTimeout(()=>this.querySelector('.dash-action-label').textContent='Copy Link', 2000)" class="dash-action-card">
                            <div class="dash-action-icon">🔗</div>
                            <div class="dash-action-label">Copy Link</div>
                        </div>
                    </div>
                </section>

                <!-- Business Stats -->
                <section>
                    <div class="dash-section-title">Business Overview</div>
                    <div class="card padded">
                        <div style="display:grid; grid-template-columns:1fr 1fr; gap:16px">
                            <div>
                                <div class="small-caps" style="margin-bottom:4px">Bookings</div>
                                <div style="font-size:24px; font-weight:800">{counts['bookings_count']}</div>
                                <div class="muted" style="font-size:12px">{counts['active_bookings'] or 0} pending</div>
                            </div>
                            <div>
                                <div class="small-caps" style="margin-bottom:4px">Active Orders</div>
                                <div style="font-size:24px; font-weight:800">{counts['active_orders'] or 0}</div>
                                <div class="muted" style="font-size:12px">of {counts['orders_count']} total</div>
                            </div>
                        </div>
                    </div>
                </section>
            </div>

            <!-- Right Column: Activity -->
            <section>
                <div class="dash-section-title">Recent Activity</div>
                <div class="card padded" style="padding-bottom:8px">
                    {activity_html}
                    <div style="padding:12px 0; text-align:center; border-top:1px solid var(--border); margin-top:4px">
                        <a href="/dashboard/inbox?biz={biz['id']}" style="text-decoration:none; font-weight:600; font-size:14px; color:var(--accent)">View All Activity →</a>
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

    def handle_business_edit(self, conn: sqlite3.Connection, business_id: str, qs: dict = None):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = None
        for b in businesses:
            if str(b["id"]) == str(business_id):
                biz = b
                break
        if not biz:
            biz = row_to_dict(conn.execute("SELECT * FROM businesses WHERE id = ? AND owner_user_id = ?", (business_id, user["id"])).fetchone())
        if not biz:
            return self.send_error(HTTPStatus.NOT_FOUND, "Business not found")
        categories = rows_to_dicts(conn.execute("SELECT * FROM categories ORDER BY name").fetchall())
        options = ""
        for c in categories:
            selected = "selected" if biz.get("category_id") == c["id"] else ""
            options += f"<option value='{h(c['id'])}' {selected}>{h(c['name'])}</option>"
        photo_text = "\n".join(json_loads(biz.get("photos_json"), []))
        success = qs.get("success", [None])[0] if qs and "success" in qs else None
        success_html = flash_banner("success", "Business settings saved successfully!") if success else ""
        content = f"""
        {success_html}
        <div class="page-header">
            <div>
                <div class="page-header-title">⚙️ Business Settings</div>
                <div class="page-header-desc">Manage your business profile, contact details, and preferences</div>
            </div>
        </div>
        <section class="card padded" style="margin-bottom:24px">
          <div class="h3" style="margin-top:0">🏪 Store URL</div>
          <div style="display:flex; align-items:center; gap:12px; padding:12px 16px; background:var(--surface2); border-radius:8px; margin-bottom:8px">
            <code style="font-size:14px; color:var(--accent); word-break:break-all">/business/{h(biz['slug'])}</code>
            <button onclick="navigator.clipboard.writeText(window.location.origin + '/business/{h(biz['slug'])}'); this.textContent='Copied!'; setTimeout(()=>this.textContent='📋 Copy', 2000)" class="btn ghost" style="white-space:nowrap; font-size:12px">📋 Copy</button>
          </div>
          <div class="muted" style="font-size:12px">This is your public directory profile URL. Share it with customers.</div>
        </section>
        <section class="card padded">
          <div class="h3" style="margin-top:0">📝 Business Details</div>
          <form method="post" action="/dashboard/business/{biz['id']}/edit">
            <label>Business Name *<input name="name" value="{h(biz['name'])}" required></label>
            <label>Tagline / Subtitle
                <input name="tagline" value="{h(biz.get('tagline') or '')}" placeholder="e.g. Premium Skincare for Every Skin Type">
            </label>
            <label>Category<select name="category_id">{options}</select></label>
            <label>Description<textarea name="description" placeholder="Tell customers what makes your business special...">{h(biz.get('description') or '')}</textarea></label>
            <label>Logo URL
                <input name="logo_url" value="{h(biz.get('logo_url') or '')}" placeholder="https://... (paste logo image link)">
            </label>
            <label>Photo URLs (one per line)
              <textarea name="photos" placeholder="https://example.com/photo1.jpg&#10;https://example.com/photo2.jpg">{h(photo_text)}</textarea>
            </label>

            <div class="h3">📍 Location</div>
            <div class="form-row">
              <div><label>City *<input name="city" value="{h(biz.get('city') or '')}" required></label></div>
              <div><label>Locality<input name="locality" value="{h(biz.get('locality') or '')}"></label></div>
            </div>
            <label>Pincode<input name="pincode" value="{h(biz.get('pincode') or '')}"></label>
            <label>Address<textarea name="address" placeholder="Full street address...">{h(biz.get('address') or '')}</textarea></label>

            <div class="h3">📞 Contact Information</div>
            <div class="form-row">
              <div><label>Phone<input name="phone" value="{h(biz.get('phone') or '')}" placeholder="9876543210"></label></div>
              <div><label>WhatsApp<input name="whatsapp" value="{h(biz.get('whatsapp') or '')}" placeholder="9876543210"></label></div>
            </div>
            <label>Email<input name="email" value="{h(biz.get('email') or '')}" placeholder="hello@yourbusiness.com"></label>
            <label>Open Hours (e.g. Mon-Sat: 10am - 9pm)
                <input name="hours_text" value="{h(json_loads(biz.get('hours_json'), {}).get('text') or '')}" placeholder="Mon-Sat: 10am - 9pm">
            </label>

            <div class="h3">⚙️ Preferences</div>
            <label>Enable payments
              <select name="is_payments_enabled">
                <option value="0" {"selected" if not biz['is_payments_enabled'] else ""}>No</option>
                <option value="1" {"selected" if biz['is_payments_enabled'] else ""}>Yes</option>
              </select>
            </label>
            <div style="margin-top:20px">
                <button class="btn primary" type="submit">💾 Save Changes</button>
            </div>
          </form>
        </section>
        """
        return self.send_html(dashboard_view("Settings", content, "settings", user, biz, businesses, qs or {}))

    def handle_business_update(self, conn: sqlite3.Connection, business_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        photos = [p.strip() for p in (data.get("photos") or "").splitlines() if p.strip()]
        conn.execute(
            """
            UPDATE businesses
            SET name=?, tagline=?, description=?, phone=?, whatsapp=?, email=?, category_id=?, city=?, locality=?, pincode=?, address=?, photos_json=?, hours_json=?, is_payments_enabled=?, logo_url=?, updated_at=datetime('now')
            WHERE id=? AND owner_user_id=?
            """,
            (
                data.get("name"),
                data.get("tagline") or None,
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
                data.get("logo_url") or None,
                business_id,
                user["id"],
            ),
        )
        conn.commit()
        return self.redirect(f"/dashboard/business/{business_id}/edit?success=1")

    def handle_products(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")

        # Check if editing a specific product
        edit_id = qs.get("edit", [None])[0] if "edit" in qs else None
        edit_product = None
        if edit_id:
            edit_product = row_to_dict(conn.execute("SELECT * FROM products WHERE id = ? AND business_id = ?", (edit_id, biz["id"])).fetchone())

        products = rows_to_dicts(conn.execute("SELECT * FROM products WHERE business_id = ? ORDER BY created_at DESC", (biz["id"],)).fetchall())
        cards = ""
        for p in products:
            img_html = f"<img src='{h(p['image_url'])}' alt='{h(p['name'])}' class='dash-item-card-img' />" if p.get("image_url") else "<div class='dash-item-card-placeholder'>📷 No Image</div>"
            active_badge = "<span class='status-badge confirmed'>Active</span>" if p['is_active'] else "<span class='status-badge cancelled'>Inactive</span>"
            mrp_html = f"<span style='font-size:12px; color:var(--muted); text-decoration:line-through; margin-left:6px'>{money_inr(p.get('compare_at_price_paise') or 0)}</span>" if p.get('compare_at_price_paise') and p['compare_at_price_paise'] > p['price_paise'] else ""
            sku_html = f"<span style='font-size:11px; color:var(--muted)'>SKU: {h(p['sku'])}</span>" if p.get('sku') else ""
            cat_html = f"<span style='font-size:11px; color:var(--accent); background:rgba(34,197,94,0.1); padding:2px 8px; border-radius:8px'>{h(p['category'])}</span>" if p.get('category') else ""
            cards += f"""
            <div class="dash-item-card">
              {img_html}
              <div class="dash-item-card-body">
                <div class="dash-item-card-name">{h(p['name'])}</div>
                <div style="display:flex; align-items:center; gap:4px; margin-bottom:4px">
                  <span class="dash-item-card-price">{money_inr(p['price_paise'])}</span>{mrp_html}
                </div>
                <div class="dash-item-card-desc">{h(p.get('description') or '')}</div>
                <div style="display:flex; gap:6px; flex-wrap:wrap; margin:6px 0">{cat_html} {sku_html}</div>
                <div class="dash-item-card-footer">
                  <span style="font-size:12px; color:var(--muted)">Stock: {h(str(p.get('stock_qty') or '∞'))}</span>
                  {active_badge}
                </div>
                <div style="display:flex; gap:6px; margin-top:8px; border-top:1px solid var(--border); padding-top:8px">
                  <a href="/dashboard/products?biz={biz['id']}&edit={p['id']}" class="btn ghost" style="font-size:12px; padding:4px 10px">✏️ Edit</a>
                  <a href="/dashboard/products/{p['id']}/detail?biz={biz['id']}" class="btn ghost" style="font-size:12px; padding:4px 10px">📄 Page</a>
                  <form method="post" action="/dashboard/products/{p['id']}/toggle" style="margin:0">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <button class="btn ghost" style="font-size:12px; padding:4px 10px" type="submit">{'🔴 Deactivate' if p['is_active'] else '🟢 Activate'}</button>
                  </form>
                  <form method="post" action="/dashboard/products/{p['id']}/delete" style="margin:0" onsubmit="return confirm('Delete this product?')">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <button class="btn ghost" style="font-size:12px; padding:4px 10px; color:#ef4444" type="submit">🗑️ Delete</button>
                  </form>
                </div>
              </div>
            </div>
            """
        if not cards:
            cards = """
            <div class="empty-state" style="grid-column: 1 / -1">
              <span class="empty-state-icon">🛍️</span>
              <div class="empty-state-title">No products yet</div>
              <div class="empty-state-desc">Add your first product below to start building your catalog and accepting orders.</div>
            </div>
            """

        # Form: either edit existing or add new
        if edit_product:
            form_title = f"✏️ Edit Product — {h(edit_product['name'])}"
            form_action = f"/dashboard/products/{edit_product['id']}/edit"
            p = edit_product
            cancel_link = f'<a href="/dashboard/products?biz={biz["id"]}" class="btn ghost" style="margin-left:8px">Cancel</a>'
            submit_label = "Save Changes"
        else:
            form_title = "➕ Add New Product"
            form_action = "/dashboard/products"
            p = {}
            cancel_link = ""
            submit_label = "Add Product"

        content = f"""
        <div class="page-header">
          <div>
            <div class="page-header-title">Products</div>
            <div class="page-header-desc">Manage your product catalog ({len(products)} items)</div>
          </div>
        </div>
        <div class="add-form-card">
          <div class="h3">{form_title}</div>
          <form method="post" action="{form_action}">
            <input type="hidden" name="biz_id" value="{biz['id']}">
            <div class="form-row">
              <div style="flex:2"><label>Product Name *<input name="name" required placeholder="e.g. Organic Green Tea 100g" value="{h(p.get('name') or '')}"></label></div>
              <div style="flex:1"><label>Category<input name="category" placeholder="e.g. Beverages, Snacks" value="{h(p.get('category') or '')}"></label></div>
            </div>
            <label>Description<textarea name="description" placeholder="Describe your product in detail — ingredients, features, usage, dimensions, etc." style="min-height:80px">{h(p.get('description') or '')}</textarea></label>
            <div class="form-row">
              <div style="flex:1"><label>Selling Price (₹) *<input name="price" required placeholder="599" value="{int(p['price_paise'] / 100) if p.get('price_paise') and p['price_paise'] % 100 == 0 else (p['price_paise'] / 100 if p.get('price_paise') else '')}"></label></div>
              <div style="flex:1"><label>MRP / Compare at (₹)<input name="compare_at_price" placeholder="799 (shown as strikethrough)" value="{int(p['compare_at_price_paise'] / 100) if p.get('compare_at_price_paise') and p['compare_at_price_paise'] % 100 == 0 else (p['compare_at_price_paise'] / 100 if p.get('compare_at_price_paise') else '')}"></label></div>
            </div>
            <div class="form-row">
              <div style="flex:1"><label>Stock Quantity<input name="stock_qty" placeholder="100 (leave empty for unlimited)" value="{h(str(p.get('stock_qty') or ''))}"></label></div>
              <div style="flex:1"><label>SKU / Product Code<input name="sku" placeholder="e.g. TEA-GRN-100" value="{h(p.get('sku') or '')}"></label></div>
            </div>
            <label>Image URL<input name="image_url" placeholder="https://... (paste image link)" value="{h(p.get('image_url') or '')}"></label>
            <div style="display:flex; align-items:center; gap:8px; margin-top:12px">
              <button class="btn primary" type="submit">{submit_label}</button>
              {cancel_link}
            </div>
          </form>
        </div>
        <div class="dash-card-grid">{cards}</div>
        """
        return self.send_html(dashboard_view("Products", content, "products", user, biz, businesses, qs))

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
        compare_at = int(float(data.get("compare_at_price") or 0) * 100) or None
        slug = unique_slug(conn, "products", slugify(name))
        conn.execute(
            """
            INSERT INTO products (business_id, name, slug, description, price_paise, stock_qty, image_url, category, compare_at_price_paise, sku)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                biz["id"],
                name,
                slug,
                data.get("description"),
                price,
                data.get("stock_qty") or None,
                data.get("image_url") or None,
                data.get("category") or None,
                compare_at,
                data.get("sku") or None,
            ),
        )
        conn.commit()
        return self.redirect(f"/dashboard/products?biz={biz['id']}")

    def handle_product_edit(self, conn: sqlite3.Connection, product_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0) if (data.get("biz_id") or "").isdigit() else 0
        biz = business_for_user(conn, user["id"], biz_id) if biz_id else self.primary_business(conn, user["id"])
        if not biz:
            return self.redirect("/dashboard/business/new")
        product = conn.execute("SELECT * FROM products WHERE id = ? AND business_id = ?", (product_id, biz["id"])).fetchone()
        if not product:
            return self.redirect(f"/dashboard/products?biz={biz['id']}")
        name = (data.get("name") or "").strip()
        price = int(float(data.get("price") or 0) * 100)
        compare_at = int(float(data.get("compare_at_price") or 0) * 100) or None
        conn.execute(
            """
            UPDATE products SET name=?, description=?, price_paise=?, stock_qty=?, image_url=?, category=?, compare_at_price_paise=?, sku=?, updated_at=datetime('now')
            WHERE id=? AND business_id=?
            """,
            (
                name,
                data.get("description") or None,
                price,
                data.get("stock_qty") or None,
                data.get("image_url") or None,
                data.get("category") or None,
                compare_at,
                data.get("sku") or None,
                product_id,
                biz["id"],
            ),
        )
        conn.commit()
        return self.redirect(f"/dashboard/products?biz={biz['id']}")

    def handle_product_toggle(self, conn: sqlite3.Connection, product_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0) if (data.get("biz_id") or "").isdigit() else 0
        biz = business_for_user(conn, user["id"], biz_id) if biz_id else self.primary_business(conn, user["id"])
        if not biz:
            return self.redirect("/dashboard/business/new")
        conn.execute("UPDATE products SET is_active = CASE WHEN is_active=1 THEN 0 ELSE 1 END WHERE id=? AND business_id=?", (product_id, biz["id"]))
        conn.commit()
        return self.redirect(f"/dashboard/products?biz={biz['id']}")

    def handle_product_delete(self, conn: sqlite3.Connection, product_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0) if (data.get("biz_id") or "").isdigit() else 0
        biz = business_for_user(conn, user["id"], biz_id) if biz_id else self.primary_business(conn, user["id"])
        if not biz:
            return self.redirect("/dashboard/business/new")
        conn.execute("DELETE FROM products WHERE id=? AND business_id=?", (product_id, biz["id"]))
        conn.commit()
        return self.redirect(f"/dashboard/products?biz={biz['id']}")

    def handle_product_detail_builder(self, conn: sqlite3.Connection, product_id: str, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        product = row_to_dict(conn.execute("SELECT * FROM products WHERE id=? AND business_id=?", (product_id, biz["id"])).fetchone())
        if not product:
            return self.redirect(f"/dashboard/products?biz={biz['id']}")
        sections = json_loads(product.get("detail_json"), [])
        content = f"""
        <div class="bldr-wrap">
          <div class="bldr-toolbar">
            <div class="bldr-toolbar-l">
              <a href="/dashboard/products?biz={biz['id']}" class="bldr-back" title="Back to Products">←</a>
              <span class="bldr-title">📄 {h(product['name'])}</span>
              <span class="bldr-badge bldr-dirty" id="bldr-dirty">Unsaved</span>
              <span class="bldr-badge bldr-saved" id="bldr-saved">Saved ✓</span>
            </div>
            <div class="bldr-toolbar-r">
              <div class="bldr-devices">
                <button class="bldr-dev active" onclick="setDevice(this,'100%')" title="Desktop">🖥</button>
                <button class="bldr-dev" onclick="setDevice(this,'768px')" title="Tablet">📱</button>
                <button class="bldr-dev" onclick="setDevice(this,'375px')" title="Mobile">📲</button>
              </div>
              <button class="btn primary" style="font-size:12px;padding:6px 14px" onclick="saveSections()">💾 Save</button>
              <a href="/business/{h(biz['slug'])}/product/{product['id']}" target="_blank" class="btn ghost" style="font-size:12px;padding:6px 14px">↗ Live</a>
            </div>
          </div>
          <div class="bldr-split">
            <div class="bldr-editor" id="bldr-editor">
              <div id="bldr-sections"></div>
              <button class="bldr-add-trigger" id="bldr-add-btn" onclick="toggleModules()">+ Add Section</button>
              <div class="bldr-mod-panel" id="bldr-mod-panel" style="display:none">
                <div class="bldr-mod-grid" id="bldr-mod-grid"></div>
              </div>
            </div>
            <div class="bldr-preview-wrap">
              <div class="bldr-frame-box" id="bldr-frame-box">
                <iframe id="bldr-frame" class="bldr-iframe"></iframe>
              </div>
            </div>
          </div>
          <form id="bldr-form" method="post" action="/dashboard/products/{product['id']}/detail?biz={biz['id']}" style="display:none">
            <input type="hidden" name="biz_id" value="{biz['id']}">
            <textarea name="detail_json" id="bldr-json"></textarea>
          </form>
        </div>
        <script>
        var SEC={json_dumps(sections)};
        var COL={{}};
        var MODS=[
          {{t:'highlights',ic:'✅',n:'Key Highlights'}},{{t:'how_to_use',ic:'📋',n:'How to Use'}},
          {{t:'specifications',ic:'📊',n:'Specifications'}},{{t:'faq',ic:'❓',n:'FAQ'}},
          {{t:'gallery',ic:'🖼️',n:'Image Gallery'}},{{t:'video',ic:'🎬',n:'Video Embed'}},
          {{t:'video_slider',ic:'📱',n:'Video Slider'}},{{t:'banner',ic:'🎯',n:'Promo Banner'}},
          {{t:'large_image',ic:'🖼️',n:'Large Image'}},{{t:'description',ic:'📝',n:'Description'}}
        ];
        function esc(s){{return String(s).replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}}
        function inp(l,v,fn){{return '<label class="bldr-lbl">'+l+'<input class="bldr-inp" value="'+esc(v||'')+'" oninput="'+fn+';SP()"></label>';}}
        function ta(l,v,fn){{return '<label class="bldr-lbl">'+l+'<textarea class="bldr-ta" oninput="'+fn+';SP()">'+esc(v||'')+'</textarea></label>';}}
        function markDirty(){{document.getElementById('bldr-dirty').classList.add('show');document.getElementById('bldr-saved').classList.remove('show');}}
        function addSection(type){{
          var s={{type:type}};
          if(type==='highlights')s.title='Key Benefits',s.items=[{{icon:'✅',title:'',text:''}}];
          else if(type==='how_to_use')s.title='How to Use',s.steps=[''];
          else if(type==='specifications')s.title='Specifications',s.items=[{{label:'',value:''}}];
          else if(type==='faq')s.title='FAQ',s.items=[{{q:'',a:''}}];
          else if(type==='gallery')s.title='Gallery',s.images=[''];
          else if(type==='video')s.title='Watch',s.url='';
          else if(type==='video_slider')s.title='Videos',s.videos=[{{thumbnail:'',url:'',label:''}}];
          else if(type==='banner')s.heading='',s.text='',s.bg_color='#22c55e',s.image_url='';
          else if(type==='large_image')s.image_url='',s.caption='';
          else if(type==='description')s.title='Details',s.content='';
          SEC.push(s);markDirty();renderEditor();updatePreview();
          document.getElementById('bldr-mod-panel').style.display='none';
          setTimeout(function(){{var e=document.getElementById('bldr-editor');e.scrollTop=e.scrollHeight;}},50);
        }}
        function removeSection(i){{if(confirm('Delete?')){{SEC.splice(i,1);delete COL[i];markDirty();renderEditor();updatePreview();}}}}
        function moveSection(i,d){{var j=i+d;if(j<0||j>=SEC.length)return;var t=SEC[i];SEC[i]=SEC[j];SEC[j]=t;markDirty();renderEditor();updatePreview();}}
        function updateField(i,f,v){{SEC[i][f]=v;markDirty();}}
        function updateItem(i,j,f,v){{
          var s=SEC[i],k=s.type==='how_to_use'?'steps':s.type==='gallery'?'images':s.type==='video_slider'?'videos':'items';
          if(k==='steps'||k==='images')s[k][j]=v;else s[k][j][f]=v;markDirty();
        }}
        function addItem(i){{
          var s=SEC[i];
          if(s.type==='highlights')s.items.push({{icon:'✅',title:'',text:''}});
          else if(s.type==='how_to_use')s.steps.push('');
          else if(s.type==='specifications')s.items.push({{label:'',value:''}});
          else if(s.type==='faq')s.items.push({{q:'',a:''}});
          else if(s.type==='gallery')s.images.push('');
          else if(s.type==='video_slider')s.videos.push({{thumbnail:'',url:'',label:''}});
          markDirty();renderEditor();updatePreview();
        }}
        function removeItem(i,j){{
          var s=SEC[i],k=s.type==='how_to_use'?'steps':s.type==='gallery'?'images':s.type==='video_slider'?'videos':'items';
          s[k].splice(j,1);markDirty();renderEditor();updatePreview();
        }}
        function toggleCollapse(i){{COL[i]=!COL[i];renderEditor();}}
        function toggleModules(){{var p=document.getElementById('bldr-mod-panel');p.style.display=p.style.display==='none'?'block':'none';}}
        function setDevice(btn,w){{document.querySelectorAll('.bldr-dev').forEach(function(b){{b.classList.remove('active')}});btn.classList.add('active');document.getElementById('bldr-frame-box').style.maxWidth=w;}}
        function renderEditor(){{
          var el=document.getElementById('bldr-sections');
          if(!SEC.length){{el.innerHTML='<div class="bldr-empty"><span class="bldr-empty-icon">📄</span><div class="bldr-empty-text">No sections yet.<br>Click "+ Add Section" below.</div></div>';return;}}
          var h='';
          for(var i=0;i<SEC.length;i++){{
            var s=SEC[i],m=MODS.find(function(x){{return x.t===s.type;}}),ic=m?m.ic:'📦',nm=m?m.n:s.type,cl=COL[i];
            h+='<div class="bldr-card'+(cl?' collapsed':'')+'">';
            h+='<div class="bldr-card-head" onclick="toggleCollapse('+i+')">';
            h+='<span class="bldr-card-chevron">▼</span><span class="bldr-card-type">'+ic+'</span><span class="bldr-card-label">'+esc(nm)+'</span>';
            h+='<span class="bldr-card-actions" onclick="event.stopPropagation()">';
            if(i>0)h+='<button class="bldr-card-btn" onclick="moveSection('+i+',-1)" title="Up">▲</button>';
            if(i<SEC.length-1)h+='<button class="bldr-card-btn" onclick="moveSection('+i+',1)" title="Down">▼</button>';
            h+='<button class="bldr-card-btn del" onclick="removeSection('+i+')" title="Delete">✕</button>';
            h+='</span></div>';
            if(!cl)h+='<div class="bldr-card-body">'+renderForm(s,i)+'</div>';
            h+='</div>';
          }}
          el.innerHTML=h;
        }}
        function renderForm(s,idx){{
          var h='';
          if(s.type==='highlights'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            (s.items||[]).forEach(function(it,j){{
              h+='<div class="bldr-item"><div style="display:flex;gap:6px">';
              h+=inp('Icon',it.icon,"updateItem("+idx+","+j+",'icon',this.value)");
              h+=inp('Title',it.title,"updateItem("+idx+","+j+",'title',this.value)");
              h+='</div>'+inp('Text',it.text,"updateItem("+idx+","+j+",'text',this.value)");
              h+='<button class="bldr-item-del" onclick="removeItem('+idx+','+j+')">✕</button></div>';
            }});
            h+='<button class="bldr-add-item" onclick="addItem('+idx+')">+ Add Highlight</button>';
          }}
          else if(s.type==='how_to_use'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            (s.steps||[]).forEach(function(st,j){{
              h+='<div class="bldr-item" style="display:flex;align-items:center;gap:6px"><span class="bldr-step-num">'+(j+1)+'</span>';
              h+=inp('Step',st,"updateItem("+idx+","+j+",'',this.value)");
              h+='<button class="bldr-item-del" onclick="removeItem('+idx+','+j+')">✕</button></div>';
            }});
            h+='<button class="bldr-add-item" onclick="addItem('+idx+')">+ Add Step</button>';
          }}
          else if(s.type==='specifications'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            (s.items||[]).forEach(function(it,j){{
              h+='<div class="bldr-item" style="display:flex;gap:6px">';
              h+=inp('Label',it.label,"updateItem("+idx+","+j+",'label',this.value)");
              h+=inp('Value',it.value,"updateItem("+idx+","+j+",'value',this.value)");
              h+='<button class="bldr-item-del" onclick="removeItem('+idx+','+j+')">✕</button></div>';
            }});
            h+='<button class="bldr-add-item" onclick="addItem('+idx+')">+ Add Spec</button>';
          }}
          else if(s.type==='faq'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            (s.items||[]).forEach(function(it,j){{
              h+='<div class="bldr-item">';
              h+=inp('Question',it.q,"updateItem("+idx+","+j+",'q',this.value)");
              h+=ta('Answer',it.a,"updateItem("+idx+","+j+",'a',this.value)");
              h+='<button class="bldr-item-del" onclick="removeItem('+idx+','+j+')">✕</button></div>';
            }});
            h+='<button class="bldr-add-item" onclick="addItem('+idx+')">+ Add FAQ</button>';
          }}
          else if(s.type==='gallery'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            (s.images||[]).forEach(function(url,j){{
              h+='<div class="bldr-item" style="display:flex;gap:6px">';
              h+=inp('Image URL',url,"updateItem("+idx+","+j+",'',this.value)");
              h+='<button class="bldr-item-del" onclick="removeItem('+idx+','+j+')">✕</button></div>';
            }});
            h+='<button class="bldr-add-item" onclick="addItem('+idx+')">+ Add Image</button>';
          }}
          else if(s.type==='video'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            h+=inp('YouTube / Video URL',s.url,"updateField("+idx+",'url',this.value)");
          }}
          else if(s.type==='video_slider'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            (s.videos||[]).forEach(function(v,j){{
              h+='<div class="bldr-item">';
              h+=inp('Thumbnail URL',v.thumbnail,"updateItem("+idx+","+j+",'thumbnail',this.value)");
              h+=inp('Video URL',v.url,"updateItem("+idx+","+j+",'url',this.value)");
              h+=inp('Label',v.label,"updateItem("+idx+","+j+",'label',this.value)");
              h+='<button class="bldr-item-del" onclick="removeItem('+idx+','+j+')">✕</button></div>';
            }});
            h+='<button class="bldr-add-item" onclick="addItem('+idx+')">+ Add Video</button>';
          }}
          else if(s.type==='banner'){{
            h+=inp('Heading',s.heading,"updateField("+idx+",'heading',this.value)");
            h+=ta('Text',s.text,"updateField("+idx+",'text',this.value)");
            h+='<div style="display:flex;gap:6px">';
            h+=inp('BG Color',s.bg_color,"updateField("+idx+",'bg_color',this.value)");
            h+=inp('BG Image URL',s.image_url,"updateField("+idx+",'image_url',this.value)");
            h+='</div>';
          }}
          else if(s.type==='large_image'){{
            h+=inp('Image URL',s.image_url,"updateField("+idx+",'image_url',this.value)");
            h+=inp('Caption',s.caption,"updateField("+idx+",'caption',this.value)");
          }}
          else if(s.type==='description'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            h+=ta('Content',s.content,"updateField("+idx+",'content',this.value)");
          }}
          return h;
        }}
        /* ── Live Preview Renderer (mirrors Python _render_detail_sections) ── */
        function buildPreview(){{
          var out='';
          SEC.forEach(function(sec){{
            var t=sec.type;
            if(t==='highlights'){{
              var items='';(sec.items||[]).forEach(function(it){{
                items+='<div class="pds-hl-item"><span class="pds-hl-icon">'+esc(it.icon||'✅')+'</span><div><div class="pds-hl-title">'+esc(it.title||'')+'</div><div class="pds-hl-text">'+esc(it.text||'')+'</div></div></div>';
              }});
              out+='<div class="pds-section pds-highlights"><h2 class="pds-heading">'+esc(sec.title||'Key Benefits')+'</h2><div class="pds-hl-grid">'+items+'</div></div>';
            }}
            else if(t==='how_to_use'){{
              var steps='';(sec.steps||[]).forEach(function(st,i){{
                steps+='<div class="pds-step"><span class="pds-step-num">'+(i+1)+'</span><span class="pds-step-text">'+esc(st)+'</span></div>';
              }});
              out+='<div class="pds-section pds-how-to-use"><h2 class="pds-heading">'+esc(sec.title||'How to Use')+'</h2><div class="pds-steps">'+steps+'</div></div>';
            }}
            else if(t==='specifications'){{
              var rows='';(sec.items||[]).forEach(function(it){{
                rows+='<div class="pds-spec-row"><span class="pds-spec-label">'+esc(it.label||'')+'</span><span class="pds-spec-value">'+esc(it.value||'')+'</span></div>';
              }});
              out+='<div class="pds-section pds-specifications"><h2 class="pds-heading">'+esc(sec.title||'Specifications')+'</h2><div class="pds-spec-table">'+rows+'</div></div>';
            }}
            else if(t==='faq'){{
              var fq='';(sec.items||[]).forEach(function(it){{
                fq+='<details class="pds-faq-item"><summary class="pds-faq-q">'+esc(it.q||'')+'</summary><div class="pds-faq-a">'+esc(it.a||'')+'</div></details>';
              }});
              out+='<div class="pds-section pds-faq"><h2 class="pds-heading">'+esc(sec.title||'FAQ')+'</h2>'+fq+'</div>';
            }}
            else if(t==='gallery'){{
              var imgs='';(sec.images||[]).forEach(function(u){{if(u)imgs+='<img class="pds-gal-img" src="'+esc(u)+'" alt="">';}});
              out+='<div class="pds-section pds-gallery"><h2 class="pds-heading">'+esc(sec.title||'Gallery')+'</h2><div class="pds-gal-grid">'+imgs+'</div></div>';
            }}
            else if(t==='video'){{
              var u=sec.url||'';if(u){{
                var vid='';
                if(u.indexOf('youtube.com/watch')>-1){{var p=u.split('v=');vid=p[1]?p[1].split('&')[0]:'';}}
                else if(u.indexOf('youtu.be/')>-1){{var p2=u.split('youtu.be/');vid=p2[1]?p2[1].split('?')[0]:'';}}
                var em=vid?'<iframe class="pds-video-iframe" src="https://www.youtube.com/embed/'+esc(vid)+'" frameborder="0" allowfullscreen></iframe>':'<video class="pds-video-player" src="'+esc(u)+'" controls></video>';
                out+='<div class="pds-section pds-video"><h2 class="pds-heading">'+esc(sec.title||'Watch')+'</h2><div class="pds-video-wrap">'+em+'</div></div>';
              }}
            }}
            else if(t==='video_slider'){{
              var cards='';(sec.videos||[]).forEach(function(v){{
                var lb=v.label?'<span class="pds-vs-label">'+esc(v.label)+'</span>':'';
                cards+='<a class="pds-vs-card" href="'+esc(v.url||'')+'" target="_blank"><img class="pds-vs-thumb" src="'+esc(v.thumbnail||'')+'" alt="">'+lb+'<span class="pds-vs-play">▶</span></a>';
              }});
              out+='<div class="pds-section pds-video-slider"><h2 class="pds-heading">'+esc(sec.title||'Videos')+'</h2><div class="pds-vs-scroll">'+cards+'</div></div>';
            }}
            else if(t==='banner'){{
              var bg='';
              if(sec.image_url)bg='background-image:url('+esc(sec.image_url)+');background-size:cover;background-position:center;';
              else if(sec.bg_color)bg='background:'+esc(sec.bg_color)+';';
              out+='<div class="pds-section pds-banner" style="'+bg+'"><div class="pds-banner-content"><h2 class="pds-banner-heading">'+esc(sec.heading||'')+'</h2><p class="pds-banner-text">'+esc(sec.text||'')+'</p></div></div>';
            }}
            else if(t==='large_image'){{
              var u2=sec.image_url||'';if(u2){{
                var cap=sec.caption?'<p class="pds-li-caption">'+esc(sec.caption)+'</p>':'';
                out+='<div class="pds-section pds-large-image"><img class="pds-li-img" src="'+esc(u2)+'" alt="'+esc(sec.caption||'')+'">'+cap+'</div>';
              }}
            }}
            else if(t==='description'){{
              var c=sec.content||'';if(c){{
                var ps=c.split('\\n').filter(function(p){{return p.trim();}}).map(function(p){{return '<p>'+esc(p)+'</p>';}}).join('');
                out+='<div class="pds-section pds-description"><h2 class="pds-heading">'+esc(sec.title||'Details')+'</h2><div class="pds-desc-content">'+ps+'</div></div>';
              }}
            }}
          }});
          return out;
        }}
        var _pt;
        function SP(){{clearTimeout(_pt);_pt=setTimeout(updatePreview,200);}}
        function updatePreview(){{
          var f=document.getElementById('bldr-frame');
          var body=buildPreview();
          if(!body)body='<div style="display:flex;flex-direction:column;align-items:center;justify-content:center;height:60vh;color:#666;font-size:14px"><div style="font-size:48px;margin-bottom:12px;opacity:.4">📄</div>Add sections to see live preview</div>';
          f.srcdoc='<!DOCTYPE html><html><head><link rel="stylesheet" href="/static/styles.css?v=41"><style>body{{padding:20px;margin:0;background:var(--bg);}}</style></head><body>'+body+'</body></html>';
        }}
        function renderModules(){{
          document.getElementById('bldr-mod-grid').innerHTML=MODS.map(function(m){{
            return '<div class="bldr-mod" onclick="addSection(\\''+m.t+'\\')"><span class="bldr-mod-icon">'+m.ic+'</span><span class="bldr-mod-name">'+m.n+'</span></div>';
          }}).join('');
        }}
        function saveSections(){{
          document.getElementById('bldr-json').value=JSON.stringify(SEC);
          document.getElementById('bldr-form').submit();
        }}
        renderEditor();renderModules();updatePreview();
        </script>
        """
        return self.send_html(dashboard_view("Product Builder", content, "products", user, biz, businesses, qs))

    def handle_product_detail_save(self, conn: sqlite3.Connection, product_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0) if (data.get("biz_id") or "").isdigit() else 0
        biz = business_for_user(conn, user["id"], biz_id) if biz_id else self.primary_business(conn, user["id"])
        if not biz:
            return self.redirect("/dashboard/business/new")
        detail_json = data.get("detail_json") or "[]"
        conn.execute("UPDATE products SET detail_json=?, updated_at=datetime('now') WHERE id=? AND business_id=?",
                     (detail_json, product_id, biz["id"]))
        conn.commit()
        return self.redirect(f"/dashboard/products/{product_id}/detail?biz={biz['id']}")

    def handle_service_detail_builder(self, conn: sqlite3.Connection, service_id: str, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        service = row_to_dict(conn.execute("SELECT * FROM services WHERE id=? AND business_id=?", (service_id, biz["id"])).fetchone())
        if not service:
            return self.redirect(f"/dashboard/services?biz={biz['id']}")
        sections = json_loads(service.get("detail_json"), [])
        content = f"""
        <div class="bldr-wrap">
          <div class="bldr-toolbar">
            <div class="bldr-toolbar-l">
              <a href="/dashboard/services?biz={biz['id']}" class="bldr-back" title="Back to Services">←</a>
              <span class="bldr-title">📄 {h(service['name'])}</span>
              <span class="bldr-badge bldr-dirty" id="bldr-dirty">Unsaved</span>
              <span class="bldr-badge bldr-saved" id="bldr-saved">Saved ✓</span>
            </div>
            <div class="bldr-toolbar-r">
              <div class="bldr-devices">
                <button class="bldr-dev active" onclick="setDevice(this,'100%')" title="Desktop">🖥</button>
                <button class="bldr-dev" onclick="setDevice(this,'768px')" title="Tablet">📱</button>
                <button class="bldr-dev" onclick="setDevice(this,'375px')" title="Mobile">📲</button>
              </div>
              <button class="btn primary" style="font-size:12px;padding:6px 14px" onclick="saveSections()">💾 Save</button>
              <a href="/business/{h(biz['slug'])}/service/{service['id']}" target="_blank" class="btn ghost" style="font-size:12px;padding:6px 14px">↗ Live</a>
            </div>
          </div>
          <div class="bldr-split">
            <div class="bldr-editor" id="bldr-editor">
              <div id="bldr-sections"></div>
              <button class="bldr-add-trigger" id="bldr-add-btn" onclick="toggleModules()">+ Add Section</button>
              <div class="bldr-mod-panel" id="bldr-mod-panel" style="display:none">
                <div class="bldr-mod-grid" id="bldr-mod-grid"></div>
              </div>
            </div>
            <div class="bldr-preview-wrap">
              <div class="bldr-frame-box" id="bldr-frame-box">
                <iframe id="bldr-frame" class="bldr-iframe"></iframe>
              </div>
            </div>
          </div>
          <form id="bldr-form" method="post" action="/dashboard/services/{service['id']}/detail?biz={biz['id']}" style="display:none">
            <input type="hidden" name="biz_id" value="{biz['id']}">
            <textarea name="detail_json" id="bldr-json"></textarea>
          </form>
        </div>
        <script>
        var SEC={json_dumps(sections)};
        var COL={{}};
        var MODS=[
          {{t:'highlights',ic:'✅',n:'Key Highlights'}},{{t:'how_to_use',ic:'📋',n:'How It Works'}},
          {{t:'specifications',ic:'📊',n:'Details'}},{{t:'faq',ic:'❓',n:'FAQ'}},
          {{t:'gallery',ic:'🖼️',n:'Image Gallery'}},{{t:'video',ic:'🎬',n:'Video Embed'}},
          {{t:'video_slider',ic:'📱',n:'Video Slider'}},{{t:'banner',ic:'🎯',n:'Promo Banner'}},
          {{t:'large_image',ic:'🖼️',n:'Large Image'}},{{t:'description',ic:'📝',n:'Description'}}
        ];
        function esc(s){{return String(s).replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}}
        function inp(l,v,fn){{return '<label class="bldr-lbl">'+l+'<input class="bldr-inp" value="'+esc(v||'')+'" oninput="'+fn+';SP()"></label>';}}
        function ta(l,v,fn){{return '<label class="bldr-lbl">'+l+'<textarea class="bldr-ta" oninput="'+fn+';SP()">'+esc(v||'')+'</textarea></label>';}}
        function markDirty(){{document.getElementById('bldr-dirty').classList.add('show');document.getElementById('bldr-saved').classList.remove('show');}}
        function addSection(type){{
          var s={{type:type}};
          if(type==='highlights')s.title='Key Benefits',s.items=[{{icon:'✅',title:'',text:''}}];
          else if(type==='how_to_use')s.title='How It Works',s.steps=[''];
          else if(type==='specifications')s.title='Details',s.items=[{{label:'',value:''}}];
          else if(type==='faq')s.title='FAQ',s.items=[{{q:'',a:''}}];
          else if(type==='gallery')s.title='Gallery',s.images=[''];
          else if(type==='video')s.title='Watch',s.url='';
          else if(type==='video_slider')s.title='Videos',s.videos=[{{thumbnail:'',url:'',label:''}}];
          else if(type==='banner')s.heading='',s.text='',s.bg_color='#22c55e',s.image_url='';
          else if(type==='large_image')s.image_url='',s.caption='';
          else if(type==='description')s.title='Details',s.content='';
          SEC.push(s);markDirty();renderEditor();updatePreview();
          document.getElementById('bldr-mod-panel').style.display='none';
          setTimeout(function(){{var e=document.getElementById('bldr-editor');e.scrollTop=e.scrollHeight;}},50);
        }}
        function removeSection(i){{if(confirm('Delete?')){{SEC.splice(i,1);delete COL[i];markDirty();renderEditor();updatePreview();}}}}
        function moveSection(i,d){{var j=i+d;if(j<0||j>=SEC.length)return;var t=SEC[i];SEC[i]=SEC[j];SEC[j]=t;markDirty();renderEditor();updatePreview();}}
        function updateField(i,f,v){{SEC[i][f]=v;markDirty();}}
        function updateItem(i,j,f,v){{
          var s=SEC[i],k=s.type==='how_to_use'?'steps':s.type==='gallery'?'images':s.type==='video_slider'?'videos':'items';
          if(k==='steps'||k==='images')s[k][j]=v;else s[k][j][f]=v;markDirty();
        }}
        function addItem(i){{
          var s=SEC[i];
          if(s.type==='highlights')s.items.push({{icon:'✅',title:'',text:''}});
          else if(s.type==='how_to_use')s.steps.push('');
          else if(s.type==='specifications')s.items.push({{label:'',value:''}});
          else if(s.type==='faq')s.items.push({{q:'',a:''}});
          else if(s.type==='gallery')s.images.push('');
          else if(s.type==='video_slider')s.videos.push({{thumbnail:'',url:'',label:''}});
          markDirty();renderEditor();updatePreview();
        }}
        function removeItem(i,j){{
          var s=SEC[i],k=s.type==='how_to_use'?'steps':s.type==='gallery'?'images':s.type==='video_slider'?'videos':'items';
          s[k].splice(j,1);markDirty();renderEditor();updatePreview();
        }}
        function toggleCollapse(i){{COL[i]=!COL[i];renderEditor();}}
        function toggleModules(){{var p=document.getElementById('bldr-mod-panel');p.style.display=p.style.display==='none'?'block':'none';}}
        function setDevice(btn,w){{document.querySelectorAll('.bldr-dev').forEach(function(b){{b.classList.remove('active')}});btn.classList.add('active');document.getElementById('bldr-frame-box').style.maxWidth=w;}}
        function renderEditor(){{
          var el=document.getElementById('bldr-sections');
          if(!SEC.length){{el.innerHTML='<div class="bldr-empty"><span class="bldr-empty-icon">📄</span><div class="bldr-empty-text">No sections yet.<br>Click "+ Add Section" below.</div></div>';return;}}
          var h='';
          for(var i=0;i<SEC.length;i++){{
            var s=SEC[i],m=MODS.find(function(x){{return x.t===s.type;}}),ic=m?m.ic:'📦',nm=m?m.n:s.type,cl=COL[i];
            h+='<div class="bldr-card'+(cl?' collapsed':'')+'">';
            h+='<div class="bldr-card-head" onclick="toggleCollapse('+i+')">';
            h+='<span class="bldr-card-chevron">▼</span><span class="bldr-card-type">'+ic+'</span><span class="bldr-card-label">'+esc(nm)+'</span>';
            h+='<span class="bldr-card-actions" onclick="event.stopPropagation()">';
            if(i>0)h+='<button class="bldr-card-btn" onclick="moveSection('+i+',-1)" title="Up">▲</button>';
            if(i<SEC.length-1)h+='<button class="bldr-card-btn" onclick="moveSection('+i+',1)" title="Down">▼</button>';
            h+='<button class="bldr-card-btn del" onclick="removeSection('+i+')" title="Delete">✕</button>';
            h+='</span></div>';
            if(!cl)h+='<div class="bldr-card-body">'+renderForm(s,i)+'</div>';
            h+='</div>';
          }}
          el.innerHTML=h;
        }}
        function renderForm(s,idx){{
          var h='';
          if(s.type==='highlights'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            (s.items||[]).forEach(function(it,j){{
              h+='<div class="bldr-item"><div style="display:flex;gap:6px">';
              h+=inp('Icon',it.icon,"updateItem("+idx+","+j+",'icon',this.value)");
              h+=inp('Title',it.title,"updateItem("+idx+","+j+",'title',this.value)");
              h+='</div>'+inp('Text',it.text,"updateItem("+idx+","+j+",'text',this.value)");
              h+='<button class="bldr-item-del" onclick="removeItem('+idx+','+j+')">✕</button></div>';
            }});
            h+='<button class="bldr-add-item" onclick="addItem('+idx+')">+ Add Highlight</button>';
          }}
          else if(s.type==='how_to_use'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            (s.steps||[]).forEach(function(st,j){{
              h+='<div class="bldr-item" style="display:flex;align-items:center;gap:6px"><span class="bldr-step-num">'+(j+1)+'</span>';
              h+=inp('Step',st,"updateItem("+idx+","+j+",'',this.value)");
              h+='<button class="bldr-item-del" onclick="removeItem('+idx+','+j+')">✕</button></div>';
            }});
            h+='<button class="bldr-add-item" onclick="addItem('+idx+')">+ Add Step</button>';
          }}
          else if(s.type==='specifications'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            (s.items||[]).forEach(function(it,j){{
              h+='<div class="bldr-item" style="display:flex;gap:6px">';
              h+=inp('Label',it.label,"updateItem("+idx+","+j+",'label',this.value)");
              h+=inp('Value',it.value,"updateItem("+idx+","+j+",'value',this.value)");
              h+='<button class="bldr-item-del" onclick="removeItem('+idx+','+j+')">✕</button></div>';
            }});
            h+='<button class="bldr-add-item" onclick="addItem('+idx+')">+ Add Spec</button>';
          }}
          else if(s.type==='faq'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            (s.items||[]).forEach(function(it,j){{
              h+='<div class="bldr-item">';
              h+=inp('Question',it.q,"updateItem("+idx+","+j+",'q',this.value)");
              h+=ta('Answer',it.a,"updateItem("+idx+","+j+",'a',this.value)");
              h+='<button class="bldr-item-del" onclick="removeItem('+idx+','+j+')">✕</button></div>';
            }});
            h+='<button class="bldr-add-item" onclick="addItem('+idx+')">+ Add FAQ</button>';
          }}
          else if(s.type==='gallery'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            (s.images||[]).forEach(function(url,j){{
              h+='<div class="bldr-item" style="display:flex;gap:6px">';
              h+=inp('Image URL',url,"updateItem("+idx+","+j+",'',this.value)");
              h+='<button class="bldr-item-del" onclick="removeItem('+idx+','+j+')">✕</button></div>';
            }});
            h+='<button class="bldr-add-item" onclick="addItem('+idx+')">+ Add Image</button>';
          }}
          else if(s.type==='video'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            h+=inp('YouTube / Video URL',s.url,"updateField("+idx+",'url',this.value)");
          }}
          else if(s.type==='video_slider'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            (s.videos||[]).forEach(function(v,j){{
              h+='<div class="bldr-item">';
              h+=inp('Thumbnail URL',v.thumbnail,"updateItem("+idx+","+j+",'thumbnail',this.value)");
              h+=inp('Video URL',v.url,"updateItem("+idx+","+j+",'url',this.value)");
              h+=inp('Label',v.label,"updateItem("+idx+","+j+",'label',this.value)");
              h+='<button class="bldr-item-del" onclick="removeItem('+idx+','+j+')">✕</button></div>';
            }});
            h+='<button class="bldr-add-item" onclick="addItem('+idx+')">+ Add Video</button>';
          }}
          else if(s.type==='banner'){{
            h+=inp('Heading',s.heading,"updateField("+idx+",'heading',this.value)");
            h+=ta('Text',s.text,"updateField("+idx+",'text',this.value)");
            h+='<div style="display:flex;gap:6px">';
            h+=inp('BG Color',s.bg_color,"updateField("+idx+",'bg_color',this.value)");
            h+=inp('BG Image URL',s.image_url,"updateField("+idx+",'image_url',this.value)");
            h+='</div>';
          }}
          else if(s.type==='large_image'){{
            h+=inp('Image URL',s.image_url,"updateField("+idx+",'image_url',this.value)");
            h+=inp('Caption',s.caption,"updateField("+idx+",'caption',this.value)");
          }}
          else if(s.type==='description'){{
            h+=inp('Section Title',s.title,"updateField("+idx+",'title',this.value)");
            h+=ta('Content',s.content,"updateField("+idx+",'content',this.value)");
          }}
          return h;
        }}
        function buildPreview(){{
          var out='';
          SEC.forEach(function(sec){{
            var t=sec.type;
            if(t==='highlights'){{
              var items='';(sec.items||[]).forEach(function(it){{
                items+='<div class="pds-hl-item"><span class="pds-hl-icon">'+esc(it.icon||'✅')+'</span><div><div class="pds-hl-title">'+esc(it.title||'')+'</div><div class="pds-hl-text">'+esc(it.text||'')+'</div></div></div>';
              }});
              out+='<div class="pds-section pds-highlights"><h2 class="pds-heading">'+esc(sec.title||'Key Benefits')+'</h2><div class="pds-hl-grid">'+items+'</div></div>';
            }}
            else if(t==='how_to_use'){{
              var steps='';(sec.steps||[]).forEach(function(st,i){{
                steps+='<div class="pds-step"><span class="pds-step-num">'+(i+1)+'</span><span class="pds-step-text">'+esc(st)+'</span></div>';
              }});
              out+='<div class="pds-section pds-how-to-use"><h2 class="pds-heading">'+esc(sec.title||'How to Use')+'</h2><div class="pds-steps">'+steps+'</div></div>';
            }}
            else if(t==='specifications'){{
              var rows='';(sec.items||[]).forEach(function(it){{
                rows+='<div class="pds-spec-row"><span class="pds-spec-label">'+esc(it.label||'')+'</span><span class="pds-spec-value">'+esc(it.value||'')+'</span></div>';
              }});
              out+='<div class="pds-section pds-specifications"><h2 class="pds-heading">'+esc(sec.title||'Specifications')+'</h2><div class="pds-spec-table">'+rows+'</div></div>';
            }}
            else if(t==='faq'){{
              var fq='';(sec.items||[]).forEach(function(it){{
                fq+='<details class="pds-faq-item"><summary class="pds-faq-q">'+esc(it.q||'')+'</summary><div class="pds-faq-a">'+esc(it.a||'')+'</div></details>';
              }});
              out+='<div class="pds-section pds-faq"><h2 class="pds-heading">'+esc(sec.title||'FAQ')+'</h2>'+fq+'</div>';
            }}
            else if(t==='gallery'){{
              var imgs='';(sec.images||[]).forEach(function(u){{if(u)imgs+='<img class="pds-gal-img" src="'+esc(u)+'" alt="">';}});
              out+='<div class="pds-section pds-gallery"><h2 class="pds-heading">'+esc(sec.title||'Gallery')+'</h2><div class="pds-gal-grid">'+imgs+'</div></div>';
            }}
            else if(t==='video'){{
              var u=sec.url||'';if(u){{
                var vid='';
                if(u.indexOf('youtube.com/watch')>-1){{var p=u.split('v=');vid=p[1]?p[1].split('&')[0]:'';}}
                else if(u.indexOf('youtu.be/')>-1){{var p2=u.split('youtu.be/');vid=p2[1]?p2[1].split('?')[0]:'';}}
                var em=vid?'<iframe class="pds-video-iframe" src="https://www.youtube.com/embed/'+esc(vid)+'" frameborder="0" allowfullscreen></iframe>':'<video class="pds-video-player" src="'+esc(u)+'" controls></video>';
                out+='<div class="pds-section pds-video"><h2 class="pds-heading">'+esc(sec.title||'Watch')+'</h2><div class="pds-video-wrap">'+em+'</div></div>';
              }}
            }}
            else if(t==='video_slider'){{
              var cards='';(sec.videos||[]).forEach(function(v){{
                var lb=v.label?'<span class="pds-vs-label">'+esc(v.label)+'</span>':'';
                cards+='<a class="pds-vs-card" href="'+esc(v.url||'')+'" target="_blank"><img class="pds-vs-thumb" src="'+esc(v.thumbnail||'')+'" alt="">'+lb+'<span class="pds-vs-play">▶</span></a>';
              }});
              out+='<div class="pds-section pds-video-slider"><h2 class="pds-heading">'+esc(sec.title||'Videos')+'</h2><div class="pds-vs-scroll">'+cards+'</div></div>';
            }}
            else if(t==='banner'){{
              var bg='';
              if(sec.image_url)bg='background-image:url('+esc(sec.image_url)+');background-size:cover;background-position:center;';
              else if(sec.bg_color)bg='background:'+esc(sec.bg_color)+';';
              out+='<div class="pds-section pds-banner" style="'+bg+'"><div class="pds-banner-content"><h2 class="pds-banner-heading">'+esc(sec.heading||'')+'</h2><p class="pds-banner-text">'+esc(sec.text||'')+'</p></div></div>';
            }}
            else if(t==='large_image'){{
              var u2=sec.image_url||'';if(u2){{
                var cap=sec.caption?'<p class="pds-li-caption">'+esc(sec.caption)+'</p>':'';
                out+='<div class="pds-section pds-large-image"><img class="pds-li-img" src="'+esc(u2)+'" alt="'+esc(sec.caption||'')+'">'+cap+'</div>';
              }}
            }}
            else if(t==='description'){{
              var c=sec.content||'';if(c){{
                var ps=c.split('\\n').filter(function(p){{return p.trim();}}).map(function(p){{return '<p>'+esc(p)+'</p>';}}).join('');
                out+='<div class="pds-section pds-description"><h2 class="pds-heading">'+esc(sec.title||'Details')+'</h2><div class="pds-desc-content">'+ps+'</div></div>';
              }}
            }}
          }});
          return out;
        }}
        var _pt;
        function SP(){{clearTimeout(_pt);_pt=setTimeout(updatePreview,200);}}
        function updatePreview(){{
          var f=document.getElementById('bldr-frame');
          var body=buildPreview();
          if(!body)body='<div style="display:flex;flex-direction:column;align-items:center;justify-content:center;height:60vh;color:#666;font-size:14px"><div style="font-size:48px;margin-bottom:12px;opacity:.4">📄</div>Add sections to see live preview</div>';
          f.srcdoc='<!DOCTYPE html><html><head><link rel="stylesheet" href="/static/styles.css?v=41"><style>body{{padding:20px;margin:0;background:var(--bg);}}</style></head><body>'+body+'</body></html>';
        }}
        function renderModules(){{
          document.getElementById('bldr-mod-grid').innerHTML=MODS.map(function(m){{
            return '<div class="bldr-mod" onclick="addSection(\\''+m.t+'\\')"><span class="bldr-mod-icon">'+m.ic+'</span><span class="bldr-mod-name">'+m.n+'</span></div>';
          }}).join('');
        }}
        function saveSections(){{
          document.getElementById('bldr-json').value=JSON.stringify(SEC);
          document.getElementById('bldr-form').submit();
        }}
        renderEditor();renderModules();updatePreview();
        </script>
        """
        return self.send_html(dashboard_view("Service Builder", content, "services", user, biz, businesses, qs))

    def handle_service_detail_save(self, conn: sqlite3.Connection, service_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0) if (data.get("biz_id") or "").isdigit() else 0
        biz = business_for_user(conn, user["id"], biz_id) if biz_id else self.primary_business(conn, user["id"])
        if not biz:
            return self.redirect("/dashboard/business/new")
        detail_json = data.get("detail_json") or "[]"
        conn.execute("UPDATE services SET detail_json=?, updated_at=datetime('now') WHERE id=? AND business_id=?",
                     (detail_json, service_id, biz["id"]))
        conn.commit()
        return self.redirect(f"/dashboard/services/{service_id}/detail?biz={biz['id']}")

    def handle_services(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")

        # Check if editing a specific service
        edit_id = qs.get("edit", [None])[0] if "edit" in qs else None
        edit_service = None
        if edit_id:
            edit_service = row_to_dict(conn.execute("SELECT * FROM services WHERE id = ? AND business_id = ?", (edit_id, biz["id"])).fetchone())

        services = rows_to_dicts(conn.execute("SELECT * FROM services WHERE business_id = ? ORDER BY created_at DESC", (biz["id"],)).fetchall())
        cards = ""
        for s in services:
            active_badge = "<span class='status-badge confirmed'>Active</span>" if s['is_active'] else "<span class='status-badge cancelled'>Inactive</span>"
            svc_img = f"<img src='{h(s['image_url'])}' alt='{h(s['name'])}' class='dash-item-card-img' />" if s.get("image_url") else "<div style='height:80px; background:var(--surface2); display:flex; align-items:center; justify-content:center; font-size:32px'>🔧</div>"
            cards += f"""
            <div class="dash-item-card">
              {svc_img}
              <div class="dash-item-card-body">
                <div class="dash-item-card-name">{h(s['name'])}</div>
                <div style="display:flex; align-items:center; gap:8px; margin-bottom:4px">
                  <span class="dash-item-card-price">{money_inr(s['price_paise'])}</span>
                  <span style="font-size:12px; color:var(--muted)">· {h(str(s['duration_minutes']))} min</span>
                </div>
                <div class="dash-item-card-desc">{h(s.get('description') or '')}</div>
                <div class="dash-item-card-footer">
                  {active_badge}
                </div>
                <div style="display:flex; gap:6px; margin-top:8px; border-top:1px solid var(--border); padding-top:8px">
                  <a href="/dashboard/services?biz={biz['id']}&edit={s['id']}" class="btn ghost" style="font-size:12px; padding:4px 10px">✏️ Edit</a>
                  <a href="/dashboard/services/{s['id']}/detail?biz={biz['id']}" class="btn ghost" style="font-size:12px; padding:4px 10px">📄 Page</a>
                  <form method="post" action="/dashboard/services/{s['id']}/toggle" style="margin:0">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <button class="btn ghost" style="font-size:12px; padding:4px 10px" type="submit">{'🔴 Deactivate' if s['is_active'] else '🟢 Activate'}</button>
                  </form>
                  <form method="post" action="/dashboard/services/{s['id']}/delete" style="margin:0" onsubmit="return confirm('Delete this service?')">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <button class="btn ghost" style="font-size:12px; padding:4px 10px; color:#ef4444" type="submit">🗑️ Delete</button>
                  </form>
                </div>
              </div>
            </div>
            """
        if not cards:
            cards = """
            <div class="empty-state" style="grid-column: 1 / -1">
              <span class="empty-state-icon">🛠️</span>
              <div class="empty-state-title">No services yet</div>
              <div class="empty-state-desc">Add your first service to let customers book appointments and sessions with you.</div>
            </div>
            """

        # Form: either edit existing or add new
        if edit_service:
            form_title = f"✏️ Edit Service — {h(edit_service['name'])}"
            form_action = f"/dashboard/services/{edit_service['id']}/edit"
            s = edit_service
            cancel_link = f'<a href="/dashboard/services?biz={biz["id"]}" class="btn ghost" style="margin-left:8px">Cancel</a>'
            submit_label = "Save Changes"
        else:
            form_title = "➕ Add New Service"
            form_action = "/dashboard/services"
            s = {}
            cancel_link = ""
            submit_label = "Add Service"

        content = f"""
        <div class="page-header">
          <div>
            <div class="page-header-title">Services</div>
            <div class="page-header-desc">Manage your service offerings ({len(services)} services)</div>
          </div>
        </div>
        <div class="add-form-card">
          <div class="h3">{form_title}</div>
          <form method="post" action="{form_action}">
            <input type="hidden" name="biz_id" value="{biz['id']}">
            <div class="form-row">
              <div style="flex:2"><label>Service Name *<input name="name" required placeholder="e.g. Deep Tissue Massage, Website Design, etc." value="{h(s.get('name') or '')}"></label></div>
              <div style="flex:1"><label>Price (₹) *<input name="price" required placeholder="1499" value="{int(s['price_paise'] / 100) if s.get('price_paise') and s['price_paise'] % 100 == 0 else (s['price_paise'] / 100 if s.get('price_paise') else '')}"></label></div>
            </div>
            <label>Description<textarea name="description" placeholder="Describe what this service includes — what the customer gets, what to expect, any prerequisites, etc." style="min-height:80px">{h(s.get('description') or '')}</textarea></label>
            <div class="form-row">
              <div style="flex:1"><label>Duration (minutes)<input name="duration" placeholder="60" value="{h(str(s.get('duration_minutes') or '60'))}"></label></div>
              <div style="flex:2"><label>Image URL<input name="image_url" placeholder="https://... (optional service image)" value="{h(s.get('image_url') or '')}"></label></div>
            </div>
            <div style="display:flex; align-items:center; gap:8px; margin-top:12px">
              <button class="btn primary" type="submit">{submit_label}</button>
              {cancel_link}
            </div>
          </form>
        </div>
        <div class="dash-card-grid">{cards}</div>
        """
        return self.send_html(dashboard_view("Services", content, "services", user, biz, businesses, qs))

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
            INSERT INTO services (business_id, name, slug, description, duration_minutes, price_paise, image_url)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (biz["id"], name, slug, data.get("description"), duration, price, data.get("image_url") or None),
        )
        conn.commit()
        return self.redirect(f"/dashboard/services?biz={biz['id']}")

    def handle_service_edit(self, conn: sqlite3.Connection, service_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0) if (data.get("biz_id") or "").isdigit() else 0
        biz = business_for_user(conn, user["id"], biz_id) if biz_id else self.primary_business(conn, user["id"])
        if not biz:
            return self.redirect("/dashboard/business/new")
        service = conn.execute("SELECT * FROM services WHERE id = ? AND business_id = ?", (service_id, biz["id"])).fetchone()
        if not service:
            return self.redirect(f"/dashboard/services?biz={biz['id']}")
        name = (data.get("name") or "").strip()
        price = int(float(data.get("price") or 0) * 100)
        duration = int(data.get("duration") or 60)
        conn.execute(
            """
            UPDATE services SET name=?, description=?, price_paise=?, duration_minutes=?, image_url=?, updated_at=datetime('now')
            WHERE id=? AND business_id=?
            """,
            (name, data.get("description") or None, price, duration, data.get("image_url") or None, service_id, biz["id"]),
        )
        conn.commit()
        return self.redirect(f"/dashboard/services?biz={biz['id']}")

    def handle_service_toggle(self, conn: sqlite3.Connection, service_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0) if (data.get("biz_id") or "").isdigit() else 0
        biz = business_for_user(conn, user["id"], biz_id) if biz_id else self.primary_business(conn, user["id"])
        if not biz:
            return self.redirect("/dashboard/business/new")
        conn.execute("UPDATE services SET is_active = CASE WHEN is_active=1 THEN 0 ELSE 1 END WHERE id=? AND business_id=?", (service_id, biz["id"]))
        conn.commit()
        return self.redirect(f"/dashboard/services?biz={biz['id']}")

    def handle_service_delete(self, conn: sqlite3.Connection, service_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0) if (data.get("biz_id") or "").isdigit() else 0
        biz = business_for_user(conn, user["id"], biz_id) if biz_id else self.primary_business(conn, user["id"])
        if not biz:
            return self.redirect("/dashboard/business/new")
        conn.execute("DELETE FROM services WHERE id=? AND business_id=?", (service_id, biz["id"]))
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
        team = team_for_business(conn, biz["id"])
        members_html = ""
        for member in team:
            label = member.get("display_name") or member.get("phone") or "Member"
            role = member.get("team_role") or "staff"
            role_badge = "<span class='status-badge confirmed'>Owner</span>" if role == "owner" else "<span class='status-badge shipped'>Staff</span>"
            members_html += f"""
            <div class="order-card" style="display:flex; align-items:center; gap:16px; padding:14px 18px">
              <div style="width:40px; height:40px; border-radius:10px; background:var(--surface2); display:flex; align-items:center; justify-content:center; font-size:18px">👤</div>
              <div style="flex:1">
                <div style="font-weight:600; font-size:15px">{h(label)}</div>
                <div style="font-size:12px; color:var(--muted)">📞 {h(member.get('phone') or 'N/A')}</div>
              </div>
              {role_badge}
            </div>
            """
        if not members_html:
            members_html = """
            <div class="empty-state">
              <span class="empty-state-icon">👥</span>
              <div class="empty-state-title">No team members</div>
              <div class="empty-state-desc">Invite staff members to help manage your business.</div>
            </div>
            """
        can_invite = biz.get("membership_role") == "owner"
        notice = ""
        if qs.get("success"):
            notice = flash_banner("success", "Team member invited successfully.")
        if qs.get("error"):
            notice = flash_banner("danger", "Unable to invite that member.")
        invite_form = ""
        if can_invite:
            invite_form = f"""
            <div class="add-form-card">
              <div class="h3">➕ Invite Staff Member</div>
              <form method="post" action="/dashboard/team">
                <input type="hidden" name="biz_id" value="{biz['id']}">
                <div class="form-row">
                  <div><label>Full name<input name="name" placeholder="e.g. Rahul Sharma"></label></div>
                  <div><label>Phone number<input name="phone" required placeholder="9876543210"></label></div>
                </div>
                <button class="btn primary" type="submit">Invite Staff</button>
              </form>
            </div>
            """
        content = f"""
        <div class="page-header">
          <div>
            <div class="page-header-title">Team</div>
            <div class="page-header-desc">Manage your team members ({len(team)} members)</div>
          </div>
        </div>
        {notice}
        {invite_form}
        <div style="display:flex; flex-direction:column; gap:8px">{members_html}</div>
        """
        return self.send_html(dashboard_view("Team", content, "team", user, biz, businesses, qs))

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

    def handle_profile_editor(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        products = rows_to_dicts(conn.execute("SELECT id FROM products WHERE business_id = ? AND is_active = 1", (biz["id"],)).fetchall())
        services = rows_to_dicts(conn.execute("SELECT id FROM services WHERE business_id = ? AND is_active = 1", (biz["id"],)).fetchall())
        reviews = conn.execute("SELECT COUNT(*) as c FROM reviews WHERE business_id = ? AND status='approved'", (biz["id"],)).fetchone()["c"]
        photos = json_loads(biz.get("photos_json"), [])
        faqs = conn.execute("SELECT COUNT(*) as c FROM business_faqs WHERE business_id = ?", (biz["id"],)).fetchone()["c"]
        biz_template = biz.get('template_id') or 'starter'
        biz_theme = biz.get('theme') or 'default'
        sections = json_loads(biz.get('profile_sections_json'), None)
        if not sections:
            sections = default_profile_sections(bool(products), bool(services), bool(reviews), bool(photos), bool(faqs), template_id=biz_template)
        type_meta = {
            'hero': ('🖼️', 'Hero Banner', 'Cover image slider'),
            'products_catalog': ('🛍️', 'Products', 'Full product grid with search & cart'),
            'services_catalog': ('🛠️', 'Services', 'Service cards with booking'),
            'reviews_showcase': ('⭐', 'Reviews', 'Customer testimonials carousel'),
            'trust_banner': ('🛡️', 'Trust Section', 'Verified badges, stats, features'),
            'about': ('ℹ️', 'About Us', 'Description, location, hours, contact'),
            'gallery': ('📷', 'Gallery', 'Photo grid'),
            'faq': ('❓', 'FAQ', 'Frequently asked questions accordion'),
            'featured_products': ('🌟', 'Featured Products', 'Highlighted product scroll'),
            'cta_banner': ('📢', 'Call to Action', 'Full-width CTA with button'),
            'custom_text': ('📝', 'Custom Text', 'Free-form text block'),
            'video': ('🎬', 'Video', 'YouTube or video embed'),
            'offers': ('🏷️', 'Offers', 'Deals, discounts, promo codes'),
            'discover': ('🔍', 'Discover', 'Content highlight cards'),
            'features': ('⚡', 'Features', 'Icon + title + text grid'),
            'stats': ('📊', 'Stats', 'Number counters strip'),
            'testimonial_highlight': ('💬', 'Testimonial', 'Large single review quote'),
            'hours_location': ('📍', 'Hours & Location', 'Business hours, address, map link'),
        }
        n_secs = len(sections)
        section_rows = ""
        for i, sec in enumerate(sections):
            st = sec['type']
            icon, label, desc = type_meta.get(st, ('📦', st, ''))
            enabled = sec.get('enabled', True)
            is_hero = (st == 'hero')
            section_rows += f"""
            <div class="pe-row{'  pe-disabled' if not enabled else ''}" draggable="true" data-idx="{i}">
              <div class="pe-num">{i+1}</div>
              <div class="pe-drag" title="Drag to reorder">☰</div>
              <div class="pe-icon">{icon}</div>
              <div class="pe-info">
                <div class="pe-label">{h(label)}</div>
                <div class="pe-desc muted">{h(desc)}</div>
              </div>
              <div class="pe-actions">
                <button class="pe-act-btn" onclick="moveSection({i},-1)" title="Move up" {'disabled' if i == 0 else ''}>▲</button>
                <button class="pe-act-btn" onclick="moveSection({i},1)" title="Move down" {'disabled' if i == n_secs - 1 else ''}>▼</button>
                <label class="pe-toggle">
                  <input type="checkbox" {'checked' if enabled else ''} onchange="toggleSection({i}, this.checked)">
                  <span class="pe-toggle-slider"></span>
                </label>
                <button class="pe-act-btn" onclick="editSection({i})" title="Edit">✏️</button>
              </div>
              <button class="pe-remove-btn" onclick="removeSection({i})" title="Remove section"{' disabled' if is_hero else ''}>×</button>
            </div>"""
        # All addable types
        addable_types = [
            ('hero', '🖼️', 'Hero Banner'),
            ('products_catalog', '🛍️', 'Products Catalog'),
            ('services_catalog', '🛠️', 'Services Catalog'),
            ('featured_products', '🌟', 'Featured Products'),
            ('offers', '🏷️', 'Offers & Deals'),
            ('discover', '🔍', 'Discover Cards'),
            ('features', '⚡', 'Features Grid'),
            ('stats', '📊', 'Stats Strip'),
            ('reviews_showcase', '⭐', 'Reviews'),
            ('testimonial_highlight', '💬', 'Testimonial Quote'),
            ('trust_banner', '🛡️', 'Trust Section'),
            ('about', 'ℹ️', 'About Us'),
            ('gallery', '📷', 'Gallery'),
            ('hours_location', '📍', 'Hours & Location'),
            ('faq', '❓', 'FAQ'),
            ('cta_banner', '📢', 'Call to Action'),
            ('custom_text', '📝', 'Custom Text'),
            ('video', '🎬', 'Video'),
        ]
        # Module library cards
        module_cards = ""
        for t, ic, lb in addable_types:
            _, _, desc_t = type_meta.get(t, ('', '', ''))
            module_cards += f"""<button class="pe-module-card" onclick="addModule('{t}')"><span class="pe-module-icon">{ic}</span><span class="pe-module-name">{lb}</span><span class="pe-module-desc">{h(desc_t)}</span></button>"""

        success = '&success=1' in self.path or 'success=1' in self.path
        biz_slug = h(biz['slug'])
        tpl_name = TEMPLATES.get(biz_template, {}).get('name', 'Starter')
        theme_name = THEMES.get(biz_theme, {}).get('name', 'Default')
        success_html = flash_banner("success", f'Sections saved! <a href="/business/{biz_slug}" target="_blank">View store →</a>') if success else ''
        content = f"""
        {success_html}
        <div class="bldr-wrap">
          <div class="bldr-toolbar">
            <div class="bldr-toolbar-l">
              <a href="/dashboard?biz={biz['id']}" class="bldr-back" title="Dashboard">←</a>
              <span class="bldr-title">🧩 Page Builder</span>
              <span style="font-size:10px;color:var(--muted)">{h(tpl_name)} · {h(theme_name)}</span>
              <span class="bldr-badge bldr-dirty" id="bldr-dirty">Unsaved</span>
              <span class="bldr-badge bldr-saved" id="bldr-saved">Saved ✓</span>
            </div>
            <div class="bldr-toolbar-r">
              <div class="bldr-devices">
                <button class="bldr-dev active" onclick="setDevice(this,'100%')" title="Desktop">🖥</button>
                <button class="bldr-dev" onclick="setDevice(this,'768px')" title="Tablet">📱</button>
                <button class="bldr-dev" onclick="setDevice(this,'375px')" title="Mobile">📲</button>
              </div>
              <button class="btn primary" style="font-size:12px;padding:6px 14px" onclick="saveSections()" id="pe-save-btn">💾 Save</button>
              <button class="btn ghost" style="font-size:12px;padding:6px 14px" onclick="resetDefaults()">↩️ Reset</button>
              <a href="/dashboard/templates?biz={biz['id']}" class="btn ghost" style="font-size:12px;padding:6px 14px">🎨 Themes</a>
              <a href="/business/{biz_slug}" target="_blank" class="btn ghost" style="font-size:12px;padding:6px 14px">↗ Live</a>
            </div>
          </div>
          <div class="bldr-split">
            <div class="bldr-editor" id="bldr-editor">
              <div class="pe-section-list" id="pe-section-list">
                {section_rows}
              </div>
              <div style="padding:8px;border-top:1px solid var(--border);margin-top:4px">
                <div style="font-size:11px;font-weight:700;color:var(--muted);margin-bottom:6px;text-transform:uppercase;letter-spacing:.4px">Add Sections</div>
                <div class="pe-module-grid-v2">
                  {module_cards}
                </div>
              </div>
              <div class="pe-edit-panel card padded" id="pe-edit-panel" style="display:none;margin:8px">
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
                  <div style="font-size:14px;font-weight:700" id="pe-edit-title">Edit Section</div>
                  <button class="bldr-card-btn" onclick="closeEditPanel()" title="Close">✕</button>
                </div>
                <div id="pe-edit-fields"></div>
              </div>
            </div>
            <div class="bldr-preview-wrap">
              <div class="bldr-frame-box" id="bldr-frame-box">
                <iframe id="bldr-frame" class="bldr-iframe" src="/business/{biz_slug}"></iframe>
              </div>
            </div>
          </div>
        </div>
        <script>
        var SECTIONS = {json.dumps(sections, ensure_ascii=False)};
        var BIZ_ID = {biz['id']};
        var SEC_VARIANTS = {json.dumps({k: [[v[0], v[1], v[2]] for v in vs] for k, vs in SECTION_VARIANTS.items()}, ensure_ascii=False)};
        function markDirty() {{ document.getElementById('pe-save-btn').textContent = '💾 Save *'; document.getElementById('bldr-dirty').classList.add('show'); document.getElementById('bldr-saved').classList.remove('show'); }}
        function setDevice(btn,w) {{ document.querySelectorAll('.bldr-dev').forEach(function(b){{b.classList.remove('active')}});btn.classList.add('active');document.getElementById('bldr-frame-box').style.maxWidth=w; }}
        function toggleSection(idx, val) {{ SECTIONS[idx].enabled = val; markDirty(); }}
        function moveSection(idx, dir) {{
          var newIdx = idx + dir;
          if (newIdx < 0 || newIdx >= SECTIONS.length) return;
          var item = SECTIONS.splice(idx, 1)[0];
          SECTIONS.splice(newIdx, 0, item);
          markDirty();
          refreshList();
        }}
        function removeSection(idx) {{
          if (!confirm('Remove this section?')) return;
          SECTIONS.splice(idx, 1);
          markDirty();
          refreshList();
        }}
        function addModule(t) {{
          var id = t + '-' + Date.now();
          SECTIONS.push({{id: id, type: t, enabled: true, props: {{}}}});
          markDirty();
          refreshList();
          // Scroll to bottom of list
          var list = document.getElementById('pe-section-list');
          setTimeout(function() {{ list.lastElementChild && list.lastElementChild.scrollIntoView({{behavior:'smooth'}}); }}, 100);
        }}
        function selectVariant(idx, vid) {{
          SECTIONS[idx].props = SECTIONS[idx].props || {{}};
          SECTIONS[idx].props.variant = vid;
          markDirty();
          // Update active state in picker
          document.querySelectorAll('.pe-variant-opt').forEach(function(b) {{
            b.classList.toggle('active', b.dataset.vid === vid);
          }});
        }}
        function editSection(idx) {{
          var sec = SECTIONS[idx];
          var p = sec.props || {{}};
          var panel = document.getElementById('pe-edit-panel');
          var fields = document.getElementById('pe-edit-fields');
          document.getElementById('pe-edit-title').textContent = 'Edit: ' + sec.type;
          var html = '<input type="hidden" id="pe-edit-idx" value="' + idx + '">';
          // Variant picker
          var variants = SEC_VARIANTS[sec.type] || [];
          if (variants.length > 0) {{
            var curVar = p.variant || variants[0][0];
            html += '<div class="pe-variant-label">Layout Style</div><div class="pe-variant-grid">';
            for (var vi = 0; vi < variants.length; vi++) {{
              var vr = variants[vi];
              var isAct = curVar === vr[0];
              html += '<button type="button" class="pe-variant-opt' + (isAct ? ' active' : '') + '" data-vid="' + vr[0] + '" onclick="selectVariant(' + idx + ',&#39;' + vr[0] + '&#39;)">';
              html += '<div class="pe-vw pe-vw-' + vr[2] + '"></div>';
              html += '<div class="pe-variant-name">' + vr[1] + '</div></button>';
            }}
            html += '</div>';
          }}
          if (sec.type === 'cta_banner') {{
            html += '<label>Heading<input id="pe-f-heading" value="' + esc(p.heading||'Ready to get started?') + '"></label>';
            html += '<label>Subtext<input id="pe-f-subtext" value="' + esc(p.subtext||'') + '"></label>';
            html += '<label>Button Text<input id="pe-f-button_text" value="' + esc(p.button_text||'Get in Touch') + '"></label>';
            html += '<label>Button Link<input id="pe-f-button_href" value="' + esc(p.button_href||'#contact') + '"></label>';
          }} else if (sec.type === 'custom_text') {{
            html += '<label>Title<input id="pe-f-title" value="' + esc(p.title||'') + '"></label>';
            html += '<label>Text<textarea id="pe-f-text" rows="4">' + esc(p.text||'') + '</textarea></label>';
          }} else if (sec.type === 'video') {{
            html += '<label>Title<input id="pe-f-title" value="' + esc(p.title||'') + '"></label>';
            html += '<label>Video URL<input id="pe-f-url" value="' + esc(p.url||'') + '"></label>';
          }} else if (sec.type === 'features') {{
            html += '<label>Title<input id="pe-f-title" value="' + esc(p.title||'Why Choose Us') + '"></label>';
          }} else if (sec.type === 'hours_location') {{
            html += '<label>Title<input id="pe-f-title" value="' + esc(p.title||'Visit Us') + '"></label>';
          }} else if (sec.type === 'stats') {{
            html += '<p style="color:var(--muted);font-size:13px">Stats are auto-generated from your business data.</p>';
          }} else {{
            html += '<label>Section Title<input id="pe-f-title" value="' + esc(p.title||'') + '"></label>';
          }}
          html += '<button class="store-btn store-btn-primary store-btn-sm" style="margin-top:12px" onclick="saveEditPanel()">Apply</button>';
          fields.innerHTML = html;
          panel.style.display = 'block';
          panel.scrollIntoView({{behavior:'smooth'}});
        }}
        function esc(s) {{ return String(s).replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }}
        function closeEditPanel() {{ document.getElementById('pe-edit-panel').style.display = 'none'; }}
        function saveEditPanel() {{
          var idx = parseInt(document.getElementById('pe-edit-idx').value);
          var sec = SECTIONS[idx];
          sec.props = sec.props || {{}};
          // Preserve variant selection
          var varBtns = document.querySelectorAll('.pe-variant-opt.active');
          if (varBtns.length) sec.props.variant = varBtns[0].dataset.vid;
          document.querySelectorAll('#pe-edit-fields [id^="pe-f-"]').forEach(function(el) {{
            var key = el.id.replace('pe-f-', '');
            sec.props[key] = el.tagName === 'TEXTAREA' ? el.value : el.value;
          }});
          closeEditPanel();
          markDirty();
        }}
        function resetDefaults() {{
          if (!confirm('Reset all sections to template defaults? Your customizations will be lost.')) return;
          SECTIONS = null;
          saveSections();
        }}
        function saveSections() {{
          var body = 'biz_id=' + BIZ_ID + '&sections_json=' + encodeURIComponent(SECTIONS ? JSON.stringify(SECTIONS) : '');
          fetch('/dashboard/profile', {{method: 'POST', headers: {{'Content-Type': 'application/x-www-form-urlencoded'}}, body: body}})
            .then(function(r) {{
              document.getElementById('pe-save-btn').textContent = '💾 Save';
              document.getElementById('bldr-dirty').classList.remove('show');
              document.getElementById('bldr-saved').classList.add('show');
              setTimeout(function(){{ document.getElementById('bldr-saved').classList.remove('show'); }}, 2000);
              var f = document.getElementById('bldr-frame'); if(f) f.src = f.src;
            }});
        }}
        var TYPE_META = {json.dumps({k: [v[0], v[1], v[2]] for k, v in type_meta.items()}, ensure_ascii=False)};
        function refreshList() {{
          var list = document.getElementById('pe-section-list');
          var html = '';
          for (var i = 0; i < SECTIONS.length; i++) {{
            var sec = SECTIONS[i];
            var m = TYPE_META[sec.type] || ['📦', sec.type, ''];
            var en = sec.enabled !== false;
            var isHero = sec.type === 'hero';
            html += '<div class="pe-row' + (en ? '' : ' pe-disabled') + '" draggable="true" data-idx="' + i + '">'
              + '<div class="pe-num">' + (i+1) + '</div>'
              + '<div class="pe-drag" title="Drag to reorder">☰</div>'
              + '<div class="pe-icon">' + m[0] + '</div>'
              + '<div class="pe-info"><div class="pe-label">' + m[1] + '</div><div class="pe-desc muted">' + m[2] + '</div></div>'
              + '<div class="pe-actions">'
              + '<button class="pe-act-btn" onclick="moveSection(' + i + ',-1)" title="Move up"' + (i === 0 ? ' disabled' : '') + '>▲</button>'
              + '<button class="pe-act-btn" onclick="moveSection(' + i + ',1)" title="Move down"' + (i === SECTIONS.length - 1 ? ' disabled' : '') + '>▼</button>'
              + '<label class="pe-toggle"><input type="checkbox"' + (en ? ' checked' : '') + ' onchange="toggleSection(' + i + ', this.checked)"><span class="pe-toggle-slider"></span></label>'
              + '<button class="pe-act-btn" onclick="editSection(' + i + ')" title="Edit">✏️</button>'
              + '</div>'
              + '<button class="pe-remove-btn" onclick="removeSection(' + i + ')" title="Remove section"' + (isHero ? ' disabled' : '') + '>×</button>'
              + '</div>';
          }}
          list.innerHTML = html;
          initDragDrop();
          refreshPreview();
        }}
        function initDragDrop() {{
          var dragIdx = null;
          var touchStartY = 0, touchEl = null;
          document.querySelectorAll('.pe-row').forEach(function(row) {{
            // Desktop drag
            row.addEventListener('dragstart', function(e) {{
              dragIdx = parseInt(this.dataset.idx);
              this.classList.add('pe-dragging');
              e.dataTransfer.effectAllowed = 'move';
            }});
            row.addEventListener('dragend', function() {{
              this.classList.remove('pe-dragging');
              dragIdx = null;
              document.querySelectorAll('.pe-row').forEach(function(r) {{ r.classList.remove('pe-drag-over'); }});
            }});
            row.addEventListener('dragover', function(e) {{
              e.preventDefault();
              e.dataTransfer.dropEffect = 'move';
              this.classList.add('pe-drag-over');
            }});
            row.addEventListener('dragleave', function() {{ this.classList.remove('pe-drag-over'); }});
            row.addEventListener('drop', function(e) {{
              e.preventDefault();
              this.classList.remove('pe-drag-over');
              var dropIdx = parseInt(this.dataset.idx);
              if (dragIdx === null || dragIdx === dropIdx) return;
              var item = SECTIONS.splice(dragIdx, 1)[0];
              SECTIONS.splice(dropIdx, 0, item);
              markDirty();
              refreshList();
            }});
            // Touch drag (mobile)
            row.addEventListener('touchstart', function(e) {{
              if (!e.target.closest('.pe-drag')) return;
              touchEl = this;
              touchStartY = e.touches[0].clientY;
              this.classList.add('pe-dragging');
              dragIdx = parseInt(this.dataset.idx);
            }}, {{passive: true}});
            row.addEventListener('touchmove', function(e) {{
              if (!touchEl) return;
              e.preventDefault();
              var y = e.touches[0].clientY;
              var rows = document.querySelectorAll('.pe-row');
              rows.forEach(function(r) {{ r.classList.remove('pe-drag-over'); }});
              var target = document.elementFromPoint(e.touches[0].clientX, y);
              if (target) {{
                var pr = target.closest('.pe-row');
                if (pr && pr !== touchEl) pr.classList.add('pe-drag-over');
              }}
            }}, {{passive: false}});
            row.addEventListener('touchend', function(e) {{
              if (!touchEl) return;
              var y = e.changedTouches[0].clientY;
              var target = document.elementFromPoint(e.changedTouches[0].clientX, y);
              touchEl.classList.remove('pe-dragging');
              document.querySelectorAll('.pe-row').forEach(function(r) {{ r.classList.remove('pe-drag-over'); }});
              if (target) {{
                var pr = target.closest('.pe-row');
                if (pr && pr !== touchEl) {{
                  var dropIdx = parseInt(pr.dataset.idx);
                  if (dragIdx !== null && dragIdx !== dropIdx) {{
                    var item = SECTIONS.splice(dragIdx, 1)[0];
                    SECTIONS.splice(dropIdx, 0, item);
                    markDirty();
                    refreshList();
                  }}
                }}
              }}
              touchEl = null;
              dragIdx = null;
            }});
          }});
        }}
        function refreshPreview() {{}}
        initDragDrop();
        </script>
        """
        return self.send_html(dashboard_view("Custom Builder", content, "profile", user, biz, businesses, qs))

    def handle_profile_save(self, conn: sqlite3.Connection):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0)
        biz = business_for_user(conn, user["id"], biz_id)
        if not biz:
            return self.redirect("/dashboard")
        sections_json = data.get("sections_json", "").strip()
        if sections_json:
            try:
                sections = json.loads(sections_json)
                conn.execute("UPDATE businesses SET profile_sections_json = ? WHERE id = ?", (json.dumps(sections, ensure_ascii=False), biz_id))
            except (json.JSONDecodeError, TypeError):
                pass
        else:
            conn.execute("UPDATE businesses SET profile_sections_json = NULL WHERE id = ?", (biz_id,))
        conn.commit()
        return self.redirect(f"/dashboard/profile?biz={biz_id}&success=1")

    def handle_template_picker(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        current_tpl = biz.get('template_id') or 'starter'
        current_theme = biz.get('theme') or 'default'
        success = '1' in qs.get('success', [])

        # Group templates by category
        categories = {}
        for tid, tpl in TEMPLATES.items():
            cat = tpl["category"]
            if cat not in categories:
                categories[cat] = []
            categories[cat].append((tid, tpl))

        cat_order = ["General", "Single Product", "Single Service", "Service Catalog", "Small Store", "Full Store", "Large Store", "Special", "Education", "Real Estate", "Food & Dining", "Fitness", "Events", "Coaching", "Automotive", "Pet Care"]
        cards_html = ""
        for cat in cat_order:
            tpls = categories.get(cat, [])
            if not tpls:
                continue
            cards_html += f'<div class="tpl-cat-title">{h(cat)}</div><div class="tpl-grid">'
            for tid, tpl in tpls:
                active = ' tpl-active' if tid == current_tpl else ''
                theme_badge = THEMES.get(tpl["theme"], {})
                cards_html += f"""
                <div class="tpl-card{active}">
                  <div class="tpl-card-icon">{tpl['icon']}</div>
                  <div class="tpl-card-name">{h(tpl['name'])}</div>
                  <div class="tpl-card-desc">{h(tpl['desc'])}</div>
                  <div class="tpl-card-theme">{theme_badge.get('icon','')} {h(theme_badge.get('name',''))}</div>
                  <form method="post" action="/dashboard/templates?biz={biz['id']}">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <input type="hidden" name="template_id" value="{tid}">
                    <input type="hidden" name="theme" value="{tpl['theme']}">
                    <button type="submit" class="store-btn store-btn-{'ghost' if tid == current_tpl else 'primary'} store-btn-sm">{'✓ Active' if tid == current_tpl else 'Apply'}</button>
                  </form>
                </div>"""
            cards_html += '</div>'

        # Theme picker with visual previews
        theme_preview_html = """<div class="tpl-theme-preview-hero"></div>
              <div class="tpl-theme-preview-bar"></div>
              <div class="tpl-theme-preview-cards"><div class="tpl-theme-preview-card"></div><div class="tpl-theme-preview-card"></div><div class="tpl-theme-preview-card"></div></div>
              <div class="tpl-theme-preview-dots"><div class="tpl-theme-preview-dot"></div><div class="tpl-theme-preview-dot"></div><div class="tpl-theme-preview-dot"></div><div class="tpl-theme-preview-dot"></div></div>
              <div class="tpl-theme-preview-btn"></div>"""
        theme_html = '<div class="tpl-grid">'
        for thid, th in THEMES.items():
            active = ' tpl-active' if thid == current_theme else ''
            theme_html += f"""
            <div class="tpl-card tpl-theme-card{active}">
              <div class="tpl-theme-preview tpl-preview-{thid}">{theme_preview_html}</div>
              <div class="tpl-card-name">{h(th['name'])}</div>
              <div class="tpl-card-desc">{h(th['desc'])}</div>
              <form method="post" action="/dashboard/templates?biz={biz['id']}">
                <input type="hidden" name="biz_id" value="{biz['id']}">
                <input type="hidden" name="template_id" value="{current_tpl}">
                <input type="hidden" name="theme" value="{thid}">
                <button type="submit" class="store-btn store-btn-{'ghost' if thid == current_theme else 'primary'} store-btn-sm">{'✓ Active' if thid == current_theme else 'Apply'}</button>
              </form>
            </div>"""
        theme_html += '</div>'

        banner = flash_banner("success", "Template applied! View your store to see changes.") if success else ""
        current_theme_name = THEMES.get(current_theme, {}).get('name', 'Default')
        current_tpl_name = TEMPLATES.get(current_tpl, {}).get('name', 'Starter')
        has_custom = bool(biz.get('profile_sections_json'))
        content = f"""
        {banner}
        <div class="page-header">
          <div class="page-header-title">🎨 Templates & Themes</div>
          <div class="page-header-desc">Choose a ready-made template, or build your own layout with the custom builder.</div>
          <a class="store-btn store-btn-ghost store-btn-sm" href="/business/{h(biz['slug'])}" target="_blank" style="margin-top:8px">Preview Store →</a>
        </div>

        <div class="tpl-two-paths">
          <a href="/dashboard/profile?biz={biz['id']}" class="tpl-path-card tpl-path-custom">
            <div class="tpl-path-icon">🧩</div>
            <div class="tpl-path-title">Custom Build</div>
            <div class="tpl-path-desc">Drag & drop modules to build your own unique page layout. Add, remove, and reorder any section.</div>
            <span class="store-btn store-btn-primary store-btn-sm" style="margin-top:12px">{'✏️ Edit Custom Layout' if has_custom else 'Start Building →'}</span>
          </a>
          <div class="tpl-path-card tpl-path-ready">
            <div class="tpl-path-icon">📐</div>
            <div class="tpl-path-title">Ready-made Templates</div>
            <div class="tpl-path-desc">Pick from {len(TEMPLATES)} professionally designed templates. One click to apply — instantly changes your page layout.</div>
            <span class="store-btn store-btn-ghost store-btn-sm" style="margin-top:12px">Browse below ↓</span>
          </div>
        </div>

        <h3 style="margin:32px 0 16px;font-size:18px;color:var(--text)">🎨 Visual Theme <span style="font-size:13px;color:var(--muted);font-weight:400">(current: {h(current_theme_name)})</span></h3>
        {theme_html}
        <h3 style="margin:32px 0 16px;font-size:18px;color:var(--text)">📐 Page Templates <span style="font-size:13px;color:var(--muted);font-weight:400">(current: {h(current_tpl_name)})</span></h3>
        {cards_html}
        """
        return self.send_html(dashboard_view("Templates & Themes", content, "templates", user, biz, businesses, qs))

    def handle_template_apply(self, conn: sqlite3.Connection):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        biz_id = int(data.get("biz_id") or 0)
        biz = business_for_user(conn, user["id"], biz_id)
        if not biz:
            return self.redirect("/dashboard")
        template_id = data.get("template_id", "starter")
        theme = data.get("theme", "default")
        if template_id not in TEMPLATES:
            template_id = "starter"
        if theme not in THEMES:
            theme = "default"
        # Update business
        conn.execute("UPDATE businesses SET template_id = ?, theme = ?, profile_sections_json = NULL WHERE id = ?", (template_id, theme, biz_id))
        conn.commit()
        return self.redirect(f"/dashboard/templates?biz={biz_id}&success=1")

    def handle_orders(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
        orders = rows_to_dicts(conn.execute("SELECT * FROM orders WHERE business_id = ? ORDER BY created_at DESC LIMIT 200", (biz["id"],)).fetchall())

        # Order summary stats
        total_revenue = sum(o.get('total_paise', 0) for o in orders if o.get('status') != 'cancelled')
        paid_count = sum(1 for o in orders if o.get('payment_status') == 'paid')
        unpaid_count = sum(1 for o in orders if o.get('payment_status') == 'unpaid' and o.get('status') != 'cancelled')
        active_count = sum(1 for o in orders if o.get('status') in ('created', 'confirmed', 'processing', 'shipped'))

        cards = ""
        for order in orders:
            items = rows_to_dicts(conn.execute(
                "SELECT oi.*, p.name as product_name FROM order_items oi LEFT JOIN products p ON p.id = oi.product_id WHERE oi.order_id = ?",
                (order["id"],),
            ).fetchall())
            items_html = "".join([f"<div class='order-card-item'><span>{h(it.get('product_name') or 'Product')} × {it['qty']}</span><span>{money_inr(it['unit_price_paise'] * it['qty'])}</span></div>" for it in items]) or "<div style='font-size:13px; color:var(--muted)'>No items</div>"

            addr_parts = [order.get('address'), order.get('city'), order.get('pincode')]
            addr_str = ", ".join([p for p in addr_parts if p])
            addr_html = f"<div style='font-size:12px; color:var(--muted); margin-top:4px'>📍 {h(addr_str)}</div>" if addr_str else ""

            cards += f"""
            <a href="/dashboard/order/{order['id']}?biz={biz['id']}" class="order-card" style="text-decoration:none; color:var(--text); display:block">
              <div class="order-card-header">
                <div>
                  <div class="order-card-id">Order #{order['id']}</div>
                  <div class="order-card-date">{h(order['created_at'].split('.')[0])}</div>
                </div>
                <div style="display:flex; gap:6px; flex-wrap:wrap">
                  <span class="status-badge {h(order['status'])}">{h(order['status'])}</span>
                  <span class="status-badge {h(order['payment_status'])}">{h(order['payment_status'])}</span>
                </div>
              </div>
              <div class="order-card-customer">
                <div class="order-card-customer-name">{h(order.get('customer_name') or 'Guest')}</div>
                <div class="order-card-contact">📞 {h(order.get('phone') or 'N/A')} · ✉️ {h(order.get('email') or 'N/A')}</div>
                {addr_html}
              </div>
              <div class="order-card-items">{items_html}</div>
              <div class="order-card-total">{money_inr(order.get('total_paise') or 0)}</div>
            </a>
            """
        if not cards:
            cards = """
            <div class="empty-state" style="grid-column: 1 / -1">
              <span class="empty-state-icon">📦</span>
              <div class="empty-state-title">No orders yet</div>
              <div class="empty-state-desc">Orders will appear here when customers purchase products from your business profile.</div>
            </div>
            """

        summary_html = f"""
        <div style="display:grid; grid-template-columns: repeat(4, 1fr); gap:12px; margin-bottom:24px">
          <div class="card padded" style="text-align:center"><div style="font-size:13px; color:var(--muted)">Total Revenue</div><div class="h2" style="margin:4px 0 0">{money_inr(total_revenue)}</div></div>
          <div class="card padded" style="text-align:center"><div style="font-size:13px; color:var(--muted)">Active Orders</div><div class="h2" style="margin:4px 0 0">{active_count}</div></div>
          <div class="card padded" style="text-align:center"><div style="font-size:13px; color:var(--muted)">Paid</div><div class="h2" style="margin:4px 0 0; color:#22c55e">{paid_count}</div></div>
          <div class="card padded" style="text-align:center"><div style="font-size:13px; color:var(--muted)">Unpaid</div><div class="h2" style="margin:4px 0 0; color:#f59e0b">{unpaid_count}</div></div>
        </div>
        """ if orders else ""

        content = f"""
        <div class="page-header">
          <div>
            <div class="page-header-title">Orders</div>
            <div class="page-header-desc">Track and fulfill customer orders ({len(orders)} total)</div>
          </div>
        </div>
        {summary_html}
        <div class="dash-card-grid cols-2">{cards}</div>
        """
        return self.send_html(dashboard_view("Orders", content, "orders", user, biz, businesses, qs))

    def handle_order_status(self, conn: sqlite3.Connection, order_id: str):
        user = self.require_user(conn)
        if not user:
            return
        data = self.parse_body()
        status = data.get("status") or "created"
        payment_status = data.get("payment_status") or "unpaid"
        order = conn.execute("SELECT business_id FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not order:
            return self.redirect("/dashboard/orders")
        if not business_for_user(conn, user["id"], order["business_id"]):
            return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        conn.execute("UPDATE orders SET status = ?, payment_status = ? WHERE id = ?", (status, payment_status, order_id))
        conn.commit()
        biz_id = data.get("biz_id") or ""
        return self.redirect(f"/dashboard/order/{order_id}?biz={biz_id}" if biz_id else f"/dashboard/order/{order_id}")

    def handle_bookings(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")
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
        cards = ""
        for booking in bookings:
            notes_preview = h((booking.get('notes') or 'No notes')[:60])
            cards += f"""
            <a href="/dashboard/booking/{booking['id']}?biz={biz['id']}" class="order-card" style="text-decoration:none; color:var(--text); display:block">
              <div class="order-card-header">
                <div>
                  <div class="order-card-id">{h(booking.get('service_name') or 'Service')}</div>
                  <div class="order-card-date">{h(booking['created_at'].split('.')[0])}</div>
                </div>
                <div style="display:flex; gap:6px; flex-wrap:wrap">
                  <span class="status-badge {h(booking['status'])}">{h(booking['status'])}</span>
                  <span class="status-badge {h(booking['payment_status'])}">{h(booking['payment_status'])}</span>
                </div>
              </div>
              <div class="order-card-customer">
                <div class="order-card-customer-name">{h(booking.get('customer_name') or 'Guest')}</div>
                <div class="order-card-contact">📞 {h(booking.get('phone') or 'N/A')} · ✉️ {h(booking.get('email') or 'N/A')}</div>
              </div>
              <div style="font-size:13px; color:var(--muted); margin-top:8px">{notes_preview}</div>
            </a>
            """
        if not cards:
            cards = """
            <div class="empty-state" style="grid-column: 1 / -1">
              <span class="empty-state-icon">📅</span>
              <div class="empty-state-title">No bookings yet</div>
              <div class="empty-state-desc">Bookings will appear here when customers book your services from your business profile.</div>
            </div>
            """
        content = f"""
        <div class="page-header">
          <div>
            <div class="page-header-title">Bookings</div>
            <div class="page-header-desc">Manage service bookings and appointments ({len(bookings)} total)</div>
          </div>
        </div>
        <div class="dash-card-grid cols-2">{cards}</div>
        """
        return self.send_html(dashboard_view("Bookings", content, "bookings", user, biz, businesses, qs))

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

        view_mode = qs.get("view", ["kanban"])[0]
        leads = rows_to_dicts(conn.execute("SELECT * FROM leads WHERE business_id = ? ORDER BY created_at DESC LIMIT 200", (biz["id"],)).fetchall())

        statuses = [
            ("new", "New", "🔵"),
            ("contacted", "Contacted", "🟡"),
            ("qualified", "Qualified", "🟣"),
            ("won", "Won", "🟢"),
            ("lost", "Lost", "🔴"),
        ]
        status_flow = ["new", "contacted", "qualified", "won", "lost"]

        # Stats
        counts = {}
        for s_key, _, _ in statuses:
            counts[s_key] = sum(1 for l in leads if l["status"] == s_key)

        stats_html = ""
        for s_key, s_label, _ in statuses:
            stats_html += f'<div class="leads-stat"><div class="leads-stat-value">{counts[s_key]}</div><div class="leads-stat-label">{s_label}</div></div>'

        # Toggle buttons
        kanban_active = "active" if view_mode == "kanban" else ""
        list_active = "active" if view_mode == "list" else ""
        toggle_html = f"""
        <div class="view-toggle">
            <a href="/dashboard/leads?biz={biz['id']}&view=kanban" class="view-toggle-btn {kanban_active}">📋 Pipeline</a>
            <a href="/dashboard/leads?biz={biz['id']}&view=list" class="view-toggle-btn {list_active}">📄 List</a>
        </div>
        """

        def lead_type_class(lead):
            if lead['type'] == 'order': return 'order'
            if lead['type'] == 'booking': return 'booking'
            return 'enquiry'

        def lead_type_label(lead):
            if lead['type'] == 'order' and lead.get('order_id'): return f"Order #{lead['order_id']}"
            if lead['type'] == 'booking': return 'Booking'
            return 'Enquiry'

        def lead_tags_html(lead):
            tags = json_loads(lead.get("tags_json"), [])
            if not tags: return ""
            return '<div class="kanban-card-tags">' + "".join(f'<span class="kanban-card-tag">{h(t)}</span>' for t in tags[:3]) + '</div>'

        if view_mode == "kanban":
            # Kanban pipeline view
            columns_html = ""
            for s_key, s_label, s_icon in statuses:
                col_leads = [l for l in leads if l["status"] == s_key]
                cards_html = ""
                for lead in col_leads:
                    # Move buttons
                    idx = status_flow.index(s_key)
                    move_btns = ""
                    if idx > 0:
                        prev_status = status_flow[idx - 1]
                        move_btns += f'<form method="post" action="/dashboard/leads/{lead["id"]}/status"><input type="hidden" name="status" value="{prev_status}"><input type="hidden" name="biz_id" value="{biz["id"]}"><input type="hidden" name="redirect" value="leads_kanban"><button type="submit" class="kanban-move-btn">← {prev_status.title()}</button></form>'
                    if idx < len(status_flow) - 1:
                        next_status = status_flow[idx + 1]
                        move_btns += f'<form method="post" action="/dashboard/leads/{lead["id"]}/status"><input type="hidden" name="status" value="{next_status}"><input type="hidden" name="biz_id" value="{biz["id"]}"><input type="hidden" name="redirect" value="leads_kanban"><button type="submit" class="kanban-move-btn">{next_status.title()} →</button></form>'

                    date_str = lead['created_at'].split(' ')[0] if lead.get('created_at') else ''
                    cards_html += f"""
                    <div class="kanban-card" onclick="window.location='/dashboard/lead/{lead['id']}?biz={biz['id']}'">
                        <div class="kanban-card-name">{h(lead.get('name') or 'Unknown')}</div>
                        <div class="kanban-card-msg">{h(lead.get('message') or 'No message')}</div>
                        <div class="kanban-card-meta">
                            <span class="kanban-card-type {lead_type_class(lead)}">{lead_type_label(lead)}</span>
                            <span>{date_str}</span>
                        </div>
                        {lead_tags_html(lead)}
                        <div class="kanban-card-actions" onclick="event.stopPropagation()">
                            {move_btns}
                        </div>
                    </div>
                    """
                if not cards_html:
                    cards_html = '<div class="kanban-empty">No leads</div>'

                columns_html += f"""
                <div class="kanban-column kanban-col-{s_key}">
                    <div class="kanban-header">
                        <span class="kanban-header-title">{s_icon} {s_label}</span>
                        <span class="kanban-count">{counts[s_key]}</span>
                    </div>
                    <div class="kanban-cards">{cards_html}</div>
                </div>
                """

            view_html = f'<div class="kanban-board">{columns_html}</div>'
        else:
            # List view
            rows_html = ""
            for lead in leads:
                type_cls = lead_type_class(lead)
                type_lbl = lead_type_label(lead)
                date_str = lead['created_at'].split(' ')[0] if lead.get('created_at') else ''
                status = lead['status']
                status_colors = {"new": "#3B82F6", "contacted": "#F59E0B", "qualified": "#8B5CF6", "won": "#22C55E", "lost": "#EF4444"}
                s_color = status_colors.get(status, "var(--muted)")
                tags = json_loads(lead.get("tags_json"), [])
                tags_str = " ".join(f'<span class="kanban-card-tag">{h(t)}</span>' for t in tags[:3])

                rows_html += f"""
                <a href="/dashboard/lead/{lead['id']}?biz={biz['id']}" class="kanban-card" style="display:flex; align-items:center; gap:16px; padding:14px 16px">
                    <div style="flex:1">
                        <div style="display:flex; align-items:center; gap:8px; margin-bottom:4px">
                            <span class="kanban-card-type {type_cls}">{type_lbl}</span>
                            <span style="font-weight:600; font-size:15px">{h(lead.get('name') or 'Unknown')}</span>
                        </div>
                        <div style="font-size:13px; color:var(--muted); margin-bottom:4px">{h((lead.get('message') or 'No message')[:80])}</div>
                        <div style="font-size:12px; color:var(--muted)">
                            📞 {h(lead.get('phone') or 'N/A')} · ✉️ {h(lead.get('email') or 'N/A')}
                        </div>
                        {f'<div style="margin-top:6px">{tags_str}</div>' if tags_str else ''}
                    </div>
                    <div style="text-align:right; min-width:100px">
                        <div style="display:inline-block; padding:4px 10px; border-radius:6px; font-size:11px; font-weight:700; text-transform:uppercase; background:{s_color}20; color:{s_color}">{status}</div>
                        <div style="font-size:11px; color:var(--muted); margin-top:4px">{date_str}</div>
                    </div>
                </a>
                """

            if not rows_html:
                rows_html = """
                <div style="text-align:center; padding:60px 20px">
                    <div style="font-size:48px; margin-bottom:12px">🎯</div>
                    <div style="font-size:18px; font-weight:600; margin-bottom:8px">No leads yet</div>
                    <div style="color:var(--muted)">Share your business profile to start receiving enquiries!</div>
                </div>
                """

            view_html = f'<div style="display:flex; flex-direction:column; gap:8px">{rows_html}</div>'

        content = f"""
        <div class="leads-header">
            <div>
                <div class="h2" style="margin:0">Leads Pipeline</div>
                <div class="muted" style="font-size:14px; margin-top:4px">Track and manage your customer enquiries</div>
            </div>
            <div style="display:flex; align-items:center; gap:16px">
                <div class="leads-stats">{stats_html}</div>
                {toggle_html}
            </div>
        </div>
        {view_html}
        """
        return self.send_html(dashboard_view("Leads Pipeline", content, "leads", user, biz, businesses, qs))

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
        redirect_to = data.get("redirect") or ""
        if redirect_to == "leads_kanban":
            return self.redirect(f"/dashboard/leads?biz={biz_id}&view=kanban" if biz_id else "/dashboard/leads?view=kanban")
        if redirect_to == "lead_detail":
            return self.redirect(f"/dashboard/lead/{lead_id}?biz={biz_id}" if biz_id else f"/dashboard/lead/{lead_id}")
        return self.redirect(f"/dashboard/leads?biz={biz_id}" if biz_id else "/dashboard/leads")

    def handle_lead_note_add(self, conn: sqlite3.Connection, lead_id: str):
        user = self.require_user(conn)
        if not user: return
        data = self.parse_body()
        lead = conn.execute("SELECT business_id FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not lead: return self.send_error(HTTPStatus.NOT_FOUND, "Lead not found")
        if not business_for_user(conn, user["id"], lead["business_id"]):
            return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        content = (data.get("content") or "").strip()
        if content:
            conn.execute(
                "INSERT INTO lead_notes (lead_id, content, created_by) VALUES (?, ?, ?)",
                (lead_id, content, user["id"]),
            )
            conn.commit()
        biz_id = data.get("biz_id") or ""
        return self.redirect(f"/dashboard/lead/{lead_id}?biz={biz_id}" if biz_id else f"/dashboard/lead/{lead_id}")

    def handle_lead_task_add(self, conn: sqlite3.Connection, lead_id: str):
        user = self.require_user(conn)
        if not user: return
        data = self.parse_body()
        lead = conn.execute("SELECT business_id FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not lead: return self.send_error(HTTPStatus.NOT_FOUND, "Lead not found")
        if not business_for_user(conn, user["id"], lead["business_id"]):
            return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        title = (data.get("title") or "").strip()
        due_at = data.get("due_at") or None
        if title:
            conn.execute(
                "INSERT INTO lead_tasks (lead_id, title, due_at) VALUES (?, ?, ?)",
                (lead_id, title, due_at),
            )
            conn.commit()
        biz_id = data.get("biz_id") or ""
        return self.redirect(f"/dashboard/lead/{lead_id}?biz={biz_id}" if biz_id else f"/dashboard/lead/{lead_id}")

    def handle_lead_task_toggle(self, conn: sqlite3.Connection, lead_id: str, task_id: str):
        user = self.require_user(conn)
        if not user: return
        data = self.parse_body()
        lead = conn.execute("SELECT business_id FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not lead: return self.send_error(HTTPStatus.NOT_FOUND, "Lead not found")
        if not business_for_user(conn, user["id"], lead["business_id"]):
            return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        task = conn.execute("SELECT * FROM lead_tasks WHERE id = ? AND lead_id = ?", (task_id, lead_id)).fetchone()
        if task:
            new_done = 0 if task["is_done"] else 1
            conn.execute("UPDATE lead_tasks SET is_done = ? WHERE id = ?", (new_done, task_id))
            conn.commit()
        biz_id = data.get("biz_id") or ""
        return self.redirect(f"/dashboard/lead/{lead_id}?biz={biz_id}" if biz_id else f"/dashboard/lead/{lead_id}")

    def handle_lead_task_delete(self, conn: sqlite3.Connection, lead_id: str, task_id: str):
        user = self.require_user(conn)
        if not user: return
        data = self.parse_body()
        lead = conn.execute("SELECT business_id FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not lead: return self.send_error(HTTPStatus.NOT_FOUND, "Lead not found")
        if not business_for_user(conn, user["id"], lead["business_id"]):
            return self.send_error(HTTPStatus.FORBIDDEN, "Not allowed")
        conn.execute("DELETE FROM lead_tasks WHERE id = ? AND lead_id = ?", (task_id, lead_id))
        conn.commit()
        biz_id = data.get("biz_id") or ""
        return self.redirect(f"/dashboard/lead/{lead_id}?biz={biz_id}" if biz_id else f"/dashboard/lead/{lead_id}")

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
        <div class="page-header">
            <div>
                <div class="page-header-title">✨ Website Builder</div>
                <div class="page-header-desc">Manage your multi-page website. Edit pages, customize theme, and preview your site.</div>
            </div>
            <a class="btn ghost" href="/b/{h(biz['slug'])}" target="_blank">👁️ Preview Site</a>
        </div>
        <section class="card padded" style="margin-bottom:24px">
          <div class="h3" style="margin-top:0">📄 Pages</div>
          <table class="table">
            <tr><th>Page</th><th>Slug</th><th>Edit</th><th>Preview</th></tr>
            {rows}
          </table>
        </section>
        {theme_editor}
        """
        return self.send_html(dashboard_view("Website Builder", content, "builder", user, biz, businesses, qs))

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
                    <div class="small-caps" style="margin-bottom:4px">Order Status</div>
                    <select name="status" style="width:100%">
                        <option value="created" {"selected" if order['status']=='created' else ""}>Created</option>
                        <option value="confirmed" {"selected" if order['status']=='confirmed' else ""}>Confirmed</option>
                        <option value="processing" {"selected" if order['status']=='processing' else ""}>Processing</option>
                        <option value="shipped" {"selected" if order['status']=='shipped' else ""}>Shipped</option>
                        <option value="delivered" {"selected" if order['status']=='delivered' else ""}>Delivered</option>
                        <option value="completed" {"selected" if order['status']=='completed' else ""}>Completed</option>
                        <option value="cancelled" {"selected" if order['status']=='cancelled' else ""}>Cancelled</option>
                    </select>
                    <div class="small-caps" style="margin:12px 0 4px">Payment Status</div>
                    <select name="payment_status" style="width:100%">
                        <option value="unpaid" {"selected" if order['payment_status']=='unpaid' else ""}>Unpaid</option>
                        <option value="pending" {"selected" if order['payment_status']=='pending' else ""}>Pending</option>
                        <option value="paid" {"selected" if order['payment_status']=='paid' else ""}>Paid</option>
                        <option value="refunded" {"selected" if order['payment_status']=='refunded' else ""}>Refunded</option>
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

        # Fetch notes
        notes = rows_to_dicts(conn.execute(
            "SELECT n.*, u.email as author_email FROM lead_notes n LEFT JOIN users u ON u.id = n.created_by WHERE n.lead_id = ? ORDER BY n.created_at DESC",
            (lead_id,)
        ).fetchall())
        notes_html = ""
        for note in notes:
            author = (note.get("author_email") or "System").split("@")[0]
            notes_html += f"""
            <div class="note-item">
                <div class="note-item-header">
                    <span class="note-item-author">{h(author)}</span>
                    <span class="note-item-date">{h(note['created_at'])}</span>
                </div>
                <div class="note-item-content">{h(note['content'])}</div>
            </div>
            """
        if not notes_html:
            notes_html = '<div style="text-align:center; padding:20px; color:var(--muted); font-size:13px">No notes yet. Add one below.</div>'

        # Fetch tasks
        tasks = rows_to_dicts(conn.execute(
            "SELECT * FROM lead_tasks WHERE lead_id = ? ORDER BY is_done ASC, created_at DESC",
            (lead_id,)
        ).fetchall())
        tasks_html = ""
        for task in tasks:
            done_cls = "done" if task["is_done"] else ""
            check_label = "✓" if task["is_done"] else ""
            due_str = f'<span class="task-due">📅 {h(task["due_at"])}</span>' if task.get("due_at") else ""
            tasks_html += f"""
            <div class="task-item {done_cls}">
                <form method="post" action="/dashboard/lead/{lead_id}/tasks/{task['id']}/toggle" style="margin:0">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <button type="submit" class="task-check-btn">{check_label}</button>
                </form>
                <span class="task-title">{h(task['title'])}</span>
                {due_str}
                <form method="post" action="/dashboard/lead/{lead_id}/tasks/{task['id']}/delete" style="margin:0">
                    <input type="hidden" name="biz_id" value="{biz['id']}">
                    <button type="submit" class="task-delete-btn">🗑</button>
                </form>
            </div>
            """
        if not tasks_html:
            tasks_html = '<div style="text-align:center; padding:16px; color:var(--muted); font-size:13px">No tasks yet</div>'

        # Status color
        status_colors = {"new": "#3B82F6", "contacted": "#F59E0B", "qualified": "#8B5CF6", "won": "#22C55E", "lost": "#EF4444"}
        s_color = status_colors.get(lead['status'], "var(--muted)")

        # Lead type
        if lead['type'] == 'order' and lead.get('order_id'):
            type_label = f"Order #{lead['order_id']}"
        elif lead['type'] == 'booking':
            type_label = "Booking"
        else:
            type_label = "Enquiry"

        # Tags
        tags = json_loads(lead.get("tags_json"), [])
        tags_html = ""
        for t in tags:
            tags_html += f'<span class="badge gray" style="display:flex; align-items:center; gap:4px">{h(t)} <form method="post" action="/dashboard/leads/{lead["id"]}/tags/remove" style="margin:0"><input type="hidden" name="tag" value="{h(t)}"><input type="hidden" name="biz_id" value="{biz["id"]}"><button style="background:none; border:none; padding:0; cursor:pointer; color:inherit; font-weight:700">×</button></form></span>'
        if not tags_html:
            tags_html = '<span style="color:var(--muted); font-size:13px">No tags</span>'

        content = f"""
        <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:20px; flex-wrap:wrap; gap:12px">
            <div>
                <a href="/dashboard/leads?biz={biz['id']}" style="text-decoration:none; color:var(--muted); font-size:13px; font-weight:600">← Back to Pipeline</a>
                <div style="display:flex; align-items:center; gap:12px; margin-top:8px">
                    <div class="h2" style="margin:0">{h(lead['name'] or 'Guest')}</div>
                    <span style="padding:4px 12px; border-radius:8px; font-size:12px; font-weight:700; text-transform:uppercase; background:{s_color}20; color:{s_color}">{lead['status']}</span>
                    <span class="kanban-card-type" style="font-size:11px">{type_label}</span>
                </div>
            </div>
        </div>

        <div class="lead-detail-grid">
            <div style="display:flex; flex-direction:column; gap:16px">
                <!-- Requirement -->
                <div class="lead-card">
                    <div class="lead-card-title">💬 Requirement</div>
                    <div style="white-space:pre-wrap; line-height:1.6; font-size:15px">{h(lead['message'] or 'No message provided')}</div>
                </div>

                <!-- Notes -->
                <div class="lead-card">
                    <div class="lead-card-title">📝 Notes</div>
                    <div class="note-list">{notes_html}</div>
                    <form method="post" action="/dashboard/lead/{lead['id']}/notes/add" class="note-form" style="margin-top:12px">
                        <input type="hidden" name="biz_id" value="{biz['id']}">
                        <textarea name="content" placeholder="Add a note..." required></textarea>
                        <button class="btn primary" style="margin-top:8px">Add Note</button>
                    </form>
                </div>

                <!-- Tasks -->
                <div class="lead-card">
                    <div class="lead-card-title">✅ Tasks</div>
                    <div class="task-list">{tasks_html}</div>
                    <form method="post" action="/dashboard/lead/{lead['id']}/tasks/add" class="task-form">
                        <input type="hidden" name="biz_id" value="{biz['id']}">
                        <input type="text" name="title" placeholder="Add a task..." required>
                        <input type="date" name="due_at">
                        <button class="btn ghost" style="white-space:nowrap">Add</button>
                    </form>
                </div>
            </div>

            <div style="display:flex; flex-direction:column; gap:16px">
                <!-- Contact Info -->
                <div class="lead-card">
                    <div class="lead-card-title">👤 Contact</div>
                    <div class="lead-contact-item">
                        <div class="lead-contact-icon">👤</div>
                        <div><strong>{h(lead['name'] or 'Unknown')}</strong></div>
                    </div>
                    <div class="lead-contact-item">
                        <div class="lead-contact-icon">📞</div>
                        <a href="tel:{h(lead.get('phone') or '')}" style="color:var(--text); text-decoration:none">{h(lead.get('phone') or 'No phone')}</a>
                    </div>
                    <div class="lead-contact-item">
                        <div class="lead-contact-icon">✉️</div>
                        <a href="mailto:{h(lead.get('email') or '')}" style="color:var(--text); text-decoration:none">{h(lead.get('email') or 'No email')}</a>
                    </div>
                    <div class="lead-contact-item">
                        <div class="lead-contact-icon">📅</div>
                        <div style="font-size:13px; color:var(--muted)">{h(lead['created_at'])}</div>
                    </div>
                </div>

                <!-- Status Update -->
                <div class="lead-card">
                    <div class="lead-card-title">🔄 Update Status</div>
                    <form method="post" action="/dashboard/leads/{lead['id']}/status">
                        <input type="hidden" name="biz_id" value="{biz['id']}">
                        <input type="hidden" name="redirect" value="lead_detail">
                        <select name="status" style="width:100%; padding:10px; background:var(--bg); border:1px solid var(--border); border-radius:8px; color:var(--text); font-size:14px">
                            <option value="new" {"selected" if lead['status']=='new' else ""}>🔵 New</option>
                            <option value="contacted" {"selected" if lead['status']=='contacted' else ""}>🟡 Contacted</option>
                            <option value="qualified" {"selected" if lead['status']=='qualified' else ""}>🟣 Qualified</option>
                            <option value="won" {"selected" if lead['status']=='won' else ""}>🟢 Won</option>
                            <option value="lost" {"selected" if lead['status']=='lost' else ""}>🔴 Lost</option>
                        </select>
                        <button class="btn primary" style="width:100%; margin-top:10px">Update Status</button>
                    </form>
                </div>

                <!-- Tags -->
                <div class="lead-card">
                    <div class="lead-card-title">🏷️ Tags</div>
                    <div style="display:flex; gap:6px; flex-wrap:wrap; margin-bottom:12px">
                        {tags_html}
                    </div>
                    <form method="post" action="/dashboard/leads/{lead['id']}/tags/add" style="display:flex; gap:8px">
                        <input type="hidden" name="biz_id" value="{biz['id']}">
                        <input type="text" name="tag" placeholder="Add tag..." style="flex:1; padding:8px 12px; background:var(--bg); border:1px solid var(--border); border-radius:8px; color:var(--text); font-size:13px" required>
                        <button class="btn ghost">Add</button>
                    </form>
                </div>
            </div>
        </div>
        """
        return self.send_html(dashboard_view("Lead Detail", content, "leads", user, biz, businesses, {}))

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

    def handle_analytics(self, conn: sqlite3.Connection, qs: dict):
        user = self.require_user(conn)
        if not user:
            return
        businesses = self.user_businesses(conn, user["id"])
        biz = self.primary_business(conn, user["id"], qs)
        if not biz:
            return self.redirect("/dashboard/business/new")

        # Date range
        range_val = qs.get("range", ["7d"])[0]
        if range_val == "today":
            date_filter = "date(created_at) = date('now')"
            prev_filter = "date(created_at) = date('now', '-1 day')"
            range_label = "Today"
        elif range_val == "30d":
            date_filter = "created_at >= datetime('now', '-30 days')"
            prev_filter = "created_at >= datetime('now', '-60 days') AND created_at < datetime('now', '-30 days')"
            range_label = "Last 30 Days"
        else:
            date_filter = "created_at >= datetime('now', '-7 days')"
            prev_filter = "created_at >= datetime('now', '-14 days') AND created_at < datetime('now', '-7 days')"
            range_label = "Last 7 Days"
            range_val = "7d"

        bid = biz["id"]

        # ── KPI: Total Sales ──
        sales_row = conn.execute(f"SELECT COALESCE(SUM(total_paise),0) as total, COUNT(*) as cnt FROM orders WHERE business_id=? AND {date_filter}", (bid,)).fetchone()
        total_sales_paise = sales_row["total"]
        total_orders = sales_row["cnt"]
        prev_sales = conn.execute(f"SELECT COALESCE(SUM(total_paise),0) as total, COUNT(*) as cnt FROM orders WHERE business_id=? AND {prev_filter}", (bid,)).fetchone()
        prev_sales_paise = prev_sales["total"]
        prev_orders = prev_sales["cnt"]

        # ── KPI: Sessions ──
        sessions = conn.execute(f"SELECT COUNT(*) as cnt FROM analytics_events WHERE business_id=? AND event_name='page_view' AND {date_filter}", (bid,)).fetchone()["cnt"]
        prev_sessions = conn.execute(f"SELECT COUNT(*) as cnt FROM analytics_events WHERE business_id=? AND event_name='page_view' AND {prev_filter}", (bid,)).fetchone()["cnt"]

        # ── KPI: Leads ──
        leads_count = conn.execute(f"SELECT COUNT(*) as cnt FROM leads WHERE business_id=? AND {date_filter}", (bid,)).fetchone()["cnt"]
        prev_leads = conn.execute(f"SELECT COUNT(*) as cnt FROM leads WHERE business_id=? AND {prev_filter}", (bid,)).fetchone()["cnt"]

        # ── KPI: Bookings ──
        bookings_count = conn.execute(f"SELECT COUNT(*) as cnt FROM bookings WHERE business_id=? AND {date_filter}", (bid,)).fetchone()["cnt"]

        # ── KPI: Avg Order Value ──
        avg_order = total_sales_paise // total_orders if total_orders > 0 else 0

        # ── Conversion Funnel ──
        add_to_cart = conn.execute(f"SELECT COUNT(*) as cnt FROM analytics_events WHERE business_id=? AND event_name='add_to_cart' AND {date_filter}", (bid,)).fetchone()["cnt"]
        checkout_starts = conn.execute(f"SELECT COUNT(*) as cnt FROM analytics_events WHERE business_id=? AND event_name='checkout_start' AND {date_filter}", (bid,)).fetchone()["cnt"]
        orders_completed = total_orders
        conv_rate = round(orders_completed / sessions * 100, 2) if sessions > 0 else 0
        prev_conv = round(prev_orders / prev_sessions * 100, 2) if prev_sessions > 0 else 0

        # ── Sales by Day (bar chart) ──
        days_count = 30 if range_val == "30d" else (1 if range_val == "today" else 7)
        sales_by_day = rows_to_dicts(conn.execute(
            f"SELECT date(created_at) as day, SUM(total_paise) as total FROM orders WHERE business_id=? AND {date_filter} GROUP BY date(created_at) ORDER BY day",
            (bid,)
        ).fetchall())
        max_day_sales = max((r["total"] for r in sales_by_day), default=1) or 1

        # ── Sessions by Day ──
        sessions_by_day = rows_to_dicts(conn.execute(
            f"SELECT date(created_at) as day, COUNT(*) as cnt FROM analytics_events WHERE business_id=? AND event_name='page_view' AND {date_filter} GROUP BY date(created_at) ORDER BY day",
            (bid,)
        ).fetchall())
        max_day_sessions = max((r["cnt"] for r in sessions_by_day), default=1) or 1

        # ── Sessions by Device ──
        devices = rows_to_dicts(conn.execute(
            f"SELECT COALESCE(device_type,'desktop') as device, COUNT(*) as cnt FROM analytics_events WHERE business_id=? AND event_name='page_view' AND {date_filter} GROUP BY COALESCE(device_type,'desktop') ORDER BY cnt DESC",
            (bid,)
        ).fetchall())
        total_device = sum(d["cnt"] for d in devices) or 1

        # ── Sessions by Referrer ──
        referrers = rows_to_dicts(conn.execute(
            f"""SELECT CASE 
                WHEN referrer IS NULL OR referrer='' THEN 'Direct'
                WHEN referrer LIKE '%google%' THEN 'Google'
                WHEN referrer LIKE '%facebook%' OR referrer LIKE '%fb.%' THEN 'Facebook'
                WHEN referrer LIKE '%instagram%' THEN 'Instagram'
                WHEN referrer LIKE '%youtube%' THEN 'YouTube'
                WHEN referrer LIKE '%twitter%' OR referrer LIKE '%x.com%' THEN 'Twitter/X'
                WHEN referrer LIKE '%whatsapp%' OR referrer LIKE '%wa.me%' THEN 'WhatsApp'
                ELSE 'Other'
            END as source, COUNT(*) as cnt
            FROM analytics_events WHERE business_id=? AND event_name='page_view' AND {date_filter}
            GROUP BY source ORDER BY cnt DESC LIMIT 8""",
            (bid,)
        ).fetchall())
        max_ref = max((r["cnt"] for r in referrers), default=1) or 1

        # ── Top Pages ──
        top_pages = rows_to_dicts(conn.execute(
            f"SELECT COALESCE(page_path, '/') as pg, COUNT(*) as cnt FROM analytics_events WHERE business_id=? AND event_name='page_view' AND {date_filter} GROUP BY page_path ORDER BY cnt DESC LIMIT 8",
            (bid,)
        ).fetchall())

        # ── Top Products by Revenue ──
        order_date_filter = date_filter.replace("created_at", "o.created_at")
        top_products = rows_to_dicts(conn.execute(
            f"""SELECT p.name, SUM(oi.unit_price_paise * oi.qty) as revenue, SUM(oi.qty) as units
            FROM order_items oi
            JOIN orders o ON o.id = oi.order_id
            JOIN products p ON p.id = oi.product_id
            WHERE o.business_id=? AND {order_date_filter}
            GROUP BY p.id ORDER BY revenue DESC LIMIT 6""",
            (bid,)
        ).fetchall())
        max_prod_rev = max((r["revenue"] for r in top_products), default=1) or 1

        # ── Sales Breakdown ──
        fulfilled_orders = conn.execute(f"SELECT COUNT(*) as cnt FROM orders WHERE business_id=? AND status IN ('delivered','completed') AND {date_filter}", (bid,)).fetchone()["cnt"]

        # ── Returning customers ──
        returning = conn.execute(
            f"SELECT COUNT(*) as cnt FROM (SELECT phone FROM orders WHERE business_id=? AND {date_filter} GROUP BY phone HAVING COUNT(*)>1)",
            (bid,)
        ).fetchone()["cnt"]
        total_customers = conn.execute(
            f"SELECT COUNT(DISTINCT phone) as cnt FROM orders WHERE business_id=? AND {date_filter}",
            (bid,)
        ).fetchone()["cnt"]
        returning_rate = round(returning / total_customers * 100, 1) if total_customers > 0 else 0

        # ── Helper: change indicator ──
        def change_html(current, previous):
            if previous == 0:
                if current > 0:
                    return '<span class="an-change up">↑ New</span>'
                return '<span class="an-change flat">—</span>'
            pct = round((current - previous) / previous * 100)
            if pct > 0:
                return f'<span class="an-change up">↑ {pct}%</span>'
            elif pct < 0:
                return f'<span class="an-change down">↓ {abs(pct)}%</span>'
            return '<span class="an-change flat">— 0%</span>'

        # ── Build HTML ──
        # Date range buttons
        range_btns = ""
        for rv, rl in [("today", "Today"), ("7d", "7 Days"), ("30d", "30 Days")]:
            active = "active" if rv == range_val else ""
            range_btns += f'<a href="/dashboard/analytics?biz={bid}&range={rv}" class="an-range-btn {active}">{rl}</a>'

        # KPI Cards
        kpi_html = f"""
        <div class="an-kpi-grid">
            <div class="an-kpi-card">
                <div class="an-kpi-label">Gross Sales</div>
                <div class="an-kpi-value">{money_inr(total_sales_paise)}</div>
                {change_html(total_sales_paise, prev_sales_paise)}
            </div>
            <div class="an-kpi-card">
                <div class="an-kpi-label">Orders</div>
                <div class="an-kpi-value">{total_orders}</div>
                {change_html(total_orders, prev_orders)}
            </div>
            <div class="an-kpi-card">
                <div class="an-kpi-label">Sessions</div>
                <div class="an-kpi-value">{sessions:,}</div>
                {change_html(sessions, prev_sessions)}
            </div>
            <div class="an-kpi-card">
                <div class="an-kpi-label">Conversion Rate</div>
                <div class="an-kpi-value">{conv_rate}%</div>
                {change_html(conv_rate, prev_conv)}
            </div>
        </div>
        """

        # Sales over time bar chart
        sales_bars = ""
        for row in sales_by_day:
            pct = int(row["total"] / max_day_sales * 100)
            label = row["day"][5:]  # MM-DD
            sales_bars += f'<div class="an-bar-col"><div class="an-bar" style="height:{max(pct,2)}%"><span class="an-bar-tip">{money_inr(row["total"])}</span></div><div class="an-bar-label">{label}</div></div>'
        if not sales_bars:
            sales_bars = '<div class="an-empty-chart">No sales data for this period</div>'

        # Sessions over time bar chart
        sess_bars = ""
        for row in sessions_by_day:
            pct = int(row["cnt"] / max_day_sessions * 100)
            label = row["day"][5:]
            sess_bars += f'<div class="an-bar-col"><div class="an-bar sess" style="height:{max(pct,2)}%"><span class="an-bar-tip">{row["cnt"]}</span></div><div class="an-bar-label">{label}</div></div>'
        if not sess_bars:
            sess_bars = '<div class="an-empty-chart">No session data for this period</div>'

        # Sales breakdown table
        breakdown_html = f"""
        <table class="an-breakdown-table">
            <tr><td>Gross Sales</td><td class="an-bd-val">{money_inr(total_sales_paise)}</td></tr>
            <tr><td>Orders</td><td class="an-bd-val">{total_orders}</td></tr>
            <tr><td>Orders Fulfilled</td><td class="an-bd-val">{fulfilled_orders}</td></tr>
            <tr><td>Avg Order Value</td><td class="an-bd-val">{money_inr(avg_order)}</td></tr>
            <tr><td>Returning Customer Rate</td><td class="an-bd-val">{returning_rate}%</td></tr>
            <tr class="an-bd-total"><td>Total Customers</td><td class="an-bd-val">{total_customers}</td></tr>
        </table>
        """

        # Conversion funnel
        funnel_steps = [
            ("Sessions", sessions, 100),
            ("Add to Cart", add_to_cart, round(add_to_cart / sessions * 100, 1) if sessions else 0),
            ("Checkout", checkout_starts, round(checkout_starts / sessions * 100, 1) if sessions else 0),
            ("Completed", orders_completed, round(orders_completed / sessions * 100, 2) if sessions else 0),
        ]
        funnel_html = '<div class="an-funnel">'
        for label, count, pct in funnel_steps:
            funnel_html += f"""
            <div class="an-funnel-step">
                <div class="an-funnel-bar-wrap"><div class="an-funnel-bar" style="width:{max(pct, 1)}%"></div></div>
                <div class="an-funnel-info">
                    <div class="an-funnel-label">{label}</div>
                    <div class="an-funnel-count">{count:,}</div>
                    <div class="an-funnel-pct">{pct}%</div>
                </div>
            </div>"""
        funnel_html += '</div>'

        # Device donut (CSS-only)
        device_colors = {"mobile": "#3B82F6", "desktop": "#22C55E", "tablet": "#F59E0B", "other": "#8B5CF6"}
        device_segments = ""
        device_legend = ""
        offset = 0
        for d in devices:
            pct = round(d["cnt"] / total_device * 100)
            color = device_colors.get(d["device"], "#6B7280")
            device_segments += f'{color} {offset}% {offset + pct}%, '
            offset += pct
            device_legend += f'<div class="an-legend-item"><span class="an-legend-dot" style="background:{color}"></span>{d["device"].title()} <span class="an-legend-val">{d["cnt"]:,} ({pct}%)</span></div>'
        if not devices:
            device_segments = "var(--surface2) 0% 100%,"
            device_legend = '<div class="an-legend-item" style="color:var(--muted)">No data</div>'
        donut_bg = f"conic-gradient({device_segments.rstrip(', ')})"

        device_html = f"""
        <div class="an-donut-wrap">
            <div class="an-donut" style="background:{donut_bg}">
                <div class="an-donut-center">
                    <div class="an-donut-total">{sessions:,}</div>
                    <div class="an-donut-sub">sessions</div>
                </div>
            </div>
            <div class="an-legend">{device_legend}</div>
        </div>
        """

        # Referrer horizontal bars
        ref_html = ""
        for r in referrers:
            pct = int(r["cnt"] / max_ref * 100)
            ref_html += f"""
            <div class="an-hbar-row">
                <div class="an-hbar-label">{h(r['source'])}</div>
                <div class="an-hbar-track"><div class="an-hbar-fill" style="width:{max(pct,2)}%"></div></div>
                <div class="an-hbar-val">{r['cnt']:,}</div>
            </div>"""
        if not ref_html:
            ref_html = '<div class="an-empty-chart">No referrer data</div>'

        # Top pages table
        pages_html = ""
        for p in top_pages:
            pages_html += f'<tr><td class="an-page-path">{h(p["pg"])}</td><td class="an-page-cnt">{p["cnt"]:,}</td></tr>'
        if not pages_html:
            pages_html = '<tr><td colspan="2" style="text-align:center;color:var(--muted)">No page data</td></tr>'

        # Top products horizontal bars
        prod_html = ""
        for p in top_products:
            pct = int(p["revenue"] / max_prod_rev * 100)
            prod_html += f"""
            <div class="an-hbar-row">
                <div class="an-hbar-label">{h(p['name'])}</div>
                <div class="an-hbar-track"><div class="an-hbar-fill prod" style="width:{max(pct,2)}%"></div></div>
                <div class="an-hbar-val">{money_inr(p['revenue'])}<br><span class="muted" style="font-size:11px">{p['units']} sold</span></div>
            </div>"""
        if not prod_html:
            prod_html = '<div class="an-empty-chart">No product sales data</div>'

        # Leads & Bookings mini cards
        extra_kpis = f"""
        <div class="an-kpi-grid" style="margin-top:24px">
            <div class="an-kpi-card">
                <div class="an-kpi-label">Leads</div>
                <div class="an-kpi-value">{leads_count}</div>
                {change_html(leads_count, prev_leads)}
            </div>
            <div class="an-kpi-card">
                <div class="an-kpi-label">Bookings</div>
                <div class="an-kpi-value">{bookings_count}</div>
            </div>
            <div class="an-kpi-card">
                <div class="an-kpi-label">Avg Order Value</div>
                <div class="an-kpi-value">{money_inr(avg_order)}</div>
            </div>
            <div class="an-kpi-card">
                <div class="an-kpi-label">Returning Rate</div>
                <div class="an-kpi-value">{returning_rate}%</div>
            </div>
        </div>
        """

        content = f"""
        <div class="page-header">
            <div>
                <div class="page-header-title">📊 Analytics</div>
                <div class="page-header-desc">{range_label} · Last refreshed just now</div>
            </div>
            <div class="an-range-bar">{range_btns}</div>
        </div>

        {kpi_html}

        <div class="an-grid-2" style="margin-top:24px">
            <div class="an-card">
                <div class="an-card-title">Total Sales Over Time</div>
                <div class="an-card-subtitle">{money_inr(total_sales_paise)} total</div>
                <div class="an-bar-chart">{sales_bars}</div>
            </div>
            <div class="an-card">
                <div class="an-card-title">Sales Breakdown</div>
                {breakdown_html}
            </div>
        </div>

        <div class="an-grid-2" style="margin-top:24px">
            <div class="an-card">
                <div class="an-card-title">Sessions Over Time</div>
                <div class="an-card-subtitle">{sessions:,} total sessions</div>
                <div class="an-bar-chart">{sess_bars}</div>
            </div>
            <div class="an-card">
                <div class="an-card-title">Conversion Funnel</div>
                <div class="an-card-subtitle">{conv_rate}% overall conversion</div>
                {funnel_html}
            </div>
        </div>

        <div class="an-grid-3" style="margin-top:24px">
            <div class="an-card">
                <div class="an-card-title">Sessions by Device</div>
                {device_html}
            </div>
            <div class="an-card">
                <div class="an-card-title">Sessions by Referrer</div>
                {ref_html}
            </div>
            <div class="an-card">
                <div class="an-card-title">Top Pages</div>
                <table class="an-pages-table">
                    <tr><th>Page</th><th>Views</th></tr>
                    {pages_html}
                </table>
            </div>
        </div>

        <div class="an-grid-2" style="margin-top:24px">
            <div class="an-card">
                <div class="an-card-title">Top Products by Revenue</div>
                {prod_html}
            </div>
            <div class="an-card">
                <div class="an-card-title">Additional Metrics</div>
                {extra_kpis}
            </div>
        </div>
        """
        return self.send_html(dashboard_view("Analytics", content, "analytics", user, biz, businesses, qs))

    def handle_analytics_track(self, conn: sqlite3.Connection):
        data = self.parse_body()
        biz_id = data.get("business_id", "")
        event_name = data.get("event", "")
        event_data = data.get("data", "")
        session_id = data.get("session_id", "")
        referrer = data.get("referrer", "")
        page_path = data.get("page_path", "")
        city = data.get("city", "")
        ua = self.headers.get("User-Agent", "")
        device_type = "desktop"
        ua_lower = ua.lower()
        if "mobile" in ua_lower or "android" in ua_lower or "iphone" in ua_lower:
            device_type = "mobile"
        elif "tablet" in ua_lower or "ipad" in ua_lower:
            device_type = "tablet"
        if biz_id and event_name:
            try:
                conn.execute(
                    "INSERT INTO analytics_events (business_id, event_name, event_data_json, session_id, referrer, user_agent, device_type, page_path, city) VALUES (?,?,?,?,?,?,?,?,?)",
                    (int(biz_id), event_name, event_data, session_id, referrer, ua, device_type, page_path, city or None),
                )
                conn.commit()
            except Exception:
                pass
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')


def run():
    conn = get_db()
    migrate(conn)
    seed_categories(conn)
    seed_demo_businesses(conn)
    conn.close()
    server = ThreadingHTTPServer(("127.0.0.1", 8000), App)
    print("Server running at http://127.0.0.1:8000")
    server.serve_forever()


if __name__ == "__main__":
    run()
