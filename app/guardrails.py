"""Safety rules that are enforced IN CODE (not just in the AI prompt).

An AI can forget instructions,
but this code can't, so the user's diet and allergens are always respected.
"""

def dish_block_reason(user, dish, extra_allergens=None):
    """Return None if the dish is OK for the user, otherwise a short reason.

    user  : dict with 'diet' and 'allergens'
    dish  : dict with 'veg_type', 'jain_friendly' and 'allergens' (a list)
    extra_allergens : more allergens to avoid for this request only (optional)
    """
    diet = user["diet"]
    veg_type = dish["veg_type"]  

    if diet == "veg" and veg_type != "veg":
        return "not vegetarian"
    if diet == "jain" and not (veg_type == "veg" and dish["jain_friendly"]):
        return "not Jain-friendly"
    if diet == "eggetarian" and veg_type == "nonveg":
        return "contains meat or fish"


    avoid = set(user["allergens"]) | set(extra_allergens or [])
    hits = [a for a in dish["allergens"] if a in avoid]
    if hits:
        return "contains " + ", ".join(hits)

    return None
