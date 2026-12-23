"""Tests for search, menus, ETA and diet/allergen rules.

Uses a temporary database, so your real twiggy.db is never touched.
"""
import tempfile
from pathlib import Path

from app import auth, commerce, db
from app.db import get_connection
from app.seed import seed

db.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"
seed()

CITIES = ["Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"]


def make_user(email, diet="veg", allergens=None, city="Mumbai"):
    return auth.create_user(email, "secret123", city=city, diet=diet, allergens=allergens or [])


def test_closed_restaurants_never_listed():
    conn = get_connection()
    closed = {r["id"] for r in conn.execute("SELECT id FROM restaurants WHERE is_open = 0")}
    conn.close()
    assert len(closed) > 0
    for city in CITIES:
        user = make_user("closed-" + city + "@t.com", diet="nonveg", city=city)
        found = commerce.search_restaurants(user, limit=100)
        assert all(r["id"] not in closed for r in found)


def test_veg_user_only_sees_veg_dishes():
    user = make_user("veg@t.com", diet="veg")
    found = commerce.search_restaurants(user, limit=100)
    assert len(found) > 0
    for r in found:
        assert all(d["veg_type"] == "veg" for d in r["top_dishes"])
    for r in found:
        menu = commerce.get_menu(user, r["id"])
        for d in menu["dishes"]:
            if d["available_to_you"]:
                assert d["veg_type"] == "veg"


def test_jain_user_only_sees_jain_dishes():
    user = make_user("jain@t.com", diet="jain")
    for r in commerce.search_restaurants(user, limit=100):
        menu = commerce.get_menu(user, r["id"])
        for d in menu["dishes"]:
            if d["available_to_you"]:
                assert d["veg_type"] == "veg" and d["jain_friendly"]


def test_eggetarian_never_sees_nonveg():
    user = make_user("egg@t.com", diet="eggetarian")
    for r in commerce.search_restaurants(user, limit=100):
        assert all(d["veg_type"] != "nonveg" for d in r["top_dishes"])


def test_allergens_never_returned():
    user = make_user("allergy@t.com", diet="nonveg", allergens=["peanut", "dairy", "shellfish"])
    found = commerce.search_restaurants(user, limit=100)
    assert len(found) > 0
    for r in found:
        menu = commerce.get_menu(user, r["id"])
        for d in menu["dishes"]:
            if d["available_to_you"]:
                assert not set(d["allergens"]) & {"peanut", "dairy", "shellfish"}
            else:
                assert d["blocked_reason"]


def test_extra_exclude_allergens_for_one_request():
    user = make_user("extra@t.com", diet="nonveg")
    found = commerce.search_restaurants(user, exclude_allergens=["Soy"], limit=100)
    soy_ids = set()
    conn = get_connection()
    for row in conn.execute("SELECT id, allergens FROM dishes"):
        if "soy" in row["allergens"]:
            soy_ids.add(row["id"])
    conn.close()
    for r in found:
        assert all(d["id"] not in soy_ids for d in r["top_dishes"])


def test_price_eta_and_spice_filters():
    user = make_user("filters@t.com", diet="veg", allergens=["peanut"], city="Bengaluru")
    found = commerce.search_restaurants(user, max_price=300, max_eta=30, spice_min=3)
    assert len(found) > 0
    for r in found:
        assert r["eta_minutes"] <= 30
        for d in r["top_dishes"]:
            assert d["price"] <= 300 and d["eta_minutes"] <= 30 and d["spice_level"] >= 3


def test_eta_formula():
    assert commerce.travel_minutes(0) == 5
    assert commerce.delivery_eta(20, 5) == 20 + 5 + 10


def test_query_by_restaurant_name_and_dish_name():
    user = make_user("query@t.com", diet="nonveg", city="Delhi")
    first = commerce.search_restaurants(user, limit=1)[0]
    by_name = commerce.search_restaurants(user, query=first["name"], limit=100)
    assert first["id"] in [r["id"] for r in by_name]
    by_dish = commerce.search_restaurants(user, query="biryani", limit=100)
    assert len(by_dish) > 0
    for r in by_dish:
        # either the restaurant name has the word, or at least one top dish does
        in_name = "biryani" in r["name"].lower()
        in_dishes = "biryani" in " ".join(d["name"].lower() for d in r["top_dishes"])
        assert in_name or in_dishes


def test_menu_unknown_restaurant_and_closed_flag():
    user = make_user("menu@t.com")
    assert commerce.get_menu(user, "R999") is None
    conn = get_connection()
    closed_id = conn.execute("SELECT id FROM restaurants WHERE is_open = 0").fetchone()["id"]
    conn.close()
    assert commerce.get_menu(user, closed_id)["restaurant"]["is_open"] is False


if __name__ == "__main__":
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_")]
    for name, func in tests:
        func()
        print("PASS", name)
    print(len(tests), "tests passed")
