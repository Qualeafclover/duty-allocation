"""ログインしているか、どの権限があるかを確かめる。どの API も最初にこのどれかを呼ぶ"""
from fastapi import HTTPException

from app import auth
from app.db import engine


def require_user(session):
    with engine.connect() as conn:
        user = auth.get_session_user(conn, session)
    if user is None:
        raise HTTPException(status_code=401, detail="ログインしていません")
    return user


def require_admin(session):
    """管理者の機能を使えるか確かめる。マスター管理者も、管理者と同じ機能を使える"""
    user = require_user(session)
    if user.role not in ("admin", "master"):
        raise HTTPException(status_code=403, detail="管理者権限が必要です")
    return user


def require_master(session):
    user = require_user(session)
    if user.role != "master":
        raise HTTPException(status_code=403, detail="マスター管理者の権限が必要です")
    return user
