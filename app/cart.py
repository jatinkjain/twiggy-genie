"""Shopping cart logic.

Rules enforced here IN CODE (the AI cannot skip them):
  - a dish that breaks the user's diet or allergens can never be added
  - closed restaurants can't take items
  - one cart holds items from only ONE restaurant
"""
from app.commerce import dish_to_dict
from app.db import get_connection
from app.guardrails import dish_block_reason

MAX_QUANTITY_PER_DISH = 50


class NotFoundError(Exception):
    """Something the user asked for does not exist (dish, order, ...). Becomes HTTP 404."""


def _check_quantity(quantity):
    if not isinstance(quantity, int) or quantity < 1 or quantity > MAX_QUANTITY_PER_DISH:
        raise ValueError("quantity must be a whole number from 1 to " + str(MAX_QUANTITY_PER_DISH))


def _get_or_create_cart_id(conn, user_id):
    row = conn.execute("SELECT id FROM carts WHERE user_id = ?", (user_id,)).fetchone()
    if row:
        return row["id"]
    cursor = conn.execute("INSERT INTO carts (user_id) VALUES (?)", (user_id,))
    return cursor.lastrowid


def get_cart(user):
    """The user's current cart: restaurant, items, and subtotal."""
    conn = get_connection()
    cart = conn.execute("SELECT * FROM carts WHERE user_id = ?", (user["id"],)).fetchone()
    restaurant = None
    items = []
    if cart and cart["restaurant_id"]:
        r = conn.execute("SELECT id, name, is_open FROM restaurants WHERE id = ?",
                         (cart["restaurant_id"],)).fetchone()
        restaurant = {"id": r["id"], "name": r["name"], "is_open": bool(r["is_open"])}
        rows = conn.execute(
            """SELECT d.id, d.name, d.price, d.prep_minutes, ci.quantity
               FROM cart_items ci JOIN dishes d ON d.id = ci.dish_id
               WHERE ci.cart_id = ? ORDER BY ci.id""",
            (cart["id"],),
        ).fetchall()
        for row in rows:
            items.append({
                "dish_id": row["id"], "name": row["name"], "price": row["price"],
                "quantity": row["quantity"], "line_total": row["price"] * row["quantity"],
                "prep_minutes": row["prep_minutes"],
            })
    conn.close()
    return {
        "restaurant": restaurant,
        "items": items,
        "item_count": sum(i["quantity"] for i in items),
        "subtotal": sum(i["line_total"] for i in items),
    }


def add_to_cart(user, dish_id, quantity=1):
    """Add a dish (or add more of it). Returns the updated cart."""
    _check_quantity(quantity)
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM dishes WHERE id = ?", (dish_id,)).fetchone()
        if row is None:
            raise NotFoundError("Dish " + str(dish_id) + " not found")
        dish = dish_to_dict(row)

        restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?",
                                  (dish["restaurant_id"],)).fetchone()
        if not restaurant["is_open"]:
            raise ValueError(restaurant["name"] + " is closed right now")

        reason = dish_block_reason(user, dish)       # <-- the safety check
        if reason:
            raise ValueError("Cannot add " + dish["name"] + ": " + reason)

        cart_id = _get_or_create_cart_id(conn, user["id"])
        cart = conn.execute("SELECT restaurant_id FROM carts WHERE id = ?", (cart_id,)).fetchone()
        has_items = conn.execute("SELECT COUNT(*) FROM cart_items WHERE cart_id = ?",
                                 (cart_id,)).fetchone()[0] > 0
        if has_items and cart["restaurant_id"] != dish["restaurant_id"]:
            raise ValueError("Your cart has items from another restaurant. Clear the cart first.")

        existing = conn.execute("SELECT quantity FROM cart_items WHERE cart_id = ? AND dish_id = ?",
                                (cart_id, dish_id)).fetchone()
        new_quantity = quantity + (existing["quantity"] if existing else 0)
        if new_quantity > MAX_QUANTITY_PER_DISH:
            raise ValueError("You can order at most " + str(MAX_QUANTITY_PER_DISH) + " of one dish")

        conn.execute("UPDATE carts SET restaurant_id = ? WHERE id = ?", (dish["restaurant_id"], cart_id))
        if existing:
            conn.execute("UPDATE cart_items SET quantity = ? WHERE cart_id = ? AND dish_id = ?",
                         (new_quantity, cart_id, dish_id))
        else:
            conn.execute("INSERT INTO cart_items (cart_id, dish_id, quantity) VALUES (?, ?, ?)",
                         (cart_id, dish_id, quantity))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_cart(user)


def set_item_quantity(user, dish_id, quantity):
    """Change how many of a dish are in the cart. quantity 0 removes it."""
    if quantity != 0:
        _check_quantity(quantity)
    conn = get_connection()
    try:
        cart = conn.execute("SELECT id FROM carts WHERE user_id = ?", (user["id"],)).fetchone()
        item = None
        if cart:
            item = conn.execute("SELECT id FROM cart_items WHERE cart_id = ? AND dish_id = ?",
                                (cart["id"], dish_id)).fetchone()
        if item is None:
            raise NotFoundError("That dish is not in your cart")

        if quantity == 0:
            conn.execute("DELETE FROM cart_items WHERE id = ?", (item["id"],))
            left = conn.execute("SELECT COUNT(*) FROM cart_items WHERE cart_id = ?",
                                (cart["id"],)).fetchone()[0]
            if left == 0:   # empty cart is free to pick any restaurant again
                conn.execute("UPDATE carts SET restaurant_id = NULL WHERE id = ?", (cart["id"],))
        else:
            conn.execute("UPDATE cart_items SET quantity = ? WHERE id = ?", (quantity, item["id"]))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_cart(user)


def clear_cart(user):
    conn = get_connection()
    cart = conn.execute("SELECT id FROM carts WHERE user_id = ?", (user["id"],)).fetchone()
    if cart:
        conn.execute("DELETE FROM cart_items WHERE cart_id = ?", (cart["id"],))
        conn.execute("UPDATE carts SET restaurant_id = NULL WHERE id = ?", (cart["id"],))
        conn.commit()
    conn.close()
    return get_cart(user)
