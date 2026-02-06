from app.db import get_db, migrate
conn = get_db()
migrate(conn)
print("Migration complete")
