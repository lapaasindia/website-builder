"""Seed 29 demo businesses — one per template — with products, services, reviews, FAQs."""
import json
import sqlite3


def seed_demo_businesses(conn: sqlite3.Connection) -> None:
    exists = conn.execute("SELECT COUNT(*) AS c FROM businesses WHERE slug='glamour-salon'").fetchone()["c"]
    if exists:
        return
    demo_user = conn.execute("SELECT id FROM users LIMIT 1").fetchone()
    if not demo_user:
        conn.execute("INSERT INTO users (phone, display_name, role) VALUES ('9000000001','Demo Owner','owner')")
        conn.commit()
        demo_user = conn.execute("SELECT id FROM users ORDER BY id DESC LIMIT 1").fetchone()
    uid = demo_user["id"]
    cat_map = {}
    for row in conn.execute("SELECT id, name FROM categories").fetchall():
        cat_map[row["name"]] = row["id"]

    for biz in _all_businesses():
        cat_id = cat_map.get(biz.get("category"))
        cur = conn.execute(
            """INSERT INTO businesses (owner_user_id,name,slug,description,phone,whatsapp,email,
               category_id,city,locality,pincode,address,hours_json,photos_json,
               is_payments_enabled,tagline,template_id,theme) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?)""",
            (uid, biz["name"], biz["slug"], biz["desc"], biz["phone"], biz["phone"], biz["email"],
             cat_id, biz["city"], biz["locality"], biz["pincode"], biz["address"],
             json.dumps({"text": biz["hours"]}), json.dumps(biz.get("photos", [])),
             biz["tagline"], biz["template_id"], biz["theme"]))
        bid = cur.lastrowid
        for p in biz.get("products", []):
            dj = json.dumps(p["detail"], ensure_ascii=False) if p.get("detail") else None
            conn.execute(
                """INSERT INTO products (business_id,name,slug,description,price_paise,stock_qty,
                   image_url,category,compare_at_price_paise,sku,detail_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (bid, p["name"], _slug(p["name"]), p.get("desc",""), p["price"],
                 p.get("stock",50), p.get("img"), p.get("cat"), p.get("mrp"), p.get("sku"), dj))
        for s in biz.get("services", []):
            dj = json.dumps(s["detail"], ensure_ascii=False) if s.get("detail") else None
            conn.execute(
                "INSERT INTO services (business_id,name,slug,description,duration_minutes,price_paise,detail_json) VALUES (?,?,?,?,?,?,?)",
                (bid, s["name"], _slug(s["name"]), s.get("desc",""), s["dur"], s["price"], dj))
        for r in biz.get("reviews", []):
            conn.execute("INSERT INTO reviews (business_id,rating,name,comment,status) VALUES (?,?,?,?,'approved')",
                (bid, r["rating"], r["name"], r["comment"]))
        for i, f in enumerate(biz.get("faqs", [])):
            conn.execute("INSERT INTO business_faqs (business_id,question,answer,sort_order) VALUES (?,?,?,?)",
                (bid, f["q"], f["a"], i))
        conn.execute("INSERT OR REPLACE INTO business_metrics (business_id,key,value) VALUES (?,?,?)",
            (bid, "profile_views", 120 + abs(hash(biz["slug"])) % 500))
    conn.commit()


def _slug(name):
    o = []
    for ch in name.strip().lower():
        if ch.isalnum(): o.append(ch)
        elif ch in " -_": o.append("-")
    s = "".join(o)
    while "--" in s: s = s.replace("--", "-")
    return s.strip("-") or "item"


def _all_businesses():
    return _part1() + _part2()


def _part1():
    return [
        {"name":"Glamour Salon & Spa","slug":"glamour-salon","desc":"Premium beauty salon — haircuts, facials, bridal makeup, spa treatments in Koramangala.",
         "phone":"9876500001","email":"hello@glamoursalon.in","category":"Beauty & Wellness","city":"Bangalore","locality":"Koramangala","pincode":"560034",
         "address":"45, 80 Feet Road","hours":"Mon-Sat: 10am-8pm","photos":["https://images.unsplash.com/photo-1560066984-138dadb4c035?w=800"],
         "template_id":"starter","theme":"default","tagline":"Where Beauty Meets Luxury",
         "products":[
             {"name":"Keratin Treatment Kit","price":249900,"mrp":349900,"desc":"Professional keratin smoothing kit.","cat":"Hair Care","sku":"GS-KER-01"},
             {"name":"Organic Face Serum","price":89900,"mrp":129900,"desc":"Vitamin C + Hyaluronic acid serum.","cat":"Skincare","sku":"GS-SER-01"},
             {"name":"Bridal Makeup Kit","price":499900,"mrp":699900,"desc":"Complete bridal makeup collection.","cat":"Makeup","sku":"GS-BRD-01"},
         ],
         "services":[
             {"name":"Classic Haircut & Styling","price":79900,"dur":45,"desc":"Precision haircut with wash and blow-dry."},
             {"name":"Bridal Makeup Package","price":1499900,"dur":180,"desc":"Complete bridal look with trial session."},
             {"name":"Deep Tissue Massage","price":249900,"dur":90,"desc":"Full body massage with essential oils."},
         ],
         "reviews":[
             {"name":"Priya S.","rating":5,"comment":"Best salon in Bangalore! Bridal package was stunning."},
             {"name":"Ananya R.","rating":5,"comment":"Love their organic facials."},
             {"name":"Meera J.","rating":4,"comment":"Great haircut experience."},
         ],
         "faqs":[{"q":"Do you accept walk-ins?","a":"Yes! Walk-ins welcome, booking recommended for bridal."},
                 {"q":"What brands do you use?","a":"L'Oréal Professional, Schwarzkopf, MAC."}]},

        {"name":"PureGlow Skincare","slug":"pureglow-skincare","desc":"Revolutionary anti-aging serum with plant stem cells. Ships Pan India.",
         "phone":"9876500002","email":"care@pureglow.in","category":"Beauty & Wellness","city":"Mumbai","locality":"Andheri West","pincode":"400053",
         "address":"Online — Ships Pan India","hours":"Online 24/7",
         "photos":["https://images.unsplash.com/photo-1556228578-0d85b1a4d571?w=800"],
         "template_id":"single-product","theme":"minimal","tagline":"Science-Backed Skincare",
         "products":[
             {"name":"Anti-Aging Serum 30ml","price":189900,"mrp":259900,"desc":"Plant stem cell serum with retinol.","cat":"Serums","sku":"PG-SRM-30",
              "detail":[
                {"type":"highlights","title":"Why This Serum Works","items":[
                    {"icon":"🧬","title":"Plant Stem Cells","text":"Swiss apple stem cell technology that repairs and regenerates skin at the cellular level."},
                    {"icon":"⚡","title":"Fast Absorption","text":"Lightweight water-based formula absorbs in 30 seconds. No greasy residue."},
                    {"icon":"🛡️","title":"Clinically Tested","text":"92% of users saw visible wrinkle reduction in 4 weeks. Dermatologist approved."},
                    {"icon":"🌿","title":"100% Vegan & Cruelty-Free","text":"No parabens, sulfates, or artificial fragrances. Safe for sensitive skin."}]},
                {"type":"how_to_use","title":"How to Apply","steps":[
                    "Cleanse face with lukewarm water and pat dry gently.",
                    "Apply 3-4 drops of serum on fingertips.",
                    "Dot on forehead, cheeks, chin and neck.",
                    "Gently massage in upward circular motions for 60 seconds.",
                    "Wait 2 minutes, then follow with moisturizer or sunscreen."]},
                {"type":"specifications","title":"Product Details","items":[
                    {"label":"Volume","value":"30ml / 1 fl oz"},
                    {"label":"Skin Type","value":"All skin types including sensitive"},
                    {"label":"Key Ingredients","value":"Retinol 0.5%, Hyaluronic Acid 2%, Plant Stem Cells"},
                    {"label":"Shelf Life","value":"24 months from manufacturing"},
                    {"label":"Made In","value":"India (GMP Certified Lab)"},
                    {"label":"Fragrance","value":"Fragrance-free"}]},
                {"type":"banner","heading":"LIMITED OFFER","text":"Buy 2 serums and get a free Day Cream SPF50 worth ₹1,499","bg_color":"#7c3aed","image_url":""},
                {"type":"large_image","image_url":"https://images.unsplash.com/photo-1620916566398-39f1143ab7be?w=1200","caption":"Clinically proven results — 92% wrinkle reduction in 4 weeks"},
                {"type":"video_slider","title":"Real Results from Real People","videos":[
                    {"thumbnail":"https://images.unsplash.com/photo-1596755389378-c31d21fd1273?w=400","url":"https://youtube.com/shorts/example1","label":"4.2K Views"},
                    {"thumbnail":"https://images.unsplash.com/photo-1512290923902-8a9f81dc236c?w=400","url":"https://youtube.com/shorts/example2","label":"8.7K Views"},
                    {"thumbnail":"https://images.unsplash.com/photo-1570172619644-dfd03ed5d881?w=400","url":"https://youtube.com/shorts/example3","label":"12.1K Views"},
                    {"thumbnail":"https://images.unsplash.com/photo-1522337360788-8b13dee7a37e?w=400","url":"https://youtube.com/shorts/example4","label":"3.5K Views"}]},
                {"type":"faq","title":"Common Questions","items":[
                    {"q":"How long before I see results?","a":"Most users notice smoother, more radiant skin within 7-10 days. Significant wrinkle reduction is typically visible after 4 weeks of consistent use."},
                    {"q":"Can I use this with other serums?","a":"Yes! Apply PureGlow serum first as it has the lightest consistency. Wait 2 minutes before layering other products."},
                    {"q":"Is it safe during pregnancy?","a":"The retinol concentration is 0.5% which is generally considered safe, but we recommend consulting your doctor before use during pregnancy."}]},
                {"type":"description","title":"The Science Behind PureGlow","content":"PureGlow Anti-Aging Serum combines cutting-edge Swiss biotechnology with time-tested Ayurvedic ingredients.\n\nOur patented PhytoCellTec™ technology uses apple stem cells from the ultra-rare Uttwiler Spätlauber apple to stimulate skin stem cell renewal. Combined with encapsulated retinol for deep wrinkle treatment and hyaluronic acid for intense hydration.\n\nEvery batch is manufactured in our GMP-certified facility in Pune and undergoes 14 quality checks before shipping. We source our botanicals from certified organic farms across India.\n\nJoin 50,000+ women who have transformed their skincare routine with PureGlow."}
              ]},
             {"name":"Day Cream SPF50","price":149900,"mrp":199900,"desc":"Lightweight moisturizer with UV protection.","cat":"Moisturizers","sku":"PG-DAY-50"},
         ],
         "services":[],"reviews":[{"name":"Rhea K.","rating":5,"comment":"Visible results in 2 weeks!"},{"name":"Simran G.","rating":5,"comment":"Best serum I've used."}],
         "faqs":[{"q":"Suitable for sensitive skin?","a":"Yes! Dermatologist-tested and fragrance-free."}]},

        {"name":"BeatDrop Audio","slug":"beatdrop-audio","desc":"Next-gen wireless earbuds — 50hr battery, ANC, spatial audio.",
         "phone":"9876500003","email":"hello@beatdrop.in","category":"Electronics","city":"Delhi","locality":"Connaught Place","pincode":"110001",
         "address":"Online + Retail Partners","hours":"Online 24/7",
         "photos":["https://images.unsplash.com/photo-1590658268037-6bf12f032f55?w=800"],
         "template_id":"product-launch","theme":"vibrant","tagline":"Sound Reimagined",
         "products":[
             {"name":"BeatDrop Pro X Earbuds","price":699900,"mrp":999900,"desc":"50hr battery, ANC, spatial audio, IPX5.","cat":"Audio","sku":"BD-PRX-BK"},
             {"name":"Charging Case (Extra)","price":149900,"mrp":199900,"desc":"Wireless charging case, USB-C + Qi.","cat":"Accessories","sku":"BD-CSE-01"},
         ],
         "services":[],"reviews":[{"name":"Arjun M.","rating":5,"comment":"ANC is insane for this price."},{"name":"Diya V.","rating":5,"comment":"Spatial audio is mind-blowing."}],
         "faqs":[{"q":"Warranty?","a":"2-year warranty. 30-day return policy."}]},

        {"name":"TerraCraft Ceramics","slug":"terracraft-ceramics","desc":"Handmade ceramic tableware from Khurja artisans.",
         "phone":"9876500004","email":"studio@terracraft.in","category":"Retail","city":"Jaipur","locality":"Amer Road","pincode":"302002",
         "address":"Studio 14, Craft Colony","hours":"Tue-Sun: 10am-6pm",
         "photos":["https://images.unsplash.com/photo-1565193566173-7a0ee3dbe261?w=800"],
         "template_id":"product-minimal","theme":"minimal","tagline":"Handmade With Heart",
         "products":[
             {"name":"Dinner Plate Set (4 pcs)","price":289900,"mrp":389900,"desc":"Hand-glazed stoneware in Ocean Blue.","cat":"Tableware","sku":"TC-PLT-04"},
             {"name":"Ceramic Mug — Speckled","price":69900,"mrp":89900,"desc":"350ml handmade mug.","cat":"Drinkware","sku":"TC-MUG-SW"},
             {"name":"Serving Bowl — Earth Tone","price":149900,"mrp":199900,"desc":"Large bowl with reactive glaze.","cat":"Tableware","sku":"TC-BWL-ET"},
         ],
         "services":[],"reviews":[{"name":"Nandini B.","rating":5,"comment":"Museum-grade quality."},{"name":"Vikram R.","rating":5,"comment":"Perfect housewarming gift."}],
         "faqs":[{"q":"Dishwasher safe?","a":"Yes! Dishwasher and microwave safe."}]},

        {"name":"PixelPerfect Studio","slug":"pixelperfect-studio","desc":"Premium web design & development studio for high-converting websites.",
         "phone":"9876500005","email":"hi@pixelperfect.in","category":"Professional Services","city":"Hyderabad","locality":"HITEC City","pincode":"500081",
         "address":"WeWork, Raheja Mindspace","hours":"Mon-Fri: 10am-7pm",
         "photos":["https://images.unsplash.com/photo-1460925895917-afdab827c52f?w=800"],
         "template_id":"single-service","theme":"default","tagline":"Websites That Convert",
         "products":[],
         "services":[
             {"name":"Landing Page Design","price":2499900,"dur":60,"desc":"High-converting single-page website with copywriting."},
             {"name":"Full Website (5 pages)","price":7499900,"dur":90,"desc":"Complete responsive website with SEO."},
             {"name":"Brand Identity Package","price":4999900,"dur":60,"desc":"Logo, colors, typography, brand guidelines."},
         ],
         "reviews":[{"name":"Rohit A.","rating":5,"comment":"Conversions went up 3x!"},{"name":"Farah K.","rating":5,"comment":"Beautiful landing page."}],
         "faqs":[{"q":"Timeline?","a":"Landing pages: 1-2 weeks. Full sites: 3-4 weeks."}]},

        {"name":"LegalEase Consultants","slug":"legalease-consult","desc":"Legal services for startups — company registration, trademark, GST compliance.",
         "phone":"9876500006","email":"consult@legalease.in","category":"Professional Services","city":"Chennai","locality":"T. Nagar","pincode":"600017",
         "address":"3rd Floor, Emerald Tower","hours":"Mon-Sat: 10am-7pm",
         "photos":["https://images.unsplash.com/photo-1589829545856-d10d557cf95f?w=800"],
         "template_id":"service-pro","theme":"ocean","tagline":"Legal Solutions Made Simple",
         "products":[],
         "services":[
             {"name":"Pvt Ltd Registration","price":999900,"dur":30,"desc":"End-to-end company incorporation in 7-10 days."},
             {"name":"Trademark Registration","price":599900,"dur":30,"desc":"Complete TM filing with search and govt fee."},
             {"name":"GST Registration","price":299900,"dur":30,"desc":"GST registration + first quarter filing."},
         ],
         "reviews":[{"name":"Suresh I.","rating":5,"comment":"Pvt Ltd registered in 8 days!"},{"name":"Lakshmi N.","rating":5,"comment":"Smooth trademark filing."}],
         "faqs":[{"q":"How long for registration?","a":"7-10 working days from document submission."}]},

        {"name":"SnapFrame Photography","slug":"snapframe-photo","desc":"Award-winning photography — weddings, portraits, product shoots.",
         "phone":"9876500007","email":"book@snapframe.in","category":"Events & Wedding","city":"Goa","locality":"Panjim","pincode":"403001",
         "address":"Beach Road Studio","hours":"By Appointment",
         "photos":["https://images.unsplash.com/photo-1554048612-b6a482bc67e5?w=800"],
         "template_id":"service-creative","theme":"vibrant","tagline":"Moments That Last Forever",
         "products":[
             {"name":"Canvas Print 16x24","price":349900,"mrp":449900,"desc":"Museum-quality canvas with frame.","cat":"Prints","sku":"SF-CNV-16"},
         ],
         "services":[
             {"name":"Wedding Photography","price":14999900,"dur":480,"desc":"Full-day — 2 photographers, 500+ photos, highlight reel."},
             {"name":"Product Photography","price":199900,"dur":60,"desc":"E-commerce shoot, 5 angles, retouched."},
             {"name":"Portrait Session","price":499900,"dur":120,"desc":"2-hour session, 30 edited photos."},
         ],
         "reviews":[{"name":"Ritika & Aman","rating":5,"comment":"Wedding photos are absolutely magical!"},{"name":"Snehal D.","rating":5,"comment":"Product photos boosted sales."}],
         "faqs":[{"q":"Destination weddings?","a":"Yes! Pan-India and international. Travel costs quoted separately."}]},

        {"name":"QuickFix Home Services","slug":"quickfix-home","desc":"Plumbing, electrical, AC repair, painting. Same-day service, 90-day warranty.",
         "phone":"9876500008","email":"book@quickfix.in","category":"Home Services","city":"Delhi","locality":"Dwarka","pincode":"110075",
         "address":"Serving all Delhi NCR","hours":"Mon-Sun: 8am-9pm",
         "photos":["https://images.unsplash.com/photo-1581578731548-c64695cc6952?w=800"],
         "template_id":"services-grid","theme":"default","tagline":"Expert Services at Your Doorstep",
         "products":[],
         "services":[
             {"name":"Plumbing Repair","price":49900,"dur":60,"desc":"Leaks, blockages, tap replacement."},
             {"name":"Electrician Visit","price":39900,"dur":60,"desc":"Wiring, switchboard, fan installation."},
             {"name":"AC Service & Repair","price":69900,"dur":90,"desc":"Deep cleaning, gas refill, compressor check."},
             {"name":"Full Home Painting","price":799900,"dur":480,"desc":"1BHK painting with primer and 2 coats."},
         ],
         "reviews":[{"name":"Rajesh K.","rating":5,"comment":"AC fixed in 2 hours!"},{"name":"Pooja M.","rating":4,"comment":"Clean painting work."},{"name":"Vikas G.","rating":5,"comment":"Best plumber in Delhi."}],
         "faqs":[{"q":"Visit fee?","a":"₹199 inspection fee adjusted against final bill."},{"q":"Warranty?","a":"90-day warranty on all repairs."}]},

        {"name":"Lotus Wellness Retreat","slug":"lotus-wellness","desc":"Ayurvedic treatments, massage, aromatherapy, meditation in Rishikesh.",
         "phone":"9876500009","email":"peace@lotuswellness.in","category":"Beauty & Wellness","city":"Rishikesh","locality":"Tapovan","pincode":"249192",
         "address":"Ganga View Road","hours":"Daily: 7am-8pm",
         "photos":["https://images.unsplash.com/photo-1544161515-4ab6ce6db874?w=800"],
         "template_id":"spa-wellness","theme":"elegant","tagline":"Restore. Rejuvenate. Reconnect.",
         "products":[
             {"name":"Ayurvedic Oil Set (3 oils)","price":129900,"mrp":179900,"desc":"Sesame, Brahmi, Ashwagandha.","cat":"Oils","sku":"LW-OIL-03"},
             {"name":"Herbal Bath Salts","price":89900,"mrp":119900,"desc":"Himalayan salt with lavender.","cat":"Bath","sku":"LW-BST-01"},
         ],
         "services":[
             {"name":"Abhyanga Oil Massage","price":349900,"dur":90,"desc":"Traditional warm oil full-body massage."},
             {"name":"Shirodhara Treatment","price":249900,"dur":60,"desc":"Warm oil stream on forehead for deep calm."},
             {"name":"7-Day Panchakarma Detox","price":4999900,"dur":120,"desc":"Complete Ayurvedic detox with meals and yoga."},
         ],
         "reviews":[{"name":"Sarah J.","rating":5,"comment":"Panchakarma was life-changing."},{"name":"Deepak N.","rating":5,"comment":"Shirodhara is an out-of-body experience."}],
         "faqs":[{"q":"Booking needed?","a":"Walk-ins for treatments. Panchakarma needs 1-week advance."}]},

        {"name":"GreenThumb Gardens","slug":"greenthumb-gardens","desc":"Gardening, landscaping, plant care for homes and offices in Bangalore.",
         "phone":"9876500010","email":"grow@greenthumb.in","category":"Home Services","city":"Bangalore","locality":"Indiranagar","pincode":"560038",
         "address":"Serving all Bangalore","hours":"Mon-Sat: 7am-6pm",
         "photos":["https://images.unsplash.com/photo-1416879595882-3373a0480b5b?w=800"],
         "template_id":"home-services","theme":"default","tagline":"Bringing Life to Your Spaces",
         "products":[
             {"name":"Indoor Plant Kit (5 plants)","price":149900,"mrp":199900,"desc":"Easy-care plants with ceramic pots.","cat":"Plants","sku":"GT-KIT-05"},
         ],
         "services":[
             {"name":"Monthly Garden Maintenance","price":299900,"dur":120,"desc":"4 visits — pruning, fertilizing, pest control."},
             {"name":"Terrace Garden Setup","price":1499900,"dur":240,"desc":"Complete design with drip irrigation."},
         ],
         "reviews":[{"name":"Karthik R.","rating":5,"comment":"Transformed our terrace!"},{"name":"Swati H.","rating":4,"comment":"Reliable and fair pricing."}],
         "faqs":[{"q":"Do you provide plants?","a":"Yes! Everything included in the quoted price."}]},

        {"name":"Threads & Co. Boutique","slug":"threads-boutique","desc":"Handloom sarees, designer kurtis, Indo-Western wear from Indian weavers.",
         "phone":"9876500011","email":"shop@threads.co.in","category":"Retail","city":"Jaipur","locality":"C Scheme","pincode":"302001",
         "address":"17, Ashok Marg","hours":"Mon-Sat: 11am-8pm",
         "photos":["https://images.unsplash.com/photo-1558618666-fcd25c85f82e?w=800"],
         "template_id":"shop-boutique","theme":"elegant","tagline":"Handcrafted Elegance",
         "products":[
             {"name":"Banarasi Silk Saree","price":849900,"mrp":1199900,"desc":"Pure silk with gold zari work.","cat":"Sarees","sku":"TC-BSS-RB","stock":8},
             {"name":"Block Print Kurti","price":199900,"mrp":299900,"desc":"Hand block-printed cotton.","cat":"Kurtis","sku":"TC-BPK-IN","stock":25},
             {"name":"Chanderi Dupatta","price":149900,"mrp":199900,"desc":"Lightweight silk with zari border.","cat":"Accessories","sku":"TC-CDP-MG"},
             {"name":"Cotton Palazzo Set","price":249900,"mrp":349900,"desc":"Ajrakh print kurta + palazzo + dupatta.","cat":"Sets","sku":"TC-CPS-AJ"},
         ],
         "services":[],"reviews":[{"name":"Divya S.","rating":5,"comment":"Banarasi saree is gorgeous!"},{"name":"Neha A.","rating":5,"comment":"My go-to for festive shopping."}],
         "faqs":[{"q":"Custom tailoring?","a":"Yes! Blouse stitching and alterations, 3-5 days."},{"q":"Return policy?","a":"7-day return on unworn items with tags."}]},

        {"name":"Brew & Bite Café","slug":"brew-bite-cafe","desc":"Specialty coffee and artisan food. Single-origin beans from Coorg.",
         "phone":"9876500012","email":"hello@brewbite.in","category":"Restaurants & Cafes","city":"Pune","locality":"Koregaon Park","pincode":"411001",
         "address":"Lane 5, Near Osho Ashram","hours":"Daily: 8am-10pm",
         "photos":["https://images.unsplash.com/photo-1501339847302-ac426a4a7cbb?w=800"],
         "template_id":"shop-cafe","theme":"default","tagline":"Sip. Savor. Repeat.",
         "products":[
             {"name":"Espresso Blend 250g","price":59900,"mrp":79900,"desc":"Medium-dark roast, chocolate and nutty notes.","cat":"Coffee","sku":"BB-ESP-250"},
             {"name":"Cold Brew 500ml","price":44900,"mrp":59900,"desc":"Ready-to-dilute concentrate.","cat":"Beverages","sku":"BB-CLB-500"},
             {"name":"Almond Croissant","price":18900,"desc":"Buttery croissant with almond frangipane.","cat":"Pastries","sku":"BB-CRS-AL","stock":999},
         ],
         "services":[{"name":"Coffee Cupping Experience","price":99900,"dur":90,"desc":"Guided tasting of 6 single-origin coffees."}],
         "reviews":[{"name":"Aditya J.","rating":5,"comment":"Best coffee in Pune."},{"name":"Mira F.","rating":5,"comment":"Avocado toast + flat white = perfect."}],
         "faqs":[{"q":"WiFi?","a":"Yes! Free high-speed WiFi with power outlets at every table."}]},

        {"name":"WoodSoul Crafts","slug":"woodsoul-crafts","desc":"Handcrafted wooden furniture from reclaimed teak and sheesham.",
         "phone":"9876500013","email":"hello@woodsoul.in","category":"Retail","city":"Jodhpur","locality":"MIA","pincode":"342003",
         "address":"Workshop 9, Artisan Lane","hours":"Mon-Sat: 9am-6pm",
         "photos":["https://images.unsplash.com/photo-1555041469-a586c61ea9bc?w=800"],
         "template_id":"shop-artisan","theme":"minimal","tagline":"Crafted by Hand, Built to Last",
         "products":[
             {"name":"Teak Coffee Table","price":1499900,"mrp":1999900,"desc":"Live-edge reclaimed teak. 120x60cm.","cat":"Furniture","sku":"WS-CTB-01","stock":3},
             {"name":"Sheesham Bookshelf","price":899900,"mrp":1199900,"desc":"5-tier ladder design, 180cm.","cat":"Furniture","sku":"WS-BSF-05","stock":5},
             {"name":"Mango Wood Tray","price":149900,"mrp":199900,"desc":"Hand-carved with brass handles.","cat":"Décor","sku":"WS-STR-MG"},
         ],
         "services":[{"name":"Custom Furniture Order","price":4999900,"dur":60,"desc":"One-of-a-kind piece, 4-6 week delivery."}],
         "reviews":[{"name":"Aishwarya N.","rating":5,"comment":"Coffee table is a work of art."},{"name":"Manish K.","rating":5,"comment":"Custom dining table exceeded expectations."}],
         "faqs":[{"q":"Ship large furniture?","a":"Yes! Pan-India via specialized carriers."}]},

        {"name":"GadgetZone Electronics","slug":"gadgetzone-store","desc":"Smartphones, laptops, audio, wearables. Authorized Apple, Samsung, Sony dealer.",
         "phone":"9876500014","email":"sales@gadgetzone.in","category":"Electronics","city":"Bangalore","locality":"MG Road","pincode":"560001",
         "address":"42, Brigade Road","hours":"Mon-Sun: 10am-9pm",
         "photos":["https://images.unsplash.com/photo-1531297484001-80022131f5a1?w=800"],
         "template_id":"store-modern","theme":"default","tagline":"Tech for Every Lifestyle",
         "products":[
             {"name":"iPhone 16 Pro 256GB","price":13499900,"mrp":13999900,"desc":"A18 Pro, 48MP camera, titanium.","cat":"Phones","sku":"GZ-IP16-256","stock":15},
             {"name":"MacBook Air M3","price":11499900,"mrp":11999900,"desc":"M3 chip, 15hr battery, Liquid Retina.","cat":"Laptops","sku":"GZ-MBA-M3","stock":10},
             {"name":"Sony WH-1000XM5","price":2999900,"mrp":3499900,"desc":"Best ANC headphones, 30hr battery.","cat":"Audio","sku":"GZ-SNY-XM5"},
             {"name":"Anker 65W GaN Charger","price":299900,"mrp":399900,"desc":"3-port fast charger, travel-friendly.","cat":"Accessories","sku":"GZ-ANK-65W"},
         ],
         "services":[{"name":"Device Setup & Transfer","price":99900,"dur":60,"desc":"Complete setup, data transfer, tutorial."}],
         "reviews":[{"name":"Aakash P.","rating":5,"comment":"Best prices + great service."},{"name":"Tanya M.","rating":4,"comment":"Wide range, knowledgeable staff."}],
         "faqs":[{"q":"EMI available?","a":"Yes! No-cost EMI on products above ₹10,000."}]},

        {"name":"Vogue Luxe Fashion","slug":"vogue-luxe-fashion","desc":"Premium fashion — designer wear, ethnic, formal suits, luxury accessories.",
         "phone":"9876500015","email":"style@vogueluxe.in","category":"Retail","city":"Mumbai","locality":"Bandra","pincode":"400050",
         "address":"56 Linking Road","hours":"Mon-Sun: 11am-9pm",
         "photos":["https://images.unsplash.com/photo-1441984904996-e0b6ba687e04?w=800"],
         "template_id":"store-fashion","theme":"elegant","tagline":"Dress the Life You Want",
         "products":[
             {"name":"Italian Wool Blazer","price":1299900,"mrp":1799900,"desc":"Slim-fit imported Italian wool.","cat":"Men's Formal","sku":"VL-BLZ-CH","stock":12},
             {"name":"Silk Anarkali — Emerald","price":899900,"mrp":1299900,"desc":"Floor-length with gold sequin.","cat":"Women's Ethnic","sku":"VL-ANK-EG","stock":8},
             {"name":"Leather Crossbody Bag","price":499900,"mrp":699900,"desc":"Genuine leather, Tan and Black.","cat":"Accessories","sku":"VL-BAG-CR"},
         ],
         "services":[
             {"name":"Personal Styling Session","price":299900,"dur":90,"desc":"1-on-1 wardrobe audit and recommendations."},
             {"name":"Custom Men's Suit","price":2499900,"dur":60,"desc":"Bespoke suit, 2 fittings, 2-week delivery."},
         ],
         "reviews":[{"name":"Ranbir M.","rating":5,"comment":"Italian blazer fits like a dream."},{"name":"Zara S.","rating":5,"comment":"Ethnic collection is unmatched."}],
         "faqs":[{"q":"Alterations?","a":"Free basic alterations on all purchases."}]},
    ]


def _part2():
    return [
        {"name":"Spice Route Kitchen","slug":"spice-route-kitchen","desc":"Authentic South Indian meals delivered hot. Home-style cooking, daily menu.",
         "phone":"9876500016","email":"order@spiceroute.in","category":"Restaurants & Cafes","city":"Chennai","locality":"Adyar","pincode":"600020",
         "address":"Cloud Kitchen — Delivery Only","hours":"Lunch 11:30am-2:30pm, Dinner 6:30-9:30pm",
         "photos":["https://images.unsplash.com/photo-1585937421612-70a008356fbe?w=800"],
         "template_id":"store-food","theme":"vibrant","tagline":"Home-Cooked Goodness, Delivered",
         "products":[
             {"name":"South Indian Thali","price":19900,"desc":"Rice, sambar, rasam, 2 curries, papad, payasam.","cat":"Meals","sku":"SR-THV-01","stock":999},
             {"name":"Chettinad Chicken Biryani","price":24900,"desc":"Fragrant basmati with Chettinad spices.","cat":"Biryani","sku":"SR-CCB-01","stock":999},
             {"name":"Filter Coffee Kit","price":34900,"mrp":44900,"desc":"Ground 80-20 blend with brass filter.","cat":"Beverages","sku":"SR-FCK-20"},
             {"name":"Murukku Box 500g","price":24900,"mrp":29900,"desc":"Crunchy rice flour murukku, no preservatives.","cat":"Snacks","sku":"SR-MRK-500"},
         ],
         "services":[
             {"name":"Weekly Meal Plan (5 days)","price":149900,"dur":30,"desc":"Lunch delivery Mon-Fri, rotating menu."},
             {"name":"Party Catering (per head)","price":59900,"dur":60,"desc":"Full South Indian meal, min 20 guests."},
         ],
         "reviews":[{"name":"Lakshmi S.","rating":5,"comment":"Exactly like grandmother's cooking!"},{"name":"Raj K.","rating":5,"comment":"Best tiffin service in Chennai."}],
         "faqs":[{"q":"Delivery areas?","a":"All Chennai. Free delivery above ₹300."}]},

        {"name":"BuildMart Hardware","slug":"buildmart-hardware","desc":"Building supplies — cement, paint, plumbing, electrical, tools. Contractor discounts.",
         "phone":"9876500017","email":"orders@buildmart.in","category":"Retail","city":"Ahmedabad","locality":"Naroda","pincode":"382330",
         "address":"NH-8, GIDC Estate","hours":"Mon-Sat: 8am-8pm",
         "photos":["https://images.unsplash.com/photo-1504148455328-c376907d081c?w=800"],
         "template_id":"mega-catalog","theme":"bento","tagline":"Everything You Need to Build",
         "products":[
             {"name":"UltraTech Cement 50kg","price":39900,"desc":"PPC grade, India's #1 cement.","cat":"Cement","sku":"BM-UTC-50","stock":500},
             {"name":"Asian Paints Royale 20L","price":649900,"mrp":749900,"desc":"Premium interior emulsion.","cat":"Paints","sku":"BM-APR-20L","stock":100},
             {"name":"Bosch Impact Drill Kit","price":349900,"mrp":449900,"desc":"13mm drill with 100-piece kit.","cat":"Tools","sku":"BM-BSH-DRL","stock":30},
             {"name":"CPVC Pipe Bundle (10 pcs)","price":199900,"mrp":249900,"desc":"Astral 1-inch pipes, 3m each.","cat":"Plumbing","sku":"BM-CPV-10","stock":150},
         ],
         "services":[{"name":"Bulk Delivery","price":49900,"dur":120,"desc":"Truck delivery for orders above ₹10,000."}],
         "reviews":[{"name":"Contractor Patel","rating":5,"comment":"Best hardware store. Great bulk pricing."},{"name":"Mukesh S.","rating":4,"comment":"Good range, helpful staff."}],
         "faqs":[{"q":"Contractor discounts?","a":"5-15% off bulk. Monthly credit for verified contractors."}]},

        {"name":"BookWorm Paradise","slug":"bookworm-paradise","desc":"Independent bookstore — 10,000+ titles, book club, author events.",
         "phone":"9876500018","email":"read@bookworm.in","category":"Retail","city":"Kolkata","locality":"College Street","pincode":"700073",
         "address":"23, Bankim Chatterjee Street","hours":"Mon-Sat: 10am-8pm",
         "photos":["https://images.unsplash.com/photo-1507842217343-583bb7270b66?w=800"],
         "template_id":"catalog-pro","theme":"default","tagline":"Every Book Has a Reader",
         "products":[
             {"name":"Atomic Habits — James Clear","price":49900,"mrp":69900,"desc":"#1 guide to building good habits.","cat":"Non-Fiction","sku":"BW-AH-01"},
             {"name":"Sapiens — Yuval Harari","price":54900,"mrp":69900,"desc":"A brief history of humankind.","cat":"Non-Fiction","sku":"BW-SAP-01"},
             {"name":"The Very Hungry Caterpillar","price":29900,"mrp":34900,"desc":"Classic children's picture book.","cat":"Children's","sku":"BW-VHC-01"},
             {"name":"BookWorm Tote Bag","price":19900,"mrp":29900,"desc":"Canvas tote — 'I'd Rather Be Reading'.","cat":"Merch","sku":"BW-TBG-01","stock":100},
         ],
         "services":[{"name":"Book Club Annual Membership","price":199900,"dur":30,"desc":"Monthly curated book + author meets + 10% off."}],
         "reviews":[{"name":"Arnab S.","rating":5,"comment":"Treasure trove on College Street."},{"name":"Ishita B.","rating":5,"comment":"Book club is wonderful."}],
         "faqs":[{"q":"Order specific titles?","a":"Yes! Special orders take 3-7 working days."}]},

        {"name":"Studio Nila Architecture","slug":"studio-nila-arch","desc":"Award-winning architecture & interior design. Residential, commercial, hospitality.",
         "phone":"9876500019","email":"hello@studionila.in","category":"Professional Services","city":"Bangalore","locality":"UB City","pincode":"560001",
         "address":"Level 12, UB Tower","hours":"Mon-Fri: 10am-7pm",
         "photos":["https://images.unsplash.com/photo-1487958449943-2429e8be8625?w=800"],
         "template_id":"portfolio","theme":"minimal","tagline":"Designing Spaces That Inspire",
         "products":[],
         "services":[
             {"name":"Residential Interior Design","price":9999900,"dur":60,"desc":"Complete design per room — concept, 3D, materials, supervision."},
             {"name":"Design Consultation (1hr)","price":499900,"dur":60,"desc":"Expert advice on layout, colors, materials, budgeting."},
         ],
         "reviews":[{"name":"Vikram I.","rating":5,"comment":"Our villa is a masterpiece."},{"name":"Café Collective","rating":5,"comment":"Footfall doubled after redesign."}],
         "faqs":[{"q":"Design process?","a":"Brief → Concept → 3D → Working drawings → Supervision."}]},

        {"name":"Dr. Mehra's Dental","slug":"mehra-dental","desc":"Advanced dental — cleanings, implants, braces, whitening. Pain-free treatments.",
         "phone":"9876500020","email":"smile@mehradental.in","category":"Healthcare","city":"Noida","locality":"Sector 62","pincode":"201301",
         "address":"A-45, 2nd Floor, Main Market","hours":"Mon-Sat: 10am-8pm",
         "photos":["https://images.unsplash.com/photo-1629909613654-28e377c37b09?w=800"],
         "template_id":"healthcare","theme":"ocean","tagline":"Your Smile, Our Passion",
         "products":[
             {"name":"Oral Care Kit","price":69900,"mrp":89900,"desc":"Electric toothbrush, floss, mouthwash.","cat":"Dental","sku":"MD-OCK-01"},
             {"name":"Whitening Strips (14 pairs)","price":149900,"mrp":199900,"desc":"Professional-grade, results in 7 days.","cat":"Whitening","sku":"MD-TWS-14"},
         ],
         "services":[
             {"name":"Check-up & Cleaning","price":99900,"dur":45,"desc":"Examination, X-ray, scaling, polishing."},
             {"name":"Root Canal Treatment","price":699900,"dur":90,"desc":"Single-sitting with microscope. Painless."},
             {"name":"Dental Implant","price":2999900,"dur":60,"desc":"Titanium implant + crown. 10-year warranty."},
             {"name":"Invisible Braces","price":8999900,"dur":30,"desc":"Clear aligners, 12-18 months. All-inclusive."},
         ],
         "reviews":[{"name":"Nitin S.","rating":5,"comment":"Zero pain root canal!"},{"name":"Poonam G.","rating":5,"comment":"Whitening results are amazing."}],
         "faqs":[{"q":"Is root canal painless?","a":"Yes! Advanced anesthesia + dental microscope for precision."}]},

        {"name":"Code & Chai — Dev","slug":"code-and-chai","desc":"Full-stack freelance dev — React, Node.js, Python. 7+ years building SaaS.",
         "phone":"9876500021","email":"dev@codeandchai.in","category":"Professional Services","city":"Remote","locality":"Anywhere","pincode":"560001",
         "address":"100% Remote — Based in Bangalore","hours":"Mon-Fri: 10am-7pm IST",
         "photos":["https://images.unsplash.com/photo-1498050108023-c5249f4df085?w=800"],
         "template_id":"freelancer","theme":"bento","tagline":"Ship Faster. Build Better.",
         "products":[{"name":"Website Starter Template","price":499900,"mrp":799900,"desc":"Next.js + Tailwind boilerplate with auth.","cat":"Templates","sku":"CC-WST-01"}],
         "services":[
             {"name":"MVP Development (4 weeks)","price":19999900,"dur":60,"desc":"Full-stack MVP — design to deployment."},
             {"name":"Hourly Consulting","price":399900,"dur":60,"desc":"Architecture review, code audit, pair programming."},
             {"name":"API Integration","price":4999900,"dur":45,"desc":"Connect any third-party API with documentation."},
         ],
         "reviews":[{"name":"StartupX","rating":5,"comment":"Built our SaaS in 6 weeks. Clean code, on time."},{"name":"Anand R.","rating":5,"comment":"Consulting saved us months."}],
         "faqs":[{"q":"Tech stack?","a":"React, Next.js, Node.js, Python, PostgreSQL, AWS."}]},

        {"name":"MathGenius Academy","slug":"mathgenius-academy","desc":"Math coaching — CBSE, ICSE, JEE, NEET, Olympiads. Expert faculty.",
         "phone":"9876500022","email":"learn@mathgenius.in","category":"Education","city":"Kota","locality":"Vigyan Nagar","pincode":"324005",
         "address":"301, Knowledge Tower","hours":"Mon-Sat: 8am-8pm",
         "photos":["https://images.unsplash.com/photo-1509062522246-3755977927d7?w=800"],
         "template_id":"education","theme":"ocean","tagline":"Unlock Your Mathematical Potential",
         "products":[
             {"name":"JEE Formula Book","price":29900,"mrp":39900,"desc":"Comprehensive formula handbook, 350 pages.","cat":"Books","sku":"MG-JFB-01"},
             {"name":"Practice Set (500 Qs)","price":19900,"mrp":24900,"desc":"Graded difficulty with video solutions.","cat":"Study Material","sku":"MG-PPS-500"},
         ],
         "services":[
             {"name":"JEE Crash Course (3 months)","price":2999900,"dur":120,"desc":"200+ hours, test series, doubt sessions."},
             {"name":"1-on-1 Online Tutoring","price":99900,"dur":60,"desc":"Personal math tutoring via Zoom."},
             {"name":"Olympiad Prep (6 months)","price":1999900,"dur":90,"desc":"IMO/RMO — advanced problem-solving."},
         ],
         "reviews":[{"name":"Aryan T.","rating":5,"comment":"99.2 percentile in JEE!"},{"name":"Isha G.","rating":5,"comment":"Daughter now loves math."}],
         "faqs":[{"q":"Free demo?","a":"Yes! 2 free demo classes, no commitment."}]},

        {"name":"Horizon Realty Group","slug":"horizon-realty","desc":"Premium real estate — luxury apartments, villas, commercial. RERA registered.",
         "phone":"9876500023","email":"info@horizonrealty.in","category":"Real Estate","city":"Gurgaon","locality":"Golf Course Road","pincode":"122002",
         "address":"Tower B, DLF Cyber City","hours":"Mon-Sat: 10am-7pm",
         "photos":["https://images.unsplash.com/photo-1560448204-e02f11c3d0e2?w=800"],
         "template_id":"real-estate","theme":"elegant","tagline":"Find Your Dream Property",
         "products":[],
         "services":[
             {"name":"Property Buying Consultation","price":0,"dur":60,"desc":"Free consultation — requirements, budget, locations."},
             {"name":"Property Valuation Report","price":999900,"dur":120,"desc":"Market analysis and fair value assessment."},
             {"name":"Rental Management","price":499900,"dur":60,"desc":"Tenant sourcing, agreement, rent collection."},
         ],
         "reviews":[{"name":"Rajat K.","rating":5,"comment":"Found perfect 3BHK at amazing price."},{"name":"Sunita M.","rating":5,"comment":"Sold property in 3 weeks above market rate."}],
         "faqs":[{"q":"Buyer fees?","a":"Free! Commission from seller/developer."},{"q":"RERA registered?","a":"Yes! All listings RERA compliant."}]},

        {"name":"Saffron & Thyme","slug":"saffron-thyme","desc":"Fine dining — Indian heritage flavors meet modern culinary artistry.",
         "phone":"9876500024","email":"reserve@saffronthyme.in","category":"Restaurants & Cafes","city":"Mumbai","locality":"Bandra West","pincode":"400050",
         "address":"23 Carter Road","hours":"Tue-Sun: 12-3pm, 7-11pm",
         "photos":["https://images.unsplash.com/photo-1414235077428-338989a2e8c0?w=800"],
         "template_id":"restaurant","theme":"elegant","tagline":"Heritage Meets Haute Cuisine",
         "products":[
             {"name":"Signature Spice Box","price":149900,"mrp":199900,"desc":"12 house-ground blends in wooden box.","cat":"Gourmet","sku":"ST-SPB-01"},
             {"name":"Cookbook — Chef Vikram","price":249900,"mrp":299900,"desc":"80 recipes, signed hardcover.","cat":"Books","sku":"ST-CBK-01"},
             {"name":"Artisanal Honey Set","price":89900,"mrp":119900,"desc":"3 single-origin honeys, 250ml each.","cat":"Gourmet","sku":"ST-HNY-01"},
         ],
         "services":[
             {"name":"Chef's Table (2 guests)","price":1499900,"dur":180,"desc":"7-course tasting menu with wine pairing."},
             {"name":"Private Dining (up to 12)","price":2999900,"dur":240,"desc":"Exclusive room with custom menu."},
         ],
         "reviews":[{"name":"Tara D.","rating":5,"comment":"Best fine dining in Mumbai."},{"name":"Anil K.","rating":5,"comment":"Chef's table experience was magical."}],
         "faqs":[{"q":"Reservations?","a":"Book online or call. Walk-ins subject to availability."}]},

        {"name":"IronForge Gym","slug":"ironforge-gym","desc":"Premium fitness center — strength, cardio, CrossFit, personal training. Open 5am-11pm.",
         "phone":"9876500025","email":"join@ironforge.in","category":"Fitness","city":"Hyderabad","locality":"Jubilee Hills","pincode":"500033",
         "address":"Road No. 36, Near KBR Park","hours":"Mon-Sun: 5am-11pm",
         "photos":["https://images.unsplash.com/photo-1534438327276-14e5300c3a48?w=800"],
         "template_id":"gym-fitness","theme":"vibrant","tagline":"Forge Your Strongest Self",
         "products":[
             {"name":"Whey Protein 1kg","price":249900,"mrp":349900,"desc":"25g protein/scoop, chocolate flavor.","cat":"Supplements","sku":"IF-WHP-1K"},
             {"name":"Gym Gloves — Premium","price":89900,"mrp":129900,"desc":"Leather with wrist support.","cat":"Gear","sku":"IF-GLV-01"},
             {"name":"Shaker Bottle 700ml","price":39900,"mrp":59900,"desc":"Leak-proof with mixing ball.","cat":"Accessories","sku":"IF-SHK-01"},
         ],
         "services":[
             {"name":"Monthly Gym Membership","price":299900,"dur":60,"desc":"Unlimited access to all equipment and group classes."},
             {"name":"Personal Training (12 sessions)","price":999900,"dur":60,"desc":"1-on-1 with certified trainer, diet plan included."},
             {"name":"CrossFit Bootcamp (1 month)","price":499900,"dur":60,"desc":"Daily 6am or 7pm sessions. All fitness levels."},
         ],
         "reviews":[{"name":"Arjun R.","rating":5,"comment":"Best gym in Hyderabad. Equipment is world-class."},{"name":"Priyanka S.","rating":5,"comment":"Personal training changed my life. Lost 15kg!"}],
         "faqs":[{"q":"Free trial?","a":"Yes! 3-day free trial pass, no commitment."},{"q":"Parking?","a":"Free parking for all members."}]},

        {"name":"RoyalAffairs Events","slug":"royal-affairs-events","desc":"Luxury wedding planning and event management. Destination weddings, corporate galas, private celebrations.",
         "phone":"9876500026","email":"plan@royalaffairs.in","category":"Events & Wedding","city":"Udaipur","locality":"Lake Pichola","pincode":"313001",
         "address":"The Lake Palace Road","hours":"Mon-Sat: 10am-8pm",
         "photos":["https://images.unsplash.com/photo-1519741497674-611481863552?w=800"],
         "template_id":"event-wedding","theme":"elegant","tagline":"Where Dreams Become Celebrations",
         "products":[
             {"name":"Wedding Invitation Suite","price":499900,"mrp":699900,"desc":"100 foil-pressed invitations with envelopes.","cat":"Stationery","sku":"RA-INV-100"},
             {"name":"Welcome Gift Hamper","price":349900,"mrp":449900,"desc":"Personalized guest welcome box with sweets and note.","cat":"Gifts","sku":"RA-WGH-01"},
         ],
         "services":[
             {"name":"Full Wedding Planning","price":49999900,"dur":120,"desc":"End-to-end — venue, décor, catering, entertainment, photography coordination."},
             {"name":"Day-of Coordination","price":9999900,"dur":60,"desc":"On-site manager ensuring everything runs perfectly on the big day."},
             {"name":"Corporate Event (per head)","price":299900,"dur":90,"desc":"Conference, gala, or team outing. AV, catering, décor included."},
         ],
         "reviews":[{"name":"Priya & Rahul","rating":5,"comment":"Our Udaipur wedding was a fairytale. Every detail was perfect."},{"name":"TechCorp India","rating":5,"comment":"Annual gala was spectacular. 500 guests, flawless execution."}],
         "faqs":[{"q":"Destination weddings?","a":"Udaipur, Jaipur, Goa, Kerala, and international. We handle everything."},{"q":"Budget range?","a":"We work with budgets from ₹10L to ₹5Cr+. Transparent pricing."}]},

        {"name":"MindShift Coaching","slug":"mindshift-coaching","desc":"Life & business coaching — leadership, career transitions, productivity, mindfulness.",
         "phone":"9876500027","email":"hello@mindshift.in","category":"Professional Services","city":"Mumbai","locality":"Powai","pincode":"400076",
         "address":"Hiranandani Gardens, Tower 3","hours":"Mon-Sat: 9am-6pm",
         "photos":["https://images.unsplash.com/photo-1552664730-d307ca884978?w=800"],
         "template_id":"coaching","theme":"minimal","tagline":"Transform Your Mindset, Transform Your Life",
         "products":[
             {"name":"Goal Setting Workbook","price":49900,"mrp":69900,"desc":"90-day structured journal for clarity and action.","cat":"Books","sku":"MS-GSW-01"},
             {"name":"Mindfulness Card Deck","price":29900,"mrp":39900,"desc":"52 weekly mindfulness exercises.","cat":"Tools","sku":"MS-MCD-52"},
         ],
         "services":[
             {"name":"1-on-1 Coaching (4 sessions)","price":1999900,"dur":60,"desc":"Monthly coaching package — goal setting, accountability, breakthroughs."},
             {"name":"Leadership Workshop (Group)","price":4999900,"dur":240,"desc":"Half-day workshop for teams of 10-20. Communication, delegation, vision."},
             {"name":"Career Transition Program","price":2999900,"dur":90,"desc":"6-session program — self-assessment, resume, interview prep, strategy."},
         ],
         "reviews":[{"name":"Anita P.","rating":5,"comment":"Coaching helped me get promoted to VP in 6 months."},{"name":"Rohan D.","rating":5,"comment":"Career transition program gave me clarity and confidence."}],
         "faqs":[{"q":"First session free?","a":"Yes! 30-minute discovery call to discuss your goals."},{"q":"Online or in-person?","a":"Both! Zoom sessions available worldwide."}]},

        {"name":"AutoElite Motors","slug":"autoelite-motors","desc":"Premium pre-owned cars — inspected, certified, warranty. Easy financing and exchange.",
         "phone":"9876500028","email":"drive@autoelite.in","category":"Automobile","city":"Pune","locality":"Hinjewadi","pincode":"411057",
         "address":"Phase 1, IT Park Road","hours":"Mon-Sun: 9am-8pm",
         "photos":["https://images.unsplash.com/photo-1492144534655-ae79c964c9d7?w=800"],
         "template_id":"auto-dealer","theme":"bento","tagline":"Drive Your Dream Car Today",
         "products":[
             {"name":"Car Ceramic Coating","price":1499900,"mrp":1999900,"desc":"9H ceramic protection, 3-year durability.","cat":"Detailing","sku":"AE-CRC-01"},
             {"name":"Dash Cam — 4K","price":699900,"mrp":899900,"desc":"Front + rear cam, night vision, GPS.","cat":"Accessories","sku":"AE-DCM-4K"},
             {"name":"Leather Seat Covers (Set)","price":499900,"mrp":699900,"desc":"Custom-fit PU leather, fits most sedans.","cat":"Interior","sku":"AE-LSC-01"},
         ],
         "services":[
             {"name":"Full Vehicle Inspection","price":299900,"dur":120,"desc":"200-point check — engine, suspension, electrical, body, interior."},
             {"name":"Car Detailing — Premium","price":499900,"dur":240,"desc":"Exterior wash, clay bar, polish, interior deep clean, AC sanitize."},
             {"name":"Exchange & Upgrade","price":0,"dur":60,"desc":"Free valuation of your current car. Instant exchange at best price."},
         ],
         "reviews":[{"name":"Sameer J.","rating":5,"comment":"Bought a certified BMW. Spotless condition, great price."},{"name":"Neeta W.","rating":5,"comment":"Exchange process was smooth and transparent."}],
         "faqs":[{"q":"Warranty on pre-owned?","a":"1-year warranty on engine and transmission. Extended plans available."},{"q":"Financing?","a":"EMI from ₹9,999/month. Tie-ups with HDFC, ICICI, SBI."}]},

        {"name":"PawsNClaws Pet Care","slug":"pawsnclaws-pets","desc":"Complete pet care — grooming, vet consultations, boarding, pet food & accessories.",
         "phone":"9876500029","email":"woof@pawsnclaws.in","category":"Retail","city":"Bangalore","locality":"HSR Layout","pincode":"560102",
         "address":"27th Main, 1st Sector","hours":"Mon-Sun: 9am-8pm",
         "photos":["https://images.unsplash.com/photo-1548199973-03cce0bbc87b?w=800"],
         "template_id":"pet-care","theme":"minimal","tagline":"Because They Deserve the Best",
         "products":[
             {"name":"Premium Dog Food 5kg","price":179900,"mrp":229900,"desc":"Grain-free, chicken & sweet potato formula.","cat":"Food","sku":"PC-DGF-5K"},
             {"name":"Cat Scratching Tower","price":249900,"mrp":349900,"desc":"4-tier sisal tower with hiding spots.","cat":"Accessories","sku":"PC-CST-01"},
             {"name":"Pet First Aid Kit","price":89900,"mrp":119900,"desc":"Essential supplies for emergencies.","cat":"Health","sku":"PC-FAK-01"},
             {"name":"Reflective Dog Harness","price":69900,"mrp":99900,"desc":"No-pull, padded, sizes S-XL.","cat":"Walking","sku":"PC-RDH-01"},
         ],
         "services":[
             {"name":"Full Grooming Session","price":149900,"dur":90,"desc":"Bath, haircut, nail trim, ear cleaning, teeth brushing."},
             {"name":"Vet Consultation","price":69900,"dur":30,"desc":"General check-up, vaccination, deworming."},
             {"name":"Pet Boarding (per night)","price":99900,"dur":1440,"desc":"AC rooms, 3 meals, playtime, daily photo updates."},
         ],
         "reviews":[{"name":"Aditi R.","rating":5,"comment":"My golden retriever loves grooming day here!"},{"name":"Vikash M.","rating":5,"comment":"Boarding service is fantastic. Daily photos gave us peace of mind."}],
         "faqs":[{"q":"Which pets do you handle?","a":"Dogs, cats, rabbits, birds, and small animals."},{"q":"Vaccination records needed?","a":"Yes, for boarding. We offer vaccinations too."}]},
    ]
