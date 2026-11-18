"""Fictional demonstration cafés and menus for the college project."""

from models import Cafe, CafePhoto, MenuCategory, MenuItem, db


CAFE_IMAGE = "https://images.unsplash.com/photo-1554118811-1e0d58224f24?auto=format&fit=crop&w=1200&q=85"
MENU_IMAGES = {
    "Coffee": "https://images.unsplash.com/photo-1495474472287-4d71bcdd2085?auto=format&fit=crop&w=800&q=80",
    "Tea": "https://images.unsplash.com/photo-1544787219-7f47ccb76574?auto=format&fit=crop&w=800&q=80",
    "Cold beverages": "https://images.unsplash.com/photo-1517701604599-bb29b565090c?auto=format&fit=crop&w=800&q=80",
    "Snacks": "https://images.unsplash.com/photo-1571091718767-18b5b1457add?auto=format&fit=crop&w=800&q=80",
    "Desserts": "https://images.unsplash.com/photo-1578985545062-69928b1d9587?auto=format&fit=crop&w=800&q=80",
    "Main course": "https://images.unsplash.com/photo-1473093295043-cdd812d0e601?auto=format&fit=crop&w=800&q=80",
}


CAFES = [
    ("Blue Pot Courtyard Demo", "Jaipur", "C-Scheme", "Budget-friendly", "Study-friendly", "Quiet indoor tables, Wi-Fi, power outlets", 650, "A calm courtyard café concept for reading, laptop work, and long coffee breaks.", "B-12, C-Scheme, Jaipur"),
    ("Gulabi Roastery Demo", "Jaipur", "Vaishali Nagar", "Aesthetic", "Cozy", "Wi-Fi, indoor seating, pastry counter", 900, "A warm, pink-toned roastery concept with comfortable booths and small-batch coffee.", "21, Gautam Marg, Vaishali Nagar, Jaipur"),
    ("Hawa Mahal Brew Room Demo", "Jaipur", "Old City", "Rooftop", "Friends", "Rooftop, heritage views, outdoor seating", 1200, "A fictional rooftop stop for evening chai and city views near Jaipur's old quarter.", "4, Tripolia Bazaar, Jaipur"),
    ("Marigold Table Demo", "Jaipur", "Malviya Nagar", "Outdoor", "Friends", "Garden seating, board games, parking", 1000, "A garden café concept designed for weekend catch-ups and shared plates.", "D-8, Malviya Nagar, Jaipur"),
    ("Amber Nook Café Demo", "Jaipur", "Amer", "Cozy", "Outdoor", "Terrace, outdoor seating, heritage area", 850, "A small, relaxed café concept with shaded terrace seating on the way to Amer Fort.", "18, Amer Road, Amer, Jaipur"),
    ("Pink City Pour House Demo", "Jaipur", "Bani Park", "Budget-friendly", "Study-friendly", "Wi-Fi, power outlets, quiet corner", 550, "An affordable neighborhood café concept with a simple menu and quiet work tables.", "7, Bani Park, Jaipur"),
    ("Jal Mahal Java Garden Demo", "Jaipur", "Jal Mahal", "Outdoor", "Aesthetic", "Garden seating, lake-side walk, outdoor seating", 1100, "A fictional garden café concept for a slow afternoon and fresh air.", "2, Amber Road, Jaipur"),
    ("Rangrez Coffee Studio Demo", "Jaipur", "Raja Park", "Aesthetic", "Friends", "Art wall, Wi-Fi, group tables", 950, "A colorful café and art-studio concept with space for groups and creative meetups.", "34, Raja Park, Jaipur"),
    ("Kesar & Kettle Demo", "Jaipur", "Mansarovar", "Budget-friendly", "Cozy", "Tea bar, indoor seating, takeaway", 600, "A fictional tea-first café concept serving familiar snacks in a comfortable neighborhood setting.", "11, Madhyam Marg, Mansarovar, Jaipur"),
    ("Nahargarh Sunset Deck Demo", "Jaipur", "Pink City", "Rooftop", "Friends", "Rooftop, sunset seating, group tables", 1400, "A made-up rooftop dining concept for groups looking for sunset views.", "5, MI Road, Jaipur"),
    ("The Little Library Latte Demo", "Jaipur", "Tonk Road", "Study-friendly", "Cozy", "Bookshelf, Wi-Fi, power outlets, quiet zone", 700, "A bookshop café concept with quiet seats for study sessions and reading.", "16, Tonk Road, Jaipur"),
    ("Bapu Bazaar Bean Stop Demo", "Jaipur", "Bapu Bazaar", "Budget-friendly", "Friends", "Quick bites, takeaway, street-facing seats", 500, "A compact, fictional café stop for affordable drinks and snacks while exploring the market.", "9, Bapu Bazaar, Jaipur"),
    ("Lake Pichola Coffee House Demo", "Udaipur", "Lal Ghat", "Rooftop", "Aesthetic", "Rooftop, lake views, outdoor seating", 1500, "A fictional Udaipur café concept with a rooftop view and a relaxed all-day menu.", "3, Lal Ghat, Udaipur"),
    ("Blue Door Bakehouse Demo", "Jodhpur", "Clock Tower", "Cozy", "Aesthetic", "Bakery counter, indoor seating, Wi-Fi", 800, "A made-up bakehouse café with a compact coffee menu and fresh pastries.", "14, Nai Sarak, Jodhpur"),
    ("Kota Chapter Café Demo", "Kota", "Talwandi", "Study-friendly", "Budget-friendly", "Study tables, Wi-Fi, power outlets", 550, "A fictional student café concept with dependable Wi-Fi and affordable comfort food.", "5, Talwandi Main Road, Kota"),
    ("Connaught Coffee Corner Demo", "Delhi", "Connaught Place", "Friends", "Aesthetic", "Group tables, Wi-Fi, central location", 1300, "A fictional central Delhi coffee spot concept for meetups and quick work breaks.", "22, Connaught Place, New Delhi"),
    ("Monsoon Window Café Demo", "Mumbai", "Bandra West", "Cozy", "Aesthetic", "Window seats, Wi-Fi, indoor seating", 1600, "A cozy café concept with window seats for monsoon afternoons and conversation.", "8, Hill Road, Bandra West, Mumbai"),
    ("Cubbon Park Coffee Lab Demo", "Bengaluru", "Church Street", "Study-friendly", "Outdoor", "Wi-Fi, outdoor seating, power outlets", 1000, "A fictional coffee lab near the park for an early brew or a laptop session.", "27, Church Street, Bengaluru"),
    ("College Street Chai & Cake Demo", "Kolkata", "College Street", "Budget-friendly", "Cozy", "Books, tea menu, quiet tables", 650, "A bookish café concept inspired by long conversations and affordable tea.", "12, College Street, Kolkata"),
    ("Pune Terrace Social Demo", "Pune", "Koregaon Park", "Rooftop", "Friends", "Rooftop, group seating, outdoor seating", 1250, "A fictional terrace café and social space for friends sharing snacks and coffee.", "10, Lane 5, Koregaon Park, Pune"),
]


MENU = [
    ("Coffee", "Cappuccino", "Espresso with steamed milk and a soft foam finish.", 150),
    ("Coffee", "Café Latte", "Espresso balanced with steamed milk.", 170),
    ("Tea", "Masala Chai", "Black tea simmered with milk and warming spices.", 90),
    ("Cold beverages", "Iced Coffee", "Chilled coffee served over ice.", 180),
    ("Cold beverages", "Lemon Mint Cooler", "A refreshing lemon and mint drink.", 140),
    ("Snacks", "Grilled Veg Sandwich", "Toasted sandwich with seasonal vegetables.", 190),
    ("Desserts", "Chocolate Brownie", "A fudgy chocolate brownie slice.", 160),
    ("Main course", "Pesto Penne Pasta", "Penne tossed with basil pesto and vegetables.", 320),
]


def seed_demo_data():
    """Insert demo cafés and eight illustrative menu items per café, without duplicates."""
    added_cafes = 0
    added_items = 0
    for name, city, locality, price_range, vibe, features, cost, description, address in CAFES:
        cafe = Cafe.query.filter_by(name=name).first()
        if cafe is None:
            cafe = Cafe(
                name=name,
                locality=f"{locality}, {city}",
                address=address,
                description=description,
                vibe=vibe,
                budget_range=price_range,
                avg_cost=cost,
                facilities=features,
                approval_status="approved",
                claim_status="unclaimed",
                verification_status="unverified",
                is_active=True,
                opening_hours="Daily, 9:00 AM–10:00 PM (illustrative)",
                open_hours="Daily, 9:00 AM–10:00 PM (illustrative)",
                cuisine="Coffee, tea, café food",
                price_range=price_range,
                info_source="demo_seed_fictional",
                menu_info="Illustrative demo menu and prices for the Brewdar college project.",
            )
            db.session.add(cafe)
            db.session.flush()
            db.session.add(CafePhoto(cafe_id=cafe.id, image_url=CAFE_IMAGE, is_main=True))
            added_cafes += 1

        if cafe.info_source != "demo_seed_fictional":
            continue
        categories = {category.category_name: category for category in cafe.categories}
        for category_name, item_name, item_description, base_price in MENU:
            category = categories.get(category_name)
            if category is None:
                category = MenuCategory(cafe_id=cafe.id, category_name=category_name)
                db.session.add(category)
                db.session.flush()
                categories[category_name] = category
            if any(item.item_name == item_name for item in category.items):
                continue
            city_factor = 1.15 if city in {"Mumbai", "Delhi", "Bengaluru"} else 1.0
            price = round(base_price * city_factor / 10) * 10
            db.session.add(MenuItem(
                category_id=category.id,
                item_name=item_name,
                description=item_description,
                price=price,
                image_url=MENU_IMAGES[category_name],
            ))
            added_items += 1
    db.session.commit()
    return added_cafes, added_items
