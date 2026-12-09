"""ログイン・ログアウト・ログイン中のユーザー・自分のパスワードの変更"""
import os

from fastapi import APIRouter, Cookie, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import text

from app import auth
from app.db import engine
from app.deps import require_user

router = APIRouter()


class LoginRequest(BaseModel):
    login_id: str
    password: str


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


@router.post("/api/me/password")
def change_password(body: PasswordChange, session: str | None = Cookie(default=None)):
    user = require_user(session)
    with engine.begin() as conn:
        row = conn.execute(
            text("SELECT password_hash FROM users WHERE id = :id"), {"id": user.id}
        ).first()
        if row is None or not auth.verify_password(row.password_hash, body.current_password):
            raise HTTPException(status_code=400, detail="現在のパスワードが違います")
        conn.execute(
            text("UPDATE users SET password_hash = :password_hash WHERE id = :id"),
            {"id": user.id, "password_hash": auth.hash_password(body.new_password)},
        )
        # 古いパスワードでログインしていたほかの端末は、ログアウトさせる
        auth.delete_other_sessions(conn, user.id, session)
    return {"status": "ok"}


@router.post("/api/login")
def login(body: LoginRequest, response: Response):
    """一般ユーザー、管理者、マスター管理者のどれも、同じログイン画面からログインする"""
    with engine.begin() as conn:
        user = auth.authenticate(conn, body.login_id, body.password)
        if user is None:
            raise HTTPException(status_code=401, detail="ユーザーIDまたはパスワードが違います")
        if not user.is_active:
            raise HTTPException(status_code=403, detail="このアカウントは無効になっています。管理者に連絡してください")
        token = auth.create_session(conn, user.id)

    response.set_cookie(
        auth.SESSION_COOKIE,
        token,
        max_age=int(auth.SESSION_LIFETIME.total_seconds()),
        httponly=True,
        samesite="lax",
        # HTTPS で公開するときは COOKIE_SECURE=true にする
        secure=os.environ.get("COOKIE_SECURE") == "true",
    )
    return {"status": "ok"}


@router.post("/api/logout")
def logout(response: Response, session: str | None = Cookie(default=None)):
    with engine.begin() as conn:
        auth.delete_session(conn, session)
    response.delete_cookie(auth.SESSION_COOKIE)
    return {"status": "ok"}


@router.get("/api/me")
def me(session: str | None = Cookie(default=None)):
    with engine.connect() as conn:
        user = auth.get_session_user(conn, session)
    if user is None:
        raise HTTPException(status_code=401, detail="ログインしていません")
    return dict(user._mapping)
