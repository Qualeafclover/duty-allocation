"""任務の完了とポイントの加算（app/completion.py と、app/jobs.py の complete_tasks）"""
import logging
from contextlib import nullcontext
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app import jobs
from app.completion import MAX_POINTS, complete_finished_tasks
from app.routers.points import my_points


def insert(conn, sql, **params):
    return conn.execute(text(sql + " RETURNING id"), params).scalar()


@pytest.fixture
def world(conn):
    """一般ユーザー 2 人（me は確定したポイントが 7 pt、other は 1 pt で無効）、期間、抽選、任務の種類（2 pt と 3 pt）。
    task(hours) で、今から hours 時間後に終わる 1 時間の任務を作る（マイナスなら、もう終わった任務）。
    ほかのテストやデモのデータで、もう終わった任務の担当があれば、先に完了にしておく（数を正しく比べるため。
    テストのトランザクションはロールバックするので、データベースには残らない）"""
    leftover = complete_finished_tasks(conn)
    if leftover["over_limit"]:  # ポイントが上限の人の担当も、ここで片付けておく
        conn.execute(text("UPDATE users SET task_points = 0 WHERE id = ANY(:ids)"), {"ids": leftover["over_limit"]})
        complete_finished_tasks(conn)
    now = conn.execute(text("SELECT app_now()")).scalar()
    me = insert(conn, "INSERT INTO users (login_id, name, task_points) VALUES ('unit-done', '完了', 7)")
    other = insert(conn, "INSERT INTO users (login_id, name, task_points, is_active) "
                         "VALUES ('unit-done-2', '無効', 1, false)")
    two = insert(conn, "INSERT INTO task_type (name, points) VALUES ('unit-受付', 2)")
    three = insert(conn, "INSERT INTO task_type (name, points) VALUES ('unit-掃除', 3)")
    period = insert(conn, "INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-完了の期間', :s, :e)",
                    s=now - timedelta(days=10), e=now - timedelta(days=5))
    raffle = insert(conn, "INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (:p, :s, :e)",
                    p=period, s=now - timedelta(days=10), e=now - timedelta(days=8))

    def task(hours, task_type=two):
        end = now + timedelta(hours=hours)
        return insert(conn, "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
                            "VALUES (:t, :p, 2, :s, :e)", t=task_type, p=period, s=end - timedelta(hours=1), e=end)

    def assign(user, task_set, status="Selected", raffle_id=raffle, withdrawn=False):
        return insert(conn, "INSERT INTO assignment (user_id, task_set_id, raffle_id, status, withdrawn_dt) "
                            "VALUES (:u, :t, :r, :s, :w)", u=user, t=task_set, r=raffle_id, s=status,
                      w=now - timedelta(days=9) if withdrawn else None)

    def status(assignment_id):
        return conn.execute(text("SELECT status FROM assignment WHERE id = :id"), {"id": assignment_id}).scalar()

    def points(user_id):
        return conn.execute(text("SELECT task_points FROM users WHERE id = :id"), {"id": user_id}).scalar()

    return SimpleNamespace(me=me, other=other, two=two, three=three, task=task, assign=assign, status=status,
                           points=points)


def test_finished_won_and_forced_tasks_are_completed_and_their_points_added(conn, world):
    w = world
    won = w.assign(w.me, w.task(-2))  # 抽選で当選（2 pt）
    forced = w.assign(w.me, w.task(-30, w.three), raffle_id=None)  # 強制割り当て（3 pt）
    inactive = w.assign(w.other, w.task(-2, w.three))  # 無効にしたユーザーも、ポイントを足す
    later = w.assign(w.me, w.task(5))  # まだ終わっていない
    # 完了にしないもの: 応募中、落選、対象外、辞退した、辞退した日時がある
    skipped = {status: w.assign(w.me, w.task(-3), status, withdrawn=status == "Withdrawn")
               for status in ["Applied", "Rejected", "Disqualified", "Withdrawn"]}
    withdrawn_selected = w.assign(w.me, w.task(-4), withdrawn=True)

    assert complete_finished_tasks(conn) == {"completed": 3, "users": 2, "points": 8, "over_limit": []}
    assert [w.status(row) for row in (won, forced, inactive, later)] == ["Completed", "Completed", "Completed", "Selected"]
    assert {status: w.status(row) for status, row in skipped.items()} == {status: status for status in skipped}
    assert w.status(withdrawn_selected) == "Selected"
    assert (w.points(w.me), w.points(w.other)) == (7 + 2 + 3, 1 + 3)


def test_task_is_completed_once_its_end_time_comes(conn, world):
    """終わる時刻ちょうどで完了にする（終わる時刻を含まないので、その時刻にはもう終わっている）"""
    w = world
    now = conn.execute(text("SELECT app_now()")).scalar()
    ending_now = w.assign(w.me, w.task(0))
    almost = w.assign(w.me, w.task(0.001))
    complete_finished_tasks(conn)
    assert conn.execute(text("SELECT end_dt FROM task_set s JOIN assignment a ON a.task_set_id = s.id "
                             "WHERE a.id = :id"), {"id": ending_now}).scalar() == now
    assert (w.status(ending_now), w.status(almost)) == ("Completed", "Selected")
    assert w.points(w.me) == 9


def test_points_are_added_only_once(conn, world):
    w = world
    w.assign(w.me, w.task(-2))
    assert complete_finished_tasks(conn)["completed"] == 1
    assert complete_finished_tasks(conn) == {"completed": 0, "users": 0, "points": 0, "over_limit": []}
    assert w.points(w.me) == 9


def test_someone_over_the_points_limit_is_left_and_others_are_completed(conn, world, caplog):
    """足すと task_points の上限を超える人は、その人の担当だけ完了にせず残す。ほかの人の完了は止めない。
    管理者がポイントを減らすと、次の回で完了になる"""
    w = world
    conn.execute(text("UPDATE users SET task_points = :p WHERE id = :id"), {"p": MAX_POINTS - 1, "id": w.other})
    stuck = w.assign(w.other, w.task(-2))  # 2 pt 足すと上限を 1 超える
    stuck_too = w.assign(w.other, w.task(-5))  # 同じ人のほかの担当も残す（一部だけ足すことはしない）
    fine = w.assign(w.me, w.task(-2))
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    jobs.complete_tasks(begin=lambda: nullcontext(conn))
    assert [w.status(row) for row in (stuck, stuck_too, fine)] == ["Selected", "Selected", "Completed"]
    assert (w.points(w.other), w.points(w.me)) == (MAX_POINTS - 1, 9)
    assert f"ユーザー ID [{w.other}] の終わった任務を完了にできませんでした" in caplog.text

    conn.execute(text("UPDATE users SET task_points = 10 WHERE id = :id"), {"id": w.other})
    assert complete_finished_tasks(conn) == {"completed": 2, "users": 1, "points": 4, "over_limit": []}
    assert w.points(w.other) == 14


def test_points_up_to_the_limit_are_added(conn, world):
    w = world
    conn.execute(text("UPDATE users SET task_points = :p WHERE id = :id"), {"p": MAX_POINTS - 2, "id": w.me})
    w.assign(w.me, w.task(-2))
    assert complete_finished_tasks(conn)["over_limit"] == []
    assert w.points(w.me) == MAX_POINTS


def test_demo_clock_ahead_completes_tasks_in_the_future(conn, world):
    w = world
    later = w.assign(w.me, w.task(5))
    complete_finished_tasks(conn)
    assert w.status(later) == "Selected"
    conn.execute(text("UPDATE demo_clock SET offset_interval = '1 day'"))
    complete_finished_tasks(conn)
    assert w.status(later) == "Completed" and w.points(w.me) == 9


def test_pending_points_become_confirmed_points(conn, world):
    """完了すると、確定前のポイントが確定したポイントに移る（合計は変わらない）。マイページの内訳にも出る"""
    w = world
    won = w.assign(w.me, w.task(-2))
    forced = w.assign(w.me, w.task(-30, w.three), raffle_id=None)
    before = my_points(conn, w.me)
    assert (before["task_points"], before["pending_points"], before["total_points"]) == (7, 5, 12)
    complete_finished_tasks(conn)
    after = my_points(conn, w.me)
    assert (after["task_points"], after["pending_points"], after["total_points"]) == (12, 0, 12)
    assert (after["completed_points"], after["other_points"]) == (5, 7)
    assert [row["id"] for row in after["completed"]] == [won, forced]  # 新しい順


def test_job_completes_tasks_and_logs(conn, world, caplog):
    w = world
    w.assign(w.me, w.task(-2))
    w.assign(w.other, w.task(-2, w.three))
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    jobs.complete_tasks(begin=lambda: nullcontext(conn))
    assert "終わった任務の担当を完了にしました（2 件。2 人に、合わせて 5 pt を足しました）" in caplog.text
    caplog.clear()
    jobs.complete_tasks(begin=lambda: nullcontext(conn))
    assert "完了にしました" not in caplog.text  # 何もしなかった回は、ログを出さない


def test_completion_runs_after_the_forced_assignment():
    """同じ回で抽選や強制割り当てで決まった担当も、任務の時間が終わっていれば、その回で完了にする"""
    assert jobs.JOBS.index(jobs.complete_tasks) > jobs.JOBS.index(jobs.force_periods)
    assert jobs.JOBS.index(jobs.complete_tasks) > jobs.JOBS.index(jobs.draw_raffles)
