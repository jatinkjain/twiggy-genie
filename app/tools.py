"""The tools Genie (the AI agent) can use.

These are the same actions as the MCP tools in mcp_server.py. Both call the same tested
functions (commerce.py, cart.py, orders.py), so every safety rule applies to both.
Here the tools are described in the 'function calling' format that LLM APIs understand.
"""
from app import cart, commerce, orders


def _spec(name, description, properties=None, required=None):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties or {}, "required": required or []},
        },
    }


TOOL_SPECS = [
    _spec(
        "search_restaurants",
        "Find open restaurants with dishes matching ALL filters. The customer's diet and allergens are applied "
        "automatically. 'query' is only for dish or restaurant NAMES, never adjectives like 'spicy'.",
        {
            "city": {"type": "string"},
            "cuisine": {"type": "string"},
            "query": {"type": "string", "description": "dish or restaurant name words"},
            "max_price": {"type": "integer", "description": "max price of one dish, rupees"},
            "min_rating": {"type": "number"},
            "max_eta_minutes": {"type": "integer"},
            "min_spice_level": {"type": "integer", "description": "1-5; 3+ means spicy"},
            "veg_only": {"type": "boolean"},
            "exclude_allergens": {"type": "array", "items": {"type": "string"}},
            "limit": {"type": "integer"},
        },
    ),
    _spec("get_menu", "Menu of one restaurant (available dishes, and unavailable ones with the reason).",
          {"restaurant_id": {"type": "string"}}, ["restaurant_id"]),
    _spec("add_to_cart", "Add a dish to the cart. Fails if it breaks the diet/allergens, the restaurant is closed, "
          "or the cart has another restaurant's items.",
          {"dish_id": {"type": "string"}, "quantity": {"type": "integer"}}, ["dish_id"]),
    _spec("update_cart_item", "Set the TOTAL quantity of a dish in the cart. 0 removes it.",
          {"dish_id": {"type": "string"}, "quantity": {"type": "integer"}}, ["dish_id", "quantity"]),
    _spec("clear_cart", "Empty the cart."),
    _spec("view_cart", "Show the cart."),
    _spec("preview_order", "Prepare the bill for the customer's approval. Nothing is ordered yet."),
    _spec("place_order", "Place the previewed order. Only after the customer's clear yes. No arguments."),
    _spec("track_order", "Status of an order.", {"order_id": {"type": "integer"}}, ["order_id"]),
    _spec("cancel_order", "Cancel an order (only before cooking starts).",
          {"order_id": {"type": "integer"}}, ["order_id"]),
]

_PROPS = {s["function"]["name"]: s["function"]["parameters"] for s in TOOL_SPECS}
TOOL_NAMES = set(_PROPS)
CART_CHANGING_TOOLS = {"add_to_cart", "update_cart_item", "clear_cart"}


def _coerce(name, args):
    """LLMs are sloppy: they send "300" instead of 300, or null. Clean the arguments up."""
    schema = _PROPS[name]
    clean = {}
    for key, prop in schema["properties"].items():
        value = args.get(key)
        if value is None or value == "":
            continue
        kind = prop["type"]
        try:
            if kind == "integer":
                value = int(float(value))
            elif kind == "number":
                value = float(value)
            elif kind == "boolean":
                value = value if isinstance(value, bool) else str(value).lower() in ("true", "yes", "1")
            elif kind == "array":
                value = [v.strip() for v in value.split(",")] if isinstance(value, str) else list(value)
            else:
                value = str(value)
        except (TypeError, ValueError):
            raise ValueError("Argument '" + key + "' must be of type " + kind)
        clean[key] = value
    for key in schema["required"]:
        if key not in clean:
            raise ValueError("Missing required argument: " + key)
    return clean


def _menu_for_agent(menu):
    """Shorter menu for the AI: only what it needs (saves tokens, avoids confusion)."""
    keep = ("id", "name", "price", "spice_level", "eta_minutes")
    blocked = [{"name": d["name"], "reason": d["blocked_reason"]} for d in menu["dishes"] if not d["available_to_you"]]
    return {
        "restaurant": {k: menu["restaurant"][k] for k in ("id", "name", "cuisine", "is_open")},
        "available_dishes": [{k: d[k] for k in keep} for d in menu["dishes"] if d["available_to_you"]],
        "unavailable_dishes": blocked[:10],
        "unavailable_total": len(blocked),
    }


def _search_for_agent(found):
    """Shorter search result for the AI: fewer fields means fewer tokens."""
    keep = ("id", "name", "price", "spice_level", "eta_minutes")
    return {
        "count": len(found),
        "restaurants": [
            {"id": r["id"], "name": r["name"], "cuisine": r["cuisine"], "rating": r["rating"],
             "eta_minutes": r["eta_minutes"], "dishes": [{k: d[k] for k in keep} for d in r["top_dishes"]]}
            for r in found
        ],
    }


def run_tool(user, name, args):
    """Run one tool for this user. Raises ValueError / NotFoundError with a readable message on problems."""
    if name not in TOOL_NAMES:
        raise ValueError("Unknown tool: " + str(name))
    a = _coerce(name, args or {})

    if name == "search_restaurants":
        found = commerce.search_restaurants(
            user, city=a.get("city"), cuisine=a.get("cuisine"), query=a.get("query"),
            max_price=a.get("max_price"), min_rating=a.get("min_rating"),
            max_eta=a.get("max_eta_minutes"), spice_min=a.get("min_spice_level"),
            veg_only=a.get("veg_only", False), exclude_allergens=a.get("exclude_allergens", []),
            limit=min(a.get("limit", 5), 8),
        )
        return _search_for_agent(found)
    if name == "get_menu":
        menu = commerce.get_menu(user, a["restaurant_id"])
        if menu is None:
            raise ValueError("Restaurant " + a["restaurant_id"] + " not found")
        return _menu_for_agent(menu)
    if name == "add_to_cart":
        return cart.add_to_cart(user, a["dish_id"], a.get("quantity", 1))
    if name == "update_cart_item":
        return cart.set_item_quantity(user, a["dish_id"], a["quantity"])
    if name == "clear_cart":
        return cart.clear_cart(user)
    if name == "view_cart":
        return cart.get_cart(user)
    if name == "preview_order":
        return orders.preview_order(user)
    if name == "place_order":
        # The agent layer fills these in after its own checks (see agent.py)
        return orders.place_order(user, args["confirmation_id"], args.get("acknowledge_warnings", False))
    if name == "track_order":
        return orders.track_order(user, a["order_id"])
    if name == "cancel_order":
        return orders.cancel_order(user, a["order_id"])
