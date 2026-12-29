"""強制割り当ての結果のページ（マイページと管理者画面の「強制割り当ての結果」。frontend/results.js の createForcedResults）のテスト。
終わった期間をデータベースに直接作り、サーバーの定期的な処理（backend/app/jobs.py）が強制割り当てをするのを待ってから、画面を確かめる。

強制割り当ては、有効な一般ユーザー全員から選ぶ（ほかのテストで作ったユーザーも）。このテストのユーザーだけが選ばれるように、
ポイントをとても少なくしておき、終わったら無効にする（次からの強制割り当てに出てこないように）"""
import hashlib
import secrets
import time
import uuid
from datetime import timedelta

import pytest
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC

from test_admin import open_admin
from test_applications import open_applications
from test_demo_clock import clock_api, demo_clock_enabled
from test_periods import now_in_db, open_detail
from test_results import DRAND_CHAIN
from test_unavailable import user_id


def wait_for_forced(db, period, timeout=60):
    """強制割り当てが終わるまで待つ。デモモードなら時計の API で処理をすぐ動かす（そうでなければ 30 秒ごとに動く）"""
    if demo_clock_enabled():
        clock_api("POST", "/shift", {"seconds": 0})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if db.execute("SELECT forced_dt FROM period WHERE id = %s", (period,)).fetchone()["forced_dt"]:
            return
        time.sleep(0.5)
    pytest.fail("強制割り当てが終わりませんでした（バックエンドのログを見てください）")


@pytest.fixture
def forced(db, make_task, make_user):
    """終わった期間（抽選なし）。時間が重なる任務 A（9:00〜10:00）と B（9:30〜10:30）に 1 人ずつ。
    ユーザー 3 人のポイントは −1000・−990・−980（ほかのどのユーザーより少ない）。2 人目は A の時間に非番。
    A は 1 人目、B は（1 人目は A と重なるので）2 人目に割り当てられる"""
    # 前のテストが途中で止まって残ったユーザー（ポイントが 0 未満なのは、このテストのユーザーだけ）を無効にする
    db.execute("UPDATE users SET is_active = false WHERE login_id LIKE 'e2e-%' AND task_points < 0")
    now = now_in_db(db)
    signature = secrets.token_hex(96)
    source = db.execute(
        "INSERT INTO rand_source (chain_hash, round_number, avail_dt, randomness, signature, previous_signature, is_demo) "
        "VALUES (%s, 1, %s, %s, %s, %s, true) RETURNING id",
        (DRAND_CHAIN, now - timedelta(hours=1), hashlib.sha256(bytes.fromhex(signature)).hexdigest(), signature,
         secrets.token_hex(96)),
    ).fetchone()["id"]
    name = f"E2E 強制-{uuid.uuid4().hex[:6]}"
    # 乱数は最後につなぐ（つなぐまで、時間が来たら動く処理は、この期間を処理しない。ユーザーやポイントを用意している
    # 途中で強制割り当てが動くと、違う材料で割り当ててしまう）
    period = db.execute("INSERT INTO period (name, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING id",
                        (name, now - timedelta(days=3), now - timedelta(hours=1))).fetchone()["id"]
    task_type = make_task(points=2)
    # ほかのテストの任務と重ならないように、ずっと先にする
    base = (now + timedelta(days=300)).replace(hour=9, minute=0, second=0, microsecond=0)
    tasks = {
        key: db.execute(
            "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
            "VALUES (%s, %s, 1, %s, %s) RETURNING id", (task_type["id"], period, start, start + timedelta(hours=1)),
        ).fetchone()["id"]
        for key, start in {"A": base, "B": base + timedelta(minutes=30)}.items()
    }
    users = [make_user() for _ in range(3)]
    ids = [user_id(db, login_id) for login_id in users]
    for user, points in zip(ids, [-1000, -990, -980]):
        db.execute("UPDATE users SET task_points = %s WHERE id = %s", (points, user))
    db.execute("INSERT INTO unavailable (user_id, start_dt, end_dt) VALUES (%s, %s, %s)",
               (ids[1], base - timedelta(hours=1), base + timedelta(minutes=20)))
    db.execute("UPDATE period SET rand_source_id = %s WHERE id = %s", (source, period))
    wait_for_forced(db, period)
    names = {user: db.execute("SELECT name FROM users WHERE id = %s", (user,)).fetchone()["name"] for user in ids}
    yield {"name": name, "period": period, "tasks": tasks, "users": users, "ids": ids, "names": names}
    db.execute("UPDATE users SET is_active = false WHERE id = ANY(%s)", (ids,))


def forced_in_db(db, forced):
    return {(row["task_set_id"], row["user_id"]) for row in db.execute(
        "SELECT a.task_set_id, a.user_id FROM assignment a JOIN task_set s ON s.id = a.task_set_id "
        "WHERE s.period_id = %s AND a.raffle_id IS NULL AND a.status = 'Selected'", (forced["period"],))}


def shown_period(driver):
    contents = driver.find_elements(By.CSS_SELECTOR, ".page.active .results-content[data-period-id]")
    return int(contents[0].get_attribute("data-period-id")) if contents else None


def people_rows(driver):
    """「全員のポイント」の行の (user_id, 割り当ての前, 割り当てた任務, 割り当てたあと)"""
    return [(int(row.get_attribute("data-user-id")), row.find_element(By.CSS_SELECTOR, ".forced-before").text,
             row.find_element(By.CSS_SELECTOR, ".forced-tasks-cell").text, row.find_element(By.CSS_SELECTOR, ".forced-after").text)
            for row in driver.find_elements(By.CSS_SELECTOR, ".page.active .forced-people tbody tr")]


def test_job_assigns_by_points_and_skips_overlaps(db, forced):
    first, second, third = forced["ids"]
    assert forced_in_db(db, forced) == {(forced["tasks"]["A"], first), (forced["tasks"]["B"], second)}
    # そのときのポイントを残す（あとで変わっても、結果のページは変わらない）
    capsule = {row["user_id"]: row["points"] for row in db.execute(
        "SELECT user_id, points FROM deadline_time_capsule WHERE period_id = %s AND user_id = ANY(%s)",
        (forced["period"], forced["ids"]))}
    assert capsule == {first: -1000, second: -990, third: -980}


def test_user_sees_everyones_points_before_and_after(driver, db, forced):
    first, second, third = forced["ids"]
    _, wait = open_applications(driver, None, forced["users"][1])
    # 自分の担当から、強制割り当ての結果を開く
    application = db.execute("SELECT id FROM assignment WHERE task_set_id = %s AND user_id = %s",
                             (forced["tasks"]["B"], second)).fetchone()["id"]
    row = wait.until(EC.visibility_of_element_located(
        (By.CSS_SELECTOR, f'#my-applications tr[data-application-id="{application}"]')))
    assert "期間終了後の割り当て" in row.text
    assert row.find_element(By.CSS_SELECTOR, ".status-badge").get_attribute("data-state") == "assigned"
    row.find_element(By.CSS_SELECTOR, ".forced-link").click()
    wait.until(EC.url_contains(f"/home.html#forced={forced['period']}"))
    wait.until(lambda d: shown_period(d) == forced["period"])
    assert driver.find_element(By.CSS_SELECTOR, ".breadcrumb strong").text == "強制割り当ての結果"
    assert forced["name"] in driver.find_element(By.CSS_SELECTOR, "#page-forced .results-summary").text
    assert "2 枠を割り当てました" in driver.find_element(By.CSS_SELECTOR, "#page-forced .results-summary").text
    assert "デモ用の乱数" in driver.find_element(By.CSS_SELECTOR, "#page-forced .results-randomness").text

    # 任務ごとの結果: A は 1 人目、B は 2 人目（自分）
    a = driver.find_element(By.CSS_SELECTOR, f'.forced-tasks tr[data-task-set-id="{forced["tasks"]["A"]}"]')
    b = driver.find_element(By.CSS_SELECTOR, f'.forced-tasks tr[data-task-set-id="{forced["tasks"]["B"]}"]')
    assert forced["names"][first] in a.text and forced["names"][second] in b.text
    assert b.find_element(By.CSS_SELECTOR, ".forced-person.mine").text == forced["names"][second]

    # 全員のポイント: 割り当ての前の少ない順なので、このテストの 3 人が先頭
    task_name = a.find_element(By.CSS_SELECTOR, ".application-task").text
    assert people_rows(driver)[:3] == [
        (first, "-1000 pt", f"{task_name}（+2）", "-998 pt"),
        (second, "-990 pt", f"{task_name}（+2）", "-988 pt"),
        (third, "-980 pt", "—", "-980 pt"),
    ]
    mine = driver.find_element(By.CSS_SELECTOR, f'.forced-people tr[data-user-id="{second}"]')
    assert "mine" in mine.get_attribute("class") and "あなた" in mine.text
    assert "2 乗の合計" in driver.find_element(By.CSS_SELECTOR, "#page-forced .forced-spread").text

    # 再読み込みしても、同じ期間を開く（アドレスの #forced=期間の ID）
    driver.refresh()
    wait.until(lambda d: shown_period(d) == forced["period"])


def test_admin_opens_the_result_from_the_period_detail(driver, db, forced):
    wait = open_admin(driver)
    open_detail(driver, wait, forced["name"])
    state = driver.find_element(By.ID, "periodForced")
    assert "割り当てました" in state.text and "すべての枠が埋まりました" in state.text
    state.find_element(By.CSS_SELECTOR, ".forced-link").click()
    wait.until(EC.url_contains(f"/admin.html#forced={forced['period']}"))
    wait.until(lambda d: shown_period(d) == forced["period"])
    assert driver.find_element(By.ID, "breadcrumbCurrent").text == "強制割り当ての結果"
    assert not driver.find_elements(By.CSS_SELECTOR, "#page-forced .forced-unfilled-cell.unfilled")
    assert [row[0] for row in people_rows(driver)[:3]] == forced["ids"]
    # 管理者には自分の行がない
    assert not driver.find_elements(By.CSS_SELECTOR, "#page-forced tr.mine")
