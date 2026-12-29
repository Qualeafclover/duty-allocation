"""マイページの「任務の応募」のテスト。期間は過去に始まっている必要があるので、データベースに直接作る"""
import uuid
from datetime import timedelta

import pytest
from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from conftest import E2E_PASSWORD
from test_access import api
from test_login import log_in
from test_settings import checkbox, open_settings, save
from test_unavailable import insert_entry, now_in_db, open_page, set_field, submit, user_id


@pytest.fixture
def period(db, make_task, rules):
    """受付中の抽選がある期間と、3 つの任務を作る。
    A: 3 日後 9:00〜10:00、B: A と 30 分重なる、C: 別の日。応募の重なりのルールはオン（rules）"""
    now = now_in_db(db)
    task_type = make_task(points=3)
    period_id = db.execute(
        "INSERT INTO period (name, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING id",
        (f"E2E 期間-{uuid.uuid4().hex[:6]}", now - timedelta(days=1), now + timedelta(days=2)),
    ).fetchone()["id"]
    raffle_id = db.execute(
        "INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING id",
        (period_id, now - timedelta(hours=1), now + timedelta(hours=1)),
    ).fetchone()["id"]
    base = (now + timedelta(days=3)).replace(hour=9, minute=0, second=0, microsecond=0)
    times = {
        "A": (base, base + timedelta(hours=1)),
        "B": (base + timedelta(minutes=30), base + timedelta(minutes=90)),
        "C": (base + timedelta(days=1), base + timedelta(days=1, hours=1)),
    }
    task_sets = {
        key: db.execute(
            "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
            "VALUES (%s, %s, 2, %s, %s) RETURNING id", (task_type["id"], period_id, start, end),
        ).fetchone()["id"]
        for key, (start, end) in times.items()
    }
    return {"id": period_id, "raffle": raffle_id, "task_sets": task_sets, "times": times,
            "task_name": task_type["name"]}


def open_applications(driver, make_user, login_id=None):
    login_id = login_id or make_user()
    log_in(driver, login_id, E2E_PASSWORD)
    wait = WebDriverWait(driver, 10, ignored_exceptions=[StaleElementReferenceException])
    wait.until(EC.url_contains("/home.html"))
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="apply"]'))).click()
    wait.until(EC.visibility_of_element_located((By.ID, "task-applications")))
    return login_id, wait


def row(driver, period, key):
    return driver.find_element(
        By.CSS_SELECTOR,
        f'.application-raffle[data-raffle-id="{period["raffle"]}"] tr[data-task-set-id="{period["task_sets"][key]}"]',
    )


def wait_for_rows(wait, period):
    wait.until(EC.visibility_of_element_located(
        (By.CSS_SELECTOR, f'.application-raffle[data-raffle-id="{period["raffle"]}"] tbody tr')))


def message(driver):
    return driver.find_element(By.CSS_SELECTOR, "#task-applications > .form-message")


def click_and_wait(driver, wait, button):
    """ボタンを押し、メッセージが出るまで待つ"""
    driver.execute_script("arguments[0].textContent = ''", message(driver))
    button.click()
    wait.until(lambda d: message(d).text.strip())
    return message(driver).text


def applications_in_db(db, login_id):
    return db.execute(
        "SELECT task_set_id, raffle_id, status FROM assignment WHERE user_id = %s ORDER BY id",
        (user_id(db, login_id),),
    ).fetchall()


def test_user_sees_open_raffle_and_applies_then_cancels(driver, db, make_user, period):
    login_id, wait = open_applications(driver, make_user)
    wait_for_rows(wait, period)
    card = driver.find_element(By.CSS_SELECTOR, f'.application-raffle[data-raffle-id="{period["raffle"]}"]')
    assert "抽選の受付" in card.text
    a = row(driver, period, "A")
    assert period["task_name"] in a.text and "3 pt" in a.text and "2 人" in a.text

    text = click_and_wait(driver, wait, a.find_element(By.CSS_SELECTOR, "button.primary-btn"))
    assert "応募しました" in text
    wait.until(lambda d: "応募中" in row(d, period, "A").text)
    assert applications_in_db(db, login_id) == [
        {"task_set_id": period["task_sets"]["A"], "raffle_id": period["raffle"], "status": "Applied"}]

    text = click_and_wait(driver, wait, row(driver, period, "A").find_element(By.XPATH, ".//button[text()='取り消す']"))
    assert "取り消しました" in text
    wait.until(lambda d: "応募中" not in row(d, period, "A").text)
    assert applications_in_db(db, login_id) == []




def my_state(driver, application_id):
    """「自分の応募と担当」の、その応募の状態（data-state）。表になければ None"""
    badges = driver.find_elements(
        By.CSS_SELECTOR, f'#my-applications tr[data-application-id="{application_id}"] .status-badge')
    return (badges[0].get_attribute("data-state"), badges[0].text) if badges else None


def insert_assignment(db, user, task_set, raffle, status):
    return db.execute(
        "INSERT INTO assignment (user_id, task_set_id, raffle_id, status) VALUES (%s, %s, %s, %s) RETURNING id",
        (user, task_set, raffle, status),
    ).fetchone()["id"]


def test_user_sees_own_application_states(driver, db, make_user, period):
    """自分の応募と担当: 応募すると「応募中」、抽選の受付が終わると「結果待ち」。終わった任務は、チェックボックスで出す"""
    login_id = make_user()
    uid = user_id(db, login_id)
    now = now_in_db(db)
    # 抽選の結果は、まだ作っていないので直接入れる: C に当選。終わった任務を 1 件完了
    won = insert_assignment(db, uid, period["task_sets"]["C"], period["raffle"], "Selected")
    past_task = db.execute(
        "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
        "SELECT task_type_id, period_id, 1, %s, %s FROM task_set WHERE id = %s RETURNING id",
        (now - timedelta(hours=2), now - timedelta(hours=1), period["task_sets"]["C"]),
    ).fetchone()["id"]
    done = insert_assignment(db, uid, past_task, None, "Completed")

    _, wait = open_applications(driver, make_user, login_id)
    wait_for_rows(wait, period)
    click_and_wait(driver, wait, row(driver, period, "A").find_element(By.CSS_SELECTOR, "button.primary-btn"))
    applied = db.execute("SELECT id FROM assignment WHERE user_id = %s AND status = 'Applied'",
                         (uid,)).fetchone()["id"]
    wait.until(lambda d: my_state(d, applied) == ("applied", "応募中"))
    assert my_state(driver, won) == ("selected", "当選")
    assert my_state(driver, done) is None  # 終わった任務は、初めは出さない
    driver.find_element(By.ID, "show-finished-applications").click()
    wait.until(lambda d: my_state(d, done) == ("completed", "完了"))

    # 抽選の受付が終わると「結果待ち」になる（ページを開き直すと読み込み直す）
    db.execute("UPDATE raffle SET end_dt = LOCALTIMESTAMP - interval '1 minute' WHERE id = %s", (period["raffle"],))
    driver.find_element(By.CSS_SELECTOR, '.nav-item[data-page="home"]').click()
    driver.find_element(By.CSS_SELECTOR, '.nav-item[data-page="apply"]').click()
    wait.until(lambda d: my_state(d, applied) == ("waiting", "結果待ち"))

def test_user_sees_upcoming_raffles_and_periods(driver, db, make_user, period):
    """これから受付が始まる抽選と、抽選のない期間は、任務と一緒に見られる。応募のボタンはない"""
    now = now_in_db(db)
    future = db.execute(
        "INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING id",
        (period["id"], now + timedelta(hours=2), now + timedelta(days=1)),
    ).fetchone()["id"]
    no_raffle = db.execute(
        "INSERT INTO period (name, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING id",
        (f"E2E 抽選なし-{uuid.uuid4().hex[:6]}", now + timedelta(days=1), now + timedelta(days=2)),
    ).fetchone()["id"]
    _, wait = open_applications(driver, make_user)
    card = wait.until(EC.visibility_of_element_located(
        (By.CSS_SELECTOR, f'.application-upcoming[data-period-id="{period["id"]}"]')))
    assert card.find_elements(By.CSS_SELECTOR, f'.upcoming-details li[data-raffle-id="{future}"]')
    # 受付中の抽選は「受付中の抽選」にだけ出す
    assert not card.find_elements(By.CSS_SELECTOR, f'li[data-raffle-id="{period["raffle"]}"]')
    rows = card.find_elements(By.CSS_SELECTOR, "tbody tr")
    assert [r.get_attribute("data-task-set-id") for r in rows] == [str(period["task_sets"][k]) for k in "ABC"]
    assert period["task_name"] in rows[0].text and "3 pt" in rows[0].text
    assert not card.find_elements(By.TAG_NAME, "button")

    empty = driver.find_element(By.CSS_SELECTOR, f'.application-upcoming[data-period-id="{no_raffle}"]')
    assert "抽選がありません" in empty.text and "まだ任務がありません" in empty.text
    assert "任務が削除されたりすることがあります" in empty.text  # まだ始まっていない期間

def test_overlapping_task_is_greyed_out_after_applying(driver, db, make_user, period):
    _, wait = open_applications(driver, make_user)
    wait_for_rows(wait, period)
    click_and_wait(driver, wait, row(driver, period, "A").find_element(By.CSS_SELECTOR, "button.primary-btn"))
    wait.until(lambda d: "応募中の任務" in row(d, period, "B").text)
    assert not row(driver, period, "B").find_element(By.CSS_SELECTOR, "button.primary-btn").is_enabled()
    assert row(driver, period, "C").find_element(By.CSS_SELECTOR, "button.primary-btn").is_enabled()


def test_overlapping_task_can_be_applied_when_rule_is_off(driver, db, make_user, period, rules):
    rules(application=False)
    login_id, wait = open_applications(driver, make_user)
    wait_for_rows(wait, period)
    click_and_wait(driver, wait, row(driver, period, "A").find_element(By.CSS_SELECTOR, "button.primary-btn"))
    wait.until(lambda d: "応募中" in row(d, period, "A").text)
    click_and_wait(driver, wait, row(driver, period, "B").find_element(By.CSS_SELECTOR, "button.primary-btn"))
    wait.until(lambda d: "応募中" in row(d, period, "B").text)
    assert len(applications_in_db(db, login_id)) == 2


def test_task_overlapping_my_unavailable_is_greyed_out(driver, db, make_user, period):
    login_id = make_user()
    start, end = period["times"]["A"]
    insert_entry(db, login_id, start - timedelta(hours=1), start + timedelta(minutes=30))
    _, wait = open_applications(driver, make_user, login_id)
    wait_for_rows(wait, period)
    a = row(driver, period, "A")
    assert "非番の日時" in a.text
    assert not a.find_element(By.CSS_SELECTOR, "button.primary-btn").is_enabled()
    # ボタンを使わずに送っても、サーバーで断る
    body = {"raffle_id": period["raffle"], "task_set_id": period["task_sets"]["A"]}
    assert api(driver, "POST", "/api/me/applications", body) == 409
    assert applications_in_db(db, login_id) == []


def test_unavailable_overlapping_an_applied_task_is_rejected(driver, db, make_user, period):
    login_id, wait = open_applications(driver, make_user)
    wait_for_rows(wait, period)
    click_and_wait(driver, wait, row(driver, period, "A").find_element(By.CSS_SELECTOR, "button.primary-btn"))
    wait.until(lambda d: "応募中" in row(d, period, "A").text)

    # 非番日時登録で、応募した任務と重なる日時を登録しようとする
    driver.find_element(By.CSS_SELECTOR, '.nav-item[data-page="calendar"]').click()
    wait.until(EC.visibility_of_element_located((By.ID, "unavailable-form")))
    start, _ = period["times"]["A"]
    set_field(driver, "start_date", start.date().isoformat())
    set_field(driver, "start_time", "00:00")
    set_field(driver, "end_date", start.date().isoformat())
    set_field(driver, "end_time", "23:59")
    text = submit(driver, wait).text
    assert "応募している任務" in text and "非番の日時が重なっています" in text
    assert db.execute("SELECT count(*) AS n FROM unavailable WHERE user_id = %s",
                      (user_id(db, login_id),)).fetchone()["n"] == 0


def test_admin_turns_application_rule_off(driver, db, make_user, rules):
    wait = open_settings(driver, make_user)
    assert checkbox(driver, "reject_overlapping_application").is_selected()
    checkbox(driver, "reject_overlapping_application").click()
    assert "設定を保存しました" in save(driver, wait).text
    assert db.execute("SELECT reject_overlapping_application FROM app_settings").fetchone()[
        "reject_overlapping_application"] is False


def test_only_regular_users_can_apply(driver, db, make_user, period):
    log_in(driver, make_user(role="admin"), E2E_PASSWORD)
    WebDriverWait(driver, 10).until(EC.url_contains("/admin.html"))
    assert api(driver, "GET", "/api/me/applications/open") == 403
    body = {"raffle_id": period["raffle"], "task_set_id": period["task_sets"]["A"]}
    assert api(driver, "POST", "/api/me/applications", body) == 403


def test_closed_raffle_does_not_accept_applications(driver, db, make_user, period):
    db.execute("UPDATE raffle SET end_dt = LOCALTIMESTAMP - interval '1 minute' WHERE id = %s", (period["raffle"],))
    open_page(driver, make_user)
    body = {"raffle_id": period["raffle"], "task_set_id": period["task_sets"]["A"]}
    assert api(driver, "POST", "/api/me/applications", body) == 409
    assert api(driver, "GET", "/api/me/applications/open") == 200


def test_raffle_waits_for_the_previous_result(driver, db, make_user, period):
    """同じ期間の前の抽選の結果が出ていないと、受付中でも応募できず、待っていると知らせる
    （前の抽選には乱数がないので、結果は出ない）"""
    now = now_in_db(db)
    db.execute("UPDATE raffle SET start_dt = %s WHERE id = %s", (now - timedelta(minutes=30), period["raffle"]))
    db.execute("INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (%s, %s, %s)",
               (period["id"], now - timedelta(hours=3), now - timedelta(hours=2)))
    _, wait = open_applications(driver, make_user)
    wait_for_rows(wait, period)
    card = driver.find_element(By.CSS_SELECTOR, f'.application-raffle[data-raffle-id="{period["raffle"]}"]')
    assert "前の抽選の結果を待っています" in card.text
    a = row(driver, period, "A")
    assert not a.find_element(By.CSS_SELECTOR, "button.primary-btn").is_enabled()
    assert "前の抽選の結果が出るまで" in a.text


def test_full_task_says_so_but_can_still_be_applied_to(driver, db, make_user, period):
    """前の抽選で必要な人数が決まった任務は「今は満員」と出す。辞退が出たときのため、応募はできる"""
    for _ in range(2):
        insert_assignment(db, user_id(db, make_user()), period["task_sets"]["A"], None, "Selected")
    insert_assignment(db, user_id(db, make_user()), period["task_sets"]["C"], None, "Selected")
    _, wait = open_applications(driver, make_user)
    wait_for_rows(wait, period)
    a = row(driver, period, "A")
    assert "今は満員" in a.text and "辞退する人がいれば" in a.text
    assert "残り 1 人" in row(driver, period, "C").text
    assert "2 人" in row(driver, period, "B").text and "残り" not in row(driver, period, "B").text
    text = click_and_wait(driver, wait, a.find_element(By.CSS_SELECTOR, "button.primary-btn"))
    assert "応募しました" in text


# --- 当選した任務の辞退 ---

def earlier_win(db, period, login_id, task="A"):
    """同じ期間の前の抽選（結果が出た）で、login_id の人が任務に当選した行を作る。前の抽選の ID と、当選の ID を返す"""
    now = now_in_db(db)
    # 結果が出た抽選には乱数の行が要る（中身は使わない。default チェーンではないので、drand から取得もしない）
    rand_source = db.execute(
        "INSERT INTO rand_source (chain_hash, round_number, avail_dt) VALUES (repeat('0', 64), 1, %s) RETURNING id",
        (now - timedelta(hours=2),),
    ).fetchone()["id"]
    raffle = db.execute(
        "INSERT INTO raffle (period_id, start_dt, end_dt, rand_source_id, drawn_dt) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (period["id"], now - timedelta(hours=20), now - timedelta(hours=2), rand_source, now - timedelta(hours=2)),
    ).fetchone()["id"]
    return raffle, insert_assignment(db, user_id(db, login_id), period["task_sets"][task], raffle, "Selected")


def mine_row(driver, application_id):
    return driver.find_element(By.CSS_SELECTOR, f'#my-applications tr[data-application-id="{application_id}"]')


def assignment_in_db(db, assignment_id):
    return db.execute("SELECT status, withdrawn_dt IS NOT NULL AS withdrawn FROM assignment WHERE id = %s",
                      (assignment_id,)).fetchone()


def test_user_withdraws_a_win_and_undoes_it(driver, db, make_user, period):
    """当選した任務を、同じ期間の抽選の受付中に辞退すると、空いた枠がすぐ見える。受付中なら取り消せる"""
    login_id = make_user()
    _, won = earlier_win(db, period, login_id)
    earlier_win(db, period, make_user())  # A（2 人）は満員
    _, wait = open_applications(driver, make_user, login_id)
    wait.until(lambda d: my_state(d, won) == ("selected", "当選"))
    assert "今は満員" in row(driver, period, "A").text
    assert "辞退できます" in mine_row(driver, won).text

    # 確認ダイアログで「キャンセル」なら、辞退しない
    withdraw_button = mine_row(driver, won).find_element(By.XPATH, ".//button[text()='辞退する']")
    withdraw_button.click()
    wait.until(EC.alert_is_present())
    driver.switch_to.alert.dismiss()
    assert assignment_in_db(db, won) == {"status": "Selected", "withdrawn": False}

    driver.execute_script("arguments[0].textContent = ''", message(driver))
    withdraw_button.click()
    wait.until(EC.alert_is_present())
    assert "取り消せます" in driver.switch_to.alert.text
    driver.switch_to.alert.accept()
    wait.until(lambda d: "辞退しました" in message(d).text)
    assert assignment_in_db(db, won) == {"status": "Withdrawn", "withdrawn": True}
    wait.until(lambda d: my_state(d, won) == ("withdrawn", "辞退"))
    assert "取り消せます" in mine_row(driver, won).text
    assert "残り 1 人" in row(driver, period, "A").text

    text = click_and_wait(driver, wait, mine_row(driver, won).find_element(By.XPATH, ".//button[text()='辞退を取り消す']"))
    assert "辞退を取り消しました" in text
    wait.until(lambda d: my_state(d, won) == ("selected", "当選"))
    assert assignment_in_db(db, won) == {"status": "Selected", "withdrawn": False}
    assert "今は満員" in row(driver, period, "A").text


def test_withdrawal_turned_off_hides_the_button(driver, db, make_user, period, rules):
    rules(withdrawal=False)
    login_id = make_user()
    _, won = earlier_win(db, period, login_id)
    earlier_win(db, period, make_user())
    _, wait = open_applications(driver, make_user, login_id)
    wait.until(lambda d: my_state(d, won) == ("selected", "当選"))
    assert mine_row(driver, won).find_elements(By.TAG_NAME, "button") == []
    assert "辞退を受け付けていません" in driver.find_element(By.ID, "my-application-rules").text
    assert "空きは出ません" in row(driver, period, "A").text
    assert api(driver, "POST", f"/api/me/applications/{won}/withdrawal") == 409


def test_admin_turns_withdrawal_off(driver, db, make_user, rules):
    wait = open_settings(driver, make_user)
    assert checkbox(driver, "allow_withdrawal").is_selected()
    checkbox(driver, "allow_withdrawal").click()
    assert "設定を保存しました" in save(driver, wait).text
    assert db.execute("SELECT allow_withdrawal FROM app_settings").fetchone()["allow_withdrawal"] is False
