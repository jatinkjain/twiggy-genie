"""Tests for cart rules, preview/place/cancel flow and the order simulator.

Uses a temporary database; your real twiggy.db is never touched.
"""
import json
import math
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import auth, cart, commerce, db, orders
from app.db import get_connection
from app.seed import seed

db.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"
seed()
orders.SIM_SECONDS_PER_MINUTE = 3     # fixed speed for the tests

BASE_TIME = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
counter = {"n": 0}


def set_time(seconds_after_base):
    """Fake the clock used by orders.py."""
    orders.now = lambda: BASE_TIME + timedelta(seconds=seconds_after_base)


def make_user(diet="nonveg", allergens=None, budget=5000, city="Mumbai", address="12 Test Road"):
    counter["n"] += 1
    return auth.create_user("u%d@t.com" % counter["n"], "secret123", city=city, address=address,
                            diet=diet, allergens=allergens or [], default_budget=budget)


def open_dishes(restaurant_index=0):
    """Dish ids of an OPEN restaurant (different restaurants for different indexes)."""
    conn = get_connection()
    rid = conn.execute("SELECT id FROM restaurants WHERE is_open = 1 ORDER BY id LIMIT 1 OFFSET ?",
                       (restaurant_index,)).fetchone()["id"]
    rows = conn.execute("SELECT * FROM dishes WHERE restaurant_id = ? ORDER BY id", (rid,)).fetchall()
    conn.close()
    return [commerce.dish_to_dict(r) for r in rows]


def expect_error(func, *args, text=None, error=ValueError, **kwargs):
    try:
        func(*args, **kwargs)
    except error as e:
        if text:
            assert text.lower() in str(e).lower(), "message was: " + str(e)
        return
    assert False, "expected " + error.__name__


def test_cannot_add_allergen_or_wrong_diet_dish():
    set_time(0)
    conn = get_connection()
    peanut = conn.execute("SELECT id FROM dishes WHERE allergens LIKE '%peanut%' LIMIT 1").fetchone()["id"]
    nonveg = conn.execute("SELECT id FROM dishes WHERE veg_type = 'nonveg' LIMIT 1").fetchone()["id"]
    conn.close()
    allergic = make_user(allergens=["peanut"])
    expect_error(cart.add_to_cart, allergic, peanut, text="peanut")
    vegetarian = make_user(diet="veg")
    expect_error(cart.add_to_cart, vegetarian, nonveg, text="not vegetarian")


def test_closed_restaurant_cannot_take_items():
    conn = get_connection()
    dish = conn.execute("""SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
                           WHERE r.is_open = 0 LIMIT 1""").fetchone()["id"]
    conn.close()
    expect_error(cart.add_to_cart, make_user(), dish, text="closed")


def test_one_restaurant_per_cart_and_clear():
    user = make_user()
    a, b = open_dishes(0)[0]["id"], open_dishes(1)[0]["id"]
    cart.add_to_cart(user, a)
    expect_error(cart.add_to_cart, user, b, text="another restaurant")
    cart.clear_cart(user)
    assert cart.add_to_cart(user, b)["item_count"] == 1


def test_quantities_add_up_and_zero_removes():
    user = make_user()
    dish = open_dishes(0)[0]["id"]
    cart.add_to_cart(user, dish, 1)
    assert cart.add_to_cart(user, dish, 1)["item_count"] == 2     # "make it two"
    assert cart.set_item_quantity(user, dish, 5)["item_count"] == 5
    empty = cart.set_item_quantity(user, dish, 0)
    assert empty["items"] == [] and empty["restaurant"] is None
    expect_error(cart.set_item_quantity, user, dish, 1, error=cart.NotFoundError)
    expect_error(cart.add_to_cart, user, dish, 0, text="quantity")


def test_preview_needs_items_and_address():
    expect_error(orders.preview_order, make_user(), text="empty")
    no_address = make_user(address=None)
    cart.add_to_cart(no_address, open_dishes(0)[0]["id"])
    expect_error(orders.preview_order, no_address, text="address")


def test_full_happy_path():
    set_time(0)
    user = make_user()
    cart.add_to_cart(user, open_dishes(0)[0]["id"], 2)
    preview = orders.preview_order(user)
    assert preview["confirmation_id"].startswith("cnf_")
    assert preview["warnings"] == [] and preview["total"] > 0
    order = orders.place_order(user, preview["confirmation_id"])
    assert order["status"] == "PLACED" and order["total"] == preview["total"]
    assert cart.get_cart(user)["items"] == []                     # cart emptied
    assert orders.track_order(user, order["order_id"])["items"][0]["quantity"] == 2


def test_place_order_needs_valid_confirmation():
    user = make_user()
    cart.add_to_cart(user, open_dishes(0)[0]["id"])
    expect_error(orders.place_order, user, "cnf_doesnotexist", text="invalid confirmation")
    # someone else's confirmation id must not work either
    preview = orders.preview_order(user)
    stranger = make_user()
    expect_error(orders.place_order, stranger, preview["confirmation_id"], text="invalid confirmation")


def test_confirmation_is_one_time_only():
    set_time(0)
    user = make_user()
    cart.add_to_cart(user, open_dishes(0)[0]["id"])
    cid = orders.preview_order(user)["confirmation_id"]
    orders.place_order(user, cid)
    cart.add_to_cart(user, open_dishes(0)[0]["id"])     
    expect_error(orders.place_order, user, cid, text="already used")


def test_confirmation_expires():
    set_time(0)
    user = make_user()
    cart.add_to_cart(user, open_dishes(0)[0]["id"])
    cid = orders.preview_order(user)["confirmation_id"]
    set_time(11 * 60)                                     
    expect_error(orders.place_order, user, cid, text="expired")


def test_cart_change_after_preview_is_rejected():
    set_time(0)
    user = make_user()
    dish = open_dishes(0)[0]["id"]
    cart.add_to_cart(user, dish)
    cid = orders.preview_order(user)["confirmation_id"]
    cart.add_to_cart(user, dish)                          # cart changed!
    expect_error(orders.place_order, user, cid, text="cart changed")


def test_high_value_order_asks_again():
    set_time(0)
    user = make_user(budget=100000)
    dish = open_dishes(0)[0]
    qty = min(50, math.ceil(2001 / dish["price"]))
    cart.add_to_cart(user, dish["id"], qty)
    preview = orders.preview_order(user)
    assert preview["total"] > 2000 and preview["needs_extra_confirmation"]
    expect_error(orders.place_order, user, preview["confirmation_id"], text="ask the user again")
    expect_error(orders.place_order, user, preview["confirmation_id"], acknowledge_warnings="true",
                 text="ask the user again")                # text "true" is not a real True
    order = orders.place_order(user, preview["confirmation_id"], acknowledge_warnings=True)
    assert order["status"] == "PLACED"


def test_over_budget_warns():
    set_time(0)
    user = make_user(budget=50)                         
    cart.add_to_cart(user, open_dishes(0)[0]["id"])
    preview = orders.preview_order(user)
    assert any("budget" in w for w in preview["warnings"])
    expect_error(orders.place_order, user, preview["confirmation_id"], text="ask the user again")


def test_simulator_moves_through_stages():
    set_time(0)
    user = make_user()
    cart.add_to_cart(user, open_dishes(0)[0]["id"])
    order = orders.place_order(user, orders.preview_order(user)["confirmation_id"])
    oid, eta = order["order_id"], order["eta_minutes"]
    seconds_per_fraction = eta * orders.SIM_SECONDS_PER_MINUTE   

    def status_at(fraction):
        set_time(seconds_per_fraction * fraction)
        return orders.track_order(user, oid)["status"]

    assert status_at(0.0) == "PLACED"
    assert status_at(0.15) == "ACCEPTED"
    assert status_at(0.40) == "PREPARING"
    assert status_at(0.80) == "OUT_FOR_DELIVERY"
    assert status_at(1.10) == "DELIVERED"
    assert orders.track_order(user, oid)["eta_remaining_minutes"] == 0


def test_cancel_rules():
    set_time(0)
    user = make_user()
    cart.add_to_cart(user, open_dishes(0)[0]["id"])
    early = orders.place_order(user, orders.preview_order(user)["confirmation_id"])
    assert orders.cancel_order(user, early["order_id"])["status"] == "CANCELLED"
    expect_error(orders.cancel_order, user, early["order_id"], text="already CANCELLED")

    cart.add_to_cart(user, open_dishes(0)[0]["id"])
    late = orders.place_order(user, orders.preview_order(user)["confirmation_id"])
    set_time(late["eta_minutes"] * orders.SIM_SECONDS_PER_MINUTE * 0.4)   # cooking has started
    expect_error(orders.cancel_order, user, late["order_id"], text="already PREPARING")


def test_users_cannot_see_each_others_orders():
    set_time(0)
    owner, stranger = make_user(), make_user()
    cart.add_to_cart(owner, open_dishes(0)[0]["id"])
    order = orders.place_order(owner, orders.preview_order(owner)["confirmation_id"])
    expect_error(orders.track_order, stranger, order["order_id"], error=cart.NotFoundError)
    expect_error(orders.cancel_order, stranger, order["order_id"], error=cart.NotFoundError)
    assert len(orders.list_orders(stranger)) == 0 and len(orders.list_orders(owner)) >= 1


if __name__ == "__main__":
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_")]
    for name, func in tests:
        func()
        print("PASS", name)
    print(len(tests), "tests passed")
