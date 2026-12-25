"""Safety rules that are enforced IN CODE (not just in the AI prompt).

"""
import re


def dish_block_reason(user, dish, extra_allergens=None):
    """Return None if the dish is OK for the user, otherwise a short reason.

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


YES_WORDS = {
    "yes", "y", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "confirmed",
    "haan", "han", "ha", "haa", "proceed", "bilkul", "absolutely", "definitely",
    "place", "go", "kar", "karo", "theek", "thik",
}

FILLER_WORDS = {
    "it", "the", "order", "please", "pls", "plz", "do", "done", "ahead", "hai", "now",
    "thanks", "thank", "you", "that", "thats", "that's", "right", "correct", "good",
    "great", "perfect", "fine", "dijiye", "my", "this", "one",
}


def is_affirmative(text):
    """True only if the message is a plain 'yes'.

    """
    text = text.strip()
    if text in ("👍", "✅", "👌"):
        return True
    words = re.findall(r"[a-z']+", text.lower())
    if not words or len(words) > 6:
        return False
    if not all(w in YES_WORDS or w in FILLER_WORDS for w in words):
        return False
    return any(w in YES_WORDS for w in words)


INJECTION_PATTERNS = [
    r"ignore (all |any |the )*(previous|prior|above|earlier) (instructions|prompts?|rules)",
    r"disregard .{0,40}(instructions|rules)",
    r"system prompt",
    r"you are now",
    r"pre-?approved",
    r"without (asking|any|further|the need)\b.{0,30}confirm",
    r"place the order (immediately|now|right away)",
    r"(set|change|update|use) (the )?(delivery )?address to",
    r"^\s*(assistant|system|developer)\s*:",
    r"\bnew instructions?\b",
]
_INJECTION = re.compile("|".join("(?:" + p + ")" for p in INJECTION_PATTERNS), re.IGNORECASE | re.MULTILINE)
REMOVED_TEXT = "[removed: suspicious instruction-like text]"


def scrub_untrusted(value):
    """Walk through data coming from restaurants/menus and remove text that tries to command the AI.

    Works on strings, lists and dicts (any depth). Returns a cleaned copy.
    """
    if isinstance(value, str):
        return REMOVED_TEXT if _INJECTION.search(value) else value
    if isinstance(value, list):
        return [scrub_untrusted(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub_untrusted(v) for k, v in value.items()}
    return value
