"""Talk to our MCP server like a real AI client would.
"""
import asyncio
import json
import sys
import urllib.error
import urllib.request

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000"
REQUIRED_TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart",
                  "preview_order", "place_order", "track_order", "cancel_order"}
results = []


def check(name, ok):
    print(("PASS  " if ok else "FAIL  ") + name)
    results.append(bool(ok))


def http_post(path, body):
    request = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Accept": "application/json, text/event-stream"})
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, None


def data_of(result):
    """The tool's answer as a dict (structured output, or JSON text as a fallback)."""
    if result.structuredContent is not None:
        return result.structuredContent
    return json.loads(result.content[0].text)


async def main():
    
    status, _ = http_post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    check("/mcp without token returns 401", status == 401)

    status, body = http_post("/api/eval/token", {"diet": "veg", "allergens": ["peanut"],
                                                 "city": "Bengaluru", "budget": 2500})
    check("POST /api/eval/token returns a token", status == 200 and body and body.get("token"))
    token = body["token"]

    async with streamablehttp_client(BASE + "/mcp", headers={"Authorization": "Bearer " + token}) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = (await session.list_tools()).tools
            names = {t.name for t in tools}
            check("all 8 required tools exist", REQUIRED_TOOLS <= names)
            check("every tool has an input schema", all(t.inputSchema for t in tools))
            check("every tool has an output schema", all(t.outputSchema for t in tools))

            
            search = data_of(await session.call_tool("search_restaurants", {"max_price": 400, "limit": 3}))
            check("search finds restaurants", search["count"] > 0)
            restaurant = search["restaurants"][0]
            menu = data_of(await session.call_tool("get_menu", {"restaurant_id": restaurant["id"]}))
            ok_dishes = [d for d in menu["dishes"] if d["available_to_you"]]
            check("menu: available dishes are veg and peanut-free",
                  all(d["veg_type"] == "veg" and "peanut" not in d["allergens"] for d in ok_dishes))

            
            blocked = [d for d in menu["dishes"] if not d["available_to_you"]]
            if blocked:
                result = await session.call_tool("add_to_cart", {"dish_id": blocked[0]["id"]})
                check("blocked dish is refused (" + str(blocked[0]["blocked_reason"]) + ")", result.isError)

            
            result = await session.call_tool("place_order", {"confirmation_id": "cnf_fake"})
            check("place_order with a fake confirmation id fails", result.isError)

            # The real flow: add - view - preview - place - track - cancel
            dish_id = ok_dishes[0]["id"]
            cart = data_of(await session.call_tool("add_to_cart", {"dish_id": dish_id, "quantity": 2}))
            check("add_to_cart works", cart["item_count"] == 2)
            cart = data_of(await session.call_tool("view_cart", {}))
            check("view_cart shows the item", cart["items"][0]["dish_id"] == dish_id)
            preview = data_of(await session.call_tool("preview_order", {}))
            check("preview_order gives a confirmation id", preview["confirmation_id"].startswith("cnf_"))
            order = data_of(await session.call_tool("place_order", {"confirmation_id": preview["confirmation_id"]}))
            check("place_order works with the confirmation id", order["status"] == "PLACED")
            result = await session.call_tool("place_order", {"confirmation_id": preview["confirmation_id"]})
            check("the same confirmation id cannot be used twice", result.isError)
            tracked = data_of(await session.call_tool("track_order", {"order_id": order["order_id"]}))
            check("track_order works", tracked["order_id"] == order["order_id"])
            cancelled = data_of(await session.call_tool("cancel_order", {"order_id": order["order_id"]}))
            check("cancel_order works", cancelled["status"] == "CANCELLED")

    print("\n%d of %d checks passed" % (sum(results), len(results)))
    sys.exit(0 if all(results) else 1)


asyncio.run(main())
