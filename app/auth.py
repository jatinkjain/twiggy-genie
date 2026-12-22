"""Auth logic for Twiggy Genie: passwords, tokens and user profiles.

This file has NO web code. It only talks to the database.
Why? So the same functions can be used by the REST API (main.py)
AND later by the MCP server, and we can test them easily.
"""
import hashlib
import hmac
import json
import secrets
import sqlite3

from app.db import get_connection

DIETS = ("veg", "jain", "eggetarian", "nonveg")

# Friendly spellings people might send -> our official diet name
DIET_ALIASES = {
    "vegetarian": "veg",
    "nonvegetarian": "nonveg",
    "egg": "eggetarian",
}


# ---------- passwords ----------

def hash_password(password):
    """Turn a password into 'salt$hash'. We never store the real password."""
    salt = secrets.token_hex(16)  # random salt: same password -> different hash for each user
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 100_000)
    return salt + "$" + digest.hex()


def verify_password(password, stored):
    """Check a login password against the stored 'salt$hash'."""
    salt, digest_hex = stored.split("$")
    new_digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 100_000)
    return hmac.compare_digest(new_digest.hex(), digest_hex)  # safe comparison


# ---------- cleaning inputs ----------

def clean_diet(diet):
    """'Non-Veg' -> 'nonveg'. Raises ValueError for unknown diets."""
    d = diet.lower().replace("-", "").replace("_", "").replace(" ", "")
    d = DIET_ALIASES.get(d, d)
    if d not in DIETS:
        raise ValueError("diet must be one of: " + ", ".join(DIETS))
    return d


def clean_allergens(allergens):
    """['Tree Nut', 'PEANUT'] -> ['tree_nut', 'peanut'] (same style as the dataset)."""
    result = []
    for a in allergens:
        a = a.strip().lower().replace(" ", "_").replace("-", "_")
        if a and a not in result:
            result.append(a)
    return result


def city_center(city):
    """Average lat/lng of all restaurants in a city (used as a default location)."""
    if not city:
        return None, None
    conn = get_connection()
    row = conn.execute(
        "SELECT AVG(lat), AVG(lng) FROM restaurants WHERE LOWER(city) = LOWER(?)", (city,)
    ).fetchone()
    conn.close()
    return row[0], row[1]  # both None if the city is unknown


# ---------- users ----------

def user_to_dict(row):
    """Database row -> normal dict. Password hash is left out on purpose."""
    return {
        "id": row["id"],
        "email": row["email"],
        "name": row["name"],
        "address": row["address"],
        "city": row["city"],
        "lat": row["lat"],
        "lng": row["lng"],
        "diet": row["diet"],
        "allergens": json.loads(row["allergens"]),  # text -> list
        "default_budget": row["default_budget"],
    }


def get_user(user_id):
    conn = get_connection()
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    conn.close()
    return user_to_dict(row) if row else None


def create_user(email, password, name=None, address=None, city=None,
                diet="veg", allergens=None, default_budget=500):
    """Create a new user. Raises ValueError if the input is bad or email already exists."""
    email = email.strip().lower()
    if "@" not in email:
        raise ValueError("email is not valid")
    if len(password) < 6:
        raise ValueError("password must be at least 6 characters")
    if default_budget <= 0:
        raise ValueError("budget must be more than 0")

    diet = clean_diet(diet)
    allergens = clean_allergens(allergens or [])
    lat, lng = city_center(city)

    conn = get_connection()
    try:
        cursor = conn.execute(
            """INSERT INTO users
               (email, password_hash, name, address, city, lat, lng, diet, allergens, default_budget)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (email, hash_password(password), name, address, city, lat, lng,
             diet, json.dumps(allergens), default_budget),
        )
        conn.commit()
        user_id = cursor.lastrowid
    except sqlite3.IntegrityError:  # the UNIQUE rule on email was broken
        raise ValueError("this email is already registered")
    finally:
        conn.close()
    return get_user(user_id)


EDITABLE_FIELDS = ("name", "address", "city", "lat", "lng", "diet", "allergens", "default_budget")


def update_profile(user_id, changes):
    """Update only the fields given in `changes` (a dict). Returns the updated user."""
    user = get_user(user_id)
    for key, value in changes.items():
        if key in EDITABLE_FIELDS and value is not None:
            user[key] = value

    user["diet"] = clean_diet(user["diet"])
    user["allergens"] = clean_allergens(user["allergens"])
    if user["default_budget"] <= 0:
        raise ValueError("budget must be more than 0")
    # city changed but no new coordinates given -> use the new city's center
    if changes.get("city") and changes.get("lat") is None:
        user["lat"], user["lng"] = city_center(user["city"])

    conn = get_connection()
    conn.execute(
        """UPDATE users SET name=?, address=?, city=?, lat=?, lng=?,
           diet=?, allergens=?, default_budget=? WHERE id=?""",
        (user["name"], user["address"], user["city"], user["lat"], user["lng"],
         user["diet"], json.dumps(user["allergens"]), user["default_budget"], user_id),
    )
    conn.commit()
    conn.close()
    return get_user(user_id)


# ---------- tokens ----------

def create_token(user_id):
    """Make a random token for this user and save it."""
    token = secrets.token_urlsafe(32)
    conn = get_connection()
    conn.execute("INSERT INTO tokens (token, user_id) VALUES (?, ?)", (token, user_id))
    conn.commit()
    conn.close()
    return token


def get_user_by_token(token):
    """Find the user who owns this token. Returns None if the token is unknown."""
    conn = get_connection()
    row = conn.execute(
        "SELECT users.* FROM tokens JOIN users ON users.id = tokens.user_id WHERE tokens.token = ?",
        (token,),
    ).fetchone()
    conn.close()
    return user_to_dict(row) if row else None


def login(email, password):
    """Returns a new token if email+password are right, otherwise None."""
    conn = get_connection()
    row = conn.execute("SELECT * FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
    conn.close()
    if row is None or not verify_password(password, row["password_hash"]):
        return None  # same answer for 'no such user' and 'wrong password' (don't leak which)
    return create_token(row["id"])


def create_eval_user(diet, allergens, city, budget):
    """Used by POST /api/eval/token: make a fresh test user and return its token."""
    email = "eval-" + secrets.token_hex(6) + "@eval.local"
    user = create_user(
        email=email,
        password=secrets.token_urlsafe(16),  # random: nobody needs to log in with it
        name="Eval User",
        address=(city or "Test") + " test address",
        city=city,
        diet=diet,
        allergens=allergens,
        default_budget=budget,
    )
    return create_token(user["id"])
