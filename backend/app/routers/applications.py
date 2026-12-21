"""任務の応募（マイページの「任務の応募」）。一般ユーザーが、受付中の抽選で任務（task_set）に応募・取り消しをする。

- 応募できるのは、抽選の受付中（raffle.start_dt〜end_dt）だけ。抽選のたびに応募し直す
- 次の任務には応募できない（docs/database.md の「割り当ての流れ」）
  - 自分の非番の日時と重なるもの
  - 担当が決まっている（Selected の）任務と時間が重なるもの
  - 応募中（Applied の）ほかの任務と時間が重なるもの（詳細設定でオフにできる）
- 取り消しは、その抽選の受付中だけ。行を削除する（抽選の前なので、辞退の記録は残さない）
- 「前の抽選の結果が出るまで、次の抽選に応募できない」は、抽選の処理を作るときに加える"""
from fastapi import APIRouter, Cookie, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from app.db import engine
from app.deps import require_user
from app.routers.settings import get_settings
from app.routers.unavailable import format_range, lock_user

router = APIRouter()


class ApplicationCreate(BaseModel):
    raffle_id: int
    task_set_id: int


def require_regular_user(session):
    """応募するのは一般ユーザーだけ（管理者・マスター管理者は任務を担当しない）"""
    user = require_user(session)
    if user.role != "user":
        raise HTTPException(status_code=403, detail="任務に応募できるのは一般ユーザーだけです")
    return user


def open_raffles(conn):
    """今が受付中の抽選（開始日時 ≦ 現在 ＜ 終了日時）"""
    return conn.execute(text(
        "SELECT f.id, f.period_id, p.name AS period_name, f.start_dt, f.end_dt "
        "FROM raffle f JOIN period p ON p.id = f.period_id "
        "WHERE f.start_dt <= LOCALTIMESTAMP AND LOCALTIMESTAMP < f.end_dt "
        "ORDER BY f.end_dt, f.id"
    )).all()


def get_open_raffle(conn, raffle_id):
    raffle = conn.execute(
        text("SELECT id, period_id, start_dt, end_dt, "
             "start_dt <= LOCALTIMESTAMP AND LOCALTIMESTAMP < end_dt AS is_open "
             "FROM raffle WHERE id = :id"),
        {"id": raffle_id},
    ).first()
    if raffle is None:
        raise HTTPException(status_code=404, detail="抽選が見つかりません")
    if not raffle.is_open:
        raise HTTPException(status_code=409, detail="この抽選は受付中ではありません")
    return raffle


def application_conflict(conn, user_id, task_set, reject_overlapping_application):
    """応募できない理由（応募できるなら None）。task_set は id、start_dt、end_dt を持つ行"""
    # 端がちょうど接するだけ（9:00〜12:00 と 12:00〜15:00）は重なりとみなさない
    params = {"user_id": user_id, "task_set_id": task_set.id,
              "start_dt": task_set.start_dt, "end_dt": task_set.end_dt}
    unavailable = conn.execute(
        text("SELECT start_dt, end_dt FROM unavailable "
             "WHERE user_id = :user_id AND start_dt < :end_dt AND end_dt > :start_dt "
             "ORDER BY start_dt, id LIMIT 1"),
        params,
    ).first()
    if unavailable is not None:
        return f"非番の日時（{format_range(unavailable.start_dt, unavailable.end_dt)}）と重なっています"
    # 担当が決まっている任務と重なるものは、設定にかかわらず応募できない（同じ任務にもう一度応募することも含む）。
    # 応募中の任務と重なるものは、設定がオンのときだけ断る（同じ任務に、別の抽選で応募し直すのはよい）
    statuses = "'Selected', 'Applied'" if reject_overlapping_application else "'Selected'"
    other = conn.execute(
        text("SELECT a.status, t.name, s.start_dt, s.end_dt FROM assignment a "
             "JOIN task_set s ON s.id = a.task_set_id JOIN task_type t ON t.id = s.task_type_id "
             f"WHERE a.user_id = :user_id AND a.withdrawn_dt IS NULL AND a.status IN ({statuses}) "
             "AND (a.status = 'Selected' OR a.task_set_id <> :task_set_id) "
             "AND s.start_dt < :end_dt AND s.end_dt > :start_dt "
             "ORDER BY a.status = 'Selected' DESC, s.start_dt, a.id LIMIT 1"),
        params,
    ).first()
    if other is not None:
        what = "担当の任務" if other.status == "Selected" else "応募中の任務"
        return f"{what}（{other.name} {format_range(other.start_dt, other.end_dt)}）と時間が重なっています"
    return None


def list_open_applications(conn, user_id):
    """受付中の抽選と、その期間の任務の一覧。任務ごとに、自分の応募と、応募できない理由を付ける"""
    settings = get_settings(conn)
    raffles = []
    for raffle in open_raffles(conn):
        task_sets = []
        for row in conn.execute(
            text("SELECT s.id, t.name AS task_name, t.points, s.manpower_need, s.start_dt, s.end_dt, "
                 "a.id AS application_id "
                 "FROM task_set s JOIN task_type t ON t.id = s.task_type_id "
                 "LEFT JOIN assignment a ON a.task_set_id = s.id AND a.raffle_id = :raffle_id "
                 "AND a.user_id = :user_id AND a.withdrawn_dt IS NULL "
                 "WHERE s.period_id = :period_id ORDER BY s.start_dt, s.id"),
            {"raffle_id": raffle.id, "period_id": raffle.period_id, "user_id": user_id},
        ):
            conflict = None if row.application_id is not None else application_conflict(
                conn, user_id, row, settings.reject_overlapping_application)
            task_sets.append({**row._mapping, "conflict": conflict})
        raffles.append({**raffle._mapping, "task_sets": task_sets})
    return raffles


def apply(conn, user_id, body):
    """応募する。呼ぶ側がトランザクションを開く。作った応募の ID を返す"""
    # 同時に送られた 2 件の応募が、どちらも重なりの確認を通ってしまわないようにする
    # （非番の日時の登録・変更とも、同じロックで 1 件ずつ処理する）
    lock_user(conn, user_id)
    raffle = get_open_raffle(conn, body.raffle_id)
    task_set = conn.execute(
        text("SELECT id, start_dt, end_dt FROM task_set WHERE id = :id AND period_id = :period_id"),
        {"id": body.task_set_id, "period_id": raffle.period_id},
    ).first()
    if task_set is None:
        raise HTTPException(status_code=404, detail="この抽選の任務が見つかりません")
    already = conn.execute(
        text("SELECT 1 FROM assignment WHERE user_id = :user_id AND task_set_id = :task_set_id "
             "AND raffle_id = :raffle_id"),
        {"user_id": user_id, "task_set_id": task_set.id, "raffle_id": raffle.id},
    ).first()
    if already is not None:
        raise HTTPException(status_code=409, detail="この任務には、この抽選ですでに応募しています")
    conflict = application_conflict(conn, user_id, task_set, get_settings(conn).reject_overlapping_application)
    if conflict is not None:
        raise HTTPException(status_code=409, detail=f"応募できません。{conflict}")
    return conn.execute(
        text("INSERT INTO assignment (user_id, task_set_id, raffle_id, status) "
             "VALUES (:user_id, :task_set_id, :raffle_id, 'Applied') RETURNING id"),
        {"user_id": user_id, "task_set_id": task_set.id, "raffle_id": raffle.id},
    ).scalar()


def cancel(conn, user_id, application_id):
    """応募を取り消す（行を削除する）。抽選の受付中で、まだ応募しただけ（Applied）のものだけ"""
    lock_user(conn, user_id)
    application = conn.execute(
        text("SELECT a.status, a.withdrawn_dt, "
             "f.start_dt <= LOCALTIMESTAMP AND LOCALTIMESTAMP < f.end_dt AS is_open "
             "FROM assignment a JOIN raffle f ON f.id = a.raffle_id "
             "WHERE a.id = :id AND a.user_id = :user_id"),
        {"id": application_id, "user_id": user_id},
    ).first()
    if application is None:
        raise HTTPException(status_code=404, detail="応募が見つかりません")
    if application.status != "Applied" or application.withdrawn_dt is not None or not application.is_open:
        raise HTTPException(status_code=409, detail="受付が終わった応募は取り消せません")
    conn.execute(text("DELETE FROM assignment WHERE id = :id"), {"id": application_id})


@router.get("/api/me/applications/open")
def read_open_applications(session: str | None = Cookie(default=None)):
    user = require_regular_user(session)
    with engine.connect() as conn:
        return list_open_applications(conn, user.id)


@router.post("/api/me/applications", status_code=201)
def add_application(body: ApplicationCreate, session: str | None = Cookie(default=None)):
    user = require_regular_user(session)
    with engine.begin() as conn:
        return {"id": apply(conn, user.id, body)}


@router.delete("/api/me/applications/{application_id}", status_code=204)
def remove_application(application_id: int, session: str | None = Cookie(default=None)):
    user = require_regular_user(session)
    with engine.begin() as conn:
        cancel(conn, user.id, application_id)
