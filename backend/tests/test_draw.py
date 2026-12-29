"""抽選（app/draw.py と、それを動かす app/jobs.py の draw_raffles）。期間・抽選・任務は conftest.py の raffle_world"""
import logging
import math
from contextlib import nullcontext
from datetime import timedelta

import pytest
from sqlalchemy import text

from app.draw import draw_order, draw_raffle, due_raffles, lottery_ticket
from app.jobs import draw_raffles
from app.routers.applications import withdraw


def drawn_dt(conn, raffle_id):
    return conn.execute(text("SELECT drawn_dt FROM raffle WHERE id = :id"), {"id": raffle_id}).scalar()


# --- くじ ---

def test_ticket_matches_the_example_in_the_docs(raffle_world):
    """docs/database.md の「当選者の決め方」の例（ラウンド 1000000、task_set 7、user_id 3・5・8・12）"""
    ticket = lottery_ticket(raffle_world.randomness, 7, 3)
    assert ticket["text"] == f"{raffle_world.randomness}:7:3"
    assert ticket["hash"] == "4e259bc5fd657"
    assert ticket["u"] == pytest.approx(0.305261, abs=1e-6)
    assert ticket["score"] == ticket["u"]  # weight が 1 なら、点数は u そのもの
    assert draw_order(raffle_world.randomness, 7, [3, 5, 8, 12]) == [5, 3, 12, 8]


def test_weight_keeps_the_score_between_0_and_1(raffle_world):
    """重み付き抽選（まだ使っていない）: 点数は u^(1/weight)。weight が大きいほど点数が上がる"""
    plain = lottery_ticket(raffle_world.randomness, 7, 3)
    heavy = lottery_ticket(raffle_world.randomness, 7, 3, weight=2)
    assert heavy["score"] == pytest.approx(math.sqrt(plain["u"]))
    assert plain["score"] < heavy["score"] < 1


def test_ticket_does_not_depend_on_other_applicants(raffle_world):
    """くじは本人・任務・乱数だけで決まる。ほかの人が外れても、残った人の順番は変わらない"""
    order = draw_order(raffle_world.randomness, 7, [3, 5, 8, 12])
    assert draw_order(raffle_world.randomness, 7, [3, 8, 12]) == [user for user in order if user != 5]


# --- 当選者を決める ---

def test_highest_scores_win_the_open_seats(conn, raffle_world):
    w = raffle_world
    for user in range(4):
        w.apply(user, "A")  # A は 2 人
    result = draw_raffle(conn, w.raffles["first"])
    winners = draw_order(w.randomness, w.tasks["A"], w.users[:4])[:2]
    statuses = {w.users[user]: w.status(user, "A") for user in range(4)}
    assert {user for user, status in statuses.items() if status == "Selected"} == set(winners)
    assert sorted(statuses.values()) == ["Rejected", "Rejected", "Selected", "Selected"]
    assert (result["selected"], result["rejected"], result["disqualified"]) == (2, 2, 0)
    assert (result["period_name"], result["number"]) == ("unit-抽選の期間", 1)
    assert drawn_dt(conn, w.raffles["first"]) == w.now


def test_seats_won_in_an_earlier_raffle_are_not_drawn_again(conn, raffle_world):
    w = raffle_world
    w.apply(0, "A")  # first では 1 人だけ。2 人のうち 1 人が決まる
    draw_raffle(conn, w.raffles["first"])
    for user in range(1, 4):
        w.apply(user, "A", raffle="second")
    draw_raffle(conn, w.raffles["second"])
    assert w.status(0, "A") == "Selected"
    assert sorted(w.status(user, "A", "second") for user in range(1, 4)) == ["Rejected", "Rejected", "Selected"]


def test_seat_freed_by_a_withdrawal_goes_to_the_open_raffle(conn, raffle_world):
    """前の抽選で当選した人が、受付中の抽選のあいだに辞退すると、空いた枠は、その抽選の応募者で埋まる"""
    w = raffle_world
    w.apply(0, "C")
    draw_raffle(conn, w.raffles["first"])
    draw_raffle(conn, w.raffles["second"])  # 応募なし。open に応募・辞退できるようになる
    (won,) = conn.execute(text("SELECT id FROM assignment WHERE user_id = :u AND status = 'Selected'"),
                          {"u": w.users[0]}).scalars()
    withdraw(conn, w.users[0], won)
    w.apply(1, "C", raffle="open")  # 満員だった任務に、辞退する人が出たときのために応募していた
    conn.execute(text("UPDATE raffle SET end_dt = :e WHERE id = :id"), {"e": w.now, "id": w.raffles["open"]})
    draw_raffle(conn, w.raffles["open"])
    assert (w.status(0, "C"), w.status(1, "C", "open")) == ("Withdrawn", "Selected")


def test_winner_is_taken_out_of_a_later_overlapping_task_in_the_same_raffle(conn, raffle_world):
    """A は B より先に処理する。A に当選した人は、B の抽選から外れ（Disqualified）、次の人が当選する"""
    w = raffle_world
    w.apply(0, "A")  # A の応募は 1 人だけなので、当選する
    w.apply(0, "B")
    w.apply(1, "B")
    result = draw_raffle(conn, w.raffles["first"])
    assert (w.status(0, "A"), w.status(0, "B"), w.status(1, "B")) == ("Selected", "Disqualified", "Selected")
    assert result["disqualified"] == 1


def test_winner_is_taken_out_of_overlapping_applications_in_other_raffles(conn, raffle_world):
    """ほかの期間の受付中の抽選への応募も、時間が重なれば外す。重ならない応募はそのまま"""
    w = raffle_world
    other_period = w.insert("INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-別の期間', :s, :e)",
                            s=w.now - timedelta(days=1), e=w.now + timedelta(days=1))
    other_raffle = w.insert("INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (:p, :s, :e)",
                            p=other_period, s=w.now - timedelta(hours=1), e=w.now + timedelta(hours=1))
    a_start, a_end = conn.execute(text("SELECT start_dt, end_dt FROM task_set WHERE id = :id"), {"id": w.tasks["A"]}).one()
    overlapping, separate = (
        w.insert("INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) VALUES (:t, :p, 1, :s, :e)",
                 t=w.task_type, p=other_period, s=start, e=end)
        for start, end in [(a_start + timedelta(minutes=10), a_end + timedelta(minutes=10)), (a_end, a_end + timedelta(hours=1))])
    rows = [w.insert("INSERT INTO assignment (user_id, task_set_id, raffle_id, status) VALUES (:u, :t, :r, 'Applied')",
                     u=w.users[0], t=task, r=other_raffle) for task in (overlapping, separate)]
    w.apply(0, "A")
    draw_raffle(conn, w.raffles["first"])
    statuses = [conn.execute(text("SELECT status FROM assignment WHERE id = :id"), {"id": row}).scalar() for row in rows]
    assert statuses == ["Disqualified", "Applied"]  # 端が接するだけの任務は外さない


def test_applicant_who_already_holds_an_overlapping_task_is_left_out(conn, raffle_world):
    """前の抽選や強制割り当てで、時間が重なる任務の担当がもう決まっている応募者は、抽選に出さない"""
    w = raffle_world
    w.apply(0, "B", raffle=None, status="Selected")  # B の担当（強制割り当て）。A と重なる
    w.apply(0, "A")
    w.apply(1, "A")
    draw_raffle(conn, w.raffles["first"])
    assert (w.status(0, "A"), w.status(1, "A")) == ("Disqualified", "Selected")


def test_inactive_applicants_are_drawn_like_everyone_else(conn, raffle_world):
    w = raffle_world
    w.apply(0, "C")
    conn.execute(text("UPDATE users SET is_active = false WHERE id = :id"), {"id": w.users[0]})
    draw_raffle(conn, w.raffles["first"])
    assert w.status(0, "C") == "Selected"


def test_raffle_without_applicants_still_gets_its_result(conn, raffle_world):
    result = draw_raffle(conn, raffle_world.raffles["first"])
    assert (result["selected"], result["rejected"], result["disqualified"]) == (0, 0, 0)
    assert drawn_dt(conn, raffle_world.raffles["first"]) is not None


def test_raffle_is_drawn_only_once(conn, raffle_world):
    w = raffle_world
    w.apply(0, "A")
    draw_raffle(conn, w.raffles["first"])
    w.apply(1, "A")  # あとから入った行（ふつうはできない）は、2 回目の抽選がないので Applied のまま
    assert draw_raffle(conn, w.raffles["first"]) is None
    assert w.status(1, "A") == "Applied"


# --- 結果を出せる抽選 ---

def test_raffle_waits_for_its_end_its_randomness_and_the_previous_result(conn, raffle_world):
    w = raffle_world
    due = set(due_raffles(conn))
    assert w.raffles["first"] in due
    assert w.raffles["second"] not in due and draw_raffle(conn, w.raffles["second"]) is None  # first の結果がまだ
    assert w.raffles["open"] not in due and draw_raffle(conn, w.raffles["open"]) is None  # 受付中
    draw_raffle(conn, w.raffles["first"])
    assert w.raffles["second"] in set(due_raffles(conn))
    # 乱数をまだ取得していない抽選は待つ
    conn.execute(text("UPDATE rand_source SET randomness = NULL, signature = NULL, previous_signature = NULL "
                      "WHERE id = (SELECT rand_source_id FROM raffle WHERE id = :id)"), {"id": w.raffles["second"]})
    assert w.raffles["second"] not in set(due_raffles(conn))
    assert draw_raffle(conn, w.raffles["second"]) is None


def test_job_draws_raffles_one_after_another(conn, raffle_world, caplog):
    """first の結果が出ると second も出せるようになるので、1 回の処理で両方出す"""
    w = raffle_world
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    w.apply(0, "A")
    w.apply(1, "A", raffle="second")
    draw_raffles(begin=lambda: nullcontext(conn))
    assert drawn_dt(conn, w.raffles["first"]) and drawn_dt(conn, w.raffles["second"])
    assert drawn_dt(conn, w.raffles["open"]) is None
    assert "unit-抽選の期間 の抽選 2" in caplog.text
