"""期間・抽選・任務（task_set）の作成。API を通さず、確認のルールと保存される値を直接確かめる"""
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import text

from app.routers.periods import (
    DRAND_CHAIN, PeriodCreate, RaffleCreate, TaskSetCreate, create_period, create_raffle, create_task_set, delete_task_set,
    drand_round_dt, first_drand_round_after, list_periods, period_availability,
)


# --- drand のラウンド ---

def test_round_time_matches_drand():
    # default チェーンのラウンド 1000000 は、2021-07-04 20:37:00 UTC（日本時間 7/5 5:37）に公開された
    assert drand_round_dt(1000000) == datetime(2021, 7, 5, 5, 37, 0)
    assert drand_round_dt(1) == datetime(2020, 7, 23, 0, 17, 30)


def test_first_round_after_is_strictly_after():
    published = drand_round_dt(1000000)
    # ちょうど公開される日時なら、そのラウンドは使わず次のラウンドにする
    assert first_drand_round_after(published) == 1000001
    assert first_drand_round_after(published - timedelta(seconds=1)) == 1000000
    assert first_drand_round_after(published - timedelta(seconds=30)) == 1000000
    assert first_drand_round_after(published + timedelta(seconds=29)) == 1000001


def test_first_round_after_is_published_within_30_seconds():
    dt = datetime(2030, 1, 4, 12, 0, 7)
    published = drand_round_dt(first_drand_round_after(dt))
    assert dt < published <= dt + timedelta(seconds=30)


def test_dates_before_drand_started_use_round_1():
    assert first_drand_round_after(datetime(2000, 1, 1)) == 1


# --- 作成 ---

@pytest.fixture
def now(conn):
    """データベースの現在時刻（日本時間）。トランザクションの中では同じ値になる"""
    return conn.execute(text("SELECT LOCALTIMESTAMP")).scalar().replace(microsecond=0)


@pytest.fixture
def period(conn, now):
    """10 日後から 7 日間の期間を作り、その行を返す"""
    start = now + timedelta(days=10)
    period_id = create_period(conn, PeriodCreate(name="unit-期間", start_dt=start, end_dt=start + timedelta(days=7)))
    return conn.execute(text("SELECT * FROM period WHERE id = :id"), {"id": period_id}).first()


@pytest.fixture
def task_type(conn):
    return conn.execute(text("INSERT INTO task_type (name, points) VALUES ('unit-task', 1) RETURNING id")).scalar()


def rand_source(conn, rand_source_id):
    return conn.execute(text("SELECT * FROM rand_source WHERE id = :id"), {"id": rand_source_id}).first()


def raffle(period, start_hours, end_hours):
    return RaffleCreate(start_dt=period.start_dt + timedelta(hours=start_hours),
                        end_dt=period.start_dt + timedelta(hours=end_hours))


def task_set(period, task_type, start_hours=0, manpower_need=3):
    start = period.end_dt + timedelta(hours=start_hours)
    return TaskSetCreate(task_type_id=task_type, manpower_need=manpower_need,
                         start_dt=start, end_dt=start + timedelta(hours=1))


def assert_error(status, message, action):
    with pytest.raises(HTTPException) as error:
        action()
    assert error.value.status_code == status
    assert message in error.value.detail


def test_period_gets_a_drand_round_after_it_ends(conn, period):
    source = rand_source(conn, period.rand_source_id)
    assert source.chain_hash == DRAND_CHAIN
    assert source.round_number == first_drand_round_after(period.end_dt)
    assert period.end_dt < source.avail_dt <= period.end_dt + timedelta(seconds=30)
    assert source.randomness is None  # 乱数はまだ公開されていない


def test_period_name_is_trimmed_and_required(conn, now):
    start = now + timedelta(days=1)
    period_id = create_period(conn, PeriodCreate(name="  12月第2週  ", start_dt=start, end_dt=start + timedelta(days=1)))
    assert conn.execute(text("SELECT name FROM period WHERE id = :id"), {"id": period_id}).scalar() == "12月第2週"
    assert_error(422, "名前を入力", lambda: create_period(
        conn, PeriodCreate(name="   ", start_dt=start, end_dt=start + timedelta(days=1))))


def test_period_end_must_be_after_start(conn, now):
    start = now + timedelta(days=1)
    assert_error(422, "終了日時は開始日時より後", lambda: create_period(
        conn, PeriodCreate(name="unit", start_dt=start, end_dt=start)))


@pytest.mark.parametrize("start_days, end_days", [
    (-2, 0),    # 終わった期間
    (-1, 1),    # 始まっている期間
    (0, 1),     # ちょうど今始まる期間
])
def test_period_that_has_started_is_rejected(conn, now, start_days, end_days):
    # 始まったあとは抽選と任務を追加できないので、始まる前にしか作れない
    assert_error(422, "開始日時が過去", lambda: create_period(conn, PeriodCreate(
        name="unit", start_dt=now + timedelta(days=start_days), end_dt=now + timedelta(days=end_days))))


def started_period(conn, now):
    """始まっている期間。画面と API からは作れないので、直接入れる（作ったあとに時間がたった場合と同じ）"""
    return conn.execute(text(
        "INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-始まった期間', :start, :end) RETURNING *"),
        {"start": now - timedelta(days=1), "end": now + timedelta(days=6)}).first()


def test_datetime_with_timezone_is_rejected():
    with pytest.raises(ValidationError):
        RaffleCreate(start_dt="2030-01-01T09:00:00+09:00", end_dt="2030-01-02T09:00:00")


def test_raffle_gets_a_drand_round_after_it_ends(conn, period):
    raffle_id = create_raffle(conn, period.id, raffle(period, 0, 72))
    row = conn.execute(text("SELECT * FROM raffle WHERE id = :id"), {"id": raffle_id}).first()
    assert row.period_id == period.id
    source = rand_source(conn, row.rand_source_id)
    assert source.round_number == first_drand_round_after(row.end_dt)
    assert row.end_dt < source.avail_dt
    # 期間とは別の行（別のラウンド）を使う
    assert row.rand_source_id != period.rand_source_id


@pytest.mark.parametrize("start_hours, end_hours", [(-1, 24), (0, 24 * 7 + 1)])
def test_raffle_must_be_inside_the_period(conn, period, start_hours, end_hours):
    assert_error(422, "期間", lambda: create_raffle(conn, period.id, raffle(period, start_hours, end_hours)))


def test_raffle_can_fill_the_whole_period(conn, period):
    create_raffle(conn, period.id, raffle(period, 0, 24 * 7))


def test_raffle_end_must_be_after_start(conn, period):
    assert_error(422, "終了日時は開始日時より後", lambda: create_raffle(conn, period.id, raffle(period, 5, 5)))


@pytest.mark.parametrize("start_hours, end_hours", [(0, 25), (47, 72), (24, 48), (30, 40), (0, 72)])
def test_raffles_in_the_same_period_cannot_overlap(conn, period, start_hours, end_hours):
    create_raffle(conn, period.id, raffle(period, 24, 48))
    assert_error(409, "重なっています", lambda: create_raffle(conn, period.id, raffle(period, start_hours, end_hours)))


def test_raffles_that_only_touch_can_both_be_made(conn, period):
    create_raffle(conn, period.id, raffle(period, 0, 24))
    create_raffle(conn, period.id, raffle(period, 24, 48))


def test_raffles_in_other_periods_do_not_overlap(conn, period):
    other = create_period(conn, PeriodCreate(name="unit-別", start_dt=period.start_dt, end_dt=period.end_dt))
    create_raffle(conn, period.id, raffle(period, 0, 24))
    create_raffle(conn, other, raffle(period, 0, 24))


def test_raffle_cannot_be_added_once_the_period_has_started(conn, now):
    period = started_period(conn, now)
    # 期間の中で、まだ始まっていない受付期間でも追加できない
    assert_error(409, "すでに始まっている", lambda: create_raffle(
        conn, period.id, RaffleCreate(start_dt=now + timedelta(days=1), end_dt=now + timedelta(days=2))))


def test_task_set_cannot_be_added_once_the_period_has_started(conn, now, task_type):
    period = started_period(conn, now)
    assert_error(409, "すでに始まっている", lambda: create_task_set(conn, period.id, task_set(period, task_type)))


def test_raffle_in_missing_period_is_404(conn, period):
    assert_error(404, "期間が見つかりません", lambda: create_raffle(conn, 0, raffle(period, 0, 24)))


def test_task_set_starts_after_the_period_ends(conn, period, task_type):
    task_set_id = create_task_set(conn, period.id, task_set(period, task_type, start_hours=0))
    row = conn.execute(text("SELECT * FROM task_set WHERE id = :id"), {"id": task_set_id}).first()
    assert (row.period_id, row.task_type_id, row.manpower_need) == (period.id, task_type, 3)
    assert row.start_dt == period.end_dt  # 期間の終わりちょうどに始まるのはよい
    assert_error(422, "期間が終わったあと", lambda: create_task_set(
        conn, period.id, task_set(period, task_type, start_hours=-1)))


def test_task_set_end_must_be_after_start(conn, period, task_type):
    body = TaskSetCreate(task_type_id=task_type, manpower_need=1, start_dt=period.end_dt, end_dt=period.end_dt)
    assert_error(422, "終了日時は開始日時より後", lambda: create_task_set(conn, period.id, body))


def test_manpower_need_is_at_least_one_with_no_upper_limit(period, task_type):
    task_set(period, task_type, manpower_need=1)
    task_set(period, task_type, manpower_need=1_000_000)
    with pytest.raises(ValidationError):
        task_set(period, task_type, manpower_need=0)


def test_large_manpower_need_is_saved(conn, period, task_type):
    create_task_set(conn, period.id, task_set(period, task_type, manpower_need=2**31 - 1))


def test_inactive_task_type_cannot_be_used(conn, period, task_type):
    conn.execute(text("UPDATE task_type SET is_active = false WHERE id = :id"), {"id": task_type})
    assert_error(422, "無効の任務", lambda: create_task_set(conn, period.id, task_set(period, task_type)))


def test_missing_task_type_is_404(conn, period):
    assert_error(404, "任務の種類が見つかりません", lambda: create_task_set(conn, period.id, task_set(period, 0)))


def test_list_shows_raffles_and_task_sets_under_their_period(conn, period, task_type):
    create_raffle(conn, period.id, raffle(period, 24, 48))
    create_raffle(conn, period.id, raffle(period, 0, 24))
    create_task_set(conn, period.id, task_set(period, task_type))
    listed = next(p for p in list_periods(conn) if p["id"] == period.id)
    assert listed["name"] == "unit-期間"
    assert listed["round_number"] == first_drand_round_after(period.end_dt)
    # 抽選は始まる順
    assert [r["start_dt"] for r in listed["raffles"]] == [period.start_dt, period.start_dt + timedelta(hours=24)]
    assert all(r["round_number"] for r in listed["raffles"])
    assert [(t["task_name"], t["manpower_need"]) for t in listed["task_sets"]] == [("unit-task", 3)]



def test_list_shows_the_same_state_as_the_users_see(conn, now, task_type):
    """「任務の応募」と同じ今の状態: 前の抽選の結果を待っている抽選と、担当がもう決まった人数（辞退した人は数えない）"""
    def insert(sql, **params):
        return conn.execute(text(sql + " RETURNING id"), params).scalar()
    period_id = insert("INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-始まった期間', :s, :e)",
                       s=now - timedelta(days=1), e=now + timedelta(days=1))
    first = insert("INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (:p, :s, :e)",
                   p=period_id, s=now - timedelta(days=1), e=now - timedelta(hours=2))  # 結果がまだ
    second = insert("INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (:p, :s, :e)",
                    p=period_id, s=now - timedelta(hours=1), e=now + timedelta(hours=1))
    task = insert("INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
                  "VALUES (:t, :p, 3, :s, :e)", t=task_type, p=period_id, s=now + timedelta(days=2),
                  e=now + timedelta(days=2, hours=1))
    for status, withdrawn in [("Selected", False), ("Withdrawn", True), ("Applied", False)]:
        user = insert("INSERT INTO users (login_id, name) VALUES (:l, 'unit-担当')", l=f"unit-held-{status}")
        insert("INSERT INTO assignment (user_id, task_set_id, raffle_id, status, withdrawn_dt) "
               "VALUES (:u, :t, :r, :s, CASE WHEN :w THEN LOCALTIMESTAMP END)",
               u=user, t=task, r=first, s=status, w=withdrawn)
    listed = next(p for p in list_periods(conn) if p["id"] == period_id)
    assert [(r["id"], r["waiting_for_previous"]) for r in listed["raffles"]] == [(first, False), (second, True)]
    assert [(t["id"], t["manpower_need"], t["held"]) for t in listed["task_sets"]] == [(task, 3, 1)]


# --- 任務の削除 ---

def task_set_exists(conn, task_set_id):
    return conn.execute(text("SELECT 1 FROM task_set WHERE id = :id"), {"id": task_set_id}).first() is not None


def test_task_set_can_be_deleted_before_the_period_starts(conn, period, task_type):
    keep = create_task_set(conn, period.id, task_set(period, task_type, start_hours=0))
    remove = create_task_set(conn, period.id, task_set(period, task_type, start_hours=2))
    delete_task_set(conn, period.id, remove)
    assert not task_set_exists(conn, remove)
    assert task_set_exists(conn, keep)  # ほかの任務は残る


def test_task_set_cannot_be_deleted_once_the_period_has_started(conn, now, task_type):
    period = started_period(conn, now)
    # 始まった期間の任務は、画面と API からは作れないので、直接入れる
    task_set_id = conn.execute(text(
        "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
        "VALUES (:t, :p, 1, :start, :end) RETURNING id"),
        {"t": task_type, "p": period.id, "start": period.end_dt, "end": period.end_dt + timedelta(hours=1)}).scalar()
    assert_error(409, "すでに始まっているので、任務は削除できません", lambda: delete_task_set(conn, period.id, task_set_id))
    assert task_set_exists(conn, task_set_id)


def test_task_set_of_another_period_is_404(conn, period, now, task_type):
    other = create_period(conn, PeriodCreate(name="unit-別", start_dt=period.start_dt, end_dt=period.end_dt))
    task_set_id = create_task_set(conn, period.id, task_set(period, task_type))
    assert_error(404, "任務が見つかりません", lambda: delete_task_set(conn, other, task_set_id))
    assert_error(404, "任務が見つかりません", lambda: delete_task_set(conn, period.id, 0))
    assert_error(404, "期間が見つかりません", lambda: delete_task_set(conn, 0, task_set_id))
    assert task_set_exists(conn, task_set_id)


def test_task_set_with_assignments_is_not_deleted(conn, period, task_type):
    # 始まる前には応募はないはずだが、もしあっても消さない
    task_set_id = create_task_set(conn, period.id, task_set(period, task_type))
    user = conn.execute(text("INSERT INTO users (login_id, name) VALUES ('unit-del', '削除') RETURNING id")).scalar()
    conn.execute(text("INSERT INTO assignment (user_id, task_set_id, status) VALUES (:u, :t, 'Applied')"),
                 {"u": user, "t": task_set_id})
    assert_error(409, "応募や割り当てがある", lambda: delete_task_set(conn, period.id, task_set_id))


# --- 対応できる人（スケジュールの点線） ---

def add_user(conn, login_id, role="user", active=True):
    return conn.execute(
        text("INSERT INTO users (login_id, name, role, is_active) VALUES (:login_id, :login_id, :role, :active) RETURNING id"),
        {"login_id": login_id, "role": role, "active": active},
    ).scalar()


def test_availability_covers_the_tasks_and_active_regular_users(conn, period, task_type):
    assert period_availability(conn, period.id)["start_dt"] is None  # 任務がないとき
    create_task_set(conn, period.id, task_set(period, task_type, start_hours=0))
    create_task_set(conn, period.id, task_set(period, task_type, start_hours=5))
    user, admin = add_user(conn, "unit-avail"), add_user(conn, "unit-avail-admin", role="admin")
    inactive = add_user(conn, "unit-avail-inactive", active=False)
    result = period_availability(conn, period.id)
    # 最初の任務の始まりから、最後の任務の終わりまで
    assert (result["start_dt"], result["end_dt"]) == (period.end_dt, period.end_dt + timedelta(hours=6))
    assert user in result["members"] and admin not in result["members"] and inactive not in result["members"]
    assert_error(404, "期間が見つかりません", lambda: period_availability(conn, 0))


def test_availability_lists_unavailable_and_tasks_of_other_periods(conn, period, task_type):
    """非番の人と、ほかの期間の任務を担当している人は対応できない。この期間の任務の担当は数えない（必要な人数に入っているため）"""
    mine = create_task_set(conn, period.id, task_set(period, task_type))  # 期間の終わりから 1 時間
    other = create_period(conn, PeriodCreate(name="unit-別の期間", start_dt=period.start_dt, end_dt=period.end_dt))
    theirs = create_task_set(conn, other, task_set(period, task_type))  # 同じ時間の、別の期間の任務
    users = {key: add_user(conn, f"unit-avail-{key}", active=key != "inactive")
             for key in ["off", "assigned", "done", "here", "withdrawn", "applied", "inactive", "later"]}
    start, end = period.end_dt, period.end_dt + timedelta(hours=1)
    for key, begin, finish in [("off", start - timedelta(hours=2), start + timedelta(minutes=30)),
                               ("inactive", start, end), ("later", end, end + timedelta(hours=1))]:
        conn.execute(text("INSERT INTO unavailable (user_id, start_dt, end_dt) VALUES (:u, :s, :e)"),
                     {"u": users[key], "s": begin, "e": finish})
    for key, task, status, withdrawn in [("assigned", theirs, "Selected", False), ("done", theirs, "Completed", False),
                                         ("here", mine, "Selected", False), ("withdrawn", theirs, "Withdrawn", True),
                                         ("applied", theirs, "Applied", False)]:
        conn.execute(text("INSERT INTO assignment (user_id, task_set_id, status, withdrawn_dt) "
                          "VALUES (:u, :t, :s, CASE WHEN :w THEN LOCALTIMESTAMP END)"),
                     {"u": users[key], "t": task, "s": status, "w": withdrawn})
    keys = {v: k for k, v in users.items()}
    busy = {(keys[row["user_id"]], row["reason"]) for row in period_availability(conn, period.id)["busy"]
            if row["user_id"] in keys}
    # 端がちょうど接するだけの非番（later）と、辞退・応募しただけ・無効の人は入らない
    assert busy == {("off", "unavailable"), ("assigned", "assigned"), ("done", "assigned")}

