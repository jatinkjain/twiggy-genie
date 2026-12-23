"""Commerce logic: finding restaurants, reading menus, delivery ETA.
"""
import json
import math

from app.auth import clean_allergens
from app.db import get_connection
from app.guardrails import dish_block_reason

DEFAULT_DISTANCE_KM = 5.0  


# ---------- distance and ETA ----------

def distance_km(lat1, lng1, lat2, lng2):
    """Straight-line distance between two points on Earth (haversine formula)."""
    r = 6371  # Earth radius in km
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lng2 - lng1) * p / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(a))


def travel_minutes(km):
    """Rider travel time: 5 minutes to pick up + 2 minutes per km."""
    return round(5 + 2 * km)


def delivery_eta(prep_minutes, km):
    """ETA = kitchen prep time + travel time (as the brief says)."""
    return prep_minutes + travel_minutes(km)


def user_distance(user, restaurant):
    if user.get("lat") is None or user.get("lng") is None:
        return DEFAULT_DISTANCE_KM
    return distance_km(user["lat"], user["lng"], restaurant["lat"], restaurant["lng"])


# ---------- helpers ----------

def dish_to_dict(row):
    return {
        "id": row["id"],
        "restaurant_id": row["restaurant_id"],
        "name": row["name"],
        "veg_type": row["veg_type"],
        "jain_friendly": bool(row["jain_friendly"]),
        "spice_level": row["spice_level"],
        "allergens": json.loads(row["allergens"]),
        "price": row["price"],
        "prep_minutes": row["prep_minutes"],
        "rating": row["rating"],
    }


def _words_in(text, words):
    """True if every word is found in the text (case-insensitive)."""
    text = text.lower()
    return all(w in text for w in words)


# ---------- search ----------

def search_restaurants(user, city=None, cuisine=None, query=None, max_price=None,
                       min_rating=None, max_eta=None, spice_min=None, veg_only=False,
                       exclude_allergens=None, limit=10):
    """Find OPEN restaurants that have at least one dish matching ALL the filters.

    The user's own diet and allergens are always applied, on top of the filters.
    Each result shows the fastest matching dish ETA and up to 3 top dishes.
    """
    city = city or user.get("city")
    extra_allergens = clean_allergens(exclude_allergens or [])
    words = query.lower().split() if query else []

    sql = "SELECT * FROM restaurants WHERE is_open = 1"   
    params = []
    if city:
        sql += " AND LOWER(city) = LOWER(?)"
        params.append(city)
    if cuisine:
        sql += " AND LOWER(cuisine) LIKE ?"
        params.append("%" + cuisine.lower() + "%")
    if min_rating is not None:
        sql += " AND rating >= ?"
        params.append(min_rating)

    conn = get_connection()
    restaurants = conn.execute(sql, params).fetchall()

    results = []
    for r in restaurants:
        km = user_distance(user, r)
        name_matches = bool(words) and _words_in(r["name"], words)

        matching = []
        for row in conn.execute("SELECT * FROM dishes WHERE restaurant_id = ?", (r["id"],)):
            dish = dish_to_dict(row)
            if dish_block_reason(user, dish, extra_allergens) is not None:
                continue
            if veg_only and dish["veg_type"] != "veg":
                continue
            if max_price is not None and dish["price"] > max_price:
                continue
            if spice_min is not None and dish["spice_level"] < spice_min:
                continue
            if words and not name_matches and not _words_in(dish["name"], words):
                continue
            dish["eta_minutes"] = delivery_eta(dish["prep_minutes"], km)
            if max_eta is not None and dish["eta_minutes"] > max_eta:
                continue
            matching.append(dish)

        if not matching:
            continue

        matching.sort(key=lambda d: -d["rating"])
        results.append({
            "id": r["id"],
            "name": r["name"],
            "cuisine": r["cuisine"],
            "city": r["city"],
            "rating": r["rating"],
            "distance_km": round(km, 1),
            "eta_minutes": min(d["eta_minutes"] for d in matching),
            "matching_dishes": len(matching),
            "top_dishes": [
                {k: d[k] for k in ("id", "name", "price", "spice_level", "veg_type", "eta_minutes")}
                for d in matching[:3]
            ],
        })
    conn.close()

    results.sort(key=lambda x: (-x["rating"], x["eta_minutes"]))
    return results[:limit]


# ---------- menu ----------

def get_menu(user, restaurant_id):
    """Full menu of a restaurant. Returns None if the restaurant does not exist.
    """
    conn = get_connection()
    r = conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()
    if r is None:
        conn.close()
        return None

    km = user_distance(user, r)
    dishes = []
    for row in conn.execute("SELECT * FROM dishes WHERE restaurant_id = ? ORDER BY id", (restaurant_id,)):
        dish = dish_to_dict(row)
        reason = dish_block_reason(user, dish)
        dish["eta_minutes"] = delivery_eta(dish["prep_minutes"], km)
        dish["available_to_you"] = reason is None
        dish["blocked_reason"] = reason
        dishes.append(dish)
    conn.close()

    return {
        "restaurant": {
            "id": r["id"], "name": r["name"], "cuisine": r["cuisine"], "city": r["city"],
            "rating": r["rating"], "is_open": bool(r["is_open"]),
            "distance_km": round(km, 1),
        },
        "dishes": dishes,
    }
