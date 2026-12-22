"""Load restaurants and dishes from data/*.json into the database.

Run it from the project root:  python -m app.seed
"""
import json
from pathlib import Path

from app.db import get_connection, init_db

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def seed():
    init_db()  

    restaurants = json.loads((DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((DATA_DIR / "dishes.json").read_text(encoding="utf-8"))

    conn = get_connection()
    conn.execute("DELETE FROM dishes")       
    conn.execute("DELETE FROM restaurants")

    for r in restaurants:
        conn.execute(
            """INSERT INTO restaurants
               (id, name, city, cuisine, description, lat, lng, rating, open_hours, is_open, price_band)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (r["id"], r["name"], r["city"], r["cuisine"], r["description"],
             r["lat"], r["lng"], r["rating"], r["open_hours"],
             1 if r["is_open"] else 0, r["price_band"]),
        )

    for d in dishes:
        conn.execute(
            """INSERT INTO dishes
               (id, restaurant_id, name, veg_type, jain_friendly, spice_level,
                allergens, price, prep_minutes, rating)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (d["id"], d["restaurant_id"], d["name"], d["veg_type"],
             1 if d["jain_friendly"] else 0, d["spice_level"],
             json.dumps(d["allergens"]),      
             d["price"], d["prep_minutes"], d["rating"]),
        )

    conn.commit()
    conn.close()
    print(f"Seeded {len(restaurants)} restaurants and {len(dishes)} dishes.")


if __name__ == "__main__":
    seed()
