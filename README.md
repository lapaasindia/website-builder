# Bharat Directory (MVP)

No-dependency prototype implementing the PRD: India-wide business directory + lead CRM + basic ecommerce/booking + website builder.

## Run locally

1. Ensure Python 3 is available.
2. Start the server:

```bash
python3 app/server.py
```

3. Open:

- http://127.0.0.1:8000

The SQLite DB is stored at `data/app.db`.

## URLs

- Directory profile: `/business/<slug>`
- Public website (subfolder, not subdomain): `/b/<slug>`
- SEO: `/sitemap.xml` and `/robots.txt`
- City SEO page: `/city/<city>`
- Category SEO page: `/category/<slug>`
- Dashboards: `/dashboard/orders`, `/dashboard/bookings`
- Team management: `/dashboard/team`
- Reviews: submit on business profiles and moderate at `/admin/reviews`

## Login (dev OTP)

- Enter a phone number on `/login`.
- The OTP is shown on-screen in development (no SMS integration in MVP).

## Admin

To access admin screens, set your user role to `admin` by running:

```bash
python3 -c "import sqlite3; c=sqlite3.connect('data/app.db'); c.execute(\"update users set role='admin' where id=1\"); c.commit(); print('done')"
```

Then visit `/admin`.
