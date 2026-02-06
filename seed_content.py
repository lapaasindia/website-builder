import sqlite3
import json

db_path = "data/app.db"
conn = sqlite3.connect(db_path)

# Update Business
description = "Experience the finest artisanal coffee and freshly baked pastries in the heart of Mumbai. A perfect spot for working, meeting friends, or just enjoying a quiet moment. We source our beans directly from Chikmagalur estates."
photos = [
    "/static/mini_site_food_1770198480010.png",
    "/static/testimonial_baker.png", 
    "/static/uploaded_media_0_1770197059653.png",
    "/static/uploaded_media_1_1770197059653.png"
]

conn.execute("""
    UPDATE businesses 
    SET description = ?, photos_json = ?, is_payments_enabled = 1
    WHERE id = 1
""", (description, json.dumps(photos)))

# Insert Products
# Clear existing first to avoid dupes if re-run
conn.execute("DELETE FROM products WHERE business_id = 1")

products = [
    ("Signature Cappuccino", 24000, "Rich espresso with velvety steamed milk foam.", "/static/uploaded_media_0_1770197059653.png"),
    ("Butter Croissant", 18000, "Classic French pastry, flaky and golden.", "/static/testimonial_baker.png"),
    ("Blueberry Cheesecake", 32000, "New York style creamy cheesecake with compote.", "/static/uploaded_media_2_1770197059653.png"),
    ("Avocado Toast", 45000, "Sourdough bread topped with mashed avocado and seeds.", "/static/uploaded_media_3_1770197059653.png")
]

for p in products:
    slug = p[0].lower().replace(" ", "-")
    conn.execute("""
        INSERT INTO products (business_id, name, price_paise, description, image_url, is_active, slug)
        VALUES (1, ?, ?, ?, ?, 1, ?)
    """, p + (slug,))

conn.commit()
print("Seeding complete.")
conn.close()
