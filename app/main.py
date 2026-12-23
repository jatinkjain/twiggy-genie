"""Twiggy Genie - main FastAPI app.
"""
from typing import List, Optional

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from app import auth, commerce
from app.db import get_connection, init_db
from app.deps import get_current_user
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

app = FastAPI(title="Twiggy Genie")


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


# ---------- routes ----------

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
    exclude_allergens: Optional[str] = None,   # comma separated, e.g. "peanut,soy"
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
