"""任務の種類の一覧・作成・有効と無効。任務の種類も削除せず、有効・無効を切り替える"""
from fastapi import APIRouter, Cookie, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.db import engine
from app.deps import require_admin
from app.models import ActiveUpdate
from app.routers.logs import log_task_type_active, log_task_type_created

router = APIRouter()


class TaskCreate(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    points: int = Field(ge=1, le=100000)  # 任務は 1 ポイント以上


@router.get("/api/tasks")
def list_tasks(session: str | None = Cookie(default=None)):
    """すべての任務を返す。今のところ一般ユーザーは任務を見る必要がないので、管理者だけ"""
    require_admin(session)
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT id, name, points, is_active FROM task_type ORDER BY id"))
        return [dict(row._mapping) for row in rows]


@router.post("/api/tasks", status_code=201)
def create_task(body: TaskCreate, session: str | None = Cookie(default=None)):
    admin = require_admin(session)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="任務名を入力してください")
    with engine.begin() as conn:
        row = conn.execute(text("INSERT INTO task_type (name, points) VALUES (:name, :points) RETURNING id, name, points, is_active"), {"name": name, "points": body.points}).first()
        log_task_type_created(conn, admin, row)
    return dict(row._mapping)


@router.patch("/api/tasks/{task_id}")
def set_task_active(task_id: int, body: ActiveUpdate, session: str | None = Cookie(default=None)):
    admin = require_admin(session)
    with engine.begin() as conn:
        # もとの状態を読んで、変わったときだけ記録する（同時に変えられないよう、行をロックする）
        was_active = conn.execute(
            text("SELECT is_active FROM task_type WHERE id = :id FOR UPDATE"), {"id": task_id}
        ).scalar()
        row = conn.execute(
            text("UPDATE task_type SET is_active = :is_active WHERE id = :id RETURNING id, name, points, is_active"),
            {"id": task_id, "is_active": body.is_active},
        ).first()
        if row is None:
            raise HTTPException(status_code=404, detail="任務が見つかりません")
        if was_active != body.is_active:
            log_task_type_active(conn, admin, row, body.is_active)
    return dict(row._mapping)
