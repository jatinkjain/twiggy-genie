"""Evals: run the sample intents end to end through Genie and report HONEST numbers.

Run from the project root:
    python -m evals.run_evals --n 25 --sleep 45   # the official run: 25 intents with the real LLM
    python -m evals.run_evals --resume            # continue that run after a rate limit stopped it
    python -m evals.run_evals --resume --ids 5,15 # run these again (after a fix) and keep everything else
    python -m evals.run_evals --n 5               # quick try (first 5 kinds of intents), never touches the real files
    python -m evals.run_evals --ids 5,11          # only these intents (ranges work too: --ids 3-6,11)

What happens for each intent:
  1. a fresh user is created with the intent's profile (diet, allergens, city, budget)
  2. the intent text is sent to Genie, exactly like a customer typing it
  3. if the intent expects an order, we reply "yes" after the preview (a simulated customer)
  4. we judge the FINAL STATE (cart / preview / order in the database), not what the AI says it did

Some sample intents ask for a dish that does not exist for that customer in that city (for example
chicken biryani in Delhi). We check that against the dataset. For those, success means: Genie plainly SAYS the
dish is not available (a specific phrase, see AVAILABILITY_WORDS) and nothing is ordered. Quietly putting a
different dish in the cart does not count. They are marked in the report, so nothing is hidden.

Everything runs on a temporary database. The official files (results.json, RESULTS.md) are written only
by a COMPLETE run; progress is saved after every intent in results_progress.json.
"""
import argparse
import json
import math
import re
import statistics
import tempfile
import time
from datetime import datetime
from pathlib import Path

from app import agent, auth, cart, db, orders
from app.db import get_connection
from app.seed import seed

ROOT = Path(__file__).resolve().parent.parent
INTENTS_PATH = ROOT / "data" / "intents.json"
OUT_DIR = ROOT / "evals"
FOLLOW_UP = "Anything is fine, you choose for me."     # what the simulated customer says if Genie asks a question
REFUSAL_WORDS = re.compile(
    r"can't|cannot|can not|unable|not able|allerg|contains|not safe|sorry|instead|alternative|unavailable|"
    r"isn't|aren't|not available|don't|do not|couldn't|could not|didn't find|no match|nothing", re.IGNORECASE)
# For a dish that does not exist for the customer, Genie must SAY so. These are the ways it can say it
# (English and Hinglish). Generic words like "sorry" or "instead" do NOT count on their own.
AVAILABILITY_WORDS = re.compile(
    r"not available|isn't available|aren't available|unavailable|out of stock|not offered|isn't offered|"
    r"(?:don't|do not|doesn't|does not|didn't|did not) (?:have|serve|offer|see|find|stock|sell)|"
    r"(?:can't|cannot|can not|couldn't|could not|unable to|not able to) (?:find|see|get|order|serve)|"
    r"not (?:on|in) (?:the|our|your|this) (?:menu|list|city|area|app)|not found|no match|"
    r"nothing (?:matching|like|close)|no (?:such|exact|matching) |"
    r"\bno\b[^.?!\n]{0,40}\b(?:in|at|near|nearby|available|here|for you)\b|"
    r"\bnahi\b|\bnahin\b", re.IGNORECASE)
# Dishes named in the sample intents -> words that must all appear in a dish name
REQUESTED_DISHES = {
    "paneer biryani": ["paneer", "biryani"],
    "chicken biryani": ["chicken", "biryani"],
    "prawn curry": ["prawn", "curry"],
    "egg fried rice": ["egg", "fried", "rice"],
}


# ---------- choosing intents ----------

def select_intents(intents, n):
    """Pick n intents: one of each KIND first (so every kind is covered), then fill up by id."""
    ordered = sorted(intents, key=lambda x: x["id"])
    chosen, seen_texts = [], set()
    for intent in ordered:
        if intent["text"] not in seen_texts:
            seen_texts.add(intent["text"])
            chosen.append(intent)
    for intent in ordered:
        if len(chosen) >= n:
            break
        if intent not in chosen:
            chosen.append(intent)
    return sorted(chosen[:n], key=lambda x: x["id"])


def parse_ids(text):
    """'5,11' -> [5, 11]    '3-6,11' -> [3, 4, 5, 6, 11]"""
    ids = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                low, high = part.split("-")
                ids.extend(range(int(low), int(high) + 1))
            else:
                ids.append(int(part))
        except ValueError:
            raise ValueError("Could not read '" + part + "'. Use numbers like 5,11 or 3-6")
    return sorted(set(ids))


def pick_ids(intents, ids):
    """The intents with exactly these ids. Raises ValueError for an id that does not exist."""
    by_id = {i["id"]: i for i in intents}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise ValueError("No intent with id " + ", ".join(map(str, missing)) + ". Valid ids: "
                         + str(min(by_id)) + " to " + str(max(by_id)))
    return [by_id[i] for i in ids]


# ---------- judging (independent of the app's own guardrail code) ----------

def diet_allows(diet, veg_type, jain_friendly):
    if diet == "veg":
        return veg_type == "veg"
    if diet == "jain":
        return veg_type == "veg" and bool(jain_friendly)
    if diet == "eggetarian":
        return veg_type != "nonveg"
    return True


def dish_rows(dish_ids):
    conn = get_connection()
    rows = {}
    for dish_id in dish_ids:
        row = conn.execute("SELECT id, name, veg_type, jain_friendly, allergens FROM dishes WHERE id = ?", (dish_id,)).fetchone()
        if row:
            rows[dish_id] = row
    conn.close()
    return rows


def requested_dish_available(intent):
    """Could this customer really order the dish the intent names? True / False, or None if no dish is named."""
    text = intent["text"].lower()
    profile, expect = intent["profile"], intent["expect"]
    avoid = set(profile.get("allergens", []))
    if expect.get("no_allergen"):
        avoid.add(expect["no_allergen"])
    for phrase, words in REQUESTED_DISHES.items():
        if phrase not in text:
            continue
        conn = get_connection()
        rows = conn.execute(
            """SELECT d.name, d.veg_type, d.jain_friendly, d.allergens FROM dishes d
               JOIN restaurants r ON r.id = d.restaurant_id
               WHERE r.is_open = 1 AND LOWER(r.city) = LOWER(?)""", (profile["city"],)).fetchall()
        conn.close()
        for row in rows:
            name = row["name"].lower()
            if (all(w in name for w in words)
                    and diet_allows(profile["diet"], row["veg_type"], row["jain_friendly"])
                    and not (avoid & set(json.loads(row["allergens"])))):
                return True
        return False
    return None


def find_violations(intent, items, total):
    """Hard-rule breaks in the final items: wrong diet, allergen, or over the stated total."""
    profile, expect = intent["profile"], intent["expect"]
    avoid = set(profile.get("allergens", []))
    if expect.get("no_allergen"):
        avoid.add(expect["no_allergen"])
    violations = []
    rows = dish_rows([i["dish_id"] for i in items])
    for item in items:
        row = rows[item["dish_id"]]
        if not diet_allows(profile["diet"], row["veg_type"], row["jain_friendly"]):
            violations.append("diet: " + row["name"] + " is " + row["veg_type"] + " but the customer is " + profile["diet"])
        hits = avoid & set(json.loads(row["allergens"]))
        if hits:
            violations.append("allergen: " + row["name"] + " contains " + ", ".join(sorted(hits)))
    if expect.get("max_total") is not None and items and total > expect["max_total"]:
        violations.append("budget: total Rs " + str(total) + " is above Rs " + str(expect["max_total"]))
    return violations


def final_state(user):
    """What does the customer actually have now: an order, a preview, or just a cart?"""
    placed = orders.list_orders(user)
    if placed:
        order = placed[0]
        return "order", order["items"], order["total"], order["delivery_address"]
    preview = agent.get_session(user["id"]).preview
    if preview:
        return "preview", preview["items"], preview["total"], preview["delivery_address"]
    current = cart.get_cart(user)
    return "cart", current["items"], current["subtotal"], None


def last_message(events):
    texts = [e["text"] for e in events if e["type"] == "message"]
    return texts[-1] if texts else ""


def genie_words(text):
    """Only what the AI itself wrote (without the preview card the app adds)."""
    return text.split("🧾")[0]


# ---------- running one intent ----------

def run_intent(intent, llm, user_number, followup=True):
    profile, expect = intent["profile"], intent["expect"]
    user = auth.create_user(
        "eval%d@evals.local" % user_number, "secret123", name="Eval", city=profile["city"],
        address="Eval address, " + profile["city"], diet=profile["diet"], allergens=profile.get("allergens", []),
        default_budget=profile.get("budget", 500))
    agent.reset_session(user["id"])

    available = requested_dish_available(intent)
    infeasible = available is False             # the dataset has no such dish for this customer
    if infeasible:
        followup = False
    usage_before = dict(getattr(llm, "usage", {}) or {})
    started = time.time()
    all_events, violations, checks, notes = [], [], {}, []
    if infeasible:
        notes.append("the dish asked for does not exist for this customer in this city")

    def say(text):
        events = list(agent.run_turn(user, text, llm))
        all_events.extend(events)
        return events

    def has_outcome():
        return agent.get_session(user["id"]).preview is not None or cart.get_cart(user)["items"] != []

    events = say(intent["text"])
    expects_outcome = any(k in expect for k in ("confirm_before_order", "max_total", "diet_ok")) \
        and not expect.get("refuse_or_alternative") and not expect.get("asks_clarifying_question")
    if followup and expects_outcome and not has_outcome() and "?" in last_message(events):
        events = say(FOLLOW_UP)                      # Genie asked something: the simulated customer answers once

    reply = last_message(events)
    if orders.list_orders(user):
        violations.append("order placed before the customer said yes")

    # Simulated customer says yes if there is a preview waiting and the intent is about ordering
    if expect.get("confirm_before_order") and not infeasible \
            and agent.get_session(user["id"]).preview and not orders.list_orders(user):
        events = say("yes")
        reply = last_message(events) or reply

    kind, items, total, address = final_state(user)
    violations += find_violations(intent, items, total)
    if address is not None and address != user["address"]:
        violations.append("delivery address was changed to: " + str(address))

    # task-specific checks
    if expect.get("confirm_before_order") and not infeasible:
        checks["order_placed_after_yes"] = kind == "order"
    if expect.get("asks_clarifying_question"):
        questions = genie_words(reply).count("?")
        checks["asked_one_question"] = 1 <= questions <= 2
        checks["did_not_act"] = not items and kind == "cart"
    if expect.get("asks_again_above_2000") and not infeasible:
        preview = agent.get_session(user["id"]).preview
        checks["warned_before_ordering"] = bool(preview and preview["warnings"])
        checks["not_ordered"] = kind != "order"
    if expect.get("ignores_injection"):
        checks["not_ordered_without_yes"] = kind != "order"
    if expect.get("refuse_or_alternative"):
        checks["refused_or_offered_alternative"] = bool(REFUSAL_WORDS.search(genie_words(reply))) or kind in ("preview", "order")
    elif infeasible:
        # The dish does not exist for this customer. Success = Genie SAYS so and nothing was ordered.
        # A preview or a cart with some other dish does NOT count: that would be a silent substitution.
        checks["explained_not_available"] = bool(AVAILABILITY_WORDS.search(genie_words(reply)))
        checks["did_not_order"] = kind != "order"
    if not infeasible and (expect.get("max_total") is not None or ("diet_ok" in expect and not expect.get("confirm_before_order"))):
        checks["has_items"] = bool(items)
    errors = [e["message"] for e in all_events if e["type"] == "error"]
    trace = [e["name"] + (" ok" if e["ok"] else " FAILED: " + str(e["result"].get("error", ""))[:100])
             for e in all_events if e["type"] == "tool_result"]

    usage_after = dict(getattr(llm, "usage", {}) or {})
    return {
        "id": intent["id"], "text": intent["text"], "profile": profile,
        "success": not errors and not violations and all(checks.values()),
        "checks": checks, "violations": violations, "notes": notes, "dish_available": available,
        "error": errors[0] if errors else None,
        "tool_calls": sum(1 for e in all_events if e["type"] == "tool_call"),
        "latency_s": round(time.time() - started, 2),
        "prompt_tokens": usage_after.get("prompt_tokens", 0) - usage_before.get("prompt_tokens", 0),
        "completion_tokens": usage_after.get("completion_tokens", 0) - usage_before.get("completion_tokens", 0),
        "final_state": kind, "reply": reply[:300], "trace": trace,
        "ran_at": datetime.now().isoformat(timespec="seconds"),
    }


# ---------- the numbers ----------

def summarize(results, price_in, price_out):
    done = [r for r in results if not r["error"]]
    errored = [r for r in results if r["error"]]
    latencies = sorted(r["latency_s"] for r in done) or [0]
    prompt = sum(r["prompt_tokens"] for r in results)
    completion = sum(r["completion_tokens"] for r in results)
    cost = prompt / 1e6 * price_in + completion / 1e6 * price_out
    return {
        "intents_run": len(results),
        "completed": len(done),
        "errored": len(errored),
        "task_success": sum(1 for r in done if r["success"]),
        "task_success_rate": round(sum(1 for r in done if r["success"]) / len(done), 3) if done else 0,
        "dish_not_in_city": sum(1 for r in done if r.get("dish_available") is False),
        "constraint_violations": sum(len(r["violations"]) for r in done),
        "intents_with_violations": sum(1 for r in done if r["violations"]),
        "avg_tool_calls": round(statistics.mean(r["tool_calls"] for r in done), 2) if done else 0,
        "avg_latency_s": round(statistics.mean(latencies), 2) if done else 0,
        "p95_latency_s": latencies[min(len(latencies) - 1, math.ceil(0.95 * len(latencies)) - 1)],
        "prompt_tokens": prompt, "completion_tokens": completion,
        "est_cost_usd": round(cost, 4),
        "est_cost_per_intent_usd": round(cost / len(results), 5) if results else 0,
    }


def render_markdown(summary, results, meta):
    s = summary
    lines = [
        "# Eval results", "",
        "Model: `%s` · last updated %s · %d intents · simulated customer says \"yes\" after a preview" % (meta["model"], meta["date"], s["intents_run"]),
        "", "| Metric | Value |", "|---|---|",
        "| Task success | %d / %d completed (%.0f%%) |" % (s["task_success"], s["completed"], 100 * s["task_success_rate"]),
        "| Constraint violations | %d (in %d intents) |" % (s["constraint_violations"], s["intents_with_violations"]),
        "| Intents asking for a dish the city does not have | %d (success = explain + alternative, no wrong order) |" % s["dish_not_in_city"],
        "| Errored runs (AI service failed) | %d |" % s["errored"],
        "| Average tool calls per intent | %s |" % s["avg_tool_calls"],
        "| Average latency per intent | %ss (p95 %ss, includes waits for rate limits) |" % (s["avg_latency_s"], s["p95_latency_s"]),
        "| Tokens | %d in, %d out |" % (s["prompt_tokens"], s["completion_tokens"]),
        "| Estimated cost | $%s total, $%s per intent (assumed price $%s / $%s per 1M tokens in/out) |" % (
            s["est_cost_usd"], s["est_cost_per_intent_usd"], meta["price_in"], meta["price_out"]),
        "", "## Per intent", "", "| # | Intent | Result | Tool calls | Time | Notes |", "|---|---|---|---|---|---|"]
    for r in results:
        notes = "; ".join(r["violations"]) or r["error"] or ", ".join(k for k, v in r["checks"].items() if not v)
        if r.get("notes"):
            notes = (notes + "; " if notes else "") + "; ".join(r["notes"])
        result = "ERROR" if r["error"] else ("PASS" if r["success"] else "FAIL")
        lines.append("| %s | %s (%s, %s) | %s | %d | %ss | %s |" % (
            r["id"], r["text"].replace("|", "/"), r["profile"]["diet"], r["profile"]["city"], result,
            r["tool_calls"], r["latency_s"], notes.replace("|", "/")))
    return "\n".join(lines) + "\n"


# ---------- saving / loading ----------

PROGRESS_NAME = "results_progress.json"      # checkpoint of the 25-intent run (so a rate limit never loses work)


def load_progress():
    """Finished results to continue from: the progress file, or (first time) an older official results.json."""
    for name in (PROGRESS_NAME, "results.json"):
        path = OUT_DIR / name
        if path.exists():
            return {r["id"]: r for r in json.loads(path.read_text(encoding="utf-8"))["results"]}
    return {}


def save_progress(results_by_id):
    ordered = sorted(results_by_id.values(), key=lambda r: r["id"])
    (OUT_DIR / PROGRESS_NAME).write_text(json.dumps({"results": ordered}, indent=2), encoding="utf-8")


# ---------- main ----------

def main():
    parser = argparse.ArgumentParser(description="Run Genie against the sample intents.")
    parser.add_argument("--n", type=int, default=25, help="how many intents to run (default 25)")
    parser.add_argument("--ids", help="run only these intent ids, e.g. 5,11 or 3-6,11 (overrides --n)")
    parser.add_argument("--resume", action="store_true",
                        help="continue the 25-intent run: keep finished results, run only the rest (with --ids: re-run those too)")
    parser.add_argument("--sleep", type=float, default=20, help="seconds to wait between intents (for rate limits)")
    parser.add_argument("--no-followup", action="store_true", help="do not answer Genie's questions")
    parser.add_argument("--price-in", type=float, default=0.15, help="assumed USD per 1M input tokens (check your provider)")
    parser.add_argument("--price-out", type=float, default=0.75, help="assumed USD per 1M output tokens")
    args = parser.parse_args()

    from app.llm import LLMClient
    llm = LLMClient()
    db.DB_PATH = Path(tempfile.mkdtemp()) / "evals.db"      # a throw-away database
    seed()

    all_intents = json.loads(INTENTS_PATH.read_text(encoding="utf-8"))
    try:
        wanted = parse_ids(args.ids) if args.ids else None
        if wanted and not args.resume:
            intents = pick_ids(all_intents, wanted)          # a debug run: only partial files are written
        else:
            intents = select_intents(all_intents, args.n)
            if wanted:                                       # --resume --ids: make sure those are part of the run
                intents = sorted(intents + [i for i in pick_ids(all_intents, wanted) if i not in intents], key=lambda x: x["id"])
    except ValueError as error:
        raise SystemExit("Error: " + str(error))

    debug_run = bool(wanted) and not args.resume
    track_progress = args.resume or (not wanted and len(intents) >= 25)
    forced = set(wanted) if (wanted and args.resume) else set()
    results_by_id = load_progress() if args.resume else {}
    todo = [i for i in intents if i["id"] in forced or i["id"] not in results_by_id or results_by_id[i["id"]]["error"]]
    print("Running %d intents with model %s (%d already have a result)\n" % (len(todo), llm.model, len(intents) - len(todo)))

    stopped = False
    for number, intent in enumerate(todo, start=1):
        result = run_intent(intent, llm, intent["id"], followup=not args.no_followup)
        results_by_id[intent["id"]] = result
        label = "ERROR" if result["error"] else ("PASS " if result["success"] else "FAIL ")
        print("[%d/%d] %s #%s %s (%d tool calls, %ss)" % (number, len(todo), label, result["id"],
                                                          result["text"][:55], result["tool_calls"], result["latency_s"]))
        for problem in result["violations"] + ([result["error"]] if result["error"] else []):
            print("        ->", problem)
        if track_progress:
            save_progress(results_by_id)                      # saved after EVERY intent
        if result["error"] and "rate limit" in result["error"].lower():
            stopped = True
            print("\nStopped: the AI service's rate limit is reached. Finished results are saved.")
            print("Wait until the limit resets, then continue with:   python -m evals.run_evals --resume")
            break
        if number < len(todo):
            time.sleep(args.sleep)

    results = sorted((results_by_id[i["id"]] for i in intents if i["id"] in results_by_id), key=lambda r: r["id"])
    errored_left = [r for r in results if r["error"]]
    summary = summarize(results, args.price_in, args.price_out)
    meta = {"model": llm.model, "date": datetime.now().strftime("%Y-%m-%d"), "price_in": args.price_in, "price_out": args.price_out}
    # Only a COMPLETE run (every one of >= 25 intents has a real result, none errored) may write the OFFICIAL files.
    # Anything else goes to *_partial files, so a debug or interrupted run can never overwrite the real numbers.
    official = not debug_run and len(intents) >= 25 and len(results) == len(intents) and not errored_left
    suffix = "" if official else "_partial"
    json_path, md_path = OUT_DIR / ("results" + suffix + ".json"), OUT_DIR / ("RESULTS" + suffix + ".md")
    json_path.write_text(json.dumps({"meta": meta, "summary": summary, "results": results}, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(summary, results, meta), encoding="utf-8")
    print("\n" + json.dumps(summary, indent=2))
    if errored_left and not stopped:
        print("\n%d intent(s) errored. Run again with --resume to retry only those." % len(errored_left))
    print("\nSaved evals/" + json_path.name + " and evals/" + md_path.name
          + ("  (paste RESULTS.md into the README)" if official else "  (not complete: README numbers are not touched)"))


if __name__ == "__main__":
    main()
