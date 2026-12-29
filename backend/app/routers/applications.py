"""任務の応募（マイページの「任務の応募」）。一般ユーザーが、受付中の抽選で任務（task_set）に応募・取り消しをする。

- 応募できるのは、抽選の受付中（raffle.start_dt〜end_dt）だけ。抽選のたびに応募し直す
- 次の任務には応募できない（docs/database.md の「割り当ての流れ」）
  - 自分の非番の日時と重なるもの
  - 担当が決まっている（Selected の）任務と時間が重なるもの
  - 応募中（Applied の）ほかの任務と時間が重なるもの（詳細設定でオフにできる）
- 取り消しは、その抽選の受付中だけ。行を削除する（抽選の前なので、辞退の記録は残さない）
- 当選した任務の辞退は、同じ期間の抽選の受付中だけ（詳細設定でオフにできる）。空いた枠は、その抽選で埋める。
  辞退の取り消しは、辞退したときの抽選の受付中だけ（そのあいだは、空いた枠を誰も取れないため）
- 同じ期間の前の抽選の結果が出るまでは、受付の期間に入っていても応募できない（docs/database.md の「前の結果を待ってから進める」）。
  結果が出た抽選も、受付の期間に入っていても（デモ用の時計を戻したときなど）応募できない
- 任務ごとに、担当がもう決まった人数（held）を付ける。画面では「残り N 人」、必要な人数に届いていれば「満員」と出す。
  満員の任務にも応募できる（受付中に辞退する人がいれば、当選することがあるため）
- これから受付が始まる抽選と、抽選のない期間も、任務と一緒に見られる（応募はまだできない）
- 自分の応募と担当の一覧で、抽選の受付が終わったあとの状態（結果待ち、当選、落選など）も見られる"""
from fastapi import APIRouter, Cookie, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from app.db import engine
from app.deps import require_user
from app.draw import HELD_COUNT, PREVIOUS_RAFFLES_DRAWN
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


# 抽選（f）の受付の期間の中（開始日時 ≦ 現在 ＜ 終了日時）で、まだ結果が出ていない
IN_WINDOW = "(f.start_dt <= app_now() AND app_now() < f.end_dt AND f.drawn_dt IS NULL)"

WAITING_MESSAGE = "前の抽選の結果が出るまで、この抽選には応募できません"


def open_raffles(conn):
    """受付の期間の中で、まだ結果が出ていない抽選。waiting_for_previous は、同じ期間の前の抽選の結果を待っていて、
    まだ応募できないもの（画面では、任務を見せて、応募できない理由を出す）"""
    return conn.execute(text(
        "SELECT f.id, f.period_id, p.name AS period_name, f.start_dt, f.end_dt, "
        f"NOT {PREVIOUS_RAFFLES_DRAWN} AS waiting_for_previous "
        "FROM raffle f JOIN period p ON p.id = f.period_id "
        f"WHERE {IN_WINDOW} ORDER BY f.end_dt, f.id"
    )).all()


def get_open_raffle(conn, raffle_id):
    raffle = conn.execute(
        text(f"SELECT f.id, f.period_id, f.start_dt, f.end_dt, {IN_WINDOW} AS in_window, "
             f"{PREVIOUS_RAFFLES_DRAWN} AS previous_drawn FROM raffle f WHERE f.id = :id"),
        {"id": raffle_id},
    ).first()
    if raffle is None:
        raise HTTPException(status_code=404, detail="抽選が見つかりません")
    if not raffle.in_window:
        raise HTTPException(status_code=409, detail="この抽選は受付中ではありません")
    if not raffle.previous_drawn:
        raise HTTPException(status_code=409, detail=WAITING_MESSAGE)
    return raffle


def accepting_raffles(conn):
    """今、応募を受け付けている抽選（受付の期間の中で、前の抽選の結果が出ていて、まだ結果が出ていないもの）。
    期間の ID → 抽選。同じ期間の抽選は重ならないので、1 つの期間に 1 つまで。当選した任務の辞退も、このあいだだけできる"""
    rows = conn.execute(text(
        f"SELECT f.id, f.period_id, f.start_dt, f.end_dt FROM raffle f WHERE {IN_WINDOW} AND {PREVIOUS_RAFFLES_DRAWN}"
    )).all()
    return {row.period_id: row for row in rows}


def can_withdraw(assignment, raffle, allow_withdrawal):
    """assignment を辞退できるか。raffle は、任務の期間で応募を受け付けている抽選（なければ None）。
    抽選で当選した任務だけ（強制割り当ては期間が終わってからなので、受付中の抽選はもうない）"""
    return (allow_withdrawal and raffle is not None and assignment.status == "Selected"
            and assignment.withdrawn_dt is None and assignment.raffle_id is not None)


def can_undo_withdrawal(assignment, raffle):
    """辞退を取り消せるか。辞退したときの抽選の受付中だけ（抽選の結果が出ると、空いた枠はほかの人のものになるため）。
    設定で辞退をオフにしても、取り消しはできる"""
    return (raffle is not None and assignment.status == "Withdrawn" and assignment.withdrawn_dt is not None
            and raffle.start_dt <= assignment.withdrawn_dt < raffle.end_dt)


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
                 f"{HELD_COUNT} AS held, a.id AS application_id "
                 "FROM task_set s JOIN task_type t ON t.id = s.task_type_id "
                 # 応募中（Applied）のものだけ。外れた（Disqualified）応募は、担当と重なる理由を出す
                 "LEFT JOIN assignment a ON a.task_set_id = s.id AND a.raffle_id = :raffle_id "
                 "AND a.user_id = :user_id AND a.withdrawn_dt IS NULL AND a.status = 'Applied' "
                 "WHERE s.period_id = :period_id ORDER BY s.start_dt, s.id"),
            {"raffle_id": raffle.id, "period_id": raffle.period_id, "user_id": user_id},
        ):
            if row.application_id is not None:
                conflict = None
            elif raffle.waiting_for_previous:
                conflict = WAITING_MESSAGE
            else:
                conflict = application_conflict(conn, user_id, row, settings.reject_overlapping_application)
            task_sets.append({**row._mapping, "conflict": conflict})
        raffles.append({**raffle._mapping, "task_sets": task_sets})
    return raffles


def list_upcoming(conn):
    """これからの抽選・期間（まだ応募できないもの）。終わっていない期間のうち、次のどちらかのもの
    - これから受付が始まる抽選がある
    - 抽選が 1 回もない（期間終了後に、すべての任務を割り当てる）

    期間ごとに、これからの抽選と、任務の一覧を付ける。まだ応募できないので、
    自分の応募や応募できない理由は付けない（受付が始まるまでに変わることがあるため）"""
    periods = []
    for period in conn.execute(text(
        "SELECT p.id, p.name, p.start_dt, p.end_dt, p.start_dt <= app_now() AS has_started "
        "FROM period p WHERE p.end_dt > app_now() "
        "AND (EXISTS (SELECT 1 FROM raffle f WHERE f.period_id = p.id AND f.start_dt > app_now()) "
        "OR NOT EXISTS (SELECT 1 FROM raffle f WHERE f.period_id = p.id)) "
        "ORDER BY p.start_dt, p.id"
    )):
        raffles = conn.execute(
            text("SELECT id, start_dt, end_dt FROM raffle "
                 "WHERE period_id = :period_id AND start_dt > app_now() ORDER BY start_dt, id"),
            {"period_id": period.id},
        ).all()
        task_sets = conn.execute(
            text("SELECT s.id, t.name AS task_name, t.points, s.manpower_need, s.start_dt, s.end_dt, "
                 f"{HELD_COUNT} AS held FROM task_set s JOIN task_type t ON t.id = s.task_type_id "
                 "WHERE s.period_id = :period_id ORDER BY s.start_dt, s.id"),
            {"period_id": period.id},
        ).all()
        periods.append({**period._mapping,
                        "raffles": [row._asdict() for row in raffles],
                        "task_sets": [row._asdict() for row in task_sets]})
    return periods


def application_state(row):
    """画面に出す状態。assignment.status に、抽選の受付中かどうかと、強制割り当てかどうかを加えたもの
    - applied: 応募した（抽選の受付中。取り消せる）
    - waiting: 応募した（抽選の受付が終わり、結果を待っている）
    - selected: 抽選で当選した
    - assigned: 期間の終わりに強制的に割り当てられた（raffle_id が NULL）
    - rejected: 落選した
    - disqualified: 時間が重なるほかの任務の担当が決まったので、抽選から外れた
    - completed: 完了した
    - withdrawn: 辞退した（withdrawn_dt が入っている）"""
    if row.withdrawn_dt is not None or row.status == "Withdrawn":
        return "withdrawn"
    if row.status == "Applied":
        return "applied" if row.raffle_is_open else "waiting"
    if row.status == "Selected":
        return "assigned" if row.raffle_id is None else "selected"
    return row.status.lower()


def list_my_applications(conn, user_id):
    """自分の応募と担当（assignment）の一覧。任務の始まる順（同じ任務なら抽選の順。強制割り当ては最後）。
    has_ended は、任務の時間が終わったか（画面では、終わったものを初めは隠す）。
    raffle_drawn は、抽選の結果が出たか（画面では、「抽選の結果」のページへのリンクを出す）。
    withdraw_until・undo_until は、辞退できる・辞退を取り消せるときに、その締め切り（受付中の抽選の終了日時）。できなければ None"""
    allow_withdrawal = get_settings(conn).allow_withdrawal
    accepting = accepting_raffles(conn)
    rows = conn.execute(
        text("SELECT a.id, a.status, a.withdrawn_dt, a.raffle_id, "
             "f.start_dt AS raffle_start_dt, f.end_dt AS raffle_end_dt, "
             f"COALESCE({IN_WINDOW}, false) AS raffle_is_open, f.drawn_dt IS NOT NULL AS raffle_drawn, "
             "p.id AS period_id, p.name AS period_name, s.id AS task_set_id, t.name AS task_name, t.points, "
             "s.start_dt, s.end_dt, s.end_dt <= app_now() AS has_ended "
             "FROM assignment a JOIN task_set s ON s.id = a.task_set_id "
             "JOIN task_type t ON t.id = s.task_type_id JOIN period p ON p.id = s.period_id "
             "LEFT JOIN raffle f ON f.id = a.raffle_id "
             "WHERE a.user_id = :user_id ORDER BY s.start_dt, s.id, f.start_dt NULLS LAST, a.id"),
        {"user_id": user_id},
    ).all()
    applications = []
    for row in rows:
        raffle = accepting.get(row.period_id)
        applications.append({
            **row._asdict(), "state": application_state(row),
            "withdraw_until": raffle.end_dt if can_withdraw(row, raffle, allow_withdrawal) else None,
            "undo_until": raffle.end_dt if can_undo_withdrawal(row, raffle) else None,
        })
    return applications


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
        text(f"SELECT a.status, a.withdrawn_dt, {IN_WINDOW} AS is_open "
             "FROM assignment a JOIN raffle f ON f.id = a.raffle_id "
             "WHERE a.id = :id AND a.user_id = :user_id"),
        {"id": application_id, "user_id": user_id},
    ).first()
    if application is None:
        raise HTTPException(status_code=404, detail="応募が見つかりません")
    if application.status != "Applied" or application.withdrawn_dt is not None or not application.is_open:
        raise HTTPException(status_code=409, detail="受付が終わった応募は取り消せません")
    conn.execute(text("DELETE FROM assignment WHERE id = :id"), {"id": application_id})


def own_assignment(conn, user_id, application_id):
    row = conn.execute(
        text("SELECT a.id, a.status, a.withdrawn_dt, a.raffle_id, a.task_set_id, s.period_id "
             "FROM assignment a JOIN task_set s ON s.id = a.task_set_id "
             "WHERE a.id = :id AND a.user_id = :user_id"),
        {"id": application_id, "user_id": user_id},
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="応募が見つかりません")
    return row


def withdraw(conn, user_id, application_id):
    """当選した任務を辞退する。行は削除せず、status を Withdrawn にして、withdrawn_dt に辞退した日時を入れる。
    空いた枠は、今受付中の抽選で埋める"""
    lock_user(conn, user_id)
    assignment = own_assignment(conn, user_id, application_id)
    if assignment.status != "Selected" or assignment.withdrawn_dt is not None or assignment.raffle_id is None:
        raise HTTPException(status_code=409, detail="辞退できるのは、抽選で当選した任務だけです")
    if not get_settings(conn).allow_withdrawal:
        raise HTTPException(status_code=409, detail="今は、任務の辞退を受け付けていません")
    raffle = accepting_raffles(conn).get(assignment.period_id)
    if not can_withdraw(assignment, raffle, True):
        raise HTTPException(status_code=409, detail="辞退できるのは、この任務の期間の抽選の受付中だけです")
    conn.execute(
        text("UPDATE assignment SET status = 'Withdrawn', withdrawn_dt = app_now() WHERE id = :id"),
        {"id": application_id},
    )


def undo_withdrawal(conn, user_id, application_id):
    """辞退を取り消して、当選に戻す（辞退の記録は残さない）。空いた枠を取り戻すので、応募と同じ理由で断ることがある"""
    lock_user(conn, user_id)
    assignment = own_assignment(conn, user_id, application_id)
    if assignment.status != "Withdrawn":
        raise HTTPException(status_code=409, detail="辞退した任務ではありません")
    raffle = accepting_raffles(conn).get(assignment.period_id)
    if not can_undo_withdrawal(assignment, raffle):
        raise HTTPException(status_code=409, detail="辞退を取り消せるのは、辞退したときの抽選の受付中だけです")
    # 辞退したあとに、重なる非番の日時を登録したり、重なる任務に応募したりしていれば断る（設定にかかわらず、
    # 担当の任務と重なる応募は残さない）。同じ任務に、受付中の抽選で応募し直したときも断る
    task_set = conn.execute(
        text("SELECT id, start_dt, end_dt FROM task_set WHERE id = :id"), {"id": assignment.task_set_id}
    ).one()
    conflict = application_conflict(conn, user_id, task_set, True)
    if conflict is None and conn.execute(
        text("SELECT 1 FROM assignment WHERE user_id = :user_id AND task_set_id = :task_set_id "
             "AND status = 'Applied' AND withdrawn_dt IS NULL"),
        {"user_id": user_id, "task_set_id": assignment.task_set_id},
    ).first() is not None:
        conflict = "この任務に、受付中の抽選で応募しています。先に応募を取り消してください"
    if conflict is not None:
        raise HTTPException(status_code=409, detail=f"辞退を取り消せません。{conflict}")
    conn.execute(
        text("UPDATE assignment SET status = 'Selected', withdrawn_dt = NULL WHERE id = :id"),
        {"id": application_id},
    )


@router.get("/api/me/applications/open")
def read_open_applications(session: str | None = Cookie(default=None)):
    user = require_regular_user(session)
    with engine.connect() as conn:
        return list_open_applications(conn, user.id)


@router.get("/api/me/applications/upcoming")
def read_upcoming_applications(session: str | None = Cookie(default=None)):
    require_regular_user(session)
    with engine.connect() as conn:
        return list_upcoming(conn)


@router.get("/api/me/applications")
def read_my_applications(session: str | None = Cookie(default=None)):
    user = require_regular_user(session)
    with engine.connect() as conn:
        return list_my_applications(conn, user.id)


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


@router.post("/api/me/applications/{application_id}/withdrawal", status_code=204)
def add_withdrawal(application_id: int, session: str | None = Cookie(default=None)):
    user = require_regular_user(session)
    with engine.begin() as conn:
        withdraw(conn, user.id, application_id)


@router.delete("/api/me/applications/{application_id}/withdrawal", status_code=204)
def remove_withdrawal(application_id: int, session: str | None = Cookie(default=None)):
    user = require_regular_user(session)
    with engine.begin() as conn:
        undo_withdrawal(conn, user.id, application_id)
