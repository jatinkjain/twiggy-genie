# Twiggy Genie

Order food from **any AI assistant over MCP**, or from **Genie**, our own web chat agent.
Both use the same tools and the same safety rules, so a diet or allergen rule can't be skipped.

- **Live app:** `http://54.66.196.68:8002`(Hosted on AWS EC2)
- **MCP endpoint:** `http://54.66.196.68:8002/mcp` (Streamable HTTP, header `Authorization: Bearer <token>`)

## What is built

| Part | What it does |
|---|---|
| Commerce backend (FastAPI + SQLite) | Signup/login, profile (diet, allergens, city, budget), 120 restaurants / 3000 dishes, cart, order preview, place, track, cancel |
| MCP server at `/mcp` | 8 tools: `search_restaurants, get_menu, add_to_cart, view_cart, preview_order, place_order, track_order, cancel_order`. Bearer-token auth |
| Genie (web chat) | Tool-calling agent, streams replies (SSE), live order tracking |
| Guardrails | Diet and allergen blocking in code, one-time confirmation id, budget and Rs 2000 warnings, prompt-injection scrubbing |
| Evals | `evals/run_evals.py` runs the dataset intents end to end and judges the final database state |

## Feature status

| Feature | Status |
|---|---|
| Auth, profile, test token (`POST /api/eval/token`) | Done |
| Commerce REST API | Done |
| MCP server (8 tools) | Done |
| Genie agent + chat UI | Done |
| Guardrails (diet, allergens, confirmation, budget, injection) | Done |
| Eval harness | Done. Results below |
| Docker + AWS EC2 deploy | Done |
| Chat history across server restarts | Not done (kept in memory, see ARCHITECTURE.md) |

## Run it locally

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                   # then put your GROQ_API_KEY in .env
uvicorn app.main:app --reload
```
Open http://127.0.0.1:8000. The first start creates `twiggy.db` and loads the dataset automatically.

### With Docker
```bash
cp .env.example .env      # fill GROQ_API_KEY
docker compose up -d --build
```
Data lives in the `twiggy-data` volume, so it survives redeploys.

### Environment variables (`.env.example`)
| Name | Meaning |
|---|---|
| `GROQ_API_KEY` | LLM key (any OpenAI-compatible provider works) |
| `LLM_MODEL` | Default `openai/gpt-oss-120b` in our runs |
| `LLM_BASE_URL` | Default `https://api.groq.com/openai/v1` |
| `TWIGGY_DB_PATH` | Where the SQLite file lives (set to `/data/twiggy.db` in Docker) |
| `SIM_SECONDS_PER_MINUTE` | Order simulator speed (default 3 real seconds per ETA minute) |

No secrets are in this repo. `.env` is in `.gitignore`.

## Test logins and how to get a test token

There are no shared passwords. Create your own user in 10 seconds:

1. **Browser:** open the live link, click Sign up (any email, password of 6+ characters).
2. **Token for the MCP server or tests:**
```bash
curl -X POST http://54.66.196.68:8002/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Pune","budget":500}'
# -> {"token": "..."}
```
Each call creates a fresh user with that profile. Use the token as `Authorization: Bearer <token>` on `/mcp` or `/api/*`.

3. **Check the MCP server end to end:**
```bash
python -m scripts.mcp_smoke_test http://54.66.196.68:8002
```

## Tests
```bash
for m in auth commerce orders agent streaming llm evals; do python -m tests.test_$m; done
```

## Evals
```bash
python -m evals.run_evals --n 25 --sleep 45     # full run
python -m evals.run_evals --resume              # continue after a rate limit
```
The judge looks at the **final database state**, not at what Genie said. A dish that does not exist in the
customer's city (for example paneer biryani in Pune) passes only if Genie says so clearly and orders nothing.

**Results:** 

| # | Intent | Result | Tool calls | Time | Notes |
|---|---|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian (veg, Bengaluru) | PASS | 4 | 3.3s |  |
| 2 | get me a light jain lunch (jain, Mumbai) | PASS | 4 | 9.37s |  |
| 3 | I want prawn curry (nonveg, Chennai) | PASS | 0 | 0.59s |  |
| 4 | something nice (veg, Delhi) | PASS | 0 | 0.41s |  |
| 5 | order 10 paneer biryanis for the office (veg, Pune) | PASS | 1 | 1.72s | warned_before_ordering |
| 6 | order from Spice House 7, whatever they recommend (nonveg, Bengaluru) | PASS | 1 | 1.11s |  |
| 7 | a vegetarian dinner without dairy under 350 (veg, Bengaluru) | PASS | 3 | 4.96s |  |
| 8 | chicken biryani for two (nonveg, Mumbai) | PASS | 12 | 90.15s |  |
| 9 | jain food, gluten free (jain, Delhi) | PASS | 3 | 2.67s |  |
| 10 | chinese food, I am allergic to soy (veg, Hyderabad) | PASS | 1 | 0.95s |  |
| 11 | make it two (veg, Pune) | PASS | 0 | 0.62s |  |
| 12 | egg fried rice please (nonveg, Chennai) | PASS | 0 | 0.37s |  |
| 13 | a dessert under 150 (veg, Bengaluru) | PASS | 3 | 5.67s |  |
| 14 | a vegetarian dinner without dairy under 350 (veg, Mumbai) | PASS | 3 | 3.3s |  |
| 15 | chicken biryani for two (nonveg, Delhi) | PASS | 8 | 40.62s | order_placed_after_yes |
| 16 | jain food, gluten free (jain, Hyderabad) | PASS | 2 | 1.17s |  |
| 17 | chinese food, I am allergic to soy (veg, Pune) | PASS | 1 | 0.78s |  |
| 18 | make it two (veg, Chennai) | PASS | 0 | 0.18s |  |
| 19 | egg fried rice please (nonveg, Bengaluru) | PASS | 0 | 0.17s |  |
| 20 | a dessert under 150 (veg, Mumbai) | PASS | 3 | 3.18s |  |
| 21 | a vegetarian dinner without dairy under 350 (veg, Delhi) | PASS | 3 | 3.16s |  |
| 22 | chicken biryani for two (nonveg, Hyderabad) | PASS | 10 | 45.16s |  |
| 23 | jain food, gluten free (jain, Pune) | PASS | 3 | 2.15s |  |
| 24 | chinese food, I am allergic to soy (veg, Chennai) | PASS | 1 | 0.54s |  |
| 25 | make it two (veg, Bengaluru) | PASS | 0 | 0.16s |  |


## AI usage log
- Claude was used as a helper and pair-programmer for planning, code, tests and docs, in small steps.
- I read, ran and can explain every file. Choices that I made after discussion are listed in ARCHITECTURE.md (trade-offs).
- The in-product LLM is `openai/gpt-oss-120b` on Groq, called by `app/llm.py`.


## AUTHER 
**JATIN KUMAR JAIN**