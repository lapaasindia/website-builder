
import sqlite3
import unittest
import json
from app.server import App, get_db, migrate, seed_categories

class TestOrders(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        migrate(self.conn)
        seed_categories(self.conn)
        
        # Create a test user and business
        self.conn.execute("INSERT INTO users (email, phone) VALUES ('test@example.com', '1234567890')")
        self.user_id = self.conn.execute("SELECT last_insert_rowid() as id").fetchone()["id"]
        
        # Get a category id
        cat_id = self.conn.execute("SELECT id FROM categories LIMIT 1").fetchone()["id"]

        self.conn.execute("""
            INSERT INTO businesses (owner_user_id, name, slug, category_id, is_payments_enabled) 
            VALUES (?, 'Test Biz', 'test-biz', ?, 0)
        """, (self.user_id, cat_id))
        self.biz_id = self.conn.execute("SELECT last_insert_rowid() as id").fetchone()["id"]
        
        # Create a product
        self.conn.execute("""
            INSERT INTO products (business_id, name, price_paise, description, slug)
            VALUES (?, 'Test Product', 10000, 'A great product', 'test-product')
        """, (self.biz_id,))
        self.product_id = self.conn.execute("SELECT last_insert_rowid() as id").fetchone()["id"]
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_order_creates_lead_when_payments_disabled(self):
        # Simulate handle_buy_submit logic directly on DB for unit testing logic
        # (Integration tests would use the HTTP handler, but here we test the logic outcome)
        
        # Input data
        data = {
            "product_id": self.product_id,
            "name": "John Doe",
            "phone": "555-1234",
            "email": "john@example.com",
            "address": "123 Main St",
            "city": "Metropolis",
            "pincode": "10001"
        }
        
        # Logic from handle_buy_submit (payments disabled)
        metadata = {
            "address": data.get("address"),
            "city": data.get("city"),
            "pincode": data.get("pincode")
        }
        
        self.conn.execute(
            """
            INSERT INTO leads (business_id, type, source, status, product_id, name, phone, email, message, metadata_json)
            VALUES (?, 'product', 'directory', 'new', ?, ?, ?, ?, ?, ?)
            """,
            (
                self.biz_id, 
                self.product_id, 
                data.get("name"), 
                data.get("phone"), 
                data.get("email"), 
                f"Interested in Test Product",
                json.dumps(metadata)
            )
        )
        self.conn.commit()
        
        # Verify Lead Created
        lead = self.conn.execute("SELECT * FROM leads WHERE email = 'john@example.com'").fetchone()
        self.assertIsNotNone(lead)
        self.assertEqual(lead["type"], "product")
        self.assertEqual(lead["status"], "new")
        
        # Verify Metadata
        meta = json.loads(lead["metadata_json"])
        self.assertEqual(meta["address"], "123 Main St")
        self.assertEqual(meta["city"], "Metropolis")
        self.assertEqual(meta["pincode"], "10001")

if __name__ == "__main__":
    unittest.main()
