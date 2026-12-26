"""任務の応募と取り消し、応募と非番の日時の重なり。API を通さず、ルールと保存される値を直接確かめる"""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.routers.applications import (
    ApplicationCreate, apply, cancel, list_my_applications, list_open_applications, list_upcoming,
)
from app.routers.unavailable import check_no_application_overlap


def insert(conn, sql, **params):
    return conn.execute(text(sql + " RETURNING id"), params).scalar()


@pytest.fixture
def now(conn):
    """データベースの現在時刻。トランザクションの中では同じ値になる"""
    return conn.execute(text("SELECT LOCALTIMESTAMP")).scalar()


def set_overlap_rule(conn, on):
    conn.execute(text("UPDATE app_settings SET reject_overlapping_application = :on"), {"on": on})


@pytest.fixture
def world(conn, now):
    """受付中の抽選がある期間を作る。期間は過去に始まっているので、API ではなくデータベースに直接入れる。

    - 抽選: 受付中（open）、受付が終わった（closed）、まだ始まっていない（future）
    - 任務: A（3 日後 9:00〜10:00）、B（A と 30 分重なる）、C（A のすぐ後。端が接するだけ）、D（別の日）"""
    set_overlap_rule(conn, True)
    user = insert(conn, "INSERT INTO users (login_id, name) VALUES ('unit-apply', '応募者')")
    other_user = insert(conn, "INSERT INTO users (login_id, name) VALUES ('unit-apply-2', 'ほかの人')")
    task_type = insert(conn, "INSERT INTO task_type (name, points) VALUES ('unit-掃除', 2)")
    period = insert(conn, "INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-期間', :s, :e)",
                    s=now - timedelta(days=1), e=now + timedelta(days=2))
    raffles = {
        "closed": insert(conn, "INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (:p, :s, :e)",
                         p=period, s=now - timedelta(days=1), e=now - timedelta(hours=2)),
        "open": insert(conn, "INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (:p, :s, :e)",
                       p=period, s=now - timedelta(hours=1), e=now + timedelta(hours=1)),
        "future": insert(conn, "INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (:p, :s, :e)",
                         p=period, s=now + timedelta(hours=2), e=now + timedelta(days=1)),
    }
    base = (now + timedelta(days=3)).replace(hour=9, minute=0, second=0, microsecond=0)
    times = {
        "A": (base, base + timedelta(hours=1)),
        "B": (base + timedelta(minutes=30), base + timedelta(minutes=90)),
        "C": (base + timedelta(hours=1), base + timedelta(hours=2)),
        "D": (base + timedelta(days=1), base + timedelta(days=1, hours=1)),
    }
    task_sets = {
        key: insert(conn, "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
                          "VALUES (:t, :p, 1, :s, :e)", t=task_type, p=period, s=start, e=end)
        for key, (start, end) in times.items()
    }
    return SimpleNamespace(user=user, other_user=other_user, task_type=task_type, period=period,
                           raffles=raffles, task_sets=task_sets, times=times)


def body(world, task="A", raffle="open"):
    return ApplicationCreate(raffle_id=world.raffles[raffle], task_set_id=world.task_sets[task])


def task_row(raffles, world, task):
    """list_open_applications の結果から、テストの期間の任務を 1 つ取り出す"""
    (raffle,) = [r for r in raffles if r["period_id"] == world.period]
    (row,) = [t for t in raffle["task_sets"] if t["id"] == world.task_sets[task]]
    return row


def add_assignment(conn, world, task, status, raffle="closed", user=None, withdrawn=False):
    return insert(
        conn,
        "INSERT INTO assignment (user_id, task_set_id, raffle_id, status, withdrawn_dt) "
        "VALUES (:u, :t, :r, :s, CASE WHEN :w THEN LOCALTIMESTAMP END)",
        u=user or world.user, t=world.task_sets[task], r=world.raffles[raffle] if raffle else None,
        s=status, w=withdrawn,
    )


def add_unavailable(conn, user, start, end):
    insert(conn, "INSERT INTO unavailable (user_id, start_dt, end_dt) VALUES (:u, :s, :e)", u=user, s=start, e=end)


def rejects(conn, world, status, match, **kwargs):
    with pytest.raises(HTTPException) as error:
        apply(conn, world.user, body(world, **kwargs))
    assert error.value.status_code == status
    assert match in error.value.detail
    return error.value.detail


# --- 一覧 ---

def test_list_shows_only_open_raffles_with_all_tasks(conn, world):
    raffles = [r for r in list_open_applications(conn, world.user) if r["period_id"] == world.period]
    assert [r["id"] for r in raffles] == [world.raffles["open"]]
    raffle = raffles[0]
    assert raffle["period_name"] == "unit-期間"
    assert [t["id"] for t in raffle["task_sets"]] == [world.task_sets[k] for k in "ABCD"]
    row = raffle["task_sets"][0]
    assert (row["task_name"], row["points"], row["manpower_need"]) == ("unit-掃除", 2, 1)
    assert row["application_id"] is None and row["conflict"] is None


def test_list_shows_my_application_and_conflicts(conn, world):
    application = apply(conn, world.user, body(world, "A"))
    raffles = list_open_applications(conn, world.user)
    assert task_row(raffles, world, "A")["application_id"] == application
    assert "応募中の任務（unit-掃除" in task_row(raffles, world, "B")["conflict"]
    assert task_row(raffles, world, "C")["conflict"] is None  # 端が接するだけ
    # ほかの人には、自分の応募は見えず、重なりの理由も出ない
    others = list_open_applications(conn, world.other_user)
    assert task_row(others, world, "A")["application_id"] is None
    assert task_row(others, world, "B")["conflict"] is None


# --- これからの抽選・期間 ---

def add_period(conn, now, name, start, end, raffles=()):
    """期間と抽選を作る。start、end、raffles の日時は、now からの時間（timedelta）"""
    period = insert(conn, "INSERT INTO period (name, start_dt, end_dt) VALUES (:n, :s, :e)",
                    n=name, s=now + start, e=now + end)
    for raffle_start, raffle_end in raffles:
        insert(conn, "INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (:p, :s, :e)",
               p=period, s=now + raffle_start, e=now + raffle_end)
    return period


def upcoming_by_name(conn, prefix="unit-"):
    return {p["name"]: p for p in list_upcoming(conn) if p["name"].startswith(prefix)}


def test_upcoming_shows_only_raffles_that_have_not_opened(conn, world):
    period = upcoming_by_name(conn)["unit-期間"]
    # 受付中（open）と、受付が終わった（closed）抽選は出さない
    assert [r["id"] for r in period["raffles"]] == [world.raffles["future"]]
    assert [t["id"] for t in period["task_sets"]] == [world.task_sets[k] for k in "ABCD"]
    task = period["task_sets"][0]
    assert (task["task_name"], task["points"], task["manpower_need"]) == ("unit-掃除", 2, 1)
    # まだ応募できないので、自分の応募や応募できない理由は付けない
    assert "application_id" not in task and "conflict" not in task
    assert period["has_started"] is True


def test_upcoming_shows_future_periods_and_periods_without_raffles(conn, now):
    day = timedelta(days=1)
    add_period(conn, now, "unit-これから", 2 * day, 4 * day, raffles=[(2 * day, 3 * day), (3 * day, 4 * day)])
    add_period(conn, now, "unit-抽選なし", -day, day)
    add_period(conn, now, "unit-抽選なし（これから）", day, 2 * day)
    add_period(conn, now, "unit-抽選が終わった", -2 * day, day, raffles=[(-2 * day, -day)])
    add_period(conn, now, "unit-終わった", -3 * day, -day)
    periods = upcoming_by_name(conn)
    # 始まる順に並ぶ。抽選がすべて始まった期間と、終わった期間は出さない
    assert list(periods) == ["unit-抽選なし", "unit-抽選なし（これから）", "unit-これから"]
    assert [r["start_dt"] for r in periods["unit-これから"]["raffles"]] == [now + 2 * day, now + 3 * day]
    assert periods["unit-これから"]["has_started"] is False
    assert periods["unit-抽選なし"]["raffles"] == [] and periods["unit-抽選なし"]["has_started"] is True
    assert periods["unit-抽選なし（これから）"]["task_sets"] == []


# --- 自分の応募と担当 ---

def my_states(conn, world, user=None):
    """自分の応募と担当の一覧を、(任務, 抽選, 状態) の組にする。任務と抽選は world のキー"""
    tasks = {v: k for k, v in world.task_sets.items()}
    raffles = {v: k for k, v in world.raffles.items()}
    return [(tasks[a["task_set_id"]], raffles.get(a["raffle_id"]), a["state"])
            for a in list_my_applications(conn, user or world.user)]


def test_my_applications_show_state_after_the_raffle_closes(conn, world):
    apply(conn, world.user, body(world, "A"))  # 受付中
    add_assignment(conn, world, "A", "Applied")  # 受付が終わった抽選（closed）。結果待ち
    add_assignment(conn, world, "B", "Rejected")
    add_assignment(conn, world, "C", "Selected")
    add_assignment(conn, world, "D", "Selected", raffle=None)  # 強制割り当て
    add_assignment(conn, world, "D", "Selected", withdrawn=True)
    # 任務の始まる順。同じ任務なら抽選の順で、強制割り当ては最後
    assert my_states(conn, world) == [
        ("A", "closed", "waiting"), ("A", "open", "applied"), ("B", "closed", "rejected"),
        ("C", "closed", "selected"), ("D", "closed", "withdrawn"), ("D", None, "assigned"),
    ]
    rows = list_my_applications(conn, world.user)
    assert (rows[0]["task_name"], rows[0]["points"], rows[0]["period_name"]) == ("unit-掃除", 2, "unit-期間")
    assert rows[0]["raffle_end_dt"] is not None and rows[-1]["raffle_end_dt"] is None
    # ほかの人の応募は見えない
    assert my_states(conn, world, world.other_user) == []


def test_my_applications_mark_finished_tasks(conn, world, now):
    add_assignment(conn, world, "A", "Completed")
    conn.execute(text("UPDATE task_set SET start_dt = :s, end_dt = :e WHERE id = :id"),
                 {"s": now - timedelta(hours=2), "e": now - timedelta(hours=1), "id": world.task_sets["A"]})
    add_assignment(conn, world, "B", "Selected")
    rows = list_my_applications(conn, world.user)
    assert [(r["state"], r["has_ended"]) for r in rows] == [("completed", True), ("selected", False)]


# --- 応募 ---

def test_apply_saves_applied_row_for_the_raffle(conn, world):
    application = apply(conn, world.user, body(world, "A"))
    row = conn.execute(text("SELECT * FROM assignment WHERE id = :id"), {"id": application}).first()
    assert (row.user_id, row.task_set_id, row.raffle_id, row.status, row.withdrawn_dt) == (
        world.user, world.task_sets["A"], world.raffles["open"], "Applied", None)


def test_cannot_apply_twice_in_the_same_raffle(conn, world):
    apply(conn, world.user, body(world, "A"))
    rejects(conn, world, 409, "すでに応募しています", task="A")


@pytest.mark.parametrize("raffle", ["closed", "future"])
def test_only_open_raffles_accept_applications(conn, world, raffle):
    rejects(conn, world, 409, "受付中ではありません", raffle=raffle)


def test_unknown_raffle_is_not_found(conn, world):
    with pytest.raises(HTTPException) as error:
        apply(conn, world.user, ApplicationCreate(raffle_id=0, task_set_id=world.task_sets["A"]))
    assert error.value.status_code == 404


def test_task_of_another_period_is_not_found(conn, world, now):
    other_period = insert(conn, "INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-別', :s, :e)",
                          s=now + timedelta(days=5), e=now + timedelta(days=6))
    other_task = insert(conn, "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
                              "VALUES (:t, :p, 1, :s, :e)", t=world.task_type, p=other_period,
                        s=now + timedelta(days=7), e=now + timedelta(days=7, hours=1))
    with pytest.raises(HTTPException) as error:
        apply(conn, world.user, ApplicationCreate(raffle_id=world.raffles["open"], task_set_id=other_task))
    assert error.value.status_code == 404


def test_task_overlapping_my_unavailable_is_rejected(conn, world):
    start, end = world.times["A"]
    add_unavailable(conn, world.user, start - timedelta(hours=1), start + timedelta(minutes=1))
    detail = rejects(conn, world, 409, "非番の日時", task="A")
    assert "応募できません" in detail
    assert "非番の日時" in task_row(list_open_applications(conn, world.user), world, "A")["conflict"]


def test_unavailable_touching_the_task_does_not_block(conn, world):
    start, end = world.times["A"]
    add_unavailable(conn, world.user, start - timedelta(hours=1), start)
    add_unavailable(conn, world.user, end, end + timedelta(hours=1))
    apply(conn, world.user, body(world, "A"))


def test_other_users_unavailable_does_not_block(conn, world):
    start, end = world.times["A"]
    add_unavailable(conn, world.other_user, start, end)
    apply(conn, world.user, body(world, "A"))


def test_overlapping_application_is_rejected_when_rule_is_on(conn, world):
    apply(conn, world.user, body(world, "A"))
    rejects(conn, world, 409, "応募中の任務（unit-掃除", task="B")
    apply(conn, world.user, body(world, "C"))  # 端が接するだけ
    apply(conn, world.user, body(world, "D"))


def test_overlapping_application_passes_when_rule_is_off(conn, world):
    set_overlap_rule(conn, False)
    apply(conn, world.user, body(world, "A"))
    apply(conn, world.user, body(world, "B"))


def test_application_in_an_earlier_raffle_also_counts(conn, world):
    # 前の抽選の応募は、抽選の処理ができるまで Applied のまま残る。重なる別の任務には応募できない
    add_assignment(conn, world, "A", "Applied", raffle="closed")
    rejects(conn, world, 409, "応募中の任務", task="B")


def test_same_task_can_be_applied_again_in_the_next_raffle(conn, world):
    add_assignment(conn, world, "A", "Applied", raffle="closed")
    apply(conn, world.user, body(world, "A"))


@pytest.mark.parametrize("rule", [True, False])
def test_task_overlapping_a_selected_task_is_always_rejected(conn, world, rule):
    set_overlap_rule(conn, rule)
    add_assignment(conn, world, "A", "Selected")
    rejects(conn, world, 409, "担当の任務（unit-掃除", task="B")
    # 担当が決まっている同じ任務に、次の抽選でもう一度応募することもできない
    rejects(conn, world, 409, "担当の任務", task="A")


@pytest.mark.parametrize("status, withdrawn", [("Rejected", False), ("Completed", False),
                                               ("Withdrawn", True), ("Selected", True)])
def test_finished_or_withdrawn_assignments_do_not_block(conn, world, status, withdrawn):
    add_assignment(conn, world, "A", status, withdrawn=withdrawn)
    apply(conn, world.user, body(world, "B"))


def test_other_users_applications_do_not_block(conn, world):
    add_assignment(conn, world, "A", "Selected", user=world.other_user)
    apply(conn, world.user, body(world, "B"))


# --- 取り消し ---

def test_cancel_deletes_the_application(conn, world):
    application = apply(conn, world.user, body(world, "A"))
    cancel(conn, world.user, application)
    assert conn.execute(text("SELECT count(*) FROM assignment WHERE id = :id"), {"id": application}).scalar() == 0
    # 取り消したあとは、もう一度応募できる
    apply(conn, world.user, body(world, "A"))


def test_cannot_cancel_after_the_raffle_closed(conn, world):
    application = add_assignment(conn, world, "A", "Applied", raffle="closed")
    with pytest.raises(HTTPException) as error:
        cancel(conn, world.user, application)
    assert error.value.status_code == 409


@pytest.mark.parametrize("status", ["Selected", "Rejected", "Completed"])
def test_cannot_cancel_a_decided_assignment(conn, world, status):
    application = add_assignment(conn, world, "A", status, raffle="open")
    with pytest.raises(HTTPException) as error:
        cancel(conn, world.user, application)
    assert error.value.status_code == 409


def test_cannot_cancel_other_users_application(conn, world):
    application = add_assignment(conn, world, "A", "Applied", raffle="open", user=world.other_user)
    with pytest.raises(HTTPException) as error:
        cancel(conn, world.user, application)
    assert error.value.status_code == 404


# --- 応募中・担当の任務と重なる非番の日時 ---

def unavailable(start, end):
    return SimpleNamespace(start_dt=start, end_dt=end)


@pytest.mark.parametrize("status, match, hint", [
    ("Applied", "応募している任務（unit-掃除", True),
    ("Selected", "担当の任務（unit-掃除", False),
])
def test_unavailable_overlapping_my_task_is_rejected(conn, world, status, match, hint):
    add_assignment(conn, world, "A", status)
    start, end = world.times["A"]
    with pytest.raises(HTTPException) as error:
        check_no_application_overlap(conn, world.user, unavailable(start + timedelta(minutes=59), end + timedelta(hours=1)))
    assert error.value.status_code == 409
    assert match in error.value.detail
    assert "非番の日時が重なっています" in error.value.detail
    assert ("先に応募を取り消してください" in error.value.detail) is hint


@pytest.mark.parametrize("status, withdrawn", [("Rejected", False), ("Completed", False), ("Applied", True)])
def test_unavailable_passes_for_finished_or_withdrawn_tasks(conn, world, status, withdrawn):
    add_assignment(conn, world, "A", status, withdrawn=withdrawn)
    check_no_application_overlap(conn, world.user, unavailable(*world.times["A"]))


def test_unavailable_touching_my_task_passes(conn, world):
    add_assignment(conn, world, "A", "Applied")
    start, end = world.times["A"]
    check_no_application_overlap(conn, world.user, unavailable(end, end + timedelta(hours=1)))
    check_no_application_overlap(conn, world.user, unavailable(start - timedelta(hours=1), start))


def test_other_users_tasks_do_not_block_unavailable(conn, world):
    add_assignment(conn, world, "A", "Applied", user=world.other_user)
    check_no_application_overlap(conn, world.user, unavailable(*world.times["A"]))


# --- データベースの制約 ---

def test_status_accepts_only_decided_values(conn, world):
    for status in ["Applied", "Selected", "Rejected", "Completed", "Withdrawn"]:
        conn.execute(text("SAVEPOINT s"))
        add_assignment(conn, world, "A", status, raffle="open")
        conn.execute(text("ROLLBACK TO SAVEPOINT s"))
    with pytest.raises(IntegrityError):
        add_assignment(conn, world, "A", "applied", raffle="open")
