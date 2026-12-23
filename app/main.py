"""Twiggy Genie - main FastAPI app.

Run it from the project root:   uvicorn app.main:app --reload
Then open http://127.0.0.1:8000/docs to try every endpoint.
"""
from typing import List, Optional

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from app import auth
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


# ---------- request shapes (pydantic checks the incoming JSON for us) ----------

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
