"""自分のポイント（マイページの「あなたのポイント」と「ポイントの内訳」）。

- 確定したポイント: users.task_points。完了した任務のポイントと、管理者の調整の合計（docs/database.md の「割り当ての流れ」）。
  完了した任務は assignment の Completed の行から分かるので、一覧で返す。管理者の調整は記録していないので、
  確定したポイントから完了した任務のポイントを引いた値を「そのほか」として返す
- 確定前のポイント: 当選した・割り当てられた（Selected）で、辞退していない任務のポイントの合計（docs の「確定前のポイント」）。
  users には保存せず、assignment から計算する。どの任務から来たかを、一覧で返す"""
from fastapi import APIRouter, Cookie, HTTPException
from sqlalchemy import text

from app.db import engine
from app.deps import require_user

router = APIRouter()

# 確定前のポイントに数える担当（a は assignment）。強制割り当て（app/forced.py）も同じ条件で数え、
# 任務の完了（app/completion.py）は、この条件の担当を完了にする
PENDING = "a.status = 'Selected' AND a.withdrawn_dt IS NULL"
COMPLETED = "a.status = 'Completed'"


def my_tasks(conn, user_id, condition, order):
    """condition に当てはまる、自分の担当の一覧。forced は、強制割り当てで割り当てられたか
    （false なら、抽選で当選した。raffle_id がその抽選）"""
    return [{**row, "forced": row["raffle_id"] is None} for row in conn.execute(text(
        "SELECT a.id, a.raffle_id, p.id AS period_id, p.name AS period_name, s.id AS task_set_id, t.name AS task_name, "
        "t.points, s.start_dt, s.end_dt "
        "FROM assignment a JOIN task_set s ON s.id = a.task_set_id JOIN task_type t ON t.id = s.task_type_id "
        "JOIN period p ON p.id = s.period_id "
        f"WHERE a.user_id = :user_id AND {condition} ORDER BY {order}"
    ), {"user_id": user_id}).mappings()]


def my_points(conn, user_id):
    """{"task_points": 確定したポイント, "pending_points": 確定前のポイント, "total_points": 合計,
    "pending": 確定前のポイントになっている任務（始まる順）,
    "completed_points": 完了した任務のポイントの合計, "other_points": そのほか（管理者の調整など。マイナスもある）,
    "completed": 完了した任務（新しい順）} を返す"""
    task_points = conn.execute(text("SELECT task_points FROM users WHERE id = :id"), {"id": user_id}).scalar_one()
    pending = my_tasks(conn, user_id, PENDING, "s.start_dt, s.id, a.id")
    completed = my_tasks(conn, user_id, COMPLETED, "s.start_dt DESC, s.id DESC, a.id DESC")
    pending_points = sum(row["points"] for row in pending)
    completed_points = sum(row["points"] for row in completed)
    return {"task_points": task_points, "pending_points": pending_points, "total_points": task_points + pending_points,
            "pending": pending, "completed_points": completed_points, "other_points": task_points - completed_points,
            "completed": completed}


@router.get("/api/me/points")
def read_my_points(session: str | None = Cookie(default=None)):
    user = require_user(session)
    if user.role != "user":
        raise HTTPException(status_code=403, detail="ポイントがあるのは一般ユーザーだけです")
    with engine.connect() as conn:
        return my_points(conn, user.id)
