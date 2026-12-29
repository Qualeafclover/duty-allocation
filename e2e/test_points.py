"""マイページの「あなたのポイント」と「ポイントの内訳」（確定前・確定したポイントと、それがどの任務から来たか）と、
任務の時間が終わったら完了にしてポイントを足す処理のテスト。期間・抽選・担当はデータベースに直接作る"""
import hashlib
import secrets
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from conftest import E2E_PASSWORD
from test_access import api
from test_demo_clock import clock_api, demo_clock_enabled
from test_login import BASE_URL, log_in
from test_results import DRAND_CHAIN, shown_raffle
from test_unavailable import now_in_db, user_id


def points_world(db, make_user, make_task, task_points):
    """確定したポイントが task_points のユーザーと、受付が終わって結果の出た抽選のある期間、任務の種類（2 pt と 3 pt）。
    assign(任務の種類, 始まる日時, 状態, 抽選) で、1 時間の任務と、その担当を作る（raffle_id=None なら強制割り当て）"""
    login_id = make_user()
    user = user_id(db, login_id)
    db.execute("UPDATE users SET task_points = %s WHERE id = %s", (task_points, user))
    now = now_in_db(db)
    signature = secrets.token_hex(96)
    source = db.execute(
        "INSERT INTO rand_source (chain_hash, round_number, avail_dt, randomness, signature, previous_signature, is_demo) "
        "VALUES (%s, 1, %s, %s, %s, %s, true) RETURNING id",
        (DRAND_CHAIN, now - timedelta(days=2), hashlib.sha256(bytes.fromhex(signature)).hexdigest(), signature,
         secrets.token_hex(96)),
    ).fetchone()["id"]
    period_name = f"E2E ポイント-{uuid.uuid4().hex[:6]}"
    period = db.execute("INSERT INTO period (name, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING id",
                        (period_name, now - timedelta(days=3), now + timedelta(days=400))).fetchone()["id"]
    raffle = db.execute(
        "INSERT INTO raffle (period_id, start_dt, end_dt, rand_source_id, drawn_dt) VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (period, now - timedelta(days=3), now - timedelta(days=2), source, now - timedelta(days=2)),
    ).fetchone()["id"]

    def assign(task_type, start, status, raffle_id, withdrawn=False):
        task_set = db.execute(
            "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
            "VALUES (%s, %s, 1, %s, %s) RETURNING id", (task_type["id"], period, start, start + timedelta(hours=1)),
        ).fetchone()["id"]
        return db.execute(
            "INSERT INTO assignment (user_id, task_set_id, raffle_id, status, withdrawn_dt) VALUES (%s, %s, %s, %s, %s) "
            "RETURNING id", (user, task_set, raffle_id, status, now if withdrawn else None),
        ).fetchone()["id"]

    return SimpleNamespace(login_id=login_id, user=user, now=now, period=period, period_name=period_name,
                           raffle=raffle, two=make_task(points=2), three=make_task(points=3), assign=assign)


@pytest.fixture
def pending(db, make_user, make_task):
    """確定したポイントが 4 pt のユーザー。担当は、強制割り当て（3 pt。先に始まる）と、抽選で当選（2 pt）。
    数えないもの: 応募中（2 pt）、辞退した（2 pt）。任務はずっと先（期間もまだ終わらないので、強制割り当ては動かない）"""
    w = points_world(db, make_user, make_task, 4)
    base = (w.now + timedelta(days=350)).replace(hour=9, minute=0, second=0, microsecond=0)
    rows = {
        "forced": w.assign(w.three, base, "Selected", None),
        "won": w.assign(w.two, base + timedelta(days=1), "Selected", w.raffle),
    }
    w.assign(w.two, base + timedelta(days=2), "Applied", w.raffle)
    w.assign(w.two, base + timedelta(days=3), "Withdrawn", w.raffle, withdrawn=True)
    return {"login_id": w.login_id, "period": w.period, "period_name": w.period_name, "raffle": w.raffle, "rows": rows,
            "names": {"forced": w.three["name"], "won": w.two["name"]}}


def test_dashboard_shows_pending_points_and_where_they_come_from(driver, pending):
    log_in(driver, pending["login_id"], E2E_PASSWORD)
    wait = WebDriverWait(driver, 10)
    wait.until(EC.text_to_be_present_in_element((By.ID, "points-note"), "確定前 +5 pt（合計 9 pt）"))
    assert driver.find_element(By.ID, "points").text == "4 pt"
    assert driver.find_element(By.ID, "points-summary").text == "確定したポイント 4 pt ＋ 確定前のポイント 5 pt ＝ 合計 9 pt"

    # 内訳: 始まる順。応募中と辞退した任務は入らない
    rows = driver.find_elements(By.CSS_SELECTOR, "#pending-points tr[data-assignment-id]")
    assert [int(row.get_attribute("data-assignment-id")) for row in rows] == [pending["rows"]["forced"], pending["rows"]["won"]]
    forced, won = rows
    assert forced.find_element(By.CSS_SELECTOR, "td").text == pending["names"]["forced"]
    assert "期間の終わりに割り当て" in forced.text and "強制割り当ての結果を見る" in forced.text and "+3 pt" in forced.text
    assert pending["period_name"] in won.text and "抽選で当選" in won.text and "+2 pt" in won.text
    assert driver.find_element(By.CSS_SELECTOR, "#pending-points .points-total").text.endswith("+5 pt")

    # 「抽選の結果を見る」で、その抽選の結果を開く
    won.find_element(By.LINK_TEXT, "抽選の結果を見る").click()
    wait.until(lambda d: shown_raffle(d, "page-results") == pending["raffle"])


def test_dashboard_without_pending_points(driver, make_user):
    log_in(driver, make_user(), E2E_PASSWORD)
    wait = WebDriverWait(driver, 10)
    wait.until(EC.text_to_be_present_in_element((By.ID, "points-note"), "確定前のポイントはありません"))
    assert driver.find_element(By.ID, "points").text == "0 pt"
    assert "確定前のポイントはありません" in driver.find_element(By.ID, "pending-points").text
    assert driver.find_element(By.ID, "confirmed-summary").text == "完了した任務 0 pt、そのほか（管理者の調整など）0 pt で、合わせて 0 pt"
    assert "完了した任務はまだありません" in driver.find_element(By.ID, "confirmed-points").text


def test_dashboard_shows_completed_tasks_and_the_rest(driver, db, make_user, make_task):
    """確定したポイント 9 pt = 完了した任務（3 pt + 2 pt）+ そのほか 4 pt。完了した任務は新しい順で、初めは閉じている"""
    w = points_world(db, make_user, make_task, 9)
    base = (w.now - timedelta(days=20)).replace(hour=9, minute=0, second=0, microsecond=0)
    older = w.assign(w.three, base, "Completed", None)
    newer = w.assign(w.two, base + timedelta(days=1), "Completed", w.raffle)
    log_in(driver, w.login_id, E2E_PASSWORD)
    wait = WebDriverWait(driver, 10)
    wait.until(EC.text_to_be_present_in_element(
        (By.ID, "confirmed-summary"), "完了した任務 5 pt、そのほか（管理者の調整など）4 pt で、合わせて 9 pt"))
    assert driver.find_element(By.ID, "points").text == "9 pt"
    details = driver.find_element(By.CSS_SELECTOR, "#confirmed-points details")
    assert details.get_attribute("open") is None
    details.find_element(By.TAG_NAME, "summary").click()
    rows = details.find_elements(By.CSS_SELECTOR, "tr[data-assignment-id]")
    assert [int(row.get_attribute("data-assignment-id")) for row in rows] == [newer, older]
    assert "抽選で当選" in rows[0].text and "+2 pt" in rows[0].text
    assert "期間の終わりに割り当て" in rows[1].text and "+3 pt" in rows[1].text
    assert details.find_element(By.CSS_SELECTOR, ".points-total").text.endswith("+5 pt")


def test_finished_task_is_completed_and_its_points_added(driver, db, make_user, make_task):
    """任務の時間が終わったら、時間が来たら動く処理が完了にして、確定したポイントに足す（無効にしたユーザーも）"""
    w = points_world(db, make_user, make_task, 4)
    # 先に無効にする（担当を入れたらすぐ完了になることがあるので）
    db.execute("UPDATE users SET is_active = false WHERE id = %s", (w.user,))
    finished = w.assign(w.three, w.now - timedelta(hours=2), "Selected", w.raffle)
    if demo_clock_enabled():
        clock_api("POST", "/shift", {"seconds": 0})  # 処理をすぐ動かす（そうでなければ 30 秒ごとに動く）
    deadline = time.monotonic() + 60
    while db.execute("SELECT status FROM assignment WHERE id = %s", (finished,)).fetchone()["status"] != "Completed":
        if time.monotonic() > deadline:
            pytest.fail("任務が完了になりませんでした（バックエンドのログを見てください）")
        time.sleep(0.5)
    assert db.execute("SELECT task_points FROM users WHERE id = %s", (w.user,)).fetchone()["task_points"] == 7

    # 有効に戻してログインすると、確定したポイントに入っている
    db.execute("UPDATE users SET is_active = true WHERE id = %s", (w.user,))
    log_in(driver, w.login_id, E2E_PASSWORD)
    wait = WebDriverWait(driver, 10)
    wait.until(EC.text_to_be_present_in_element((By.ID, "points-note"), "確定前のポイントはありません"))
    assert driver.find_element(By.ID, "points").text == "7 pt"
    assert driver.find_element(By.ID, "confirmed-summary").text == "完了した任務 3 pt、そのほか（管理者の調整など）4 pt で、合わせて 7 pt"


def test_points_api_is_only_for_regular_users(driver):
    driver.get(BASE_URL)
    assert api(driver, "GET", "/api/me/points") == 401
    log_in(driver, "admin", "admin-password")
    WebDriverWait(driver, 10).until(EC.url_contains("/admin.html"))
    assert api(driver, "GET", "/api/me/points") == 403
