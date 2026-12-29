"""抽選の結果（app/routers/results.py）。期間・抽選・任務は conftest.py の raffle_world"""
import pytest
from fastapi import HTTPException

from app.draw import draw_order, draw_raffle
from app.routers.results import list_drawn_raffles, raffle_results


def task_of(results, raffle_world, key):
    (task,) = [task for task in results["tasks"] if task["id"] == raffle_world.tasks[key]]
    return task


def test_results_show_every_applicant_ranked_by_score(conn, raffle_world):
    w = raffle_world
    for user in range(4):
        w.apply(user, "A")
    draw_raffle(conn, w.raffles["first"])
    results = raffle_results(conn, w.raffles["first"])
    assert (results["period_name"], results["number"], results["is_demo"]) == ("unit-抽選の期間", 1, False)
    assert results["drand_url"] == f"https://api.drand.sh/{results['chain_hash']}/public/1000000"
    assert results["randomness"] == w.randomness
    # 任務は、抽選と同じ順（始まる順）
    assert [task["id"] for task in results["tasks"]] == [w.tasks[key] for key in "ABC"]
    task = task_of(results, w, "A")
    order = draw_order(w.randomness, w.tasks["A"], w.users[:4])
    assert [entry["user_id"] for entry in task["entries"]] == order
    assert [entry["rank"] for entry in task["entries"]] == [1, 2, 3, 4]
    assert [entry["result"] for entry in task["entries"]] == ["selected", "selected", "rejected", "rejected"]
    first = task["entries"][0]
    assert first["name"].startswith("抽選") and first["text"] == f"{w.randomness}:{w.tasks['A']}:{order[0]}"
    assert len(first["hash"]) == 13 and 0 < first["u"] < 1
    assert (task["seats"], task["manpower_need"], task["disqualified"]) == (2, 2, [])


def test_disqualified_applicants_are_listed_with_the_reason(conn, raffle_world):
    w = raffle_world
    w.apply(0, "A")
    w.apply(0, "B")
    w.apply(1, "B")
    draw_raffle(conn, w.raffles["first"])
    task = task_of(raffle_results(conn, w.raffles["first"]), w, "B")
    assert [entry["user_id"] for entry in task["entries"]] == [w.users[1]]
    (out,) = task["disqualified"]
    assert out["user_id"] == w.users[0]
    assert out["reason"].startswith("unit-抽選の任務（") and out["reason"].endswith("の担当と重なるため")


def test_seats_leave_out_those_won_in_earlier_raffles(conn, raffle_world):
    w = raffle_world
    w.apply(0, "A")
    draw_raffle(conn, w.raffles["first"])
    w.apply(1, "A", raffle="second")
    draw_raffle(conn, w.raffles["second"])
    task = task_of(raffle_results(conn, w.raffles["second"]), w, "A")
    assert (task["manpower_need"], task["seats"]) == (2, 1)


def test_drawn_raffles_are_listed_newest_first(conn, raffle_world):
    w = raffle_world
    draw_raffle(conn, w.raffles["first"])
    draw_raffle(conn, w.raffles["second"])
    ours = [row for row in list_drawn_raffles(conn) if row["period_id"] == w.period]
    assert [(row["id"], row["number"]) for row in ours] == [(w.raffles["second"], 2), (w.raffles["first"], 1)]


@pytest.mark.parametrize("raffle, status, message", [("open", 409, "まだ出ていません"), (None, 404, "見つかりません")])
def test_results_need_a_drawn_raffle(conn, raffle_world, raffle, status, message):
    with pytest.raises(HTTPException) as error:
        raffle_results(conn, raffle_world.raffles[raffle] if raffle else 0)
    assert error.value.status_code == status and message in error.value.detail
