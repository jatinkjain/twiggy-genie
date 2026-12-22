"""Database setup for Twiggy Genie.

We use Python's built-in sqlite3 module (no extra install needed).
This file does two things:
  1. get_connection() -> opens the database file
  2. init_db()        -> creates all tables if they don't exist yet
"""
import sqlite3
from pathlib import Path

# The database file lives in the project root: twiggy-genie/twiggy.db
DB_PATH = Path(__file__).resolve().parent.parent / "twiggy.db"


def get_connection():
    """Open a connection to the SQLite database."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row            # lets us read rows like dicts: row["name"]
    conn.execute("PRAGMA foreign_keys = ON")  # SQLite ignores foreign keys unless we turn this on
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    email            TEXT NOT NULL UNIQUE,
    password_hash    TEXT NOT NULL,
    name             TEXT,
    address          TEXT,
    city             TEXT,
    lat              REAL,
    lng              REAL,
    diet             TEXT NOT NULL DEFAULT 'veg',     
    allergens        TEXT NOT NULL DEFAULT '[]',      
    default_budget   INTEGER NOT NULL DEFAULT 500,
    created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tokens (
    token       TEXT PRIMARY KEY,                     
    user_id     INTEGER NOT NULL REFERENCES users(id),
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS restaurants (
    id           TEXT PRIMARY KEY,                     
    name         TEXT NOT NULL,
    city         TEXT NOT NULL,
    cuisine      TEXT NOT NULL,
    description  TEXT,                               
    lat          REAL NOT NULL,
    lng          REAL NOT NULL,
    rating       REAL,
    open_hours   TEXT,
    is_open      INTEGER NOT NULL,                     
    price_band   INTEGER
);

CREATE TABLE IF NOT EXISTS dishes (
    id             TEXT PRIMARY KEY,                   
    restaurant_id  TEXT NOT NULL REFERENCES restaurants(id),
    name           TEXT NOT NULL,
    veg_type       TEXT NOT NULL,                      
    jain_friendly  INTEGER NOT NULL,
    spice_level    INTEGER NOT NULL,                 
    allergens      TEXT NOT NULL DEFAULT '[]',         
    price          INTEGER NOT NULL,                   
    prep_minutes   INTEGER NOT NULL,
    rating         REAL
);

CREATE TABLE IF NOT EXISTS carts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL UNIQUE REFERENCES users(id),  
    restaurant_id  TEXT REFERENCES restaurants(id)               
);

CREATE TABLE IF NOT EXISTS cart_items (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    cart_id   INTEGER NOT NULL REFERENCES carts(id) ON DELETE CASCADE,
    dish_id   TEXT NOT NULL REFERENCES dishes(id),
    quantity  INTEGER NOT NULL CHECK (quantity > 0),
    UNIQUE (cart_id, dish_id)
);

CREATE TABLE IF NOT EXISTS confirmations (
    id           TEXT PRIMARY KEY,                     
    user_id      INTEGER NOT NULL REFERENCES users(id),
    cart_json    TEXT NOT NULL,                       
    total        INTEGER NOT NULL,
    eta_minutes  INTEGER NOT NULL,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    used         INTEGER NOT NULL DEFAULT 0           
);

CREATE TABLE IF NOT EXISTS orders (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id          INTEGER NOT NULL REFERENCES users(id),
    restaurant_id    TEXT NOT NULL REFERENCES restaurants(id),
    status           TEXT NOT NULL DEFAULT 'PLACED',   
    total            INTEGER NOT NULL,
    eta_minutes      INTEGER NOT NULL,
    address          TEXT,
    confirmation_id  TEXT REFERENCES confirmations(id),
    placed_at        TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_items (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id  INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    dish_id   TEXT NOT NULL REFERENCES dishes(id),
    name      TEXT NOT NULL,                           
    price     INTEGER NOT NULL,                      
    quantity  INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dishes_restaurant ON dishes(restaurant_id);
CREATE INDEX IF NOT EXISTS idx_restaurants_city  ON restaurants(city);
CREATE INDEX IF NOT EXISTS idx_orders_user       ON orders(user_id);
"""


def init_db():
    """Create all tables (safe to run many times)."""
    conn = get_connection()
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()


if __name__ == "__main__":
    init_db()
    print("Database ready at:", DB_PATH)
