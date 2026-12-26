"""Twiggy Genie - main FastAPI app.

"""
import contextlib
from pathlib import Path
from typing import List, Optional

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from app import agent, auth, cart, commerce, orders, streaming
from app.db import get_connection, init_db
from app.deps import get_current_user
from app.llm import LLMClient
from app.mcp_server import mcp, mcp_asgi_app
from app.seed import seed


def prepare_database():
    """Create tables, and load the dataset if the database is empty."""
    init_db()
    conn = get_connection()
    count = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
    conn.close()
    if count == 0:
        seed()


prepare_database()


@contextlib.asynccontextmanager
async def lifespan(app):
    """FastAPI does not start the MCP session manager by itself, so we do it here."""
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Twiggy Genie", lifespan=lifespan)



class SignupRequest(BaseModel):
    email: str
    password: str
    name: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    diet: str = "veg"
    allergens: List[str] = []
    default_budget: int = 500


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdate(BaseModel):
    name: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    diet: Optional[str] = None
    allergens: Optional[List[str]] = None
    default_budget: Optional[int] = None


class EvalProfile(BaseModel):
    diet: str = "veg"
    allergens: List[str] = []
    city: Optional[str] = None
    budget: int = 500


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/auth/signup")
def signup(body: SignupRequest):
    try:
        user = auth.create_user(
            email=body.email, password=body.password, name=body.name,
            address=body.address, city=body.city, diet=body.diet,
            allergens=body.allergens, default_budget=body.default_budget,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    return {"token": auth.create_token(user["id"]), "user": user}


@app.post("/api/auth/login")
def login(body: LoginRequest):
    token = auth.login(body.email, body.password)
    if token is None:
        raise HTTPException(status_code=401, detail="Wrong email or password")
    return {"token": token}


@app.get("/api/me")
def get_me(user: dict = Depends(get_current_user)):
    return user


@app.put("/api/me")
def update_me(body: ProfileUpdate, user: dict = Depends(get_current_user)):
    changes = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        return auth.update_profile(user["id"], changes)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))


@app.post("/api/eval/token")
def eval_token(profile: EvalProfile):
    """Required by the contest's automated tests: fresh user + token."""
    try:
        token = auth.create_eval_user(profile.diet, profile.allergens, profile.city, profile.budget)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    return {"token": token}


@app.get("/api/restaurants")
def search_restaurants(
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    q: Optional[str] = None,
    max_price: Optional[int] = None,
    min_rating: Optional[float] = None,
    max_eta: Optional[int] = None,
    spice_min: Optional[int] = None,
    veg_only: bool = False,
    exclude_allergens: Optional[str] = None,   
    limit: int = 10,
    user: dict = Depends(get_current_user),
):
    allergens = exclude_allergens.split(",") if exclude_allergens else []
    found = commerce.search_restaurants(
        user, city=city, cuisine=cuisine, query=q, max_price=max_price,
        min_rating=min_rating, max_eta=max_eta, spice_min=spice_min,
        veg_only=veg_only, exclude_allergens=allergens, limit=limit,
    )
    return {"count": len(found), "restaurants": found}


@app.get("/api/restaurants/{restaurant_id}/menu")
def restaurant_menu(restaurant_id: str, user: dict = Depends(get_current_user)):
    menu = commerce.get_menu(user, restaurant_id)
    if menu is None:
        raise HTTPException(status_code=404, detail="Restaurant not found")
    return menu



class AddItem(BaseModel):
    dish_id: str
    quantity: int = 1


class SetQuantity(BaseModel):
    quantity: int


class PlaceOrderRequest(BaseModel):
    confirmation_id: str
    acknowledge_warnings: bool = False


def run(func, *args, **kwargs):
    """Call a logic function and turn its errors into proper HTTP errors."""
    try:
        return func(*args, **kwargs)
    except cart.NotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))


@app.get("/api/cart")
def view_cart(user: dict = Depends(get_current_user)):
    return cart.get_cart(user)


@app.post("/api/cart/items")
def add_cart_item(body: AddItem, user: dict = Depends(get_current_user)):
    return run(cart.add_to_cart, user, body.dish_id, body.quantity)


@app.put("/api/cart/items/{dish_id}")
def set_cart_item(dish_id: str, body: SetQuantity, user: dict = Depends(get_current_user)):
    return run(cart.set_item_quantity, user, dish_id, body.quantity)


@app.delete("/api/cart")
def empty_cart(user: dict = Depends(get_current_user)):
    return cart.clear_cart(user)


@app.post("/api/orders/preview")
def preview_order(user: dict = Depends(get_current_user)):
    return run(orders.preview_order, user)


@app.post("/api/orders")
def place_order(body: PlaceOrderRequest, user: dict = Depends(get_current_user)):
    return run(orders.place_order, user, body.confirmation_id, body.acknowledge_warnings)


@app.get("/api/orders")
def my_orders(user: dict = Depends(get_current_user)):
    return {"orders": orders.list_orders(user)}


@app.get("/api/orders/{order_id}")
def get_order(order_id: int, user: dict = Depends(get_current_user)):
    return run(orders.track_order, user, order_id)


@app.post("/api/orders/{order_id}/cancel")
def cancel_order(order_id: int, user: dict = Depends(get_current_user)):
    return run(orders.cancel_order, user, order_id)



class ChatRequest(BaseModel):
    message: str


_llm = None


def get_llm():
    """One shared LLM client, created the first time it is needed."""
    global _llm
    if _llm is None:
        _llm = LLMClient()
    return _llm


STREAM_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}   # no buffering: events must arrive live


@app.post("/api/chat")
def chat(body: ChatRequest, user: dict = Depends(get_current_user)):
    message = body.message.strip()
    if not message or len(message) > 1000:
        raise HTTPException(status_code=400, detail="Message must be 1 to 1000 characters")
    return StreamingResponse(streaming.chat_stream(user, message, get_llm()),
                             media_type="text/event-stream", headers=STREAM_HEADERS)


@app.post("/api/chat/reset")
def reset_chat(user: dict = Depends(get_current_user)):
    agent.reset_session(user["id"])
    return {"ok": True}


@app.get("/api/orders/{order_id}/stream")
def order_updates(order_id: int, user: dict = Depends(get_current_user)):
    stream = run(streaming.order_stream, user, order_id)     # 404 if it is not your order
    return StreamingResponse(stream, media_type="text/event-stream", headers=STREAM_HEADERS)


STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(STATIC_DIR / "index.html")


# ---------- MCP server at /mcp ----------
app.mount("/", mcp_asgi_app)
