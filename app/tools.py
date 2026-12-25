"""The tools Genie (the AI agent) can use.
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
        "Find OPEN restaurants that have dishes matching ALL filters. The customer's diet and allergens are "
        "applied automatically. Use 'query' only for a dish or restaurant NAME (e.g. 'paneer biryani', "
        "'Spice House 7'), never for adjectives like 'spicy'.",
        {
            "city": {"type": "string", "description": "Defaults to the customer's city"},
            "cuisine": {"type": "string", "description": "e.g. 'South Indian', 'Chinese', 'Desserts'"},
            "query": {"type": "string", "description": "Dish or restaurant name words"},
            "max_price": {"type": "integer", "description": "Max price of ONE dish in rupees"},
            "min_rating": {"type": "number", "description": "0 to 5"},
            "max_eta_minutes": {"type": "integer", "description": "Must arrive within this many minutes"},
            "min_spice_level": {"type": "integer", "description": "1 mild to 5 very hot. Use 3+ for 'spicy'"},
            "veg_only": {"type": "boolean", "description": "Only pure vegetarian dishes"},
            "exclude_allergens": {"type": "array", "items": {"type": "string"},
                                  "description": "Extra allergens to avoid, e.g. ['peanut']"},
            "limit": {"type": "integer", "description": "Max restaurants (default 10)"},
        },
    ),
    _spec(
        "get_menu",
        "Menu of one restaurant: dishes available to this customer, and dishes that are unavailable with the reason.",
        {"restaurant_id": {"type": "string", "description": "e.g. 'R001'"}},
        ["restaurant_id"],
    ),
    _spec(
        "add_to_cart",
        "Add a dish to the cart (adds to existing quantity). Fails if the dish breaks the customer's diet or "
        "allergens, the restaurant is closed, or the cart has another restaurant's items.",
        {"dish_id": {"type": "string", "description": "e.g. 'D0001', exactly as returned by a tool"},
         "quantity": {"type": "integer", "description": "How many (default 1)"}},
        ["dish_id"],
    ),
    _spec(
        "update_cart_item",
        "Set the TOTAL quantity of a dish already in the cart. quantity 0 removes it ('make it two' -> 2).",
        {"dish_id": {"type": "string"}, "quantity": {"type": "integer"}},
        ["dish_id", "quantity"],
    ),
    _spec("clear_cart", "Empty the cart (needed to order from a different restaurant)."),
    _spec("view_cart", "Show the current cart."),
    _spec(
        "preview_order",
        "Prepare the order for the customer's approval. Returns the bill and ETA. Nothing is ordered yet. "
        "After calling it, reply with ONE short sentence; the app shows the full preview itself.",
    ),
    _spec(
        "place_order",
        "Place the order that was previewed. Only call this when the customer's latest message is a clear "
        "'yes' to the preview. Takes no arguments.",
    ),
    _spec("track_order", "Status of an order.",
          {"order_id": {"type": "integer"}}, ["order_id"]),
    _spec("cancel_order", "Cancel an order (only before cooking starts).",
          {"order_id": {"type": "integer"}}, ["order_id"]),
]

_PROPS = {s["function"]["name"]: s["function"]["parameters"] for s in TOOL_SPECS}
TOOL_NAMES = set(_PROPS)
CART_CHANGING_TOOLS = {"add_to_cart", "update_cart_item", "clear_cart"}


def _coerce(name, args):
    """LLMs are sloppy: they send "300" instead of 300, or null. Cleaning the arguments up."""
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
    keep = ("id", "name", "price", "spice_level", "veg_type", "eta_minutes")
    return {
        "restaurant": menu["restaurant"],
        "available_dishes": [{k: d[k] for k in keep} for d in menu["dishes"] if d["available_to_you"]],
        "unavailable_dishes": [{"name": d["name"], "reason": d["blocked_reason"]}
                               for d in menu["dishes"] if not d["available_to_you"]],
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
            limit=a.get("limit", 10),
        )
        return {"count": len(found), "restaurants": found}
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
        return orders.place_order(user, args["confirmation_id"], args.get("acknowledge_warnings", False))
    if name == "track_order":
        return orders.track_order(user, a["order_id"])
    if name == "cancel_order":
        return orders.cancel_order(user, a["order_id"])
