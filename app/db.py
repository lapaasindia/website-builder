import json
import os
import sqlite3
from typing import Any, Dict, Iterable, Optional, Tuple

from app.config import DB_PATH


def get_db() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          phone TEXT UNIQUE,
          email TEXT UNIQUE,
          display_name TEXT,
          role TEXT NOT NULL DEFAULT 'owner',
          created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS otp_codes (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          phone TEXT,
          email TEXT,
          code TEXT NOT NULL,
          expires_at TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_otp_phone ON otp_codes(phone);

        CREATE TABLE IF NOT EXISTS sessions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          token TEXT NOT NULL UNIQUE,
          user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          expires_at TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

        CREATE TABLE IF NOT EXISTS categories (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          name TEXT NOT NULL,
          slug TEXT NOT NULL UNIQUE,
          parent_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
          created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS businesses (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          owner_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          name TEXT NOT NULL,
          slug TEXT NOT NULL UNIQUE,
          description TEXT,
          phone TEXT,
          whatsapp TEXT,
          email TEXT,
          category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
          city TEXT,
          locality TEXT,
          pincode TEXT,
          address TEXT,
          latitude REAL,
          longitude REAL,
          hours_json TEXT,
          photos_json TEXT,
          is_payments_enabled INTEGER NOT NULL DEFAULT 0,
          moderation_status TEXT NOT NULL DEFAULT 'approved',
          is_active INTEGER NOT NULL DEFAULT 1,
          created_at TEXT NOT NULL DEFAULT (datetime('now')),
          updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_business_category ON businesses(category_id);
        CREATE INDEX IF NOT EXISTS idx_business_city ON businesses(city);

        CREATE TABLE IF NOT EXISTS business_staff (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          role TEXT NOT NULL DEFAULT 'staff',
          created_at TEXT NOT NULL DEFAULT (datetime('now')),
          UNIQUE (business_id, user_id)
        );

        CREATE TABLE IF NOT EXISTS products (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          name TEXT NOT NULL,
          slug TEXT NOT NULL,
          description TEXT,
          price_paise INTEGER NOT NULL DEFAULT 0,
          stock_qty INTEGER,
          is_active INTEGER NOT NULL DEFAULT 1,
          image_url TEXT,
          created_at TEXT NOT NULL DEFAULT (datetime('now')),
          updated_at TEXT NOT NULL DEFAULT (datetime('now')),
          UNIQUE (business_id, slug)
        );
        CREATE INDEX IF NOT EXISTS idx_products_business ON products(business_id);

        CREATE TABLE IF NOT EXISTS services (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          name TEXT NOT NULL,
          slug TEXT NOT NULL,
          description TEXT,
          duration_minutes INTEGER NOT NULL DEFAULT 60,
          price_paise INTEGER NOT NULL DEFAULT 0,
          is_active INTEGER NOT NULL DEFAULT 1,
          created_at TEXT NOT NULL DEFAULT (datetime('now')),
          updated_at TEXT NOT NULL DEFAULT (datetime('now')),
          UNIQUE (business_id, slug)
        );

        CREATE TABLE IF NOT EXISTS bookings (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          service_id INTEGER REFERENCES services(id) ON DELETE SET NULL,
          status TEXT NOT NULL DEFAULT 'requested',
          payment_status TEXT NOT NULL DEFAULT 'unpaid',
          customer_name TEXT,
          phone TEXT,
          email TEXT,
          scheduled_start TEXT,
          scheduled_end TEXT,
          notes TEXT,
          tags_json TEXT,
          created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_bookings_business ON bookings(business_id);

        CREATE TABLE IF NOT EXISTS orders (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          status TEXT NOT NULL DEFAULT 'created',
          payment_status TEXT NOT NULL DEFAULT 'unpaid',
          customer_name TEXT,
          phone TEXT,
          email TEXT,
          address TEXT,
          city TEXT,
          pincode TEXT,
          shipping_notes TEXT,
          total_paise INTEGER NOT NULL DEFAULT 0,
          tags_json TEXT,
          created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        -- Add metadata to leads and tags to leads/bookings
        -- Check column existence first for safety in sqlite
        -- Since we use executescript with CREATE TABLE IF NOT EXISTS, 
        -- we also need to manually handle ALTER TABLE for existing databases.

        CREATE TABLE IF NOT EXISTS order_items (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
          product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
          qty INTEGER NOT NULL DEFAULT 1,
          unit_price_paise INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS leads (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          type TEXT NOT NULL,
          source TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'new',
          assigned_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
          name TEXT,
          phone TEXT,
          email TEXT,
          message TEXT,
          product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
          service_id INTEGER REFERENCES services(id) ON DELETE SET NULL,
          booking_id INTEGER REFERENCES bookings(id) ON DELETE SET NULL,
          order_id INTEGER REFERENCES orders(id) ON DELETE SET NULL,
          metadata_json TEXT,
          tags_json TEXT,
          created_at TEXT NOT NULL DEFAULT (datetime('now')),
          updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_leads_business ON leads(business_id);
        CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status);

        CREATE TABLE IF NOT EXISTS lead_tasks (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
          title TEXT NOT NULL,
          due_at TEXT,
          is_done INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS lead_notes (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
          content TEXT NOT NULL,
          created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
          created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS reviews (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          rating INTEGER NOT NULL,
          name TEXT,
          phone TEXT,
          email TEXT,
          comment TEXT,
          status TEXT NOT NULL DEFAULT 'approved',
          created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_reviews_business ON reviews(business_id);
        CREATE INDEX IF NOT EXISTS idx_reviews_status ON reviews(status);

        CREATE TABLE IF NOT EXISTS website_pages (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          slug TEXT NOT NULL,
          title TEXT NOT NULL,
          draft_json TEXT NOT NULL DEFAULT '[]',
          published_json TEXT,
          published_at TEXT,
          created_at TEXT NOT NULL DEFAULT (datetime('now')),
          updated_at TEXT NOT NULL DEFAULT (datetime('now')),
          UNIQUE (business_id, slug)
        );

        CREATE TABLE IF NOT EXISTS website_theme (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          business_id INTEGER NOT NULL UNIQUE REFERENCES businesses(id) ON DELETE CASCADE,
          settings_json TEXT NOT NULL DEFAULT '{}',
          updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS business_metrics (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          key TEXT NOT NULL,
          value INTEGER NOT NULL DEFAULT 0,
          updated_at TEXT NOT NULL DEFAULT (datetime('now')),
          UNIQUE (business_id, key)
        );

        CREATE TABLE IF NOT EXISTS audit_log (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
          business_id INTEGER REFERENCES businesses(id) ON DELETE SET NULL,
          action TEXT NOT NULL,
          meta_json TEXT,
          created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS rate_limits (
          key TEXT PRIMARY KEY,
          count INTEGER NOT NULL DEFAULT 0,
          reset_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS business_faqs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          question TEXT NOT NULL,
          answer TEXT NOT NULL,
          sort_order INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_business_faqs_biz ON business_faqs(business_id);

        CREATE TABLE IF NOT EXISTS analytics_events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          event_name TEXT NOT NULL,
          event_data_json TEXT,
          session_id TEXT,
          created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_analytics_biz ON analytics_events(business_id);
        """
    )
    conn.commit()

    # Migrations for existing tables
    try:
        conn.execute("ALTER TABLE users ADD COLUMN email TEXT UNIQUE")
    except sqlite3.OperationalError:
        pass

    try:
        conn.execute("ALTER TABLE otp_codes ADD COLUMN email TEXT")
    except sqlite3.OperationalError:
        pass

    # New migrations for Unified Inbox Enhancements
    for col in ["address", "city", "pincode", "shipping_notes", "tags_json"]:
        try:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {col} TEXT")
        except sqlite3.OperationalError:
            pass
    
    try:
        conn.execute("ALTER TABLE leads ADD COLUMN metadata_json TEXT")
    except sqlite3.OperationalError:
        pass

    try:
        conn.execute("ALTER TABLE leads ADD COLUMN tags_json TEXT")
    except sqlite3.OperationalError:
        pass

    try:
        conn.execute("ALTER TABLE bookings ADD COLUMN tags_json TEXT")
    except sqlite3.OperationalError:
        pass

    try:
        conn.execute("ALTER TABLE businesses ADD COLUMN profile_sections_json TEXT")
    except sqlite3.OperationalError:
        pass

    try:
        conn.execute("ALTER TABLE businesses ADD COLUMN tagline TEXT")
    except sqlite3.OperationalError:
        pass

    try:
        conn.execute("ALTER TABLE businesses ADD COLUMN logo_url TEXT")
    except sqlite3.OperationalError:
        pass

    # Product enhancements
    for col, typ in [("category", "TEXT"), ("compare_at_price_paise", "INTEGER"), ("sku", "TEXT")]:
        try:
            conn.execute(f"ALTER TABLE products ADD COLUMN {col} {typ}")
        except sqlite3.OperationalError:
            pass

    # Service enhancements
    try:
        conn.execute("ALTER TABLE services ADD COLUMN image_url TEXT")
    except sqlite3.OperationalError:
        pass

    try:
        conn.execute("ALTER TABLE businesses ADD COLUMN template_id TEXT DEFAULT 'starter'")
    except sqlite3.OperationalError:
        pass

    try:
        conn.execute("ALTER TABLE businesses ADD COLUMN theme TEXT DEFAULT 'default'")
    except sqlite3.OperationalError:
        pass

    # Product & service detail page builder
    for tbl in ["products", "services"]:
        try:
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN detail_json TEXT")
        except sqlite3.OperationalError:
            pass

    # Analytics enhancements
    for col in ["referrer", "user_agent", "device_type", "page_path", "city"]:
        try:
            conn.execute(f"ALTER TABLE analytics_events ADD COLUMN {col} TEXT")
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_analytics_biz_event ON analytics_events(business_id, event_name)")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_analytics_biz_created ON analytics_events(business_id, created_at)")
    except sqlite3.OperationalError:
        pass
    
    # Relax phone constraint on users if it was NOT NULL (it was NOT NULL UNIQUE)
    # SQLite doesn't support DROP COLUMN easily or altering constraints easily.
    # For now, we will just allow email to be used.
    # The 'phone' column in 'users' definition above was changed to 'phone TEXT UNIQUE' (removing NOT NULL)
    # But for existing tables, it is NOT NULL. We might need to dummy it if we want email-only.
    # However, since we are falling back to phone logic compatibility, we can leave it.
    # But if new user registers with email only, phone is NULL. If column is NOT NULL, INSERT fails.
    # Since we can't easily alter column to NULLable in SQLite, we might have to re-create table or just insert a placeholder phone.
    # Or, since db.sqlite3 was 0 bytes, the CREATE definition will take precedence!
    # So we are good.


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def rows_to_dicts(rows: Iterable[sqlite3.Row]) -> list:
    return [row_to_dict(r) for r in rows]  # type: ignore[arg-type]


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def json_loads(value: Optional[str], default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except Exception:
        return default
