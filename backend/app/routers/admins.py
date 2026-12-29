"""マスター管理者による管理者の管理。
管理者も削除せず、有効・無効を切り替える（ほかのユーザーと同じく、履歴の ID を残すため）"""
from fastapi import APIRouter, Cookie, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import auth
from app.db import engine
from app.deps import require_master
from app.models import ActiveUpdate, UserCreate
from app.routers.logs import log_account_active, log_account_created

router = APIRouter()


ADMIN_COLUMNS = "id, login_id, name, is_active"


@router.get("/api/master/admins")
def list_admins(session: str | None = Cookie(default=None)):
    require_master(session)
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT {ADMIN_COLUMNS} FROM users WHERE role = 'admin' ORDER BY id"))
        return [dict(row._mapping) for row in rows]


@router.post("/api/master/admins", status_code=201)
def create_admin(body: UserCreate, session: str | None = Cookie(default=None)):
    master = require_master(session)
    login_id, name = body.login_id.strip(), body.name.strip()
    if not login_id or not name:
        raise HTTPException(status_code=422, detail="ユーザーIDと名前を入力してください")
    try:
        with engine.begin() as conn:
            row = conn.execute(
                text("INSERT INTO users (login_id, name, role, password_hash) "
                     "VALUES (:login_id, :name, 'admin', :password_hash) "
                     f"RETURNING {ADMIN_COLUMNS}"),
                {"login_id": login_id, "name": name, "password_hash": auth.hash_password(body.password)},
            ).first()
            log_account_created(conn, master, row, "admin")
    except IntegrityError:
        raise HTTPException(status_code=409, detail="そのユーザーIDはすでに使われています")
    return dict(row._mapping)


@router.patch("/api/master/admins/{admin_id}")
def set_admin_active(admin_id: int, body: ActiveUpdate, session: str | None = Cookie(default=None)):
    master = require_master(session)
    with engine.begin() as conn:
        # もとの状態を読んで、変わったときだけ記録する（同時に変えられないよう、行をロックする）
        was_active = conn.execute(
            text("SELECT is_active FROM users WHERE id = :id AND role = 'admin' FOR UPDATE"), {"id": admin_id}
        ).scalar()
        row = conn.execute(
            text("UPDATE users SET is_active = :is_active WHERE id = :id AND role = 'admin' "
                 f"RETURNING {ADMIN_COLUMNS}"),
            {"id": admin_id, "is_active": body.is_active},
        ).first()
        if row is None:
            raise HTTPException(status_code=404, detail="管理者が見つかりません")
        if not body.is_active:
            # ログイン中なら、その場でログアウトさせる
            auth.delete_user_sessions(conn, admin_id)
        if was_active != body.is_active:
            log_account_active(conn, master, row, "admin", body.is_active)
    return dict(row._mapping)


class PasswordReset(BaseModel):
    password: str = Field(min_length=8, max_length=200)


@router.post("/api/master/admins/{admin_id}/password")
def reset_admin_password(admin_id: int, body: PasswordReset, session: str | None = Cookie(default=None)):
    """管理者がパスワードを忘れたときに、マスター管理者が新しいパスワードを設定する"""
    require_master(session)
    with engine.begin() as conn:
        row = conn.execute(
            text("UPDATE users SET password_hash = :password_hash WHERE id = :id AND role = 'admin' "
                 f"RETURNING {ADMIN_COLUMNS}"),
            {"id": admin_id, "password_hash": auth.hash_password(body.password)},
        ).first()
        if row is None:
            raise HTTPException(status_code=404, detail="管理者が見つかりません")
        # 古いパスワードでログインしていた端末は、ログアウトさせる
        auth.delete_user_sessions(conn, admin_id)
    return dict(row._mapping)
