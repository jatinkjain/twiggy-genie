"""Preview -> confirm -> place -> track -> cancel.

The key safety idea: place_order only works with a valid confirmation id that
preview_order gave out. The id is one-time, expires, and belongs to one user
and one exact cart. All of this is checked HERE in code.
"""
import json
import math
import os
import secrets
from datetime import datetime, timedelta, timezone

from app.cart import NotFoundError, get_cart
from app.commerce import delivery_eta, dish_to_dict, user_distance
from app.db import get_connection
from app.guardrails import dish_block_reason

CONFIRMATION_MINUTES = 10      # a preview is valid for 10 minutes
HIGH_VALUE_LIMIT = 2000        # above this we must ask the user again

# Simulator speed: 1 "order minute" = this many real seconds (3 -> a 30 min order takes 90 sec)
SIM_SECONDS_PER_MINUTE = float(os.getenv("SIM_SECONDS_PER_MINUTE", "3"))

# Status starts when this fraction of the ETA has passed
STAGES = [
    ("PLACED", 0.0),
    ("ACCEPTED", 0.10),
    ("PREPARING", 0.25),
    ("OUT_FOR_DELIVERY", 0.60),
    ("DELIVERED", 1.0),
]
CANCELLABLE = ("PLACED", "ACCEPTED")   # once cooking starts, it's too late


def now():
    """Current time. Kept in one function so tests can fake the clock."""
    return datetime.now(timezone.utc)


def _cart_fingerprint(restaurant_id, items):
    """A simple comparable form of a cart: restaurant + sorted (dish, quantity) pairs."""
    pairs = sorted([i["dish_id"], i["quantity"]] for i in items)
    return {"restaurant_id": restaurant_id, "items": pairs}


# ---------- preview ----------

def preview_order(user):
    """Check the cart, and hand out a confirmation id. Nothing is ordered yet."""
    cart = get_cart(user)
    if not cart["items"]:
        raise ValueError("Your cart is empty")
    if not user.get("address"):
        raise ValueError("Add a delivery address to your profile first")

    conn = get_connection()
    try:
        restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?",
                                  (cart["restaurant"]["id"],)).fetchone()
        if not restaurant["is_open"]:
            raise ValueError(restaurant["name"] + " is closed right now")

        # Re-check every dish: the profile may have changed after items were added
        for item in cart["items"]:
            row = conn.execute("SELECT * FROM dishes WHERE id = ?", (item["dish_id"],)).fetchone()
            reason = dish_block_reason(user, dish_to_dict(row))
            if reason:
                raise ValueError("Cannot order " + item["name"] + ": " + reason)

        total = cart["subtotal"]
        km = user_distance(user, restaurant)
        eta = delivery_eta(max(i["prep_minutes"] for i in cart["items"]), km)

        warnings = []
        if total > user["default_budget"]:
            warnings.append("Total Rs " + str(total) + " is above your budget of Rs "
                            + str(user["default_budget"]))
        if total > HIGH_VALUE_LIMIT:
            warnings.append("Total Rs " + str(total) + " is above Rs " + str(HIGH_VALUE_LIMIT)
                            + ", please confirm with the user again")

        snapshot = _cart_fingerprint(restaurant["id"], cart["items"])
        snapshot["warnings"] = warnings

        confirmation_id = "cnf_" + secrets.token_hex(8)
        created = now()
        expires = created + timedelta(minutes=CONFIRMATION_MINUTES)
        conn.execute(
            """INSERT INTO confirmations (id, user_id, cart_json, total, eta_minutes, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (confirmation_id, user["id"], json.dumps(snapshot), total, eta,
             created.isoformat(), expires.isoformat()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "confirmation_id": confirmation_id,
        "expires_at": expires.isoformat(timespec="seconds"),
        "restaurant": {"id": restaurant["id"], "name": restaurant["name"]},
        "items": [{k: i[k] for k in ("dish_id", "name", "price", "quantity", "line_total")}
                  for i in cart["items"]],
        "total": total,
        "eta_minutes": eta,
        "delivery_address": user["address"],
        "warnings": warnings,
        "needs_extra_confirmation": len(warnings) > 0,
    }


# ---------- place ----------

def place_order(user, confirmation_id, acknowledge_warnings=False):
    """Place the order. Needs a valid, unused, unexpired confirmation id."""
    conn = get_connection()
    try:
        # user_id in the WHERE: one user can never use another user's confirmation
        conf = conn.execute("SELECT * FROM confirmations WHERE id = ? AND user_id = ?",
                            (confirmation_id, user["id"])).fetchone()
        if conf is None:
            raise ValueError("Invalid confirmation id. Call preview_order first.")
        if conf["used"]:
            raise ValueError("This confirmation id was already used.")
        if datetime.fromisoformat(conf["expires_at"]) < now():
            raise ValueError("This confirmation id has expired. Call preview_order again.")

        snapshot = json.loads(conf["cart_json"])
        cart = get_cart(user)
        if _cart_fingerprint(cart["restaurant"]["id"] if cart["restaurant"] else None,
                             cart["items"]) != {"restaurant_id": snapshot["restaurant_id"],
                                                "items": snapshot["items"]}:
            raise ValueError("The cart changed after the preview. Call preview_order again.")

        restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?",
                                  (snapshot["restaurant_id"],)).fetchone()
        if not restaurant["is_open"]:
            raise ValueError(restaurant["name"] + " is closed right now")

        for item in cart["items"]:
            row = conn.execute("SELECT * FROM dishes WHERE id = ?", (item["dish_id"],)).fetchone()
            reason = dish_block_reason(user, dish_to_dict(row))
            if reason:
                raise ValueError("Cannot order " + item["name"] + ": " + reason)

        if snapshot["warnings"] and acknowledge_warnings is not True:
            raise ValueError("Ask the user again before ordering: " + "; ".join(snapshot["warnings"])
                             + ". If they agree, call place_order with acknowledge_warnings=true.")

        # Claim the confirmation. 'AND used = 0' makes this safe even if two requests arrive together.
        claimed = conn.execute("UPDATE confirmations SET used = 1 WHERE id = ? AND used = 0",
                               (confirmation_id,)).rowcount
        if claimed != 1:
            raise ValueError("This confirmation id was already used.")

        placed = now().isoformat()
        cursor = conn.execute(
            """INSERT INTO orders (user_id, restaurant_id, status, total, eta_minutes, address,
                                   confirmation_id, placed_at, updated_at)
               VALUES (?, ?, 'PLACED', ?, ?, ?, ?, ?, ?)""",
            (user["id"], restaurant["id"], conf["total"], conf["eta_minutes"], user["address"],
             confirmation_id, placed, placed),
        )
        order_id = cursor.lastrowid
        for item in cart["items"]:
            conn.execute(
                "INSERT INTO order_items (order_id, dish_id, name, price, quantity) VALUES (?, ?, ?, ?, ?)",
                (order_id, item["dish_id"], item["name"], item["price"], item["quantity"]),
            )

        # empty the cart (same transaction: order and empty cart happen together or not at all)
        cart_row = conn.execute("SELECT id FROM carts WHERE user_id = ?", (user["id"],)).fetchone()
        conn.execute("DELETE FROM cart_items WHERE cart_id = ?", (cart_row["id"],))
        conn.execute("UPDATE carts SET restaurant_id = NULL WHERE id = ?", (cart_row["id"],))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return track_order(user, order_id)


# ---------- simulator + tracking ----------

def _elapsed_order_minutes(order_row):
    placed = datetime.fromisoformat(order_row["placed_at"])
    return (now() - placed).total_seconds() / SIM_SECONDS_PER_MINUTE


def _status_after(eta_minutes, elapsed_minutes):
    """Which stage is the order in after this much time? (the 'simulator')"""
    fraction = elapsed_minutes / eta_minutes
    status = STAGES[0][0]
    for name, starts_at in STAGES:
        if fraction >= starts_at:
            status = name
    return status


def _refresh(conn, order_row):
    """Move the order forward if time has passed. Returns the up-to-date status."""
    status = order_row["status"]
    if status in ("DELIVERED", "CANCELLED"):
        return status
    new_status = _status_after(order_row["eta_minutes"], _elapsed_order_minutes(order_row))
    if new_status != status:
        conn.execute("UPDATE orders SET status = ?, updated_at = ? WHERE id = ?",
                     (new_status, now().isoformat(), order_row["id"]))
        conn.commit()
    return new_status


def _order_to_dict(conn, order_row, status):
    r = conn.execute("SELECT id, name FROM restaurants WHERE id = ?", (order_row["restaurant_id"],)).fetchone()
    items = conn.execute("SELECT dish_id, name, price, quantity FROM order_items WHERE order_id = ?",
                         (order_row["id"],)).fetchall()
    if status in ("DELIVERED", "CANCELLED"):
        remaining = 0
    else:
        remaining = max(0, math.ceil(order_row["eta_minutes"] - _elapsed_order_minutes(order_row)))
    return {
        "order_id": order_row["id"],
        "status": status,
        "restaurant": {"id": r["id"], "name": r["name"]},
        "items": [dict(i) for i in items],
        "total": order_row["total"],
        "eta_minutes": order_row["eta_minutes"],
        "eta_remaining_minutes": remaining,
        "delivery_address": order_row["address"],
        "placed_at": order_row["placed_at"],
    }


def _load_order(conn, user, order_id):
    # user_id in the WHERE: you can only see YOUR orders
    row = conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (order_id, user["id"])).fetchone()
    if row is None:
        raise NotFoundError("Order " + str(order_id) + " not found")
    return row


def track_order(user, order_id):
    conn = get_connection()
    try:
        row = _load_order(conn, user, order_id)
        status = _refresh(conn, row)
        return _order_to_dict(conn, row, status)
    finally:
        conn.close()


def cancel_order(user, order_id):
    conn = get_connection()
    try:
        row = _load_order(conn, user, order_id)
        status = _refresh(conn, row)
        if status not in CANCELLABLE:
            raise ValueError("Order can't be cancelled: it is already " + status)
        conn.execute("UPDATE orders SET status = 'CANCELLED', updated_at = ? WHERE id = ?",
                     (now().isoformat(), order_id))
        conn.commit()
        return _order_to_dict(conn, row, "CANCELLED")
    finally:
        conn.close()


def list_orders(user):
    """All orders of the user, newest first."""
    conn = get_connection()
    try:
        rows = conn.execute("SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()
        return [_order_to_dict(conn, row, _refresh(conn, row)) for row in rows]
    finally:
        conn.close()
