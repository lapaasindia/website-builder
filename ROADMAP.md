# SoloPages — Roadmap & Pending Tasks

> **Competitor benchmark:** Shopify  
> **Last updated:** Feb 11, 2026

---

## What's Already Built

| Area | Features |
|------|----------|
| **Storefront** | Public business profile, product/service detail pages, themes, templates |
| **Products** | CRUD, pricing, compare-at price, SKU, stock qty, categories |
| **Services** | CRUD, duration, pricing, booking form |
| **Cart & Checkout** | localStorage cart, form-based checkout, order confirmation |
| **Orders** | Status tracking, payment status, order detail, tags |
| **Bookings** | Service bookings, status management |
| **Leads/CRM** | Kanban pipeline, list view, tags, notes, tasks |
| **Inbox** | Unified view of orders + bookings + leads |
| **Analytics** | Sessions, sales, conversion funnel, devices, referrers, top pages/products |
| **Team** | Invite staff, owner/staff roles |
| **Website Builder** | Multi-page, block-based editor, draft/publish |
| **Profile Editor** | Drag-drop sections, enable/disable, 18+ module types |
| **Templates & Themes** | Multiple templates + visual themes |
| **Reviews** | Customer reviews with admin moderation |
| **Auth** | OTP-based phone login |
| **SEO** | Meta tags, Open Graph |
| **Directory** | Search, city pages, category pages |

---

## Pending Tasks — Prioritized

### Tier 1 — High Impact (Must-Have for Shopify Parity)

| # | Feature | Description | Effort | Status |
|---|---------|-------------|--------|--------|
| 1 | **Discount Codes / Coupons** | Create % off, flat off, min purchase, expiry date, usage limits. Apply at checkout. | Medium | Pending |
| 2 | **Product Variants** | Size, color, material options per product. Each variant can have its own price, stock, SKU, image. | Medium | Pending |
| 3 | **Image Upload** | Direct image upload from dashboard (currently URL-paste only). Store in `/static/uploads/`. | Medium | Pending |
| 4 | **Customer List** | View all customers (from orders/bookings/leads), order history per customer, total spend, last order date. | Easy | Pending |
| 5 | **Email / WhatsApp Notifications** | Order confirmation, status updates, booking reminders sent to customer via WhatsApp API or email. | Medium | Pending |
| 6 | **Inventory Auto-Deduct** | Automatically decrease stock on purchase. Show "Out of Stock" badge. Low-stock alerts in dashboard. | Easy | Pending |
| 7 | **Shipping & Tracking** | Add tracking number per order, shipping rates config, delivery status updates. | Medium | Pending |
| 8 | **Payment Gateway (Razorpay / UPI)** | Real online payments — Razorpay integration, UPI QR, payment confirmation webhook. | Hard | Pending |

### Tier 2 — Medium Impact (Builds Stickiness & Retention)

| # | Feature | Description | Effort | Status |
|---|---------|-------------|--------|--------|
| 9 | **Abandoned Cart Recovery** | Track carts that didn't convert (via analytics events). Dashboard view + WhatsApp reminder. | Medium | Pending |
| 10 | **Product Collections** | Group products into collections (e.g. "Summer Sale", "New Arrivals", "Best Sellers"). Display on storefront. | Easy | Pending |
| 11 | **Blog / Content Pages** | Blog post editor for SEO content marketing. Publish articles linked to the business. | Medium | Pending |
| 12 | **CSV Export / Import** | Export orders, products, customers as CSV. Import products from CSV. | Easy | Pending |
| 13 | **Tax / GST Settings** | Configure tax rates per business. Show tax breakdown on invoices and checkout. | Easy | Pending |
| 14 | **Refund Management** | Process full/partial refunds from order detail page. Track refund status. | Easy | Pending |
| 15 | **Order Invoice PDF** | Generate downloadable PDF invoice from order detail. Include business logo, GST, line items. | Medium | Pending |
| 16 | **Custom Domain** | Allow merchants to connect their own domain (e.g. `store.example.com`). | Hard | Pending |

### Tier 3 — Nice to Have (Differentiators)

| # | Feature | Description | Effort | Status |
|---|---------|-------------|--------|--------|
| 17 | **Wishlist / Save for Later** | Customers can save products. Increases return visits. | Easy | Pending |
| 18 | **Per-Product Reviews** | Reviews tied to specific products (not just business-level). Star ratings on product cards. | Easy | Pending |
| 19 | **Staff Permissions** | Granular role-based access — view-only, edit products, manage orders, full admin. | Medium | Pending |
| 20 | **Bulk Actions** | Bulk edit products (price, stock, status). Bulk update order statuses. | Easy | Pending |
| 21 | **Sitemap.xml** | Auto-generated sitemap for better SEO crawling by Google. | Easy | Pending |
| 22 | **Social Sharing** | Share buttons on product pages, WhatsApp catalog integration. | Easy | Pending |
| 23 | **Gift Cards** | Digital gift cards — purchase, redeem at checkout. | Medium | Pending |
| 24 | **Webhooks / API** | REST API for third-party integrations (Zapier, custom apps). | Hard | Pending |

---

## Recommended Build Order

The following order maximizes merchant value with the least effort first:

```
Phase 1 — Core Commerce (Week 1-2)
├── 1. Discount Codes / Coupons
├── 6. Inventory Auto-Deduct + Low Stock Alerts
├── 4. Customer List
└── 12. CSV Export

Phase 2 — Product Experience (Week 3-4)
├── 3. Image Upload
├── 2. Product Variants
├── 10. Product Collections
└── 18. Per-Product Reviews

Phase 3 — Operations (Week 5-6)
├── 7. Shipping & Tracking
├── 13. Tax / GST Settings
├── 14. Refund Management
└── 15. Order Invoice PDF

Phase 4 — Growth & Engagement (Week 7-8)
├── 5. Email / WhatsApp Notifications
├── 9. Abandoned Cart Recovery
├── 11. Blog / Content Pages
└── 21. Sitemap.xml

Phase 5 — Scale (Week 9+)
├── 8. Payment Gateway (Razorpay / UPI)
├── 16. Custom Domain
├── 19. Staff Permissions
└── 24. Webhooks / API
```

---

## Key Architectural Notes

- **Database:** SQLite (`data/app.db`) — works for single-server, consider PostgreSQL for scale.
- **Server:** Python `http.server` — no framework. Consider migrating to FastAPI/Flask for middleware, async, etc.
- **Frontend:** Server-rendered HTML + vanilla JS. No React/Vue — keeps it simple but limits interactivity.
- **Storage:** No file upload — only URL references. Image upload will need a `/static/uploads/` directory + multipart form handling.
- **Payments:** Currently COD/manual only. Razorpay integration needs API keys + webhook endpoint.
- **Notifications:** No email/SMS infra. Options: Resend (email), WhatsApp Business API, or Twilio.

---

## Completed Tasks

- [x] Analytics dashboard (Shopify-style with KPIs, charts, funnel)
- [x] Event tracking pipeline (page_view, add_to_cart, checkout_start)
- [x] Dark theme select dropdown fix
- [x] Product detail page tracking
- [x] Service detail page tracking
- [x] Checkout tracking
- [x] Device type detection
- [x] Referrer & page path tracking
