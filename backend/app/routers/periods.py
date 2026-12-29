"""期間（period）と、その中の抽選（raffle）・任務（task_set）の一覧と作成。管理者（マスター管理者も）だけが使う。
任務（task_set）は、期間が始まる前なら削除できる。ほかの変更・削除は作らない。
スケジュールの点線のために、任務の時間に対応できない人（非番・ほかの期間の任務の担当）も返す。
期間が始まったあとは、抽選も任務も追加・削除できない（docs/database.md の「期間が始まったら変えない」）"""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Cookie, HTTPException
from pydantic import BaseModel, Field, NaiveDatetime
from sqlalchemy import text

from app.db import engine
from app.deps import require_admin
from app.draw import HELD_COUNT, PREVIOUS_RAFFLES_DRAWN
from app.routers.unavailable import format_range

router = APIRouter()

# drand の default チェーン（30 秒ごと）。値は https://api.drand.sh/{DRAND_CHAIN}/info で確かめられる
DRAND_CHAIN = "8990e7a9aaed2ffed73dbd7092123d6f289930540d7651336225dc172e51b2ce"
DRAND_GENESIS = datetime.fromtimestamp(1595431050, timezone.utc)  # ラウンド 1 が公開された日時
DRAND_INTERVAL = timedelta(seconds=30)
JST = timezone(timedelta(hours=9))

# データベースの INTEGER に入る最大の数。必要な人数に上限はないが、これより大きい数は保存できない
MAX_INTEGER = 2**31 - 1


class PeriodCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    # 日時はタイムゾーンなしの日本時間（例: 2026-12-01T09:00:00）
    start_dt: NaiveDatetime
    end_dt: NaiveDatetime


class RaffleCreate(BaseModel):
    start_dt: NaiveDatetime
    end_dt: NaiveDatetime


class TaskSetCreate(BaseModel):
    task_type_id: int
    manpower_need: int = Field(ge=1, le=MAX_INTEGER)
    start_dt: NaiveDatetime
    end_dt: NaiveDatetime


# --- drand のラウンド ---

def drand_round_dt(round_number):
    """そのラウンドの乱数が公開される日時（タイムゾーンなしの日本時間）"""
    return (DRAND_GENESIS + (round_number - 1) * DRAND_INTERVAL).astimezone(JST).replace(tzinfo=None)


def first_drand_round_after(dt):
    """dt（日本時間）より後に、最初に公開されるラウンドの番号。dt ちょうどに公開されるラウンドは使わない"""
    elapsed = dt.replace(tzinfo=JST) - DRAND_GENESIS
    return max(1, elapsed // DRAND_INTERVAL + 2)


def insert_rand_source(conn, after_dt):
    """after_dt のあとに最初に公開されるラウンドを rand_source に入れ、その ID を返す。
    乱数はまだ公開されていないので、乱数・署名は空のまま（公開されたあとに取得する。今後作る）"""
    round_number = first_drand_round_after(after_dt)
    return conn.execute(
        text("INSERT INTO rand_source (chain_hash, round_number, avail_dt) "
             "VALUES (:chain, :round, :avail_dt) RETURNING id"),
        {"chain": DRAND_CHAIN, "round": round_number, "avail_dt": drand_round_dt(round_number)},
    ).scalar()


# --- 入力の確認 ---

def format_dt(dt):
    return f"{dt:%Y/%m/%d %H:%M}"


def check_range(body):
    if body.end_dt <= body.start_dt:
        raise HTTPException(status_code=422, detail="終了日時は開始日時より後にしてください")


def has_started(conn, start_dt):
    return start_dt <= conn.execute(text("SELECT app_now()")).scalar()


def check_period_not_started(conn, period, what, action="追加"):
    """期間が始まったあとは、抽選と任務を追加・削除できない。応募を受け付け始めてから足すと、
    どの抽選にも入らない任務ができたり、応募の様子を見てから抽選や任務を足し引きできたりしてしまうため"""
    if has_started(conn, period.start_dt):
        raise HTTPException(status_code=409, detail=f"この期間はすでに始まっているので、{what}は{action}できません")


def get_period(conn, period_id, lock=False):
    period = conn.execute(
        text("SELECT id, start_dt, end_dt FROM period WHERE id = :id" + (" FOR UPDATE" if lock else "")),
        {"id": period_id},
    ).first()
    if period is None:
        raise HTTPException(status_code=404, detail="期間が見つかりません")
    return period


# --- 作成（呼ぶ側がトランザクションを開く） ---

def create_period(conn, body):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="期間の名前を入力してください")
    check_range(body)
    # 期間は、始まる前にしか作れない（始まると抽選と任務を追加できないため）。
    # 始まる前なら、使う drand の乱数（end_dt のあとに公開される）も、まだ誰にも分からない
    if has_started(conn, body.start_dt):
        raise HTTPException(
            status_code=422,
            detail="開始日時が過去です。期間は、これから始まるように登録してください（始まったあとは、抽選と任務を追加できないため）",
        )
    # 期間の終わりの強制割り当てのタイブレークに使う乱数。期間の end_dt のあとに公開されるラウンド
    rand_source_id = insert_rand_source(conn, body.end_dt)
    return conn.execute(
        text("INSERT INTO period (name, start_dt, end_dt, rand_source_id) "
             "VALUES (:name, :start_dt, :end_dt, :rand) RETURNING id"),
        {"name": name, "start_dt": body.start_dt, "end_dt": body.end_dt, "rand": rand_source_id},
    ).scalar()


def create_raffle(conn, period_id, body):
    # 同じ期間に同時に 2 件作られても、どちらも重なりの確認を通ってしまわないよう、期間の行をロックする
    period = get_period(conn, period_id, lock=True)
    check_period_not_started(conn, period, "抽選")
    check_range(body)
    if body.start_dt < period.start_dt or body.end_dt > period.end_dt:
        raise HTTPException(
            status_code=422,
            detail=f"抽選は期間（{format_range(period.start_dt, period.end_dt)}）の中に収めてください",
        )
    # 端がちょうど接するだけ（9:00〜12:00 と 12:00〜15:00）は重なりとみなさない
    overlap = conn.execute(
        text("SELECT start_dt, end_dt FROM raffle "
             "WHERE period_id = :period_id AND start_dt < :end_dt AND end_dt > :start_dt "
             "ORDER BY start_dt LIMIT 1"),
        {"period_id": period_id, "start_dt": body.start_dt, "end_dt": body.end_dt},
    ).first()
    if overlap is not None:
        raise HTTPException(
            status_code=409,
            detail=f"同じ期間の抽選（{format_range(overlap.start_dt, overlap.end_dt)}）と重なっています",
        )
    # 当選者を決める乱数。抽選の end_dt のあとに公開されるラウンド
    rand_source_id = insert_rand_source(conn, body.end_dt)
    return conn.execute(
        text("INSERT INTO raffle (period_id, start_dt, end_dt, rand_source_id) "
             "VALUES (:period_id, :start_dt, :end_dt, :rand) RETURNING id"),
        {"period_id": period_id, "start_dt": body.start_dt, "end_dt": body.end_dt, "rand": rand_source_id},
    ).scalar()


def create_task_set(conn, period_id, body):
    period = get_period(conn, period_id)
    check_period_not_started(conn, period, "任務")
    task_type = conn.execute(
        text("SELECT is_active FROM task_type WHERE id = :id"), {"id": body.task_type_id}
    ).first()
    if task_type is None:
        raise HTTPException(status_code=404, detail="任務の種類が見つかりません")
    if not task_type.is_active:
        raise HTTPException(status_code=422, detail="無効の任務の種類は使えません")
    check_range(body)
    # 任務は、期間（申し込み）が終わったあとに行う。期間の end_dt ちょうどに始まるのはよい
    if body.start_dt < period.end_dt:
        raise HTTPException(
            status_code=422,
            detail=f"任務は期間が終わったあと（{format_dt(period.end_dt)} 以降）に始まるようにしてください",
        )
    return conn.execute(
        text("INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
             "VALUES (:task_type_id, :period_id, :manpower_need, :start_dt, :end_dt) RETURNING id"),
        {"task_type_id": body.task_type_id, "period_id": period_id, "manpower_need": body.manpower_need,
         "start_dt": body.start_dt, "end_dt": body.end_dt},
    ).scalar()


# --- 削除（呼ぶ側がトランザクションを開く） ---

def delete_task_set(conn, period_id, task_set_id):
    """期間が始まる前の任務を削除する。始まる前は応募も割り当てもない（抽選の受付は期間の中にある）ので、
    行ごと消しても履歴は失われない"""
    # 期間の行をロックして、削除の確認のあいだに、ほかの処理と入れ違いにならないようにする
    period = get_period(conn, period_id, lock=True)
    found = conn.execute(
        text("SELECT 1 FROM task_set WHERE id = :id AND period_id = :period_id"),
        {"id": task_set_id, "period_id": period_id},
    ).first()
    if found is None:
        raise HTTPException(status_code=404, detail="任務が見つかりません")
    check_period_not_started(conn, period, "任務", "削除")
    # 念のため: 応募や割り当てがある任務は消さない（始まる前にはないはず）
    if conn.execute(text("SELECT 1 FROM assignment WHERE task_set_id = :id LIMIT 1"), {"id": task_set_id}).first():
        raise HTTPException(status_code=409, detail="応募や割り当てがある任務は削除できません")
    conn.execute(text("DELETE FROM task_set WHERE id = :id"), {"id": task_set_id})


# --- 一覧 ---

def list_periods(conn):
    """期間を新しい順に返す。それぞれに、抽選と任務の一覧と、使う drand のラウンドを付ける。
    画面に、一般ユーザーの「任務の応募」と同じ今の状態を出すために、次も付ける
    - 抽選の waiting_for_previous: 結果がまだで、同じ期間の前の抽選の結果を待っている
    - 任務の held: 担当がもう決まった人数（当選・強制割り当て・完了。辞退していない）
    - 期間の forced_dt: 強制割り当てを終えた日時（まだなら None）。has_randomness: 期間の乱数を取得したか"""
    periods = [
        {**row._mapping, "raffles": [], "task_sets": []}
        for row in conn.execute(text(
            "SELECT p.id, p.name, p.start_dt, p.end_dt, p.forced_dt, r.round_number, r.avail_dt, "
            # 強制割り当てを待っている理由を画面に出すため（抽選の結果がまだか、期間の乱数がまだか）
            "r.randomness IS NOT NULL AS has_randomness "
            "FROM period p LEFT JOIN rand_source r ON r.id = p.rand_source_id "
            "ORDER BY p.start_dt DESC, p.id DESC"))
    ]
    by_id = {period["id"]: period for period in periods}
    for row in conn.execute(text(
            "SELECT f.id, f.period_id, f.start_dt, f.end_dt, f.drawn_dt, r.round_number, r.avail_dt, "
            f"f.drawn_dt IS NULL AND NOT {PREVIOUS_RAFFLES_DRAWN} AS waiting_for_previous "
            "FROM raffle f LEFT JOIN rand_source r ON r.id = f.rand_source_id "
            "ORDER BY f.start_dt, f.id")):
        by_id[row.period_id]["raffles"].append(dict(row._mapping))
    for row in conn.execute(text(
            "SELECT s.id, s.period_id, s.task_type_id, t.name AS task_name, s.manpower_need, s.start_dt, s.end_dt, "
            f"{HELD_COUNT} AS held "
            "FROM task_set s JOIN task_type t ON t.id = s.task_type_id "
            "ORDER BY s.start_dt, s.id")):
        by_id[row.period_id]["task_sets"].append(dict(row._mapping))
    return periods


# --- 対応できる人（スケジュールの点線） ---

def period_availability(conn, period_id):
    """期間の任務がある時間（最初の任務の始まり〜最後の任務の終わり）に、任務を担当できない人を返す。
    画面では「有効な一般ユーザーの数 − その時刻に busy の人の数」を、対応できる人数として点線で描く。

    - members: 有効な一般ユーザーの ID（管理者と、無効にしたユーザーは数えない）
    - busy: その時間に重なる、有効な一般ユーザーの次の日時（reason で区別する）
      - unavailable: 非番の日時
      - assigned: ほかの期間の任務の担当（当選・強制割り当て・完了。辞退したものは除く）
    この期間の任務の担当は入れない。その人数は、この期間の必要な人数にもう入っているので、引くと二重に数えてしまう"""
    get_period(conn, period_id)
    window = conn.execute(
        text("SELECT min(start_dt) AS start_dt, max(end_dt) AS end_dt FROM task_set WHERE period_id = :period_id"),
        {"period_id": period_id},
    ).first()
    members = [row.id for row in conn.execute(
        text("SELECT id FROM users WHERE role = 'user' AND is_active ORDER BY id"))]
    if window.start_dt is None:  # 任務がない
        return {"start_dt": None, "end_dt": None, "members": members, "busy": []}
    busy = conn.execute(
        text("SELECT un.user_id, un.start_dt, un.end_dt, 'unavailable' AS reason "
             "FROM unavailable un JOIN users u ON u.id = un.user_id "
             "WHERE u.role = 'user' AND u.is_active AND un.start_dt < :end_dt AND un.end_dt > :start_dt "
             "UNION ALL "
             "SELECT a.user_id, s.start_dt, s.end_dt, 'assigned' AS reason "
             "FROM assignment a JOIN task_set s ON s.id = a.task_set_id JOIN users u ON u.id = a.user_id "
             "WHERE u.role = 'user' AND u.is_active AND a.status IN ('Selected', 'Completed') "
             "AND a.withdrawn_dt IS NULL AND s.period_id <> :period_id "
             "AND s.start_dt < :end_dt AND s.end_dt > :start_dt "
             "ORDER BY start_dt, user_id"),
        {"period_id": period_id, "start_dt": window.start_dt, "end_dt": window.end_dt},
    )
    return {"start_dt": window.start_dt, "end_dt": window.end_dt, "members": members,
            "busy": [row._asdict() for row in busy]}


# --- API ---

@router.get("/api/periods")
def get_periods(session: str | None = Cookie(default=None)):
    require_admin(session)
    with engine.connect() as conn:
        return list_periods(conn)


@router.get("/api/periods/{period_id}/availability")
def get_period_availability(period_id: int, session: str | None = Cookie(default=None)):
    require_admin(session)
    with engine.connect() as conn:
        return period_availability(conn, period_id)


@router.post("/api/periods", status_code=201)
def add_period(body: PeriodCreate, session: str | None = Cookie(default=None)):
    require_admin(session)
    with engine.begin() as conn:
        return {"id": create_period(conn, body)}


@router.post("/api/periods/{period_id}/raffles", status_code=201)
def add_raffle(period_id: int, body: RaffleCreate, session: str | None = Cookie(default=None)):
    require_admin(session)
    with engine.begin() as conn:
        return {"id": create_raffle(conn, period_id, body)}


@router.post("/api/periods/{period_id}/task_sets", status_code=201)
def add_task_set(period_id: int, body: TaskSetCreate, session: str | None = Cookie(default=None)):
    require_admin(session)
    with engine.begin() as conn:
        return {"id": create_task_set(conn, period_id, body)}


@router.delete("/api/periods/{period_id}/task_sets/{task_set_id}", status_code=204)
def remove_task_set(period_id: int, task_set_id: int, session: str | None = Cookie(default=None)):
    require_admin(session)
    with engine.begin() as conn:
        delete_task_set(conn, period_id, task_set_id)
