"""管理者の「詳細設定」"""
from fastapi import APIRouter, Cookie
from pydantic import BaseModel
from sqlalchemy import text

from app.db import engine
from app.deps import require_admin, require_user

router = APIRouter()


SETTINGS_COLUMNS = ("reject_past_unavailable, reject_overlapping_unavailable, reject_overlapping_application, "
                    "allow_withdrawal")


def get_settings(conn):
    return conn.execute(text(f"SELECT {SETTINGS_COLUMNS} FROM app_settings WHERE id = 1")).one()


class SettingsUpdate(BaseModel):
    reject_past_unavailable: bool
    reject_overlapping_unavailable: bool
    reject_overlapping_application: bool
    allow_withdrawal: bool


@router.get("/api/settings")
def read_settings(session: str | None = Cookie(default=None)):
    """一般ユーザーも、画面にルールを表示するために読む"""
    require_user(session)
    with engine.connect() as conn:
        return dict(get_settings(conn)._mapping)


@router.put("/api/settings")
def update_settings(body: SettingsUpdate, session: str | None = Cookie(default=None)):
    require_admin(session)
    with engine.begin() as conn:
        row = conn.execute(
            text("UPDATE app_settings SET reject_past_unavailable = :reject_past_unavailable, "
                 "reject_overlapping_unavailable = :reject_overlapping_unavailable, "
                 "reject_overlapping_application = :reject_overlapping_application, "
                 "allow_withdrawal = :allow_withdrawal "
                 f"WHERE id = 1 RETURNING {SETTINGS_COLUMNS}"),
            body.model_dump(),
        ).one()
    return dict(row._mapping)
