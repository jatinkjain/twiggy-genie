# Architecture

## Diagram

```
 Any MCP client (Claude, Cursor...)          Browser (static/index.html)
        |  Bearer token                              |  Bearer token
        v                                            v
   POST /mcp  ----+                         /api/chat (SSE) , /api/*
 (FastMCP, 8 tools)|                                 |
                   |                          Genie agent loop (app/agent.py)
                   |                           |  LLM (Groq, OpenAI-compatible)
                   |                           v
                   +--------> tools.py  <------+   (same tools, called in-process)
                                 |
                                 v
              guardrails.py  +  commerce / cart / orders / auth
                                 |
                                 v
                           SQLite (twiggy.db)
```

One rule: **the model proposes, the code decides.** Every dish goes through `dish_block_reason`
and every order through the confirmation flow, whichever door (MCP, REST or Genie) it came through.

## Data model (SQLite)
- `users` (profile: diet, allergens as JSON, city, default budget) and `tokens`
- `restaurants`, `dishes` (veg_type, jain_friendly, allergens, price)
- `carts`, `cart_items`
- `confirmations` (one-time id, user, cart snapshot, expiry)
- `orders`, `order_items` (name and price copied at order time, so later menu changes don't rewrite history)

## Guardrails
1. Diet and allergens are blocked in code on search, menu, add to cart and preview.
2. `place_order` needs a confirmation id from a preview. The id is one-time, expires in 10 minutes,
   belongs to one user, and is tied to a snapshot of the cart. If the cart changes, it is invalid.
3. Over Rs 2000 or over budget: warning that must be acknowledged (`acknowledge_warnings`).
4. Genie places an order only on a plain "yes" to a preview it has shown (`is_affirmative`). "Yes but make it two" is not a yes.
5. Restaurant text is untrusted: descriptions are never sent to the agent, and other text goes through `scrub_untrusted`.

## Order tracking
A lazy, time-based simulator: status is calculated from time since `placed_at` when someone asks
(PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED). No background worker, so nothing to crash or leak.

## Trade-offs
| Choice | Why | Cost |
|---|---|---|
| SQLite, allergens as JSON | Zero setup, one file, fast enough for the contest | One writer at a time; no joins on allergens |
| Plain tool-calling loop, not LangGraph | Small enough to explain every line | No built-in graph tooling |
| Genie calls tools in-process, not over HTTP MCP | Faster, fewer failure points | MCP path is tested separately (smoke test) |
| Chat history in memory | Simple | Lost on restart; one server only |
| Lazy order simulator | No background jobs | Status only updates when read |
| DNS-rebinding protection off | Needed to be reachable by IP and any host name | Auth relies on the bearer token |
| Small prompts and tool outputs | Free-tier token limits (8k per minute) | Less context per turn |
| One Groq key for app and evals | Simple | Rate limits are shared; run big evals locally |
