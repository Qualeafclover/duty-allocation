"""任務の応募と取り消し、当選した任務の辞退、応募と非番の日時の重なり。API を通さず、ルールと保存される値を直接確かめる"""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.routers.applications import (
    ApplicationCreate, apply, cancel, list_my_applications, list_open_applications, list_upcoming, undo_withdrawal,
    withdraw,
)
from app.routers.unavailable import check_no_application_overlap


def insert(conn, sql, **params):
    return conn.execute(text(sql + " RETURNING id"), params).scalar()


@pytest.fixture
def now(conn):
    """データベースの現在時刻。トランザクションの中では同じ値になる"""
    return conn.execute(text("SELECT LOCALTIMESTAMP")).scalar()


def insert_rand_source(conn):
    return insert(conn, "INSERT INTO rand_source (chain_hash, round_number, avail_dt) VALUES (repeat('0', 64), 1, '2020-01-01')")


def set_overlap_rule(conn, on):
    conn.execute(text("UPDATE app_settings SET reject_overlapping_application = :on"), {"on": on})


@pytest.fixture
def world(conn, now):
    """受付中の抽選がある期間を作る。期間は過去に始まっているので、API ではなくデータベースに直接入れる。

    - 抽選: 受付中（open）、受付が終わって結果が出た（closed）、まだ始まっていない（future）。
      closed の結果が出ているので、open に応募できる（前の抽選の結果を待たない）
    - 任務: A（3 日後 9:00〜10:00）、B（A と 30 分重なる）、C（A のすぐ後。端が接するだけ）、D（別の日）"""
    set_overlap_rule(conn, True)
    user = insert(conn, "INSERT INTO users (login_id, name) VALUES ('unit-apply', '応募者')")
    other_user = insert(conn, "INSERT INTO users (login_id, name) VALUES ('unit-apply-2', 'ほかの人')")
    task_type = insert(conn, "INSERT INTO task_type (name, points) VALUES ('unit-掃除', 2)")
    period = insert(conn, "INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-期間', :s, :e)",
                    s=now - timedelta(days=1), e=now + timedelta(days=2))
    raffles = {
        "closed": insert(conn, "INSERT INTO raffle (period_id, start_dt, end_dt, rand_source_id, drawn_dt) "
                               "VALUES (:p, :s, :e, :r, :d)", p=period, s=now - timedelta(days=1),
                         e=now - timedelta(hours=2), r=insert_rand_source(conn), d=now - timedelta(hours=1)),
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


# --- 前の抽選の結果を待つ ---

def test_next_raffle_waits_until_the_previous_result_is_out(conn, world):
    """同じ期間の前の抽選（closed）の結果が出るまでは、受付の期間に入っていても応募できない"""
    conn.execute(text("UPDATE raffle SET drawn_dt = NULL WHERE id = :id"), {"id": world.raffles["closed"]})
    rejects(conn, world, 409, "前の抽選の結果が出るまで")
    (raffle,) = [r for r in list_open_applications(conn, world.user) if r["period_id"] == world.period]
    assert raffle["waiting_for_previous"] is True
    assert task_row([raffle], world, "A")["conflict"] == "前の抽選の結果が出るまで、この抽選には応募できません"


def test_raffle_with_a_result_takes_no_more_applications(conn, world):
    """デモ用の時計を戻すと、結果が出た抽選の受付の期間に戻ることがある。それでも応募は受け付けない"""
    conn.execute(text("UPDATE raffle SET rand_source_id = :r, drawn_dt = LOCALTIMESTAMP WHERE id = :id"),
                 {"r": insert_rand_source(conn), "id": world.raffles["open"]})
    rejects(conn, world, 409, "受付中ではありません")
    assert not [r for r in list_open_applications(conn, world.user) if r["period_id"] == world.period]


def test_disqualified_application_is_shown_but_no_longer_live(conn, world):
    """時間が重なる任務（B）の担当が決まって、受付中の抽選の応募（A）が外れたとき"""
    add_assignment(conn, world, "B", "Selected")
    application = add_assignment(conn, world, "A", "Disqualified", raffle="open")
    states = {row["id"]: row["state"] for row in list_my_applications(conn, world.user)}
    assert states[application] == "disqualified"
    # 受付中の一覧では、応募中としては出さず、担当と重なる理由を出す（取り消しもできない）
    row = task_row(list_open_applications(conn, world.user), world, "A")
    assert row["application_id"] is None and "担当の任務" in row["conflict"]
    with pytest.raises(HTTPException) as error:
        cancel(conn, world.user, application)
    assert error.value.status_code == 409



# --- 担当がもう決まった人数（満員の任務） ---

def test_lists_show_how_many_already_hold_the_task(conn, world):
    """前の抽選で当選した人（辞退していない）を数える。辞退した人、落選した人、応募しただけの人は数えない"""
    add_assignment(conn, world, "D", "Selected", user=world.other_user)
    add_assignment(conn, world, "C", "Selected", user=world.other_user, withdrawn=True)
    add_assignment(conn, world, "C", "Rejected")
    add_assignment(conn, world, "B", "Applied", raffle="open", user=world.other_user)
    (raffle,) = [r for r in list_open_applications(conn, world.user) if r["period_id"] == world.period]
    held = {t["id"]: t["held"] for t in raffle["task_sets"]}
    assert [held[world.task_sets[k]] for k in "ABCD"] == [0, 0, 0, 1]
    upcoming = {t["id"]: t["held"] for t in upcoming_by_name(conn)["unit-期間"]["task_sets"]}
    assert upcoming == held


def test_full_task_still_takes_applications(conn, world):
    """満員の任務にも応募できる（受付中に辞退する人がいれば、当選することがあるため）"""
    add_assignment(conn, world, "D", "Selected", user=world.other_user)
    row = task_row(list_open_applications(conn, world.user), world, "D")
    assert (row["held"], row["manpower_need"], row["conflict"]) == (1, 1, None)
    assert apply(conn, world.user, body(world, "D"))


# --- 当選した任務の辞退と、辞退の取り消し ---

def assignment_row(conn, assignment_id):
    return conn.execute(text("SELECT status, withdrawn_dt FROM assignment WHERE id = :id"),
                        {"id": assignment_id}).one()


def set_withdrawal_rule(conn, on):
    conn.execute(text("UPDATE app_settings SET allow_withdrawal = :on"), {"on": on})


def my_row(conn, world, assignment_id):
    (row,) = [a for a in list_my_applications(conn, world.user) if a["id"] == assignment_id]
    return row


def refused(action, conn, world, assignment_id, status, match):
    with pytest.raises(HTTPException) as error:
        action(conn, world.user, assignment_id)
    assert error.value.status_code == status
    assert match in error.value.detail


def raffle_end(conn, world, raffle="open"):
    return conn.execute(text("SELECT end_dt FROM raffle WHERE id = :id"), {"id": world.raffles[raffle]}).scalar()


def test_withdraw_frees_the_seat_and_can_be_undone_until_the_raffle_closes(conn, world, now):
    won = add_assignment(conn, world, "D", "Selected")  # 前の抽選（closed）で当選した
    assert my_row(conn, world, won)["withdraw_until"] == raffle_end(conn, world)
    withdraw(conn, world.user, won)
    assert tuple(assignment_row(conn, won)) == ("Withdrawn", now)
    # 空いた枠は、受付中の抽選で埋める（画面の「人数」にもすぐ出る）
    assert task_row(list_open_applications(conn, world.other_user), world, "D")["held"] == 0
    row = my_row(conn, world, won)
    assert (row["state"], row["withdraw_until"], row["undo_until"]) == ("withdrawn", None, raffle_end(conn, world))

    undo_withdrawal(conn, world.user, won)
    assert tuple(assignment_row(conn, won)) == ("Selected", None)  # 辞退の記録は残さない
    assert task_row(list_open_applications(conn, world.other_user), world, "D")["held"] == 1


def test_cannot_withdraw_when_the_setting_is_off_but_can_still_undo(conn, world):
    won = add_assignment(conn, world, "D", "Selected")
    other = add_assignment(conn, world, "C", "Selected")
    withdraw(conn, world.user, other)
    set_withdrawal_rule(conn, False)
    assert my_row(conn, world, won)["withdraw_until"] is None
    refused(withdraw, conn, world, won, 409, "受け付けていません")
    assert assignment_row(conn, won).status == "Selected"
    # 辞退した人は、オフのあいだも取り消せる
    assert my_row(conn, world, other)["undo_until"] == raffle_end(conn, world)
    undo_withdrawal(conn, world.user, other)
    assert assignment_row(conn, other).status == "Selected"


@pytest.mark.parametrize("change", [
    # 抽選と抽選のあいだ（受付中の抽選がない）
    "UPDATE raffle SET start_dt = LOCALTIMESTAMP + interval '30 minutes' WHERE id = :open",
    # 前の抽選の結果を待っている
    "UPDATE raffle SET drawn_dt = NULL WHERE id = :closed",
])
def test_can_withdraw_only_while_a_raffle_of_the_period_is_open(conn, world, change):
    won = add_assignment(conn, world, "D", "Selected")
    conn.execute(text(change), {"open": world.raffles["open"], "closed": world.raffles["closed"]})
    assert my_row(conn, world, won)["withdraw_until"] is None
    refused(withdraw, conn, world, won, 409, "抽選の受付中だけ")


def test_a_raffle_of_another_period_does_not_open_withdrawal(conn, world, now):
    """辞退できるのは、任務の期間の抽選の受付中だけ。ほかの期間の抽選が受付中でも、空いた枠を埋める抽選がない"""
    conn.execute(text("UPDATE raffle SET start_dt = :s WHERE id = :id"),
                 {"s": now + timedelta(minutes=30), "id": world.raffles["open"]})
    other_period = add_period(conn, now, "unit-別の期間", -timedelta(hours=1), timedelta(days=1),
                              raffles=[(-timedelta(hours=1), timedelta(hours=1))])
    assert any(r["period_id"] == other_period for r in list_open_applications(conn, world.user))
    won = add_assignment(conn, world, "D", "Selected")
    refused(withdraw, conn, world, won, 409, "抽選の受付中だけ")


@pytest.mark.parametrize("status, raffle", [
    ("Applied", "open"), ("Rejected", "closed"), ("Completed", "closed"), ("Disqualified", "closed"),
    ("Withdrawn", "closed"), ("Selected", None),  # 強制割り当て
])
def test_only_raffle_wins_can_be_withdrawn(conn, world, status, raffle):
    assignment = add_assignment(conn, world, "D", status, raffle=raffle)
    refused(withdraw, conn, world, assignment, 409, "抽選で当選した任務だけ")


def test_cannot_withdraw_or_undo_for_another_user(conn, world):
    won = add_assignment(conn, world, "D", "Selected", user=world.other_user)
    refused(withdraw, conn, world, won, 404, "見つかりません")
    withdraw(conn, world.other_user, won)
    refused(undo_withdrawal, conn, world, won, 404, "見つかりません")


def test_cannot_undo_after_the_raffle_closed(conn, world, now):
    won = add_assignment(conn, world, "D", "Selected")
    withdraw(conn, world.user, won)
    conn.execute(text("UPDATE raffle SET end_dt = :e WHERE id = :id"), {"e": now, "id": world.raffles["open"]})
    assert my_row(conn, world, won)["undo_until"] is None
    refused(undo_withdrawal, conn, world, won, 409, "辞退したときの抽選の受付中だけ")


def test_cannot_undo_a_withdrawal_from_an_earlier_raffle(conn, world, now):
    """前の抽選（closed）の受付中にした辞退は、次の抽選（open）の受付中でも取り消せない（空いた枠は closed で埋まった）"""
    won = add_assignment(conn, world, "D", "Selected")
    conn.execute(text("UPDATE assignment SET status = 'Withdrawn', withdrawn_dt = :w WHERE id = :id"),
                 {"w": now - timedelta(hours=3), "id": won})
    assert my_row(conn, world, won)["undo_until"] is None
    refused(undo_withdrawal, conn, world, won, 409, "辞退したときの抽選の受付中だけ")


def test_undo_needs_a_withdrawn_row(conn, world):
    won = add_assignment(conn, world, "D", "Selected")
    refused(undo_withdrawal, conn, world, won, 409, "辞退した任務ではありません")


@pytest.mark.parametrize("after_withdrawing, match", [
    ("unavailable", "非番の日時"),
    ("overlapping", "応募中の任務（unit-掃除"),
    ("same", "先に応募を取り消してください"),
])
def test_undo_is_refused_when_it_would_clash(conn, world, after_withdrawing, match):
    """辞退を取り消すことは、空いた枠を取り戻すこと。辞退したあとに、重なる非番の日時を登録したり、
    重なる任務（同じ任務も）に応募したりしていれば断る。重なる応募は、設定がオフでも断る"""
    set_overlap_rule(conn, False)
    won = add_assignment(conn, world, "A", "Selected")
    withdraw(conn, world.user, won)
    start, end = world.times["A"]
    if after_withdrawing == "unavailable":
        add_unavailable(conn, world.user, start, end)
    else:
        application = apply(conn, world.user, body(world, "B" if after_withdrawing == "overlapping" else "A"))
    refused(undo_withdrawal, conn, world, won, 409, match)
    assert assignment_row(conn, won).status == "Withdrawn"
    if after_withdrawing != "unavailable":
        cancel(conn, world.user, application)  # 応募を取り消せば、辞退を取り消せる
        undo_withdrawal(conn, world.user, won)
        assert assignment_row(conn, won).status == "Selected"


def test_withdrawn_task_no_longer_blocks_applications_or_unavailable(conn, world):
    """辞退した任務と重なる任務に応募でき、重なる非番の日時も登録できる"""
    won = add_assignment(conn, world, "A", "Selected")
    rejects(conn, world, 409, "担当の任務", task="B")
    withdraw(conn, world.user, won)
    assert apply(conn, world.user, body(world, "B"))
    start, end = world.times["A"]
    check_no_application_overlap(conn, world.user, unavailable(start, start + timedelta(minutes=15)))  # B とは重ならない

