"""全員の非番の日時のタイムライン（マイページと管理者画面の「非番タイムライン」）。
公開メモは「ほかのメンバー全員が見られます」と案内しているので、メモも含めて返す"""
from datetime import timedelta

from fastapi import APIRouter, Cookie, HTTPException, Query
from pydantic import NaiveDatetime
from sqlalchemy import text

from app.db import engine
from app.deps import require_user

router = APIRouter()

MAX_DAYS = 31  # 一度に読み込める期間（画面は 1 週間ずつ表示する）


def timeline(conn, start_dt, end_dt):
    """start_dt〜end_dt に少しでも重なる、有効な一般ユーザー全員の非番の日時。
    メンバーは、マイページのメンバー一覧と同じく有効な一般ユーザー（日程がない人も含む）"""
    members = conn.execute(
        text("SELECT id, name FROM users WHERE role = 'user' AND is_active ORDER BY id")
    )
    # 端がちょうど接するだけ（期間の終わりに始まる日程など）は、期間に入らない
    entries = conn.execute(
        text("SELECT un.id, un.user_id, un.start_dt, un.end_dt, un.details "
             "FROM unavailable un JOIN users u ON u.id = un.user_id "
             "WHERE u.role = 'user' AND u.is_active "
             "AND un.start_dt < :end_dt AND un.end_dt > :start_dt "
             "ORDER BY un.start_dt, un.id"),
        {"start_dt": start_dt, "end_dt": end_dt},
    )
    return {
        "members": [dict(row._mapping) for row in members],
        "entries": [dict(row._mapping) for row in entries],
    }


def check_range(start_dt, end_dt):
    if end_dt <= start_dt:
        raise HTTPException(status_code=422, detail="期間の終わりは始めより後にしてください")
    if end_dt - start_dt > timedelta(days=MAX_DAYS):
        raise HTTPException(status_code=422, detail=f"一度に表示できる期間は {MAX_DAYS} 日までです")


@router.get("/api/unavailable/timeline")
def read_timeline(
    # 日時はタイムゾーンなしの日本時間（例: 2026-12-14T00:00:00）。end の日時は含まない
    start: NaiveDatetime = Query(),
    end: NaiveDatetime = Query(),
    session: str | None = Cookie(default=None),
):
    """ログインしている人なら誰でも見られる（一般ユーザー、管理者、マスター管理者）"""
    require_user(session)
    check_range(start, end)
    with engine.connect() as conn:
        return timeline(conn, start, end)
