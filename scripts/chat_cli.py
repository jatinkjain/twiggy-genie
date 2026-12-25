"""Chat with Genie in the terminal (to try the agent before we build the web UI).

"""
import secrets

from app import agent, auth
from app.db import get_connection, init_db
from app.llm import LLMClient
from app.seed import seed

init_db()
conn = get_connection()
empty = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0] == 0
conn.close()
if empty:
    seed()


def ask(question, default):
    answer = input(question + " [" + default + "]: ").strip()
    return answer or default


diet = ask("Diet (veg/jain/eggetarian/nonveg)", "veg")
allergens = [a for a in ask("Allergens, comma separated (or none)", "peanut").split(",") if a.strip() and a.strip() != "none"]
city = ask("City", "Bengaluru")
budget = int(ask("Budget in rupees", "500"))

user = auth.create_user("cli-" + secrets.token_hex(4) + "@cli.local", "secret123", name="CLI user",
                        address="12 Test Road, " + city, city=city, diet=diet, allergens=allergens,
                        default_budget=budget)
llm = LLMClient()
print("\nGenie is ready. Say what you want to eat.\n")

while True:
    text = input("You: ").strip()
    if text.lower() in ("quit", "exit"):
        break
    if not text:
        continue
    for event in agent.run_turn(user, text, llm):
        if event["type"] == "tool_call":
            print("   🔧", event["name"], event["arguments"])
        elif event["type"] == "tool_result" and not event["ok"]:
            print("   ⛔", event["result"]["error"])
        elif event["type"] == "error":
            print("   ❌", event["message"])
        elif event["type"] == "message":
            print("\nGenie:", event["text"], "\n")
