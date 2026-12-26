"""Server-Sent Events (SSE): a way to push many small messages over ONE open HTTP response.

Browser <-- "data: {...}\n\n" <-- "data: {...}\n\n" <-- ... (the connection stays open)
We use it for (1) the chat: tool calls and the answer appear live, and
(2) live order tracking: the status is pushed when it changes.
"""
import json
import threading
import time
from collections import defaultdict

from app import agent, orders

_chat_locks = defaultdict(threading.Lock)   


def sse(event):
    """One event in SSE format: 'data: <json>' followed by a blank line."""
    return "data: " + json.dumps(event) + "\n\n"


def chat_stream(user, message, llm):
    """Run one chat turn and yield each agent event as an SSE message."""
    with _chat_locks[user["id"]]:
        try:
            for event in agent.run_turn(user, message, llm):
                yield sse(event)
        except Exception as error:               # a bug on our side must not hang the browser
            print("Chat crashed:", repr(error))
            yield sse({"type": "error", "message": "Something went wrong. Please try again."})
            yield sse({"type": "done"})


def order_stream(user, order_id, sleep=time.sleep, max_polls=900):
    """Push the order's status whenever it changes, until it is delivered or cancelled.

    Raises NotFoundError at once if the order is not this user's (checked BEFORE streaming starts).
    """
    first = orders.track_order(user, order_id)       # also checks ownership
    return _order_events(user, order_id, first, sleep, max_polls)


def _order_events(user, order_id, order, sleep, max_polls):
    last = None
    for _ in range(max_polls):
        key = (order["status"], order["eta_remaining_minutes"])
        if key != last:
            yield sse({"type": "status", "order": order})
            last = key
        if order["status"] in ("DELIVERED", "CANCELLED"):
            break
        sleep(1)
        order = orders.track_order(user, order_id)
    yield sse({"type": "done"})
