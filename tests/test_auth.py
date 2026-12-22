"""Tests for app/auth.py. Run from the project root:  python -m tests.test_auth

The tests use a temporary database, so your real twiggy.db is never touched.
"""
import tempfile
from pathlib import Path

from app import db, auth
from app.seed import seed

# Point the app at a throw-away database file
db.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"
seed()


def test_password_hash_and_verify():
    stored = auth.hash_password("secret123")
    assert "secret123" not in stored          # real password is not stored
    assert auth.verify_password("secret123", stored)
    assert not auth.verify_password("wrong", stored)


def test_create_user_cleans_input():
    user = auth.create_user("A@Test.com ", "secret123", city="Mumbai",
                            diet="Non-Veg", allergens=["Tree Nut", "peanut", "PEANUT"])
    assert user["email"] == "a@test.com"
    assert user["diet"] == "nonveg"
    assert user["allergens"] == ["tree_nut", "peanut"]
    assert user["lat"] is not None            # city center was filled in


def test_duplicate_email_rejected():
    auth.create_user("dup@test.com", "secret123")
    try:
        auth.create_user("dup@test.com", "secret123")
        assert False, "should have raised ValueError"
    except ValueError:
        pass


def test_bad_inputs_rejected():
    for kwargs in ({"diet": "pizza"}, {"password": "123"}, {"default_budget": 0}):
        args = {"email": "bad@test.com", "password": "secret123"}
        args.update(kwargs)
        try:
            auth.create_user(**args)
            assert False, "should have raised ValueError for " + str(kwargs)
        except ValueError:
            pass


def test_login_and_token():
    auth.create_user("login@test.com", "secret123", diet="jain")
    assert auth.login("login@test.com", "wrongpass") is None
    assert auth.login("nobody@test.com", "secret123") is None
    token = auth.login("login@test.com", "secret123")
    assert token
    assert auth.get_user_by_token(token)["email"] == "login@test.com"
    assert auth.get_user_by_token("fake-token") is None


def test_update_profile():
    user = auth.create_user("upd@test.com", "secret123", city="Pune")
    updated = auth.update_profile(user["id"], {"diet": "jain", "default_budget": 800, "city": "Delhi"})
    assert updated["diet"] == "jain"
    assert updated["default_budget"] == 800
    assert updated["lat"] != user["lat"]      # moved to Delhi's center


def test_eval_users_are_isolated():
    t1 = auth.create_eval_user("veg", ["peanut"], "Mumbai", 500)
    t2 = auth.create_eval_user("nonveg", [], "Delhi", 300)
    u1, u2 = auth.get_user_by_token(t1), auth.get_user_by_token(t2)
    assert u1["id"] != u2["id"]
    assert u1["allergens"] == ["peanut"] and u2["diet"] == "nonveg"


if __name__ == "__main__":
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_")]
    for name, func in tests:
        func()
        print("PASS", name)
    print(len(tests), "tests passed")
