"""期間の終わりの強制割り当て（app/forced.py と、それを動かす app/jobs.py の force_periods、結果の API）"""
import logging
import random
from contextlib import nullcontext
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import text

import app.forced as forced
from app.forced import (
    InputsChanged, Task, backup_plan, decide, due_periods, force_period, overlaps, pair_ticket, prepare, rank, save, solve,
    spread,
)
from app.jobs import JOBS, draw_raffles, force_periods
from app.routers.periods import list_periods
from app.routers.results import forced_results, list_forced_periods
from test_schema import DRAND_CHAIN, DRAND_ROUND

BASE = datetime(2030, 1, 10, 9, 0)


def task(task_id, start_minutes, end_minutes, points, seats=1):
    """BASE（9:00）から何分後に始まり、何分後に終わるか"""
    return Task(task_id, BASE + timedelta(minutes=start_minutes), BASE + timedelta(minutes=end_minutes), points, seats)


def run(tasks, points, blocked=(), weights=None):
    """solve を、割り当てられない組（blocked）を除いて動かす。くじの数を指定しなければ、本物と同じ計算で作る"""
    candidates = [(t.id, user) for t in tasks for user in points if (t.id, user) not in set(blocked)]
    if weights is None:
        weights = {pair: pair_ticket(DRAND_ROUND["randomness"], 1, *pair)["weight"] for pair in candidates}
    return solve(tasks, points, candidates, weights)


# --- くじ ---

def test_pair_ticket_uses_the_period_task_and_user():
    ticket = pair_ticket(DRAND_ROUND["randomness"], 7, 12, 3)
    assert ticket["text"] == f"{DRAND_ROUND['randomness']}:forced:7:12:3"
    assert len(ticket["hash"]) == 8 and ticket["weight"] == int(ticket["hash"], 16)
    assert ticket["weight"] != pair_ticket(DRAND_ROUND["randomness"], 7, 3, 12)["weight"]


# --- 決め方（データベースなし） ---

def test_someone_free_only_for_one_task_gets_that_task():
    """非番で 1 つの任務にしか出られない人も、その任務を担当する（ポイントの少ない順に 1 つずつ決めると、
    いちばん軽い任務だけになる例）。Alice（0 pt）は両方、Bob（1 pt）は 9:00 だけ（13:00 は非番）、Carol（5 pt）は両方に出られる"""
    tasks = [task(1, 0, 60, 10), task(2, 240, 300, 10)]
    result = run(tasks, {1: 0, 2: 1, 3: 5}, blocked=[(2, 2)])
    assert result == {"filled": 2, "spread": 10 ** 2 + 11 ** 2 + 5 ** 2, "chosen": {(1, 2), (2, 1)}, "proven": True,
                      "backup": False}


def test_filling_every_seat_comes_before_fewest_points():
    """時間が重なる 2 つの任務。Alice（0 pt）が 9:00 を取ると、9:30 に出られる人がいなくなる"""
    tasks = [task(1, 0, 60, 2), task(2, 30, 90, 2)]
    assert run(tasks, {1: 0, 2: 5}, blocked=[(2, 2)])["chosen"] == {(1, 2), (2, 1)}


def test_tasks_that_only_touch_can_go_to_the_same_person():
    tasks = [task(1, 0, 60, 2), task(2, 60, 120, 2)]  # 9:00〜10:00 と 10:00〜11:00
    assert run(tasks, {1: 0, 2: 50})["chosen"] == {(1, 1), (2, 1)}


def test_overlapping_tasks_never_go_to_the_same_person():
    """1 人しかいないので、重なる 2 つ目の任務は埋まらない"""
    tasks = [task(1, 0, 60, 2), task(2, 30, 90, 2)]
    result = run(tasks, {1: 0}, blocked=[])
    assert result["filled"] == 1 and len(result["chosen"]) == 1


def test_weights_break_ties():
    """同じポイントの 2 人と、同じポイントの 2 つの任務。どちらの分け方も同じくらいよいので、くじの数の合計の小さいほう"""
    tasks = [task(1, 0, 60, 2), task(2, 240, 300, 2)]
    light = {(1, 1): 1, (2, 2): 1, (1, 2): 5, (2, 1): 5}
    assert run(tasks, {1: 0, 2: 0}, weights=light)["chosen"] == {(1, 1), (2, 2)}
    heavy = {pair: 6 - weight for pair, weight in light.items()}
    assert run(tasks, {1: 0, 2: 0}, weights=heavy)["chosen"] == {(1, 2), (2, 1)}


def test_weights_never_beat_evenness():
    """くじの数は、同じくらいよい割り当ての中から選ぶときだけ使う。ポイントの多い人のくじの数がどれだけ小さくても、選ばない"""
    tasks = [task(1, 0, 60, 3)]
    assert run(tasks, {1: 0, 2: 4}, weights={(1, 1): 2 ** 32 - 1, (1, 2): 0})["chosen"] == {(1, 1)}


def test_nobody_can_take_the_seats():
    tasks = [task(1, 0, 60, 3, seats=2)]
    assert run(tasks, {1: 0, 2: 1}, blocked=[(1, 1), (1, 2)]) == {
        "filled": 0, "spread": 0 + 1, "chosen": set(), "proven": True, "backup": False}


# --- 予備の割り当て（backup_plan） ---

def backup(tasks, points, blocked=(), weights=None):
    candidates = [(t.id, user) for t in tasks for user in points if (t.id, user) not in set(blocked)]
    if weights is None:
        weights = {pair: pair_ticket(DRAND_ROUND["randomness"], 1, *pair)["weight"] for pair in candidates}
    return backup_plan(tasks, points, candidates, weights)


def test_backup_fills_the_task_with_the_fewest_spare_people_first():
    """9:30 の任務は Alice しか出られない（余裕 0）ので、先に Alice。9:00 は残った Bob。
    始まる順に決めると、9:00 が Alice（0 pt）になり、9:30 が埋まらない"""
    tasks = [task(1, 0, 60, 2), task(2, 30, 90, 2)]
    assert backup(tasks, {1: 0, 2: 5}, blocked=[(2, 2)]) == {(1, 2), (2, 1)}


def test_backup_breaks_ties_by_start_time_then_weights():
    """余裕が同じ任務は、始まりの早い順。ポイントが同じ人は、くじの数の小さい人"""
    tasks = [task(1, 0, 60, 2), task(2, 240, 300, 2)]
    light_for_bob = {(1, 1): 5, (1, 2): 1, (2, 1): 5, (2, 2): 1}
    assert backup(tasks, {1: 0, 2: 0}, weights=light_for_bob) == {(1, 2), (2, 1)}
    light_for_alice = {pair: 6 - weight for pair, weight in light_for_bob.items()}
    assert backup(tasks, {1: 0, 2: 0}, weights=light_for_alice) == {(1, 1), (2, 2)}


def test_solver_is_more_even_than_the_backup():
    """Alice 0 pt、Bob 1 pt、Carol 1 pt。9:00 の任務（1 pt）は Bob が非番、13:00 の任務（2 pt）は誰でも。
    予備は、余裕の少ない 9:00 を先に Alice にするので、13:00 が 1 pt の誰かに行き、2 乗の合計が 9 + 1 + 1 = 11。
    ソルバーは 13:00 を Alice、9:00 を Carol にして 4 + 1 + 4 = 9"""
    tasks = [task(1, 0, 60, 1), task(2, 240, 300, 2)]
    points = {1: 0, 2: 1, 3: 1}
    assert spread(points, tasks, backup(tasks, points, blocked=[(1, 2)])) == 11
    result = run(tasks, points, blocked=[(1, 2)])
    assert (result["chosen"], result["spread"], result["backup"]) == ({(2, 1), (1, 3)}, 9, False)


def shifts_example():
    """予備が、埋められる枠を残してしまう例。1 人 1 枠、どれも 1 pt。
    早番 9:00〜11:00、中番 2 つ 10:00〜12:00、遅番 11:00〜13:00。Alice（0 pt）は 12:00〜13:00、Bob（0 pt）は 9:00〜10:00 が非番、
    Carol（1 pt）は 1 日空いている。全部埋めるには、Carol が早番と遅番（続けて出られる）、Alice と Bob が中番"""
    tasks = [task(1, 0, 120, 1), task(2, 60, 180, 1), task(3, 60, 180, 1), task(4, 120, 240, 1)]
    return tasks, {1: 0, 2: 0, 3: 1}, [(4, 1), (1, 2)]


def test_solver_fills_seats_the_backup_leaves_empty():
    """予備は、余裕の少ない早番を先に、ポイントの少ない Alice にする。Alice は中番に出られなくなり、3 枠しか埋まらない"""
    tasks, points, blocked = shifts_example()
    assert backup(tasks, points, blocked) == {(1, 1), (2, 2), (3, 3)}
    result = run(tasks, points, blocked)
    assert result["filled"] == 4 and {(1, 3), (4, 3)} <= result["chosen"]


@pytest.fixture
def solver_gives_up_after(monkeypatch):
    """ソルバーが、何回目かの計算から、時間内に何も見つけられなかったことにする"""
    def give_up_after(count):
        calls = []
        real = forced.cp_model.CpSolver.Solve

        def solve_until(self, model, *args, **kwargs):
            calls.append(1)
            return real(self, model, *args, **kwargs) if len(calls) <= count else forced.cp_model.UNKNOWN

        monkeypatch.setattr(forced.cp_model.CpSolver, "Solve", solve_until)
        return calls
    return give_up_after


def test_when_time_runs_out_the_best_answer_so_far_is_used(solver_gives_up_after):
    """2 と 3 が時間内に終わらなくても、1 の答え（4 枠）を使う。予備（3 枠）よりよいので、予備は使わない"""
    calls = solver_gives_up_after(1)
    result = run(*shifts_example())
    assert (result["filled"], result["proven"], result["backup"], len(calls)) == (4, False, False, 3)


def test_when_nothing_is_found_at_all_the_backup_is_used(solver_gives_up_after):
    calls = solver_gives_up_after(0)
    tasks, points, blocked = shifts_example()
    result = run(tasks, points, blocked)
    assert result["chosen"] == backup(tasks, points, blocked)
    assert (result["filled"], result["proven"], result["backup"], len(calls)) == (3, False, True, 3)


def test_backup_is_kept_when_the_solver_finds_something_worse(monkeypatch):
    """時間切れのとき、ソルバーの答えが予備より悪ければ、予備を使う（ここでは、ソルバーが「誰も割り当てない」を返したことにする）"""
    monkeypatch.setattr(forced, "_solve", lambda model, x, previous: (set(), False))
    tasks, points, blocked = shifts_example()
    result = run(tasks, points, blocked)
    assert (result["chosen"], result["proven"], result["backup"]) == (backup(tasks, points, blocked), False, True)


def valid(tasks, blocked, chosen):
    """枠の数より多く割り当てず、割り当てられない組を使わず、1 人に時間が重なる任務を 2 つ割り当てていないか"""
    by_id = {t.id: t for t in tasks}
    return (not set(chosen) & set(blocked)
            and all(sum(1 for task_id, _ in chosen if task_id == t.id) <= t.seats for t in tasks)
            and not any(a != b and u == v and overlaps(by_id[a], by_id[b]) for a, u in chosen for b, v in chosen))


def brute_force(tasks, points, blocked, weights):
    """solve と同じ答えを、すべての割り当てを調べて求める（ソルバーを使わない）。小さい問題だけ。
    いちばんよいものが 1 つに決まることも確かめる"""
    pairs = [(t.id, user) for t in tasks for user in points if (t.id, user) not in blocked]
    ranked = []
    for mask in range(1 << len(pairs)):
        chosen = frozenset(pairs[i] for i in range(len(pairs)) if mask >> i & 1)
        if valid(tasks, blocked, chosen):
            ranked.append((rank(points, tasks, weights, chosen), chosen))
    ranked.sort(key=lambda row: row[0])
    assert len(ranked) == 1 or ranked[0][0] != ranked[1][0]
    return set(ranked[0][1])


@pytest.mark.parametrize("seed", range(12))
def test_solve_matches_checking_every_possible_assignment(seed):
    """小さい問題をたくさん作り、すべての割り当てを調べた答えと同じになることを確かめる。予備の割り当ても調べる"""
    rnd = random.Random(seed)
    tasks = sorted((task(i, start := 30 * rnd.randrange(0, 5), start + 30 * rnd.randrange(1, 4),
                         rnd.randrange(1, 4), rnd.randrange(1, 3)) for i in range(1, 4)),
                   key=lambda t: (t.start_dt, t.id))
    points = {user: rnd.randrange(0, 5) for user in range(1, 5)}
    blocked = {(t.id, user) for t in tasks for user in points if rnd.random() < 0.25}
    weights = {(t.id, user): rnd.randrange(2 ** 32) for t in tasks for user in points}
    assert run(tasks, points, blocked, weights)["chosen"] == brute_force(tasks, points, blocked, weights)
    assert valid(tasks, blocked, backup(tasks, points, blocked, weights))  # 予備も、守ることは守る


def test_huge_points_do_not_break_the_solver():
    """ポイントが task_points の上限（2147483647）の人がいても解ける（2 乗そのものを使うと、ソルバーの整数からあふれて
    MODEL_INVALID になっていた）。枠を埋めるのが先なので、その人にも割り当てる"""
    result = run([task(1, 0, 60, 2, seats=2)], {1: 2**31 - 1, 2: 0})
    assert (result["chosen"], result["proven"], result["backup"]) == ({(1, 1), (1, 2)}, True, False)
    assert result["spread"] == (2**31 - 1 + 2) ** 2 + 2 ** 2


@pytest.mark.parametrize("seed", range(6))
def test_solve_matches_checking_every_assignment_with_points_near_the_limits(seed):
    """ポイントが INTEGER の上限・下限の人や、マイナスの人がいても、すべての割り当てを調べた答えと同じになる"""
    rnd = random.Random(seed)
    tasks = sorted((task(i, start := 30 * rnd.randrange(0, 5), start + 30 * rnd.randrange(1, 4),
                         rnd.randrange(1, 4), rnd.randrange(1, 3)) for i in range(1, 4)),
                   key=lambda t: (t.start_dt, t.id))
    points = {1: 2**31 - 1, 2: -2**31, 3: rnd.randrange(-5, 5), 4: rnd.randrange(-5, 5)}
    blocked = {(t.id, user) for t in tasks for user in points if rnd.random() < 0.25}
    weights = {(t.id, user): rnd.randrange(2 ** 32) for t in tasks for user in points}
    result = run(tasks, points, blocked, weights)
    assert result["proven"] and result["chosen"] == brute_force(tasks, points, blocked, weights)


def test_answer_does_not_depend_on_the_number_of_solver_threads(monkeypatch):
    rnd = random.Random(99)
    tasks = sorted((task(i, start := 30 * rnd.randrange(0, 10), start + 30 * rnd.randrange(1, 5),
                         rnd.choice([1, 2, 3, 5]), rnd.randrange(1, 3)) for i in range(1, 7)),
                   key=lambda t: (t.start_dt, t.id))
    points = {user: rnd.randrange(0, 8) for user in range(1, 9)}
    blocked = {(t.id, user) for t in tasks for user in points if rnd.random() < 0.3}
    answers = []
    for workers in (1, 4):
        monkeypatch.setattr(forced, "SOLVE_WORKERS", workers)
        answers.append(run(tasks, points, blocked))
    assert answers[0] == answers[1]


# --- データベース ---

@pytest.fixture
def forced_world(conn):
    """終わった期間（乱数あり、抽選なし）と、一般ユーザー 3 人（ポイント 0・1・5）。
    ほかのユーザーは、このテストの中だけ無効にする（強制割り当ては、有効な一般ユーザー全員から選ぶため）。
    ほかの期間も、このテストの中だけ強制割り当てを終えたことにする（force_periods に処理させない）"""
    def insert(sql, **params):
        return conn.execute(text(sql + " RETURNING id"), params).scalar()

    def rand_source():
        return insert("INSERT INTO rand_source (chain_hash, round_number, avail_dt, randomness, signature, previous_signature) "
                      "VALUES (:c, 1000000, '2021-07-05 05:37', :randomness, :signature, :previous_signature)",
                      c=DRAND_CHAIN, **DRAND_ROUND)

    now = conn.execute(text("SELECT app_now()")).scalar()
    conn.execute(text("UPDATE users SET is_active = false WHERE role = 'user'"))
    conn.execute(text("UPDATE period SET forced_dt = app_now() WHERE forced_dt IS NULL AND rand_source_id IS NOT NULL"))
    users = [insert("INSERT INTO users (login_id, name, task_points) VALUES (:l, :n, :p)",
                    l=f"unit-forced-{i}", n=name, p=points)
             for i, (name, points) in enumerate([("Alice", 0), ("Bob", 1), ("Carol", 5)])]
    ten = insert("INSERT INTO task_type (name, points) VALUES ('unit-強制の任務', 10)")
    period = insert("INSERT INTO period (name, start_dt, end_dt, rand_source_id) VALUES ('unit-強制の期間', :s, :e, :r)",
                    s=now - timedelta(days=3), e=now - timedelta(hours=1), r=rand_source())
    base = (now + timedelta(days=2)).replace(hour=9, minute=0, second=0, microsecond=0)

    def add_task(start_hours, end_hours, need=1, period_id=period, type_id=ten):
        return insert("INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) VALUES (:t, :p, :n, :s, :e)",
                      t=type_id, p=period_id, n=need, s=base + timedelta(hours=start_hours), e=base + timedelta(hours=end_hours))

    def unavailable(user, start_hours, end_hours):
        insert("INSERT INTO unavailable (user_id, start_dt, end_dt) VALUES (:u, :s, :e)",
               u=users[user], s=base + timedelta(hours=start_hours), e=base + timedelta(hours=end_hours))

    def rows(sql, **params):
        return conn.execute(text(sql), {"p": period, **params}).all()

    return SimpleNamespace(now=now, users=users, period=period, base=base, insert=insert, rand_source=rand_source,
                           add_task=add_task, unavailable=unavailable, rows=rows, task_type=ten)


def assignments(w):
    return set(w.rows("SELECT a.task_set_id, a.user_id, a.status FROM assignment a JOIN task_set s ON s.id = a.task_set_id "
                      "WHERE s.period_id = :p AND a.raffle_id IS NULL"))


def capsule(w):
    return {row.user_id: (row.points, row.pending_points) for row in w.rows(
        "SELECT user_id, points, pending_points FROM deadline_time_capsule WHERE period_id = :p")}


def test_force_period_saves_the_assignments_and_everyones_points(conn, forced_world):
    w = forced_world
    alice, bob, carol = w.users
    first, second = w.add_task(0, 1), w.add_task(4, 5)
    w.unavailable(1, 3, 6)  # Bob は 2 つ目の任務の時間に非番
    # Carol には、当選したがまだ完了していない任務（10 pt）が、ほかの期間にある
    other_period = w.insert("INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-ほかの期間', :s, :e)",
                            s=w.now - timedelta(days=3), e=w.now + timedelta(days=1))
    w.insert("INSERT INTO assignment (user_id, task_set_id, status) VALUES (:u, :t, 'Selected')",
             u=carol, t=w.add_task(24, 25, period_id=other_period))
    summary = force_period(conn, w.period)
    assert summary == {"period_name": "unit-強制の期間", "assigned": 2, "unfilled": 0, "disqualified": 0, "proven": True,
                       "backup": False}
    # Alice（0 pt）を 9:00 にすると、13:00 に出られるのは Carol（15 pt）だけ。Bob を 9:00、Alice を 13:00 にするほうが平ら
    assert assignments(w) == {(first, bob, "Selected"), (second, alice, "Selected")}
    # そのときのポイント（確定、未完了）を、有効な一般ユーザー全員の分残す
    assert capsule(w) == {alice: (0, 0), bob: (1, 0), carol: (5, 10)}
    assert w.rows("SELECT forced_dt FROM period WHERE id = :p")[0].forced_dt == w.now
    assert force_period(conn, w.period) is None  # 2 回は処理しない


def test_people_who_already_hold_a_task_are_left_out_but_withdrawn_winners_can_come_back(conn, forced_world):
    w = forced_world
    alice, bob, carol = w.users
    raffle = w.insert("INSERT INTO raffle (period_id, start_dt, end_dt, rand_source_id, drawn_dt) "
                      "VALUES (:p, :s, :e, :r, :e)", p=w.period, s=w.now - timedelta(days=3),
                      e=w.now - timedelta(days=2), r=w.rand_source())
    target = w.add_task(0, 1, need=3)
    for user, status in [(alice, "Selected"), (carol, "Withdrawn")]:
        w.insert("INSERT INTO assignment (user_id, task_set_id, raffle_id, status) VALUES (:u, :t, :r, :s)",
                 u=user, t=target, r=raffle, s=status)
    # Bob は、ほかの期間で、時間が重なる任務の担当がある
    other_period = w.insert("INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-ほかの期間', :s, :e)",
                            s=w.now - timedelta(days=3), e=w.now + timedelta(days=1))
    w.insert("INSERT INTO assignment (user_id, task_set_id, status) VALUES (:u, :t, 'Selected')",
             u=bob, t=w.add_task(0.5, 1.5, period_id=other_period))
    assert prepare(conn, w.period).blocked == {(target, alice), (target, bob)}
    force_period(conn, w.period)
    assert assignments(w) == {(target, carol, "Selected")}


def test_forced_pick_takes_out_overlapping_applications_elsewhere(conn, forced_world):
    w = forced_world
    alice = w.users[0]
    for user in w.users[1:]:
        w.unavailable(w.users.index(user), 0, 2)
    target = w.add_task(0, 1)
    other_period = w.insert("INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-受付中の期間', :s, :e)",
                            s=w.now - timedelta(days=1), e=w.now + timedelta(days=1))
    open_raffle = w.insert("INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (:p, :s, :e)",
                           p=other_period, s=w.now - timedelta(hours=1), e=w.now + timedelta(hours=1))
    applied = w.insert("INSERT INTO assignment (user_id, task_set_id, raffle_id, status) VALUES (:u, :t, :r, 'Applied')",
                       u=alice, t=w.add_task(0.5, 1.5, period_id=other_period), r=open_raffle)
    assert force_period(conn, w.period)["disqualified"] == 1
    assert assignments(w) == {(target, alice, "Selected")}
    assert conn.execute(text("SELECT status FROM assignment WHERE id = :id"), {"id": applied}).scalar() == "Disqualified"


def test_only_active_regular_users_are_considered(conn, forced_world):
    w = forced_world
    w.add_task(0, 1)
    conn.execute(text("UPDATE users SET is_active = false WHERE id = :id"), {"id": w.users[0]})
    w.insert("INSERT INTO users (login_id, name, role) VALUES ('unit-forced-admin', '管理者', 'admin')")
    force_period(conn, w.period)
    assert set(capsule(w)) == set(w.users[1:])
    assert {user for _, user, _ in assignments(w)} == {w.users[1]}


def test_seats_left_unfilled_when_nobody_can_take_them(conn, forced_world):
    w = forced_world
    w.add_task(0, 1, need=4)  # 3 人しかいない
    assert force_period(conn, w.period) == {"period_name": "unit-強制の期間", "assigned": 3, "unfilled": 1,
                                            "disqualified": 0, "proven": True, "backup": False}


def test_period_filled_by_raffles_is_marked_done(conn, forced_world):
    w = forced_world
    raffle = w.insert("INSERT INTO raffle (period_id, start_dt, end_dt, rand_source_id, drawn_dt) "
                      "VALUES (:p, :s, :e, :r, :e)", p=w.period, s=w.now - timedelta(days=3),
                      e=w.now - timedelta(days=2), r=w.rand_source())
    task_set = w.add_task(0, 1)
    w.insert("INSERT INTO assignment (user_id, task_set_id, raffle_id, status) VALUES (:u, :t, :r, 'Selected')",
             u=w.users[2], t=task_set, r=raffle)
    assert force_period(conn, w.period) == {"period_name": "unit-強制の期間", "assigned": 0, "unfilled": 0,
                                            "disqualified": 0, "proven": True, "backup": False}
    assert w.rows("SELECT forced_dt FROM period WHERE id = :p")[0].forced_dt is not None
    assert not assignments(w) and set(capsule(w)) == set(w.users)  # ポイントは残す（結果のページで見せる）


@pytest.mark.parametrize("change", ["not_ended", "raffle_not_drawn", "no_randomness"])
def test_period_is_not_forced_before_it_is_due(conn, forced_world, change):
    w = forced_world
    w.add_task(0, 1)
    if change == "not_ended":
        conn.execute(text("UPDATE period SET end_dt = app_now() + interval '1 hour' WHERE id = :p"), {"p": w.period})
    elif change == "raffle_not_drawn":
        w.insert("INSERT INTO raffle (period_id, start_dt, end_dt, rand_source_id) VALUES (:p, :s, :e, :r)",
                 p=w.period, s=w.now - timedelta(days=3), e=w.now - timedelta(days=2), r=w.rand_source())
    else:
        empty = w.insert("INSERT INTO rand_source (chain_hash, round_number, avail_dt) VALUES (:c, 1, '2030-01-01')",
                         c=DRAND_CHAIN)
        conn.execute(text("UPDATE period SET rand_source_id = :r WHERE id = :p"), {"r": empty, "p": w.period})
    assert w.period not in due_periods(conn)
    assert force_period(conn, w.period) is None
    assert not assignments(w) and w.rows("SELECT forced_dt FROM period WHERE id = :p")[0].forced_dt is None


def test_save_refuses_when_something_changed_while_deciding(conn, forced_world):
    w = forced_world
    w.add_task(0, 1)
    inputs = prepare(conn, w.period)
    result = decide(inputs)
    w.unavailable(0, 0, 2)  # 計算しているあいだに、Alice が非番を登録した
    with pytest.raises(InputsChanged):
        save(conn, inputs, result)
    assert not assignments(w) and not capsule(w)


# --- 定期的に動かす処理 ---

def test_job_runs_after_the_raffles(conn, forced_world, caplog):
    assert JOBS.index(force_periods) == JOBS.index(draw_raffles) + 1
    w = forced_world
    w.add_task(0, 1)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        force_periods(begin=lambda: nullcontext(conn))
    assert len(assignments(w)) == 1
    assert "強制割り当てをしました（unit-強制の期間。割り当て 1 件、埋まらなかった枠 0 件、外した応募 0 件）" in caplog.text


def test_job_warns_when_the_answer_is_not_proven_to_be_the_best(conn, forced_world, monkeypatch, caplog):
    import app.jobs as jobs
    forced_world.add_task(0, 1)
    monkeypatch.setattr(jobs, "decide", lambda inputs: {**decide(inputs), "proven": False})
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        force_periods(begin=lambda: nullcontext(conn))
    assert len(assignments(forced_world)) == 1  # 保存はする
    assert "いちばんよい割り当てだとは確かめきれませんでした" in caplog.text


def test_job_warns_when_the_backup_is_used(conn, forced_world, monkeypatch, caplog):
    import app.jobs as jobs
    forced_world.add_task(0, 1)
    monkeypatch.setattr(jobs, "decide", lambda inputs: {**decide(inputs), "proven": False, "backup": True})
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        force_periods(begin=lambda: nullcontext(conn))
    assert len(assignments(forced_world)) == 1
    assert "予備の割り当て（余裕の少ない任務から順に埋める方法）よりよいものが見つかりませんでした" in caplog.text
    assert "いちばんよい割り当てだとは確かめきれませんでした" not in caplog.text


def test_job_recalculates_when_something_changed(conn, forced_world, monkeypatch, caplog):
    w = forced_world
    w.add_task(0, 1)
    calls = []
    original = forced.load_inputs

    def changing(conn_, period):
        """1 回目の保存のときだけ、計算のあいだに非番が登録されたことにする"""
        calls.append(period.id)
        if len(calls) == 2:
            w.unavailable(0, 0, 2)
        return original(conn_, period)

    monkeypatch.setattr(forced, "load_inputs", changing)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        force_periods(begin=lambda: nullcontext(conn))
    assert "計算し直します" in caplog.text
    alice, bob, _ = w.users
    assert {user for _, user, _ in assignments(w)} == {bob}  # Alice は非番になったので、次にポイントの少ない Bob


# --- 結果を見る ---

def test_results_show_tasks_and_everyones_points_before_and_after(conn, forced_world):
    w = forced_world
    alice, bob, carol = w.users
    first, second = w.add_task(0, 1), w.add_task(4, 5, need=2)
    w.unavailable(1, 3, 6)
    force_period(conn, w.period)
    # あとでポイントが変わっても、結果のページの「割り当ての前」は変わらない
    conn.execute(text("UPDATE users SET task_points = 100 WHERE id = :id"), {"id": carol})
    results = forced_results(conn, w.period)
    assert (results["name"], results["randomness"], results["is_demo"]) == ("unit-強制の期間", DRAND_ROUND["randomness"], False)
    assert results["drand_url"].endswith("/public/1000000")
    by_task = {task["id"]: task for task in results["tasks"]}
    assert (by_task[first]["seats"], by_task[first]["selected"], by_task[first]["unfilled"]) == (1, [bob], 0)
    # 2 つ目は 2 人募集。Bob は非番なので、Alice と Carol
    assert (by_task[second]["seats"], by_task[second]["selected"], by_task[second]["unfilled"]) == (
        2, sorted([alice, carol]), 0)
    people = [(p["user_id"], p["points"], p["pending_points"], p["points_before"], p["tasks"], p["points_after"])
              for p in results["people"]]
    assert people == [(alice, 0, 0, 0, [second], 10), (bob, 1, 0, 1, [first], 11), (carol, 5, 0, 5, [second], 15)]
    assert (results["filled"], results["seats"]) == (3, 3)
    assert (results["spread_before"], results["spread_after"]) == (0 + 1 + 25, 10 ** 2 + 11 ** 2 + 15 ** 2)
    assert [period["id"] for period in list_forced_periods(conn)].count(w.period) == 1
    # 管理者の「期間の管理」でも、強制割り当てを終えたことが分かる
    (listed,) = [period for period in list_periods(conn) if period["id"] == w.period]
    assert listed["forced_dt"] is not None and listed["has_randomness"]


@pytest.mark.parametrize("period, status, message", [
    (0, 404, "見つかりません"), ("open", 409, "まだ終わっていません"),
])
def test_results_need_a_forced_period(conn, forced_world, period, status, message):
    with pytest.raises(HTTPException) as error:
        forced_results(conn, forced_world.period if period == "open" else period)
    assert (error.value.status_code, message in error.value.detail) == (status, True)
