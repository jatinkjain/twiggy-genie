"""Tests for the SSE helpers. Run from the project root:  python -m tests.test_streaming"""
import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import auth, cart, commerce, db, orders, streaming
from app.cart import NotFoundError
from app.seed import seed

db.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"
seed()
orders.SIM_SECONDS_PER_MINUTE = 3
BASE = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
clock = {"t": 0}
orders.now = lambda: BASE + timedelta(seconds=clock["t"])
counter = {"n": 0}


def make_user():
    counter["n"] += 1
    return auth.create_user("s%d@t.com" % counter["n"], "secret123", city="Pune", address="1 Road",
                            diet="nonveg", default_budget=5000)


def parse(stream_text):
    """Turn 'data: {...}\\n\\n' chunks back into dicts (what the browser does)."""
    return [json.loads(chunk[6:]) for chunk in stream_text.split("\n\n") if chunk.startswith("data: ")]


def place_an_order(user):
    dish = commerce.search_restaurants(user, limit=1)[0]["top_dishes"][0]
    cart.add_to_cart(user, dish["id"])
    return orders.place_order(user, orders.preview_order(user)["confirmation_id"])


def test_sse_format():
    assert streaming.sse({"type": "done"}) == 'data: {"type": "done"}\n\n'


def test_chat_stream_wraps_agent_events_and_survives_crashes():
    class Boom:
        def complete(self, messages, tools):
            raise ValueError("bug")      # agent turns LLM errors into an error event

    text = "".join(streaming.chat_stream(make_user(), "hi", Boom()))
    events = parse(text)
    assert events[0]["type"] == "error" and events[-1]["type"] == "done"


def test_order_stream_pushes_each_status_until_delivered():
    clock["t"] = 0
    user = make_user()
    order = place_an_order(user)
    seconds_total = order["eta_minutes"] * orders.SIM_SECONDS_PER_MINUTE

    def fake_sleep(seconds):                    # time jumps instead of waiting for real
        clock["t"] += seconds_total / 12

    events = parse("".join(streaming.order_stream(user, order["order_id"], sleep=fake_sleep)))
    statuses = [e["order"]["status"] for e in events if e["type"] == "status"]
    assert statuses[0] == "PLACED" and statuses[-1] == "DELIVERED"
    for stage in ("ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY"):
        assert stage in statuses
    assert events[-1]["type"] == "done"


def test_order_stream_of_someone_elses_order_is_refused():
    clock["t"] = 0
    owner, stranger = make_user(), make_user()
    order = place_an_order(owner)
    try:
        streaming.order_stream(stranger, order["order_id"])
        assert False
    except NotFoundError:
        pass


def test_cancelled_order_stream_ends():
    clock["t"] = 0
    user = make_user()
    order = place_an_order(user)
    orders.cancel_order(user, order["order_id"])
    events = parse("".join(streaming.order_stream(user, order["order_id"], sleep=lambda s: None)))
    assert events[0]["order"]["status"] == "CANCELLED" and events[-1]["type"] == "done"


if __name__ == "__main__":
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_")]
    for name, func in tests:
        func()
        print("PASS", name)
    print(len(tests), "tests passed")
