"""ユーザー（一般ユーザー）の一覧・作成・有効と無効・ポイントの調整"""
from fastapi import APIRouter, Cookie, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import DataError, IntegrityError

from app import auth
from app.db import engine
from app.deps import require_admin, require_user
from app.models import ActiveUpdate, UserCreate
from app.routers.logs import log_account_active, log_account_created, log_points_adjusted

router = APIRouter()


@router.get("/api/users")
def list_users(session: str | None = Cookie(default=None)):
    """管理者とマスター管理者にはマスター管理者以外のすべてのユーザーを、一般ユーザーには有効な一般ユーザーだけを返す（管理者は含めない）"""
    user = require_user(session)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, login_id, name, role, task_points, is_active FROM users "
                "WHERE role <> 'master' AND (:is_admin OR (is_active AND role = 'user')) ORDER BY id"
            ),
            {"is_admin": user.role in ("admin", "master")},
        )
        return [dict(row._mapping) for row in rows]


@router.post("/api/users", status_code=201)
def create_user(body: UserCreate, session: str | None = Cookie(default=None)):
    admin = require_admin(session)
    login_id, name = body.login_id.strip(), body.name.strip()
    if not login_id or not name:
        raise HTTPException(status_code=422, detail="ユーザーIDと名前を入力してください")
    try:
        with engine.begin() as conn:
            row = conn.execute(
                text("INSERT INTO users (login_id, name, password_hash) VALUES (:login_id, :name, :password_hash) RETURNING id, login_id, name, role, task_points, is_active"),
                {"login_id": login_id, "name": name, "password_hash": auth.hash_password(body.password)},
            ).first()
            log_account_created(conn, admin, row, "user")
    except IntegrityError:
        raise HTTPException(status_code=409, detail="そのユーザーIDはすでに使われています")
    return dict(row._mapping)


# ユーザーと任務は削除せず、有効・無効を切り替える。行を消さないので、
# 割り当てなどの履歴から参照されていても ID がそのまま残る
@router.patch("/api/users/{user_id}")
def set_user_active(user_id: int, body: ActiveUpdate, session: str | None = Cookie(default=None)):
    admin = require_admin(session)
    # 自分自身は無効にできない（画面にもボタンを出していない）
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="自分自身の状態は変更できません")
    with engine.begin() as conn:
        # もとの状態を読んで、変わったときだけ記録する（同時に変えられないよう、行をロックする）
        was_active = conn.execute(
            text("SELECT is_active FROM users WHERE id = :id AND role = 'user' FOR UPDATE"), {"id": user_id}
        ).scalar()
        row = conn.execute(
            text("UPDATE users SET is_active = :is_active WHERE id = :id AND role = 'user' "
                 "RETURNING id, login_id, name, role, task_points, is_active"),
            {"id": user_id, "is_active": body.is_active},
        ).first()
        if row is None:
            target = conn.execute(text("SELECT role FROM users WHERE id = :id"), {"id": user_id}).first()
            # マスター管理者はユーザー一覧に出さないので、存在しないユーザーと同じ 404 にする
            if target is None or target.role == "master":
                raise HTTPException(status_code=404, detail="ユーザーが見つかりません")
            raise HTTPException(status_code=403, detail="管理者の有効・無効は、マスター管理者だけが変更できます")
        if not body.is_active:
            # ログイン中なら、その場でログアウトさせる
            auth.delete_user_sessions(conn, user_id)
        if was_active != body.is_active:
            log_account_active(conn, admin, row, "user", body.is_active)
    return dict(row._mapping)


class PointsAdjust(BaseModel):
    # 正の数で加算、負の数で減算する
    points: int = Field(ge=-100000, le=100000)
    # 理由（任意）。記録（log）に残し、ログインしている人なら誰でも見られる
    reason: str = Field(default="", max_length=200)


@router.post("/api/users/{user_id}/points")
def adjust_points(user_id: int, body: PointsAdjust, session: str | None = Cookie(default=None)):
    """有効な一般ユーザーのポイントを加算・減算する。合計を 0 未満にはできない。理由と一緒に記録に残す"""
    admin = require_admin(session)
    if body.points == 0:
        raise HTTPException(status_code=422, detail="0 以外のポイントを入力してください")
    try:
        with engine.begin() as conn:
            # 読んでから書き戻すと同時の調整が失われるので、データベース側で加算する。
            # 0 未満にならないかの確認も同じ文で行い、同時に減算されても 0 未満にならないようにする
            row = conn.execute(
                text(
                    "UPDATE users SET task_points = task_points + :points "
                    "WHERE id = :id AND role = 'user' AND is_active AND task_points + :points >= 0 "
                    "RETURNING id, login_id, name, role, task_points, is_active"
                ),
                {"id": user_id, "points": body.points},
            ).first()
            if row is None:
                # 更新できなかった理由を調べて、分かりやすいエラーにする
                target = conn.execute(
                    text("SELECT role, is_active, task_points FROM users WHERE id = :id"), {"id": user_id}
                ).first()
                if target is None:
                    raise HTTPException(status_code=404, detail="ユーザーが見つかりません")
                if target.role != "user" or not target.is_active:
                    raise HTTPException(status_code=400, detail="ポイントを調整できるのは、有効な一般ユーザーだけです")
                raise HTTPException(
                    status_code=400,
                    detail=f"ポイントは 0 未満にできません（現在のポイント: {target.task_points} pt）",
                )
            log_points_adjusted(conn, admin, row, body.points, row.task_points, body.reason.strip())
    except DataError:
        # 合計が INTEGER の上限を超えた
        raise HTTPException(status_code=400, detail="ポイントの合計が上限を超えるため、調整できません")
    return dict(row._mapping)
