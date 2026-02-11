# One-Page Ecommerce + Lead Engine — Refined Implementation Plan

> Transforms the business profile page (`/b/{slug}`) from a brochure into a conversion engine.
> Three jobs: **sell products**, **sell services**, **capture leads**.

---

## Design Principles

- **5-second rule**: Visitor must understand value + action in the first screen
- **One page, three intents**: Use intent tabs (Product | Service | Enquire) — no mixed messaging
- **Specific CTAs**: "Shop Best Seller" / "Book Free Consultation" / "Get Matched" — never generic "Get Started"
- **Mobile-first**: Big thumb-friendly CTAs, sticky bottom bar
- **Dark premium theme**: Already in place — extend with glass/soft-shadow cards, micro-animations
- **Performance targets**: LCP ≤ 2.5s, INP ≤ 200ms, CLS ≤ 0.1

---

## Current State (What Already Exists)

| Section | Status | Notes |
|---------|--------|-------|
| Sticky header/nav | ✅ Done | `bp-nav` with section links |
| Hero with cover image | ✅ Done | `bp-hero` — needs intent tabs |
| About section | ✅ Done | `bp-section` |
| Product grid | ✅ Done | `bp-product-card` — needs detail pages |
| Service cards | ✅ Done | `bp-service-card` — needs detail pages |
| Gallery | ✅ Done | `bp-gallery` |
| Reviews | ✅ Done | `bp-review-card` with rating summary |
| Contact/lead form | ✅ Done | Single-step form — needs 2-step upgrade |
| Footer | ✅ Done | `bp-footer` |
| Trust strip | ❌ Missing | |
| Intent tabs in hero | ❌ Missing | |
| Mobile bottom CTA | ❌ Missing | |
| Product detail page | ❌ Missing | |
| Service detail page | ❌ Missing | |
| Cart + checkout | ❌ Missing | |
| How It Works | ❌ Missing | |
| FAQ section | ❌ Missing | |
| Smart filters | ❌ Missing | |
| Event tracking | ❌ Missing | |

---

## Phase 6: Hero Intent Engine + Trust Strip + Mobile CTA [HIGH PRIORITY]

**Goal**: First screen drives engagement — visitors choose their intent immediately.

### 6a: Hero Intent Tabs
- Add 3 tabs inside hero: **Products** | **Services** | **Enquire**
- Each tab changes:
  - Headline text (outcome-based per intent)
  - Primary CTA button (Shop → Book → Get Matched)
  - Visual emphasis below fold (reorder sections based on intent)
- Default tab = Products (or auto-detect from URL param `?intent=service`)
- Pure JS tab switching, no page reload

### 6b: Trust Strip
- Immediately below hero
- Content: ⭐ rating | review count | "Verified Business" badge | category tags | "Secure Checkout" icon
- Pull data from existing `reviews` table (avg rating, count)
- Horizontal scroll on mobile

### 6c: Sticky Mobile Bottom CTA Bar
- Fixed bottom bar on mobile (hidden on desktop)
- Shows: business name + primary CTA button
- Auto-hides when scrolled to contact section (avoid duplicate CTA)
- CSS: `position: fixed; bottom: 0; z-index: 100`

### DB Changes
- None required (all data already exists)

### Files to Modify
- `app/server.py` — `handle_business_profile()` hero HTML
- `static/styles.css` — New CSS for intent tabs, trust strip, mobile CTA bar
- `static/app.js` — Tab switching JS

---

## Phase 7: Product & Service Detail Pages [HIGH PRIORITY]

**Goal**: Deep pages for SEO and conversion — visitors explore before buying.

### 7a: Product Detail Page (`/b/{slug}/product/{id}`)
- Large image (or gallery if multiple)
- Product name, price, description (full)
- Stock availability indicator
- "Add to Cart" button (primary) + "Enquire" button (secondary)
- Related products grid (same business)
- Reviews for this product (future: per-product reviews)
- Breadcrumb: Business > Products > Product Name
- SEO: `<title>`, `<meta description>`, structured data (`Product` schema)

### 7b: Service Detail Page (`/b/{slug}/service/{id}`)
- Service name, price, duration
- Full description / scope of work
- "Book Now" button (primary) + "Enquire" button (secondary)
- Process/timeline visual (if data available)
- Related services grid
- Breadcrumb: Business > Services > Service Name
- SEO: `<title>`, `<meta description>`, structured data (`Service` schema)

### Routes to Add
- GET `/b/{slug}/product/{id}` → `handle_product_detail()`
- GET `/b/{slug}/service/{id}` → `handle_service_detail()`

### DB Changes
- None required (products + services tables already exist)
- Future: `product_images` table for gallery, `product_reviews` for per-product reviews

### Files to Modify
- `app/server.py` — New handler methods + route matching
- `static/styles.css` — Product/service detail page styles

---

## Phase 8: Cart + Checkout + Thank You [HIGH PRIORITY]

**Goal**: Complete the purchase journey — visitor → buyer in one session.

### 8a: Cart Drawer
- Slide-out cart panel (right side)
- Triggered by "Add to Cart" button
- Shows: items, qty +/- controls, line totals, grand total
- "Proceed to Checkout" button
- Storage: `localStorage` (no server-side cart needed for MVP)
- Cart icon in sticky nav with item count badge
- Pure JS implementation in `app.js`

### 8b: Checkout Page (`/b/{slug}/checkout`)
- Clean single-page form:
  - Customer info: Name, Phone, Email
  - Delivery address (optional, based on business type)
  - Order summary (pulled from localStorage cart)
  - Payment method: COD / UPI / Online (configurable per business)
- Submit creates `orders` + `order_items` + `leads` records
- Redirects to thank-you page

### 8c: Thank You Page (`/b/{slug}/thank-you/{order_id}`)
- Order confirmation with details
- WhatsApp link to chat with business
- "Continue Shopping" link back to profile
- Upsell: "You might also like" product cards

### Routes to Add
- GET `/b/{slug}/checkout` → `handle_public_checkout()`
- POST `/b/{slug}/checkout` → `handle_public_checkout_submit()`
- GET `/b/{slug}/thank-you/{order_id}` → `handle_public_thank_you()`

### DB Changes
- None required (orders + order_items tables already exist)
- May add `businesses.payment_methods_json` field

### Files to Modify
- `app/server.py` — New handler methods + routes
- `static/styles.css` — Checkout + thank-you page styles
- `static/app.js` — Cart drawer logic (add/remove/update items, localStorage)

---

## Phase 9: Enhanced 2-Step Lead Capture [MEDIUM PRIORITY]

**Goal**: Better lead quality — low friction first step, qualification second step.

### 9a: 2-Step Lead Form
- Replace current single contact form with 2-step:
  - **Step 1** (visible): Name, Phone/Email, Need Type dropdown (Product/Service/General)
  - **Step 2** (slides in after Step 1): Budget range, Timeline, City
  - Step 2 is optional — user can skip and submit after Step 1
- Progress indicator (Step 1 of 2 / Step 2 of 2)
- Smooth JS animation between steps

### 9b: WhatsApp + Click-to-Call Integration
- WhatsApp floating button (bottom-right corner)
- Pre-filled WhatsApp message: "Hi, I found you on SoloPages. I'm interested in..."
- Click-to-call button in header and contact section
- Phone number from `businesses.phone` field

### DB Changes
- Add columns to `leads` table: `budget_range`, `timeline`, `city`
- Or store in existing `metadata_json` field

### Files to Modify
- `app/server.py` — Update contact form HTML + lead creation handler
- `static/styles.css` — 2-step form styles, WhatsApp button
- `static/app.js` — Multi-step form JS

---

## Phase 10: Content Sections — How It Works, FAQ, Testimonials [MEDIUM PRIORITY]

**Goal**: Build trust and reduce objections — content that converts.

### 10a: "How It Works" Section
- 3-step visual block:
  1. Choose (product/service/vendor) — 🔍 icon
  2. Compare (price, reviews, timeline) — ⚖️ icon
  3. Buy or Enquire — 🛒 icon
- Clean horizontal layout on desktop, vertical on mobile
- Positioned between services and reviews sections

### 10b: FAQ Section
- Accordion-style FAQ block
- Business owners can add FAQs from dashboard settings
- Focus on buying objections: delivery, refund, timeline, support, warranty
- New DB table: `business_faqs (id, business_id, question, answer, sort_order, created_at)`

### 10c: Enhanced Testimonials
- Upgrade existing reviews section
- Add "outcome proof" format: before/after snippets
- Counter animation: "X happy customers", "Y orders completed"
- Pull real data from orders + reviews tables

### DB Changes
- New table: `business_faqs`

### Files to Modify
- `app/server.py` — New sections in business profile + FAQ CRUD in dashboard
- `static/styles.css` — How It Works, FAQ accordion, enhanced testimonials
- `static/app.js` — Accordion toggle, counter animation

---

## Phase 11: Smart Filtering + Tracking + Polish [LOW PRIORITY]

**Goal**: Optimize discovery and measure everything.

### 11a: Smart Filter / Finder Block
- Filter chips above product/service grids: Category, Price Range, Rating
- "Top Picks" highlighted cards
- JS-powered filtering (no page reload)
- Each card: thumbnail, starting price, trust tags, "View Details" + "Enquire" buttons

### 11b: Event Tracking
- Track key events via JS:
  - `hero_cta_click`, `intent_tab_switch`
  - `card_view`, `add_to_cart`
  - `service_book_click`
  - `lead_form_start`, `lead_form_submit`
  - `whatsapp_click`, `checkout_start`, `purchase_complete`
- Store in new `analytics_events` table or send to external analytics
- Dashboard analytics view for business owners

### 11c: Performance Polish
- Lazy load images below fold
- Preload hero image
- Minimize CSS/JS (concatenate Phase CSS into main file)
- Responsive image sizes (`srcset`)
- Skeleton loading states for slow connections

### DB Changes
- New table: `analytics_events (id, business_id, event_name, event_data_json, session_id, created_at)`

### Files to Modify
- `app/server.py` — Filter logic, analytics endpoint, dashboard analytics page
- `static/styles.css` — Filter chips, skeleton states
- `static/app.js` — Filtering, event tracking, lazy loading

---

## Conversion Flows Summary

### Flow 1: Product Buyer
```
Hero (Products tab) → Product Card → Add to Cart → Cart Drawer → Checkout → Thank You
```

### Flow 2: Service Buyer
```
Hero (Services tab) → Service Card → Service Detail → Book Now / Lead Form → Follow-up
```

### Flow 3: Directory Lead
```
Hero (Enquire tab) → Browse/Filter → 2-Step Lead Form / WhatsApp / Click-to-Call
```

---

## One-Page Section Order (Final)

```
[Sticky Header + Nav]
[Hero + Intent Tabs + Primary CTA]
[Trust Strip]
[Smart Finder / Filters]            ← Phase 11
[Featured Products + Services]       ← Existing (enhanced)
[How It Works]                       ← Phase 10
[Testimonials + Results]             ← Phase 10
[Pricing + Packages]                 ← Phase 10
[2-Step Lead Form]                   ← Phase 9
[FAQ]                                ← Phase 10
[Final CTA]
[Footer]
[Mobile Bottom CTA Bar]             ← Phase 6
```

---

## Copy Starters

| Element | Copy |
|---------|------|
| Hero Headline | "Find the Right Option. Buy Fast. Grow Faster." |
| Hero Subheadline | "Compare trusted providers, buy products, or book services — all in one place." |
| CTA (Products) | "Shop Best Seller" |
| CTA (Services) | "Book Free Consultation" |
| CTA (Enquire) | "Get Matched Now" |
| Trust Strip | "⭐ 4.8 rating · 500+ happy customers · ✅ Verified Business · 🔒 Secure Checkout" |
| How It Works | "Choose → Compare → Buy" |
| Final CTA | "Get Best Match in 30 Seconds" |

---

## Priority Order for Implementation

1. **Phase 6** — Hero + Trust + Mobile CTA (first-screen impact)
2. **Phase 7** — Product/Service detail pages (SEO + deep conversion)
3. **Phase 8** — Cart + Checkout (complete purchase flow)
4. **Phase 9** — 2-step lead form + WhatsApp (lead quality)
5. **Phase 10** — Content sections (trust building)
6. **Phase 11** — Filtering + tracking + polish (optimization)
