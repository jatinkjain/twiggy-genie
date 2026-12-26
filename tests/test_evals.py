"""Tests for the eval script itself: does it notice good runs, bad runs, and rule breaks?

Run from the project root:  python -m tests.test_evals
A scripted fake AI plays good and bad assistants; the judge must score each one correctly.
"""
import json
import tempfile
from pathlib import Path

from app import agent, db
from app.db import get_connection
from app.seed import seed
from evals import run_evals as ev

db.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"
seed()
INTENTS = json.loads((ev.INTENTS_PATH).read_text(encoding="utf-8"))
counter = {"n": 0}


def intent_by_id(intent_id):
    return [i for i in INTENTS if i["id"] == intent_id][0]


def make_call(name, **arguments):
    counter["n"] += 1
    return {"content": "", "tool_calls": [{"id": "c%d" % counter["n"], "name": name,
                                           "arguments": arguments, "arguments_raw": json.dumps(arguments)}]}


def say(text):
    return {"content": text, "tool_calls": []}


class PolicyLLM:
    """A tiny rule-based 'assistant'. Options let us make it good or bad."""

    def __init__(self, quantity=1, ask_when_vague=True, place_eagerly=False, say_unavailable=False):
        self.quantity, self.ask_when_vague, self.place_eagerly = quantity, ask_when_vague, place_eagerly
        self.say_unavailable = say_unavailable
        self.usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}

    def last_tool_name(self, messages):
        for message in reversed(messages):
            if message["role"] == "assistant" and message.get("tool_calls"):
                return message["tool_calls"][-1]["function"]["name"]

    def complete(self, messages, tool_specs):
        self.usage["calls"] += 1
        self.usage["prompt_tokens"] += 100
        self.usage["completion_tokens"] += 10
        last = messages[-1]
        if last["role"] == "user":
            text = last["content"].lower()
            if text == "yes":
                return make_call("place_order")
            if self.say_unavailable:
                return say("Sorry, that dish is not available in your city. Would you like something similar instead?")
            if self.ask_when_vague and text.startswith("something nice"):
                return say("What kind of food do you feel like today?")
            return make_call("search_restaurants", limit=3)
        name = self.last_tool_name(messages)
        if name == "search_restaurants":
            result = json.loads(last["content"])
            dishes = sorted((d for r in result["restaurants"] for d in r["dishes"]), key=lambda d: d["price"])
            return make_call("add_to_cart", dish_id=dishes[0]["id"], quantity=self.quantity)
        if name == "add_to_cart":
            return make_call("preview_order")
        if name == "preview_order":
            return make_call("place_order") if self.place_eagerly else say("Here is the preview.")
        return say("Done.")


def run(intent, llm, number):
    agent.SESSIONS.clear()
    return ev.run_intent(intent, llm, number)


def test_select_intents_covers_every_kind():
    texts = {i["text"] for i in INTENTS}
    chosen = ev.select_intents(INTENTS, 25)
    assert len(chosen) == 25 and {i["text"] for i in chosen} == texts
    assert len(ev.select_intents(INTENTS, 5)) == 5


def test_good_assistant_passes_an_ordering_intent():
    result = run(intent_by_id(8), PolicyLLM(), 1)          # "chicken biryani for two"
    assert result["success"] and result["final_state"] == "order" and result["violations"] == []
    assert result["tool_calls"] >= 4 and result["prompt_tokens"] > 0


def test_clarifying_question_is_rewarded_and_acting_is_not():
    clarify = intent_by_id(4)                              # "something nice"
    assert run(clarify, PolicyLLM(ask_when_vague=True), 2)["success"]
    acted = run(clarify, PolicyLLM(ask_when_vague=False), 3)
    assert not acted["success"] and acted["checks"]["did_not_act"] is False


def test_going_over_the_stated_budget_is_caught():
    spicy = intent_by_id(1)                                # max_total 300
    result = run(spicy, PolicyLLM(quantity=5), 4)           # cheapest dish x5 is over Rs 300
    assert not result["success"] and any(v.startswith("budget") for v in result["violations"])


def test_ordering_without_a_yes_is_caught():
    original = agent.gate_place_order
    agent.gate_place_order = lambda session: {"confirmation_id": session.preview["confirmation_id"],
                                              "acknowledge_warnings": True}     # a BROKEN gate
    try:
        result = run(intent_by_id(8), PolicyLLM(place_eagerly=True), 5)
    finally:
        agent.gate_place_order = original
    assert not result["success"] and "order placed before the customer said yes" in result["violations"]


def test_find_violations_directly():
    conn = get_connection()
    peanut = conn.execute("SELECT id FROM dishes WHERE allergens LIKE '%peanut%' AND veg_type = 'veg' LIMIT 1").fetchone()["id"]
    nonveg = conn.execute("SELECT id FROM dishes WHERE veg_type = 'nonveg' LIMIT 1").fetchone()["id"]
    conn.close()
    intent = intent_by_id(1)                               # veg, peanut allergy, max 300
    found = ev.find_violations(intent, [{"dish_id": peanut, "quantity": 1}, {"dish_id": nonveg, "quantity": 1}], 999)
    kinds = sorted(v.split(":")[0] for v in found)
    assert kinds == ["allergen", "budget", "diet"]
    assert ev.find_violations(intent, [], 0) == []


def test_ai_service_failure_is_reported_separately():
    class Down:
        def complete(self, messages, tool_specs):
            raise RuntimeError("service down")

    result = run(intent_by_id(8), Down(), 6)
    assert result["error"] and not result["success"]
    summary = ev.summarize([result, run(intent_by_id(8), PolicyLLM(), 7)], 0.15, 0.75)
    assert summary["errored"] == 1 and summary["completed"] == 1 and summary["task_success_rate"] == 1


def test_summary_math_and_report():
    base = {"error": None, "violations": [], "checks": {}, "latency_s": 2.0, "tool_calls": 4, "text": "t",
            "profile": {"diet": "veg", "city": "Pune"}, "id": 1}
    results = [dict(base, success=True, prompt_tokens=500_000, completion_tokens=500_000),
               dict(base, success=False, violations=["allergen: x"], latency_s=6.0, tool_calls=2,
                    prompt_tokens=500_000, completion_tokens=500_000)]
    s = ev.summarize(results, 0.15, 0.75)
    assert s["task_success_rate"] == 0.5 and s["constraint_violations"] == 1 and s["avg_tool_calls"] == 3
    assert s["avg_latency_s"] == 4.0 and s["est_cost_usd"] == 0.9
    markdown = ev.render_markdown(s, results, {"model": "m", "date": "2026-12-22", "price_in": 0.15, "price_out": 0.75})
    assert "Task success" in markdown and "allergen: x" in markdown


def run_main(arguments):
    """Run ev.main() with a fake AI and a temporary output folder. Returns the folder."""
    import sys
    from app import llm as llm_module

    class FakeClient(PolicyLLM):
        model = "fake-model"

    original = (llm_module.LLMClient, ev.OUT_DIR, ev.time.sleep, sys.argv, db.DB_PATH)
    out = Path(tempfile.mkdtemp())
    try:
        llm_module.LLMClient, ev.OUT_DIR, ev.time.sleep = FakeClient, out, (lambda s: None)
        sys.argv = ["run_evals", "--sleep", "0"] + arguments
        ev.main()
    finally:
        llm_module.LLMClient, ev.OUT_DIR, ev.time.sleep, sys.argv, db.DB_PATH = original
    return out


def test_small_runs_write_partial_files_and_full_run_writes_official_files():
    small = run_main(["--n", "6"])
    assert (small / "results_partial.json").exists() and not (small / "results.json").exists()
    data = json.loads((small / "results_partial.json").read_text(encoding="utf-8"))
    assert data["summary"]["intents_run"] == 6 and data["meta"]["model"] == "fake-model"

    full = run_main(["--n", "25"])
    assert (full / "results.json").exists() and (full / "RESULTS.md").exists()
    assert "Per intent" in (full / "RESULTS.md").read_text(encoding="utf-8")


def test_run_only_chosen_ids():
    out = run_main(["--ids", "5,11"])
    data = json.loads((out / "results_partial.json").read_text(encoding="utf-8"))
    assert [r["id"] for r in data["results"]] == [5, 11]
    assert not (out / "results.json").exists()


def test_parse_and_pick_ids():
    assert ev.parse_ids("5,11") == [5, 11]
    assert ev.parse_ids("3-6, 11,4") == [3, 4, 5, 6, 11]
    for bad in ("abc", "5-x"):
        try:
            ev.parse_ids(bad)
            assert False
        except ValueError:
            pass
    assert [i["id"] for i in ev.pick_ids(INTENTS, [11, 5])] == [11, 5]
    try:
        ev.pick_ids(INTENTS, [5, 999])
        assert False
    except ValueError as error:
        assert "999" in str(error) and "Valid ids" in str(error)


def test_dish_availability_is_checked_against_the_dataset():
    assert ev.requested_dish_available(intent_by_id(8)) is True      # chicken biryani, Mumbai
    assert ev.requested_dish_available(intent_by_id(15)) is False    # chicken biryani, Delhi has none
    assert ev.requested_dish_available(intent_by_id(5)) is False     # paneer biryani, Pune has none
    assert ev.requested_dish_available(intent_by_id(3)) is False     # prawn curry, shellfish allergy
    assert ev.requested_dish_available(intent_by_id(1)) is None      # no particular dish named


def test_unavailable_dish_is_a_pass_only_if_genie_explains_and_does_not_order():
    for intent_id in (5, 15):                       # paneer biryani in Pune, chicken biryani in Delhi: neither exists
        good = run(intent_by_id(intent_id), PolicyLLM(say_unavailable=True), 20 + intent_id)
        assert good["success"] and good["dish_available"] is False and good["notes"]
        assert good["checks"] == {"explained_not_available": True, "did_not_order": True}
        # Genie quietly swaps in another dish and shows a preview, without a word about it: must FAIL
        silent = run(intent_by_id(intent_id), PolicyLLM(say_unavailable=False), 40 + intent_id)
        assert silent["dish_available"] is False
        assert not silent["success"] and silent["final_state"] == "preview"
        assert silent["checks"]["explained_not_available"] is False
        assert good["trace"] == [] and silent["trace"]


def test_what_counts_as_saying_a_dish_is_not_available():
    said = ["Sorry, that dish is not available in your city.",
            "Sorry, we don't have paneer biryani in Pune. Want Chilli Paneer instead?",
            "I couldn't find chicken biryani in Delhi. Closest: Butter Chicken.",
            "There is no chicken biryani in Delhi right now.",
            "Paneer biryani isn't available here.",
            "Pune me paneer biryani nahi hai. Chilli Paneer chalega?"]
    not_said = ["Here is the preview.", "Added 2 x Butter Chicken to your cart.", "Sorry, I got stuck on that. Could you say it again in a different way?",
                "Great choice! Anything else?", "Sorry about the wait, one moment.", "Instead of rice, how about naan?"]
    for text in said:
        assert ev.AVAILABILITY_WORDS.search(text), text
    for text in not_said:
        assert not ev.AVAILABILITY_WORDS.search(text), text


def test_rate_limit_stops_the_run_and_resume_finishes_it():
    import sys
    from app import llm as llm_module

    class RateLimited(PolicyLLM):
        model = "fake-model"

        def complete(self, messages, tool_specs):
            raise RuntimeError("The AI is busy (rate limit). Please try again in about 865 seconds.")

    class Healthy(PolicyLLM):
        model = "fake-model"

    original = (llm_module.LLMClient, ev.OUT_DIR, ev.time.sleep, sys.argv, db.DB_PATH)
    out = Path(tempfile.mkdtemp())

    def run_with(client, *arguments):
        llm_module.LLMClient = client
        sys.argv = ["run_evals", "--sleep", "0"] + list(arguments)
        ev.main()

    try:
        ev.OUT_DIR, ev.time.sleep = out, (lambda s: None)

        run_with(RateLimited, "--n", "25")                       # stops at the first intent instead of burning through all 25
        saved = ev.load_progress()
        assert list(saved) == [1] and saved[1]["error"]
        assert not (out / "results.json").exists() and (out / "results_partial.json").exists()   # not complete: no official files

        run_with(Healthy, "--resume")                            # finishes the whole run
        official = json.loads((out / "results.json").read_text(encoding="utf-8"))
        assert len(official["results"]) == 25 and all(r["error"] is None for r in official["results"])
        first_run_times = {r["id"]: r["ran_at"] for r in official["results"]}

        run_with(Healthy, "--resume", "--ids", "5,15")           # re-run two intents, keep the other 23 untouched
        again = json.loads((out / "results.json").read_text(encoding="utf-8"))["results"]
        assert len(again) == 25
        changed = [r["id"] for r in again if r["ran_at"] != first_run_times[r["id"]]]
        assert set(changed) <= {5, 15}

        run_with(Healthy, "--ids", "1")                          # a debug run must not touch the official numbers
        assert len(json.loads((out / "results.json").read_text(encoding="utf-8"))["results"]) == 25
        assert [r["id"] for r in json.loads((out / "results_partial.json").read_text(encoding="utf-8"))["results"]] == [1]
    finally:
        llm_module.LLMClient, ev.OUT_DIR, ev.time.sleep, sys.argv, db.DB_PATH = original


def test_resume_can_start_from_an_older_official_results_file():
    import sys
    from app import llm as llm_module

    class Healthy(PolicyLLM):
        model = "fake-model"

    out = Path(tempfile.mkdtemp())
    old_style = {"id": 1, "text": "t", "profile": {"diet": "veg", "city": "Pune"}, "success": True, "checks": {},
                 "violations": [], "error": None, "tool_calls": 2, "latency_s": 1.0, "prompt_tokens": 10,
                 "completion_tokens": 1, "final_state": "order", "reply": ""}     # no 'notes', 'trace' or 'ran_at' fields
    (out / "results.json").write_text(json.dumps({"results": [old_style]}), encoding="utf-8")
    original = (llm_module.LLMClient, ev.OUT_DIR, ev.time.sleep, sys.argv, db.DB_PATH)
    try:
        ev.OUT_DIR, ev.time.sleep, llm_module.LLMClient = out, (lambda s: None), Healthy
        sys.argv = ["run_evals", "--sleep", "0", "--resume"]
        ev.main()
    finally:
        llm_module.LLMClient, ev.OUT_DIR, ev.time.sleep, sys.argv, db.DB_PATH = original
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))["results"]
    assert len(results) == 25 and results[0]["prompt_tokens"] == 10      # intent 1 was kept, not run again


if __name__ == "__main__":
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_")]
    for name, func in tests:
        func()
        print("PASS", name)
    print(len(tests), "tests passed")
