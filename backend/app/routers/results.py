"""抽選と強制割り当ての結果（マイページと管理者画面の「抽選の結果」「強制割り当ての結果」のページ。画面は frontend/results.js）。
公平さと透明さのため、ログインしている人なら誰でも（一般ユーザーも管理者も）、結果が出たすべての抽選・強制割り当てについて、
全員の名前と結果を見られる（docs/database.md の「抽選の結果を見る」「強制割り当ての結果を見る」）。
抽選のくじは保存しない。保存した乱数から、そのときと同じ計算（app/draw.py の lottery_ticket）で作り直す"""
from fastapi import APIRouter, Cookie, HTTPException
from sqlalchemy import text

from app.db import engine
from app.deps import require_user
from app.draw import lottery_ticket
from app.routers.unavailable import format_range

router = APIRouter()

# drand の乱数を、誰でもブラウザーで見られる URL
DRAND_PUBLIC_URL = "https://api.drand.sh/{chain_hash}/public/{round_number}"

# number は、期間の中で何回目の抽選か（受付の始まる順）
RAFFLE_COLUMNS = (
    "f.id, f.period_id, p.name AS period_name, f.start_dt, f.end_dt, f.drawn_dt, "
    "(SELECT count(*) FROM raffle e WHERE e.period_id = f.period_id AND e.start_dt <= f.start_dt) AS number"
)


def list_drawn_raffles(conn):
    """結果が出た抽選（受付の終わりが新しい順）"""
    return conn.execute(text(
        f"SELECT {RAFFLE_COLUMNS} FROM raffle f JOIN period p ON p.id = f.period_id "
        "WHERE f.drawn_dt IS NOT NULL ORDER BY f.end_dt DESC, f.id DESC"
    )).mappings().all()


def disqualified_reason(conn, user_id, task):
    """外れた理由（その人が担当になった、時間が重なるほかの任務）。見つからなければ None"""
    other = conn.execute(text(
        "SELECT t.name, s.start_dt, s.end_dt FROM assignment h JOIN task_set s ON s.id = h.task_set_id "
        "JOIN task_type t ON t.id = s.task_type_id "
        "WHERE h.user_id = :user_id AND h.status IN ('Selected', 'Completed', 'Withdrawn') AND h.task_set_id <> :task_set_id "
        "AND s.start_dt < :end_dt AND s.end_dt > :start_dt ORDER BY s.start_dt, h.id LIMIT 1"
    ), {"user_id": user_id, "task_set_id": task.id, "start_dt": task.start_dt, "end_dt": task.end_dt}).first()
    return None if other is None else f"{other.name}（{format_range(other.start_dt, other.end_dt)}）の担当と重なるため"


def task_results(conn, raffle, task):
    """1 つの任務の結果。
    - seats: この抽選で募集した人数（必要な人数 − 前の抽選までに担当が決まった人数）
    - entries: 抽選に出た応募者。くじの点数の高い順（rank は順位）。result は selected（当選）か rejected（落選）。
      当選したあとに辞退した人は withdrawn が true
    - disqualified: 時間が重なるほかの任務の担当が決まったので、抽選から外れた応募者"""
    params = {"raffle_id": raffle.id, "task_set_id": task.id}
    # 前の抽選で当選した人。あとで完了・辞退していても数える（辞退がこの抽選より前なら、その枠は空いていた）
    held_before = conn.execute(text(
        "SELECT count(*) FROM assignment b JOIN raffle e ON e.id = b.raffle_id "
        "WHERE b.task_set_id = :task_set_id AND e.period_id = :period_id AND e.end_dt <= :start_dt "
        "AND b.status IN ('Selected', 'Completed', 'Withdrawn') AND (b.withdrawn_dt IS NULL OR b.withdrawn_dt > :drawn_dt)"
    ), {**params, "period_id": raffle.period_id, "start_dt": raffle.start_dt, "drawn_dt": raffle.drawn_dt}).scalar()
    entries, disqualified = [], []
    for row in conn.execute(text(
        "SELECT a.user_id, u.name, a.status, a.withdrawn_dt FROM assignment a JOIN users u ON u.id = a.user_id "
        "WHERE a.raffle_id = :raffle_id AND a.task_set_id = :task_set_id ORDER BY a.user_id"
    ), params):
        if row.status == "Disqualified":
            disqualified.append({"user_id": row.user_id, "name": row.name,
                                 "reason": disqualified_reason(conn, row.user_id, task)})
            continue
        entries.append({
            "user_id": row.user_id, "name": row.name,
            "result": "rejected" if row.status == "Rejected" else "selected",
            "withdrawn": row.status == "Withdrawn" or row.withdrawn_dt is not None,
            **lottery_ticket(raffle.randomness, task.id, row.user_id),
        })
    entries.sort(key=lambda entry: (-entry["score"], entry["user_id"]))
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
    return {**task._mapping, "seats": max(task.manpower_need - held_before, 0),
            "entries": entries, "disqualified": disqualified}


def raffle_results(conn, raffle_id):
    """抽選の結果。使った乱数（drand のラウンドと、乱数を見られる URL）と、任務ごとの結果（task_results）"""
    raffle = conn.execute(text(
        f"SELECT {RAFFLE_COLUMNS}, r.chain_hash, r.round_number, r.avail_dt, r.randomness, r.is_demo "
        "FROM raffle f JOIN period p ON p.id = f.period_id LEFT JOIN rand_source r ON r.id = f.rand_source_id "
        "WHERE f.id = :id"
    ), {"id": raffle_id}).first()
    if raffle is None:
        raise HTTPException(status_code=404, detail="抽選が見つかりません")
    if raffle.drawn_dt is None:
        raise HTTPException(status_code=409, detail="この抽選の結果は、まだ出ていません")
    tasks = conn.execute(text(
        "SELECT s.id, t.name AS task_name, t.points, s.manpower_need, s.start_dt, s.end_dt "
        "FROM task_set s JOIN task_type t ON t.id = s.task_type_id "
        "WHERE s.period_id = :period_id ORDER BY s.start_dt, s.id"  # 抽選と同じ順
    ), {"period_id": raffle.period_id}).all()
    return {
        **raffle._mapping,
        "drand_url": DRAND_PUBLIC_URL.format(chain_hash=raffle.chain_hash, round_number=raffle.round_number),
        "tasks": [task_results(conn, raffle, task) for task in tasks],
    }


@router.get("/api/raffles/results")
def read_drawn_raffles(session: str | None = Cookie(default=None)):
    require_user(session)
    with engine.connect() as conn:
        return list_drawn_raffles(conn)


@router.get("/api/raffles/{raffle_id}/results")
def read_raffle_results(raffle_id: int, session: str | None = Cookie(default=None)):
    require_user(session)
    with engine.connect() as conn:
        return raffle_results(conn, raffle_id)


# --- 強制割り当ての結果 ---

def list_forced_periods(conn):
    """強制割り当てを終えた期間（終わりが新しい順）"""
    return conn.execute(text(
        "SELECT id, name, start_dt, end_dt, forced_dt FROM period WHERE forced_dt IS NOT NULL ORDER BY end_dt DESC, id DESC"
    )).mappings().all()


def forced_results(conn, period_id):
    """強制割り当ての結果。割り当てる前と後の、全員のポイントを返す（前は deadline_time_capsule に残した値）。

    - tasks: 期間の任務。raffle_held は抽選で担当が決まった人数、seats は強制割り当てで募集した人数
      （必要な人数 − raffle_held）、selected は割り当てた人、unfilled は埋まらなかった枠の数
    - people: 強制割り当てのときの有効な一般ユーザー全員。points は確定したポイント、pending_points は当選したが
      まだ完了していない任務のポイント、points_before はその合計、tasks は割り当てた任務、points_after は割り当てたあと
    - filled・seats: 埋めた枠の数、募集した枠の数
    - spread_before・spread_after: 全員のポイントの 2 乗の合計（割り当ての前と後。小さいほど平ら）"""
    period = conn.execute(text(
        "SELECT p.id, p.name, p.start_dt, p.end_dt, p.forced_dt, r.chain_hash, r.round_number, r.avail_dt, "
        "r.randomness, r.is_demo FROM period p LEFT JOIN rand_source r ON r.id = p.rand_source_id WHERE p.id = :id"
    ), {"id": period_id}).first()
    if period is None:
        raise HTTPException(status_code=404, detail="期間が見つかりません")
    if period.forced_dt is None:
        raise HTTPException(status_code=409, detail="この期間の強制割り当ては、まだ終わっていません")
    tasks = [dict(row) for row in conn.execute(text(
        "SELECT s.id, t.name AS task_name, t.points, s.manpower_need, s.start_dt, s.end_dt, "
        # 抽選で担当が決まった人（強制割り当ての前に決まっていた人）。期間が終わったあとは辞退できないので、そのときと同じ数
        "(SELECT count(*) FROM assignment a WHERE a.task_set_id = s.id AND a.raffle_id IS NOT NULL "
        " AND a.status IN ('Selected', 'Completed') AND a.withdrawn_dt IS NULL) AS raffle_held "
        "FROM task_set s JOIN task_type t ON t.id = s.task_type_id "
        "WHERE s.period_id = :id ORDER BY s.start_dt, s.id"
    ), {"id": period_id}).mappings()]
    # 強制割り当ての行（raffle_id が NULL）。あとで完了になったものも含む
    forced = conn.execute(text(
        "SELECT a.task_set_id, a.user_id FROM assignment a JOIN task_set s ON s.id = a.task_set_id "
        "WHERE s.period_id = :id AND a.raffle_id IS NULL ORDER BY s.start_dt, s.id, a.user_id"
    ), {"id": period_id}).all()
    people = {row.user_id: {**row._mapping, "points_before": row.points + row.pending_points, "tasks": []}
              for row in conn.execute(text(
                  "SELECT c.user_id, u.name, c.points, c.pending_points FROM deadline_time_capsule c "
                  "JOIN users u ON u.id = c.user_id WHERE c.period_id = :id"
              ), {"id": period_id})}
    by_id = {task["id"]: task for task in tasks}
    for task in tasks:
        task["seats"] = max(task["manpower_need"] - task["raffle_held"], 0)
        task["selected"] = []
    for task_id, user_id in forced:
        by_id[task_id]["selected"].append(user_id)
        people[user_id]["tasks"].append(task_id)
    for task in tasks:
        task["unfilled"] = task["seats"] - len(task["selected"])
    for person in people.values():
        person["points_after"] = person["points_before"] + sum(by_id[task_id]["points"] for task_id in person["tasks"])
    # 割り当ての前のポイントの少ない順（同じなら user_id の順）
    ordered = sorted(people.values(), key=lambda person: (person["points_before"], person["user_id"]))
    return {
        **period._mapping,
        "drand_url": DRAND_PUBLIC_URL.format(chain_hash=period.chain_hash, round_number=period.round_number),
        "tasks": tasks, "people": ordered,
        "filled": len(forced), "seats": sum(task["seats"] for task in tasks),
        "spread_before": sum(person["points_before"] ** 2 for person in ordered),
        "spread_after": sum(person["points_after"] ** 2 for person in ordered),
    }


@router.get("/api/forced/results")
def read_forced_periods(session: str | None = Cookie(default=None)):
    require_user(session)
    with engine.connect() as conn:
        return list_forced_periods(conn)


@router.get("/api/forced/{period_id}/results")
def read_forced_results(period_id: int, session: str | None = Cookie(default=None)):
    require_user(session)
    with engine.connect() as conn:
        return forced_results(conn, period_id)
