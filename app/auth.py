import time
import uuid
from contextlib import closing

import jwt
from fastapi import Header, HTTPException

from app.config import settings
from app.db import connect


def create_token(actor_id: str, role: str) -> str:
    return jwt.encode(
        {
            "sub": actor_id,
            "role": role,
            "iat": int(time.time()),
            "exp": int(time.time()) + 86400,
            "jti": uuid.uuid4().hex,
        },
        settings.jwt_secret,
        algorithm="HS256",
    )


def get_actor(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.removeprefix("Bearer ").strip()
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Invalid bearer token") from exc
    actor_id = payload.get("sub")
    role = payload.get("role")
    with closing(connect()) as connection:
        actor = connection.execute(
            "SELECT id, role, capacity FROM actors WHERE id = ?", (actor_id,)
        ).fetchone()
    if actor is None or actor["role"] != role:
        raise HTTPException(status_code=401, detail="Invalid bearer token")
    return dict(actor)


def require_role(actor: dict, *roles: str) -> None:
    if actor["role"] not in roles:
        raise HTTPException(status_code=403, detail="Role not permitted")
