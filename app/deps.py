"""FastAPI 'dependencies': small helpers that routes can ask for.

get_current_user reads the 'Authorization: Bearer <token>' header
and gives the route the logged-in user (or stops with 401).
"""
from typing import Optional

from fastapi import Header, HTTPException

from app.auth import get_user_by_token


def get_current_user(authorization: Optional[str] = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization[len("Bearer "):].strip()
    user = get_user_by_token(token)
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid token")
    return user
