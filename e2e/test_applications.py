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
