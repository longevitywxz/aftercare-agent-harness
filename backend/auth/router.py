import hmac
import time
import jwt
from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from ..contracts import Login, Problem
from ..db import users, hash_password

router = APIRouter(prefix="/api/auth", tags=["auth"])
bearer = HTTPBearer(auto_error=False)


def current_user(
    request: Request, credentials: HTTPAuthorizationCredentials = Depends(bearer)
):
    if not credentials:
        raise Problem("Unauthorized", "请先登录。", 401)
    try:
        payload = jwt.decode(
            credentials.credentials,
            request.app.state.settings.jwt_secret,
            algorithms=["HS256"],
        )
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise Problem("Unauthorized", "登录已过期，请重新登录。", 401) from exc
    with request.app.state.db.engine.connect() as conn:
        row = (
            conn.execute(select(users).where(users.c.id == user_id)).mappings().first()
        )
    if not row:
        raise Problem("Unauthorized", "登录账号已失效。", 401)
    return {"id": row["id"], "username": row["username"]}


@router.post("/login")
def login(body: Login, request: Request):
    with request.app.state.db.engine.connect() as conn:
        row = (
            conn.execute(select(users).where(users.c.username == body.username))
            .mappings()
            .first()
        )
    if not row or not hmac.compare_digest(
        row["password_hash"],
        hash_password(body.password, row["password_hash"].split(":")[0]),
    ):
        raise Problem("InvalidCredentials", "用户名或密码不正确。", 401)
    token = jwt.encode(
        {
            "sub": str(row["id"]),
            "iat": int(time.time()),
            "exp": int(time.time()) + 3600,
        },
        request.app.state.settings.jwt_secret,
        algorithm="HS256",
    )
    return {"token": token, "user": {"id": row["id"], "username": row["username"]}}
