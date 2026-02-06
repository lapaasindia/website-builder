# PRD — Solopages (India Business Directory + Ecommerce + Bookings + CRM + Website Builder)

## 1. Summary
Solopages is a multi‑tenant platform for **all business types in India** where:
- Consumers can **discover businesses**, **buy products** (if payments enabled), **book services**, or **submit enquiries**.
- Businesses can create a **directory listing**, publish a **full website** with a drag‑and‑drop builder, and manage all enquiries/orders/bookings in a **CRM**.
- Platform starts **free** and transitions to **freemium subscriptions**.

**Checkout model:** Per‑business checkout only.  
**Payments optional:** If not enabled, actions convert to **lead generation**.  
**Public website URL:** sub‑folder format `/b/<business-slug>` (no subdomain).

---

## 2. Goals & Success Metrics

### Goals
1. Fast onboarding for SMBs across India.
2. Strong SEO‑driven discovery and traffic.
3. High conversion from visits → enquiries/bookings/orders.
4. Retention via CRM + website builder.

### Metrics
- **North Star:** Qualified conversions per active business per month  
  (paid order OR confirmed booking OR qualified lead)
- Business growth: new businesses/week, profile completion %, publish rate
- Consumer growth: organic sessions, search → profile CTR, profile → action CTR
- CRM adoption: response time, pipeline usage, win rate
- Monetization readiness: % businesses enabling payments, upgrade intent

---

## 3. Personas
1. **Consumer** — searches local businesses, wants fast action.
2. **Business Owner** — wants leads + website + credibility.
3. **Business Staff** — manages leads/orders/bookings.
4. **Admin** — moderates content and categories.

---

## 4. Scope

### MVP Scope (Must‑Have)
- Directory search & discovery
- Business profiles with CTAs
- Lead capture + CRM pipeline
- Products + services + booking flows
- Website builder (block‑based, responsive)
- Admin console for categories + moderation
- SEO: schema, sitemap, canonical URLs
- Multi‑vendor cart
- Marketplace logistics/fulfillment
- Advanced marketing automation
- Native mobile apps

---

## 5. Functional Requirements

### 5.1 Directory Search
- Search by keyword, category, city, locality, pincode
- Business cards show name, category, city, rating, payments enabled badge
- SEO pages:  
  - `/category/<slug>`  
  - `/city/<city-slug>`  
  - `/search`

### 5.2 Business Profile
- Business details: name, description, photos, hours, address, contact
- CTAs: Call, WhatsApp, Enquire, Buy/Book
- Product and service previews
- Gallery
- Reviews + rating summary

### 5.3 Ecommerce (Per Business)
- Product catalog: name, price, description, stock, image
- Checkout form (when payments enabled)
- If payments disabled: product enquiry lead
- Order status management (created → paid → fulfilled/cancelled)

### 5.4 Service Bookings
- Service catalog with price + duration
- Booking request flow
- If payments disabled: booking lead
- Booking status management

### 5.5 CRM
- Unified lead inbox
- Pipeline stages: New → Contacted → Qualified → Won/Lost
- Assignment to staff
- Lead details (type/source/notes)

### 5.6 Website Builder
- Drag‑and‑drop block editor (block‑based)
- Pages: Home, About, Products, Services, Contact
- Blocks: Hero, Text, CTA, Image, Gallery, Products, Services, FAQ, Testimonials, Reviews, Map, Contact, Footer
- Publish pipeline: draft vs published

### 5.7 Admin Console
- Category management
- Business moderation
- Reviews moderation

---

## 6. Non‑Functional Requirements
- **Performance:** LCP < 2.5s on 4G
- **SEO:** canonical URLs, schema.org, sitemap, robots
- **Reliability:** 99.9% uptime post‑MVP
- **Security:** OTP auth, RBAC, rate limits
- **Compliance:** DPDP‑ready (consent + data retention)

---

## 7. SEO Requirements
- Structured data: LocalBusiness, Product, Service, AggregateRating
- `/sitemap.xml` and `/robots.txt`
- Fast image loading (lazy, async decode)
- Clean slugs and canonical tags

---

## 8. UX & Design Requirements
- Default **dark theme** with **green accent**
- Premium SaaS layout with:  
  - Hero + social proof  
  - Integrations strip  
  - Inspiration cards  
  - Feature grid  
  - Testimonials carousel  
  - Stats row  
  - CTA banner

---

## 9. Data Model (MVP)
- User, Session, OTP
- Business, BusinessLocation
- Category, Tag
- Product, Service
- Order, OrderItem
- Booking
- Lead, LeadTask
- Review
- WebsitePage, WebsiteTheme
- Metrics

---

## 10. Task List (Detailed Backlog)

### Epic A — Onboarding & Auth
- OTP auth for business owners
- User roles (owner, staff, admin)

### Epic B — Business Listings
- Business create/edit flow
- Photos/gallery support
- Listing moderation flags

### Epic C — Search & SEO
- Keyword/city/category search
- City/category SEO pages
- Sitemap + robots

### Epic D — CRM & Leads
- Lead capture from directory + websites
- Kanban pipeline
- Lead assignment + status updates

### Epic E — Ecommerce
- Product CRUD
- Order workflow + status updates
- Payments integration (phase 2)

### Epic F — Bookings
- Services CRUD
- Booking request workflow
- Booking status updates

### Epic G — Website Builder
- Drag‑drop editor
- Block library
- Publish pipeline
- Subfolder public sites `/b/<slug>`

### Epic H — Reviews
- Reviews submission
- Ratings summary
- Admin moderation

### Epic I — Admin
- Category management
- Reviews moderation
- Business moderation

### Epic J — Analytics
- Profile + site view tracking
- Dashboard metrics

---

## 11. Acceptance Tests
- Business can be created and published
- Search returns correct results
- Lead created from profile/website
- Product enquiry vs paid checkout works
- Booking request flow works
- Website builder publishes correctly
- Reviews submit + appear in profile
- Admin can hide reviews

---

## 12. Risks
- SEO scale: must avoid thin pages
- Payments/checkout compliance
- Spam leads/reviews → moderation tools required
