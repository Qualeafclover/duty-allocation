"""記録（「記録」のページと GET /api/logs）。管理者の操作が、その操作と一緒に記録され、
ログインしている人なら誰でも見られる。drand の記録は backend/tests/test_jobs.py で確かめる"""
import pytest
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from conftest import E2E_PASSWORD
from test_access import api
from test_admin import (
    add_task, add_user, log_out, open_admin, open_points_form, set_active, show_page, unique, user_in_db,
)
from test_login import log_in
from test_master import admin_row, modal_submit, open_console, wait_for_user


@pytest.fixture
def start(db):
    """テストの前からある記録の、一番新しい ID"""
    return db.execute("SELECT coalesce(max(id), 0) AS id FROM log").fetchone()["id"]


def admin_logs(db, start):
    """start より新しい、管理者の操作の記録（サーバーが自動で書く、デモ用の乱数などの記録は除く）"""
    return db.execute("SELECT * FROM log WHERE id > %s AND admin_id IS NOT NULL ORDER BY id", (start,)).fetchall()


def wait_for_logs(wait, db, start, count):
    wait.until(lambda _: len(admin_logs(db, start)) >= count, message=f"記録が {count} 件になりませんでした")
    return admin_logs(db, start)


def account_id(db, login_id):
    return db.execute("SELECT id FROM users WHERE login_id = %s", (login_id,)).fetchone()["id"]


def log_row(driver, wait, log_id):
    """「記録」のページの、その記録の行"""
    return wait.until(EC.visibility_of_element_located((By.CSS_SELECTOR, f'#logs tr[data-log-id="{log_id}"]')))


def check_page(driver, wait, logs, labels):
    """「記録」のページを開き、logs（古い順）が、新しい順に、種類の表示名（labels）とデータベースと同じ説明で出ているか確かめる"""
    show_page(driver, wait, "logs")
    for log, label in zip(logs, labels, strict=True):
        row = log_row(driver, wait, log["id"])
        assert row.find_element(By.CLASS_NAME, "log-event").text == label
        assert row.find_element(By.CLASS_NAME, "log-details").text == log["details"]
    ids = {log["id"] for log in logs}
    shown = [int(row.get_attribute("data-log-id")) for row in driver.find_elements(By.CSS_SELECTOR, "#logs tbody tr")]
    assert [log_id for log_id in shown if log_id in ids] == [log["id"] for log in reversed(logs)]


def test_points_adjustment_is_logged_with_the_reason_and_everyone_can_read_it(driver, db, make_user, start):
    login_id, reader = make_user(), make_user()
    wait = open_admin(driver)
    open_points_form(driver, wait, login_id, 4, reason="当番を代わってもらったため")
    user_in_db(wait, db, login_id, task_points=4)

    [log] = wait_for_logs(wait, db, start, 1)
    assert (log["event_name"], log["admin_id"], log["user_id"]) == (
        "points_adjusted", account_id(db, "admin"), account_id(db, login_id))
    assert log["details"] == (f"管理者（admin）が、E2E {login_id}（{login_id}）のポイントを 4 pt 加算しました"
                              "（0 pt → 4 pt）。理由: 当番を代わってもらったため")
    assert log["reveal_dt"] == log["log_dt"]

    # 管理者の「記録」のページ
    show_page(driver, wait, "logs")
    row = log_row(driver, wait, log["id"])
    assert row.find_element(By.CLASS_NAME, "log-event").text == "ポイントの調整"
    assert row.find_element(By.CLASS_NAME, "log-details").text == log["details"]

    # 一般ユーザーも、ほかの人の記録を見られる
    log_out(driver, wait)
    log_in(driver, reader, E2E_PASSWORD)
    wait.until(EC.url_contains("/home.html"))
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="logs"]'))).click()
    assert "当番を代わってもらったため" in log_row(driver, wait, log["id"]).text
    assert api(driver, "GET", "/api/logs") == 200


def test_reason_longer_than_200_characters_is_rejected(driver, db, make_user, start):
    login_id = make_user()
    open_admin(driver)
    path = f"/api/users/{account_id(db, login_id)}/points"
    assert api(driver, "POST", path, {"points": 1, "reason": "あ" * 201}) == 422
    assert api(driver, "POST", path, {"points": 1, "reason": "あ" * 200}) == 200
    assert [log["details"].endswith("あ" * 200) for log in admin_logs(db, start)] == [True]


def test_failed_points_adjustment_is_not_logged(driver, db, make_user, start):
    login_id = make_user()
    wait = open_admin(driver)
    open_points_form(driver, wait, login_id, -5, reason="減らしすぎ")
    wait.until(EC.text_to_be_present_in_element((By.ID, "formError"), "0 未満にできません"))
    assert admin_logs(db, start) == []


def test_account_creation_and_activation_are_logged(driver, db, start):
    wait = open_admin(driver)
    login_id = unique("e2e-log")
    add_user(driver, wait, login_id, "E2E 記録")
    set_active(driver, wait, "users", login_id, False)
    set_active(driver, wait, "users", login_id, True)
    user_id = account_id(db, login_id)
    # 状態が変わらないときは、記録しない
    assert api(driver, "PATCH", f"/api/users/{user_id}", {"is_active": True}) == 200

    logs = wait_for_logs(wait, db, start, 3)
    account = f"一般ユーザーのアカウント「E2E 記録（{login_id}）」"
    assert [(log["event_name"], log["user_id"], log["details"]) for log in logs] == [
        ("account_created", user_id, f"管理者（admin）が、{account}を作りました"),
        ("account_deactivated", user_id, f"管理者（admin）が、{account}を無効にしました"),
        ("account_activated", user_id, f"管理者（admin）が、{account}を有効にしました"),
    ]
    check_page(driver, wait, logs, ["アカウントの作成", "アカウントを無効に", "アカウントを有効に"])


def test_task_type_changes_are_logged(driver, db, start):
    wait = open_admin(driver)
    name = unique("E2E 記録の任務")
    add_task(driver, wait, name, 3)
    set_active(driver, wait, "tasks", name, False)
    set_active(driver, wait, "tasks", name, True)
    task_id = db.execute("SELECT id FROM task_type WHERE name = %s", (name,)).fetchone()["id"]
    assert api(driver, "PATCH", f"/api/tasks/{task_id}", {"is_active": True}) == 200

    logs = wait_for_logs(wait, db, start, 3)
    assert [(log["event_name"], log["user_id"], log["details"]) for log in logs] == [
        ("task_type_created", None, f"管理者（admin）が、任務の種類「{name}」（3 pt）を作りました"),
        ("task_type_deactivated", None, f"管理者（admin）が、任務の種類「{name}」を無効にしました"),
        ("task_type_activated", None, f"管理者（admin）が、任務の種類「{name}」を有効にしました"),
    ]
    check_page(driver, wait, logs, ["任務の種類の作成", "任務の種類を無効に", "任務の種類を有効に"])


def test_admin_account_changes_by_the_master_are_logged(driver, db, make_user, start):
    master, wait = open_console(driver, make_user)
    login_id = unique("e2e-log-admin")
    driver.find_element(By.ID, "addAdminBtn").click()
    modal_submit(driver, {"name": "E2E 記録の管理者", "login_id": login_id, "password": E2E_PASSWORD})
    admin_row(driver, wait, login_id).find_element(By.CLASS_NAME, "deactivate-btn").click()
    driver.switch_to.alert.accept()
    wait_for_user(wait, db, login_id, is_active=False)

    logs = wait_for_logs(wait, db, start, 2)
    master_name = f"E2E {master}（{master}）"
    account = f"管理者のアカウント「E2E 記録の管理者（{login_id}）」"
    assert [(log["event_name"], log["admin_id"], log["user_id"], log["details"]) for log in logs] == [
        ("account_created", account_id(db, master), account_id(db, login_id), f"{master_name}が、{account}を作りました"),
        ("account_deactivated", account_id(db, master), account_id(db, login_id), f"{master_name}が、{account}を無効にしました"),
    ]
    # マスター管理者の画面（admin.html）にも「記録」のページがある
    check_page(driver, wait, logs, ["アカウントの作成", "アカウントを無効に"])


@pytest.fixture
def many_logs(db):
    """「もっと見る」を出すため、1 回に読む数（100 件）より多い記録を直接入れる。終わったら消す"""
    ids = [db.execute("INSERT INTO log (event_name, details) VALUES ('e2e_test', %s) RETURNING id",
                      (f"E2E の記録 {number}",)).fetchone()["id"] for number in range(101)]
    yield ids
    db.execute("DELETE FROM log WHERE id = ANY(%s)", (ids,))


def test_more_button_shows_older_logs(driver, make_user, many_logs):
    log_in(driver, make_user(), E2E_PASSWORD)
    wait = WebDriverWait(driver, 10)
    wait.until(EC.url_contains("/home.html"))
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="logs"]'))).click()
    newest = log_row(driver, wait, many_logs[-1])
    # 知らない種類は、そのまま出す
    assert newest.find_element(By.CLASS_NAME, "log-event").text == "e2e_test"
    assert len(driver.find_elements(By.CSS_SELECTOR, "#logs tbody tr")) == 100
    assert driver.find_elements(By.CSS_SELECTOR, f'#logs tr[data-log-id="{many_logs[0]}"]') == []

    driver.find_element(By.CLASS_NAME, "logs-more").click()
    assert log_row(driver, wait, many_logs[0]).find_element(By.CLASS_NAME, "log-details").text == "E2E の記録 0"
    # 新しい順のまま、続きに足す
    shown = [int(row.get_attribute("data-log-id")) for row in driver.find_elements(By.CSS_SELECTOR, "#logs tbody tr")]
    assert shown == sorted(shown, reverse=True) and len(shown) > 100
