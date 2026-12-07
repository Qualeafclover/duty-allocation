"""抽選のルール。テストごとにロールバックするので、データベースには何も残らない"""
from datetime import datetime

import pytest
from sqlalchemy import text

from app import raffle

# 受付期間 6/1〜6/7（[6/1 0:00, 6/8 0:00)）。日時はタイムゾーンなしの日本時間
SET_START = datetime(2030, 6, 1)
SET_END = datetime(2030, 6, 8)


def scalar(conn, sql, **params):
    return conn.execute(text(sql), params).scalar()


def add_user(conn, login_id, points, role="user", is_active=True):
    return scalar(
        conn,
        "INSERT INTO users (login_id, name, role, task_points, is_active) "
        "VALUES (:login_id, :login_id, :role, :points, :is_active) RETURNING id",
        login_id=f"raffle_test_{login_id}", role=role, points=points, is_active=is_active,
    )


@pytest.fixture
def task_type_id(conn):
    return scalar(conn, "INSERT INTO task_type (name, points) VALUES ('raffle_test', 1) RETURNING id")


def add_round(conn, task_type_id, start, end, need=1, set_start=SET_START, set_end=SET_END):
    period_id = scalar(
        conn, "INSERT INTO period (name, start_dt, end_dt) VALUES ('raffle_test', :s, :e) RETURNING id",
        s=start, e=end,
    )
    return scalar(
        conn,
        "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
        "VALUES (:t, :p, :n, :s, :e) RETURNING id",
        t=task_type_id, p=period_id, n=need, s=set_start, e=set_end,
    )


def apply(conn, task_set_id, *user_ids, status="applied"):
    for user_id in user_ids:
        conn.execute(
            text("INSERT INTO assignment (user_id, task_set_id, status) VALUES (:u, :t, :s)"),
            {"u": user_id, "t": task_set_id, "s": status},
        )


def add_unavailable(conn, user_id, start, end):
    conn.execute(
        text("INSERT INTO unavailable (user_id, start_dt, end_dt) VALUES (:u, :s, :e)"),
        {"u": user_id, "s": start, "e": end},
    )


def draw(conn, task_type_id, seed=1):
    return raffle.draw(conn, task_type_id, SET_START, SET_END, seed)


def ids(people):
    return [p["id"] for p in people]


def test_fewer_points_win_first(conn, task_type_id):
    many, few, middle = add_user(conn, "many", 5), add_user(conn, "few", 0), add_user(conn, "middle", 2)
    ts = add_round(conn, task_type_id, datetime(2030, 6, 1), datetime(2030, 6, 3), need=2)
    apply(conn, ts, many, few, middle)

    (result,) = draw(conn, task_type_id)["rounds"]
    assert ids(result["candidates"]) == [few, middle, many]
    assert ids(result["winners"]) == [few, middle]
    assert result["shortage"] == 0


def test_unavailable_overlap_is_excluded(conn, task_type_id):
    busy, edge, free = add_user(conn, "busy", 0), add_user(conn, "edge", 0), add_user(conn, "free", 9)
    ts = add_round(conn, task_type_id, datetime(2030, 6, 2), datetime(2030, 6, 3))
    apply(conn, ts, busy, edge, free)
    add_unavailable(conn, busy, datetime(2030, 6, 2, 9), datetime(2030, 6, 2, 12))
    # 回が始まる時刻ちょうどに終わる日程は、重ならない
    add_unavailable(conn, edge, datetime(2030, 6, 1), datetime(2030, 6, 2))

    (result,) = draw(conn, task_type_id)["rounds"]
    assert [(p["id"], p["reason"]) for p in result["excluded"]] == [(busy, "unavailable")]
    assert ids(result["candidates"]) == [edge, free]


def test_winner_of_earlier_round_is_excluded_later(conn, task_type_id):
    a, b = add_user(conn, "a", 0), add_user(conn, "b", 3)
    # 回は期間の順に抽選する（登録した順ではない）
    second = add_round(conn, task_type_id, datetime(2030, 6, 4), datetime(2030, 6, 6))
    first = add_round(conn, task_type_id, datetime(2030, 6, 1), datetime(2030, 6, 3))
    apply(conn, first, a, b)
    apply(conn, second, a, b)

    r1, r2 = draw(conn, task_type_id)["rounds"]
    assert r1["task_set_id"] == first and ids(r1["winners"]) == [a]
    assert [(p["id"], p["reason"]) for p in r2["excluded"]] == [(a, "already_won")]
    assert ids(r2["winners"]) == [b]


def test_only_active_general_users_who_applied(conn, task_type_id):
    ok = add_user(conn, "ok", 9)
    inactive = add_user(conn, "inactive", 0, is_active=False)
    admin = add_user(conn, "admin", 0, role="admin")
    other_status = add_user(conn, "other", 0)
    ts = add_round(conn, task_type_id, datetime(2030, 6, 1), datetime(2030, 6, 2), need=3)
    apply(conn, ts, ok, inactive, admin)
    apply(conn, ts, other_status, status="assigned")

    (result,) = draw(conn, task_type_id)["rounds"]
    assert ids(result["candidates"]) == [ok]
    assert result["excluded"] == []
    assert result["shortage"] == 2


def test_same_seed_gives_same_result_and_ties_are_random(conn, task_type_id):
    users = [add_user(conn, f"tie{i}", 1) for i in range(6)]
    ts = add_round(conn, task_type_id, datetime(2030, 6, 1), datetime(2030, 6, 2))
    apply(conn, ts, *users)

    def order(seed):
        return ids(draw(conn, task_type_id, seed)["rounds"][0]["candidates"])

    assert order(7) == order(7)
    assert sorted(order(7)) == users
    # 同じポイントの順番はシードで変わる
    assert len({tuple(order(seed)) for seed in range(10)}) > 1


def test_seed_is_chosen_when_omitted(conn, task_type_id):
    add_round(conn, task_type_id, datetime(2030, 6, 1), datetime(2030, 6, 2))
    result = raffle.draw(conn, task_type_id, SET_START, SET_END)
    assert 0 <= result["seed"] <= raffle.SEED_MAX


def test_round_outside_the_set_period_is_skipped(conn, task_type_id):
    user = add_user(conn, "u", 0)
    ts = add_round(conn, task_type_id, datetime(2030, 6, 7), datetime(2030, 6, 9))
    apply(conn, ts, user)

    (result,) = draw(conn, task_type_id)["rounds"]
    assert result["skipped"] is True
    assert result["winners"] == []


def test_unknown_set_returns_none(conn, task_type_id):
    assert raffle.draw(conn, task_type_id, SET_START, datetime(2030, 6, 9)) is None


def test_list_sets_groups_rounds_by_task_and_period(conn, task_type_id):
    add_round(conn, task_type_id, datetime(2030, 6, 1), datetime(2030, 6, 3))
    add_round(conn, task_type_id, datetime(2030, 6, 3), datetime(2030, 6, 8))
    add_round(conn, task_type_id, datetime(2030, 7, 1), datetime(2030, 7, 2),
              set_start=datetime(2030, 7, 1), set_end=datetime(2030, 7, 8))

    sets = [s for s in raffle.list_sets(conn) if s["task_type_id"] == task_type_id]
    assert [(s["start_dt"], s["end_dt"], s["round_count"]) for s in sets] == [
        (SET_START, SET_END, 2),
        (datetime(2030, 7, 1), datetime(2030, 7, 8), 1),
    ]
