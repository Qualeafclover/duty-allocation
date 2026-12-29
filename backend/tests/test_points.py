"""自分のポイント（app/routers/points.py）。確定前のポイントに数える任務と、その内訳"""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.forced import load_inputs
from app.routers.points import my_points


def insert(conn, sql, **params):
    return conn.execute(text(sql + " RETURNING id"), params).scalar()


@pytest.fixture
def world(conn):
    """一般ユーザー 2 人（me は確定したポイントが 7 pt）、受付が終わった抽選のある期間、任務の種類（2 pt と 3 pt）。
    task(...) で、その期間に任務を作る（何日後の何時からか）"""
    now = conn.execute(text("SELECT app_now()")).scalar()
    me = insert(conn, "INSERT INTO users (login_id, name, task_points) VALUES ('unit-points', 'ポイント', 7)")
    other = insert(conn, "INSERT INTO users (login_id, name) VALUES ('unit-points-2', 'ほかの人')")
    two = insert(conn, "INSERT INTO task_type (name, points) VALUES ('unit-受付', 2)")
    three = insert(conn, "INSERT INTO task_type (name, points) VALUES ('unit-掃除', 3)")
    period = insert(conn, "INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-ポイントの期間', :s, :e)",
                    s=now - timedelta(days=1), e=now + timedelta(days=5))
    raffle = insert(conn, "INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (:p, :s, :e)",
                    p=period, s=now - timedelta(days=1), e=now - timedelta(hours=1))
    base = (now + timedelta(days=2)).replace(hour=9, minute=0, second=0, microsecond=0)

    def task(day, hour, task_type=two):
        start = base + timedelta(days=day, hours=hour)
        return insert(conn, "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
                            "VALUES (:t, :p, 2, :s, :e)", t=task_type, p=period, s=start, e=start + timedelta(hours=1))

    def assign(user, task_set, status, raffle_id=raffle, withdrawn=False):
        return insert(conn, "INSERT INTO assignment (user_id, task_set_id, raffle_id, status, withdrawn_dt) "
                            "VALUES (:u, :t, :r, :s, :w)", u=user, t=task_set, r=raffle_id, s=status,
                      w=now if withdrawn else None)

    return SimpleNamespace(me=me, other=other, two=two, three=three, period=period, raffle=raffle, task=task,
                           assign=assign)


def test_pending_points_come_from_won_and_forced_tasks_that_are_not_withdrawn(conn, world):
    w = world
    later = w.assign(w.me, w.task(1, 0), "Selected")  # 抽選で当選（2 pt）。2 つ目に始まる
    forced = w.assign(w.me, w.task(0, 0, w.three), "Selected", raffle_id=None)  # 強制割り当て（3 pt）。最初に始まる
    # 数えないもの: 応募中、落選、対象外、完了（もう確定したポイントに入っている）、辞退、辞退した日時がある
    for status in ["Applied", "Rejected", "Disqualified", "Completed", "Withdrawn"]:
        w.assign(w.me, w.task(2, 0), status, withdrawn=status == "Withdrawn")
    w.assign(w.me, w.task(3, 0), "Selected", withdrawn=True)
    w.assign(w.other, w.task(4, 0), "Selected")  # ほかの人の担当

    points = my_points(conn, w.me)
    assert (points["task_points"], points["pending_points"], points["total_points"]) == (7, 5, 12)
    rows = [(p["id"], p["task_name"], p["points"], p["forced"], p["raffle_id"], p["period_name"]) for p in points["pending"]]
    assert rows == [
        (forced, "unit-掃除", 3, True, None, "unit-ポイントの期間"),
        (later, "unit-受付", 2, False, w.raffle, "unit-ポイントの期間"),
    ]
    assert points["pending"][0]["end_dt"] - points["pending"][0]["start_dt"] == timedelta(hours=1)


def test_no_pending_points(conn, world):
    assert my_points(conn, world.me) == {"task_points": 7, "pending_points": 0, "total_points": 7, "pending": [],
                                         "completed_points": 0, "other_points": 7, "completed": []}


def test_confirmed_points_come_from_completed_tasks_and_the_rest(conn, world):
    """確定したポイントの内訳: 完了した任務（新しい順）と、そのほか（確定したポイントから引いた残り）"""
    w = world
    older = w.assign(w.me, w.task(0, 0), "Completed")
    newer = w.assign(w.me, w.task(1, 0, w.three), "Completed", raffle_id=None)
    w.assign(w.me, w.task(2, 0), "Selected")  # 確定前（完了の一覧には入らない）
    w.assign(w.other, w.task(3, 0), "Completed")  # ほかの人の完了
    points = my_points(conn, w.me)
    assert [(p["id"], p["points"], p["forced"]) for p in points["completed"]] == [(newer, 3, True), (older, 2, False)]
    assert (points["task_points"], points["completed_points"], points["other_points"]) == (7, 5, 2)
    assert len(points["pending"]) == 1


def test_other_points_can_be_negative(conn, world):
    """管理者がポイントを引いたときは、そのほかがマイナスになる"""
    w = world
    w.assign(w.me, w.task(0, 0, w.three), "Completed")
    w.assign(w.me, w.task(1, 0, w.three), "Completed")
    conn.execute(text("UPDATE users SET task_points = 4 WHERE id = :id"), {"id": w.me})
    points = my_points(conn, w.me)
    assert (points["task_points"], points["completed_points"], points["other_points"]) == (4, 6, -2)


def test_forced_assignment_counts_the_same_pending_points(conn, world):
    """強制割り当ての「割り当ての前」のポイントと、マイページの数が同じになる"""
    w = world
    w.assign(w.me, w.task(0, 0, w.three), "Selected", raffle_id=None)
    w.assign(w.me, w.task(1, 0), "Selected")
    w.assign(w.me, w.task(2, 0), "Selected", withdrawn=True)
    w.assign(w.me, w.task(3, 0), "Applied")
    inputs = load_inputs(conn, SimpleNamespace(id=w.period, name="unit-ポイントの期間", randomness=None))
    points = my_points(conn, w.me)
    assert inputs.points[w.me] == (points["task_points"], points["pending_points"]) == (7, 5)
