"""非番の日時（マイページの「非番日時登録」）の一覧・登録・変更・削除と、
管理者によるユーザーの非番の日時の確認・削除"""
from datetime import timedelta

from fastapi import APIRouter, Cookie, HTTPException
from pydantic import BaseModel, Field, NaiveDatetime
from sqlalchemy import text

from app.db import engine
from app.deps import require_admin, require_user
from app.routers.settings import get_settings

router = APIRouter()


class UnavailableCreate(BaseModel):
    # 日時はタイムゾーンなしの日本時間（例: 2026-12-01T09:00:00）。
    # タイムゾーン付き（+09:00 や Z）は、どちらの時刻か混乱するので受け付けない
    start_dt: NaiveDatetime
    end_dt: NaiveDatetime
    details: str = Field(default="", max_length=500)


UNAVAILABLE_COLUMNS = "id, start_dt, end_dt, details"


def check_unavailable(body):
    if body.end_dt <= body.start_dt:
        raise HTTPException(status_code=422, detail="終了日時は開始日時より後にしてください")


def format_range(start_dt, end_dt):
    """エラーメッセージ用に "2026/12/01 09:00〜2026/12/01 23:59" の形にする（画面の日時と同じ形）。
    画面と同じく、0:00 で終わる日程は前の日の 23:59 までとして見せる"""
    if end_dt.hour == 0 and end_dt.minute == 0:
        end_dt -= timedelta(minutes=1)
    return f"{start_dt:%Y/%m/%d %H:%M}〜{end_dt:%Y/%m/%d %H:%M}"


def check_unavailable_rules(conn, user_id, body, editing=None):
    """過去の日時と、ほかの日程との重なりを確かめる。editing は変更する日程の行（新規登録なら None）。
    どちらの確認も、管理者の「詳細設定」でオフにできる。呼ぶ前に lock_user でユーザーの行をロックしておく"""
    settings = get_settings(conn)
    if settings.reject_past_unavailable:
        check_not_past(conn, body, editing)
    if settings.reject_overlapping_unavailable:
        check_no_overlap(conn, user_id, body, editing)


def touches_past(conn, entry):
    """開始日時が現在より前なら、一部でも過去にかかっている（終わった日程も、始まっている日程も含む）"""
    return entry.start_dt < conn.execute(text("SELECT LOCALTIMESTAMP")).scalar()


def check_not_past(conn, body, editing):
    """一部でも過去にかかる日程は、登録も変更もできない。
    過去にかかるように変更することも、過去にかかっている日程を変更して過去から外すこともできない"""
    if editing is not None and touches_past(conn, editing):
        raise HTTPException(status_code=400, detail="すでに始まっている日程は変更できません")
    # 開始日時が現在より後なら、終了日時も現在より後（終了日時は開始日時より後なので）
    if touches_past(conn, body):
        raise HTTPException(status_code=422, detail="過去の日時は登録できません。開始日時を現在より後にしてください")


def check_can_delete(conn, entry):
    """過去の日時を断る設定のときは、一部でも過去にかかっている日程は削除できない"""
    if get_settings(conn).reject_past_unavailable and touches_past(conn, entry):
        raise HTTPException(status_code=400, detail="すでに始まっている日程は削除できません")


def check_no_overlap(conn, user_id, body, editing):
    # 端がちょうど接するだけ（9:00〜12:00 と 12:00〜15:00）は重なりとみなさない
    overlap = conn.execute(
        text("SELECT start_dt, end_dt FROM unavailable "
             "WHERE user_id = :user_id AND id IS DISTINCT FROM CAST(:editing_id AS INTEGER) "
             "AND start_dt < :end_dt AND end_dt > :start_dt "
             "ORDER BY start_dt LIMIT 1"),
        {"user_id": user_id, "editing_id": editing.id if editing is not None else None,
         "start_dt": body.start_dt, "end_dt": body.end_dt},
    ).first()
    if overlap is not None:
        raise HTTPException(
            status_code=409,
            detail=f"登録済みの日程（{format_range(overlap.start_dt, overlap.end_dt)}）と期間が重なっています",
        )


def check_no_application_overlap(conn, user_id, body):
    """応募中・担当の任務と時間が重なる非番の日時は、登録も変更もできない（設定にかかわらず）。
    応募したあとに非番を入れると、当選しても担当できなくなるため。先に応募を取り消してもらう"""
    task = conn.execute(
        text("SELECT a.status, t.name, s.start_dt, s.end_dt FROM assignment a "
             "JOIN task_set s ON s.id = a.task_set_id JOIN task_type t ON t.id = s.task_type_id "
             "WHERE a.user_id = :user_id AND a.withdrawn_dt IS NULL AND a.status IN ('Applied', 'Selected') "
             "AND s.start_dt < :end_dt AND s.end_dt > :start_dt "
             "ORDER BY s.start_dt, a.id LIMIT 1"),
        {"user_id": user_id, "start_dt": body.start_dt, "end_dt": body.end_dt},
    ).first()
    if task is not None:
        if task.status == "Selected":
            what, hint = "担当の任務", ""
        else:
            what, hint = "応募している任務", "登録するには、先に応募を取り消してください"
        raise HTTPException(
            status_code=409,
            detail=f"{what}（{task.name} {format_range(task.start_dt, task.end_dt)}）と非番の日時が重なっています。{hint}",
        )


def lock_user(conn, user_id):
    """同じユーザーの日程の登録・変更・削除を 1 件ずつ処理させる。同時に送られた 2 件が、
    どちらも重なりの確認を通って保存されてしまわないようにする。
    削除もここで待たせる。変更の途中で日程が消えると、変更する行がなくなってエラー（500）になるため"""
    conn.execute(text("SELECT 1 FROM users WHERE id = :id FOR UPDATE"), {"id": user_id})


@router.get("/api/me/unavailable")
def list_unavailable(session: str | None = Cookie(default=None)):
    user = require_user(session)
    with engine.connect() as conn:
        rows = conn.execute(
            text(f"SELECT {UNAVAILABLE_COLUMNS} FROM unavailable "
                 "WHERE user_id = :user_id ORDER BY start_dt, id"),
            {"user_id": user.id},
        )
        return [dict(row._mapping) for row in rows]


@router.post("/api/me/unavailable", status_code=201)
def add_unavailable(body: UnavailableCreate, session: str | None = Cookie(default=None)):
    user = require_user(session)
    check_unavailable(body)
    with engine.begin() as conn:
        lock_user(conn, user.id)
        check_unavailable_rules(conn, user.id, body)
        check_no_application_overlap(conn, user.id, body)
        row = conn.execute(
            text("INSERT INTO unavailable (user_id, start_dt, end_dt, details) "
                 "VALUES (:user_id, :start_dt, :end_dt, :details) "
                 f"RETURNING {UNAVAILABLE_COLUMNS}"),
            {"user_id": user.id, "start_dt": body.start_dt, "end_dt": body.end_dt,
             "details": body.details.strip() or None},
        ).first()
    return dict(row._mapping)


@router.put("/api/me/unavailable/{unavailable_id}")
def update_unavailable(
    unavailable_id: int, body: UnavailableCreate, session: str | None = Cookie(default=None)
):
    user = require_user(session)
    check_unavailable(body)
    with engine.begin() as conn:
        lock_user(conn, user.id)
        editing = conn.execute(
            text(f"SELECT {UNAVAILABLE_COLUMNS} FROM unavailable WHERE id = :id AND user_id = :user_id"),
            {"id": unavailable_id, "user_id": user.id},
        ).first()
        if editing is None:
            raise HTTPException(status_code=404, detail="日程が見つかりません")
        check_unavailable_rules(conn, user.id, body, editing)
        check_no_application_overlap(conn, user.id, body)
        row = conn.execute(
            text("UPDATE unavailable SET start_dt = :start_dt, end_dt = :end_dt, details = :details "
                 "WHERE id = :id "
                 f"RETURNING {UNAVAILABLE_COLUMNS}"),
            {"id": unavailable_id, "start_dt": body.start_dt,
             "end_dt": body.end_dt, "details": body.details.strip() or None},
        ).first()
    return dict(row._mapping)


@router.delete("/api/me/unavailable/{unavailable_id}", status_code=204)
def remove_unavailable(unavailable_id: int, session: str | None = Cookie(default=None)):
    user = require_user(session)
    with engine.begin() as conn:
        lock_user(conn, user.id)
        entry = conn.execute(
            text("SELECT start_dt FROM unavailable WHERE id = :id AND user_id = :user_id FOR UPDATE"),
            {"id": unavailable_id, "user_id": user.id},
        ).first()
        if entry is None:
            raise HTTPException(status_code=404, detail="日程が見つかりません")
        check_can_delete(conn, entry)
        conn.execute(text("DELETE FROM unavailable WHERE id = :id"), {"id": unavailable_id})


# ===== 管理者による確認・削除 =====
# ユーザーが自分では変更・削除できなくなった日程（過去にかかる日程など）を、管理者が消せるようにする。
# 「詳細設定」のルールに関係なく、いつでも削除できる


@router.get("/api/users/{user_id}/unavailable")
def list_user_unavailable(user_id: int, session: str | None = Cookie(default=None)):
    """そのユーザーの非番の日時を、過去の日程も含めてすべて返す"""
    require_admin(session)
    with engine.connect() as conn:
        rows = conn.execute(
            text(f"SELECT {UNAVAILABLE_COLUMNS} FROM unavailable "
                 "WHERE user_id = :user_id ORDER BY start_dt, id"),
            {"user_id": user_id},
        )
        return [dict(row._mapping) for row in rows]


def admin_delete_unavailable(conn, user_id, unavailable_id):
    """ルールの設定を見ずに削除する。そのユーザーの日程でなければ False"""
    result = conn.execute(
        text("DELETE FROM unavailable WHERE id = :id AND user_id = :user_id"),
        {"id": unavailable_id, "user_id": user_id},
    )
    return result.rowcount > 0


@router.delete("/api/users/{user_id}/unavailable/{unavailable_id}", status_code=204)
def remove_user_unavailable(user_id: int, unavailable_id: int, session: str | None = Cookie(default=None)):
    require_admin(session)
    with engine.begin() as conn:
        # ユーザー本人の変更と同時に削除しないよう、本人の登録・変更・削除と同じ順番待ちに並ぶ
        lock_user(conn, user_id)
        if not admin_delete_unavailable(conn, user_id, unavailable_id):
            raise HTTPException(status_code=404, detail="日程が見つかりません")
