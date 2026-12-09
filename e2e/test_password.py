"""パスワード変更のテスト。テストごとに新しいユーザーを作るので、サンプルユーザーのパスワードは変わらない"""
import hashlib

from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from conftest import E2E_PASSWORD
from test_access import api
from test_login import log_in

NEW_PASSWORD = "new-e2e-password"


def open_home(driver, make_user):
    login_id = make_user()
    log_in(driver, login_id, E2E_PASSWORD)
    wait = WebDriverWait(driver, 10)
    wait.until(EC.url_contains("/home.html"))
    # パスワード変更は「アカウント設定」のページにある
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="account"]'))).click()
    wait.until(EC.visibility_of_element_located((By.ID, "password-form")))
    return login_id, wait


def change_password(driver, wait, current, new):
    form = driver.find_element(By.ID, "password-form")
    form.find_element(By.NAME, "current_password").send_keys(current)
    form.find_element(By.NAME, "new_password").send_keys(new)
    form.find_element(By.CSS_SELECTOR, "button[type=submit]").click()
    message = driver.find_element(By.ID, "password-message")
    wait.until(lambda d: message.is_displayed() and message.text.strip())
    return message


def test_change_password_shows_success_and_new_password_works(driver, make_user):
    login_id, wait = open_home(driver, make_user)
    message = change_password(driver, wait, E2E_PASSWORD, NEW_PASSWORD)
    # 以前は、変更できても「通信に失敗しました」と表示されていた
    assert "パスワードの変更が完了しました" in message.text
    assert "error" not in message.get_attribute("class")
    assert driver.find_element(By.NAME, "current_password").get_attribute("value") == ""

    driver.find_element(By.ID, "logout-button").click()
    wait.until(EC.presence_of_element_located((By.ID, "login-form")))
    log_in(driver, login_id, E2E_PASSWORD)
    wait.until(EC.text_to_be_present_in_element((By.ID, "error"), "パスワードが違います"))
    log_in(driver, login_id, NEW_PASSWORD)
    wait.until(EC.url_contains("/home.html"))


def test_wrong_current_password_shows_error(driver, make_user):
    _, wait = open_home(driver, make_user)
    message = change_password(driver, wait, "not-my-password", NEW_PASSWORD)
    assert message.text == "現在のパスワードが違います"
    assert "error" in message.get_attribute("class")


def test_password_change_logs_out_other_sessions(driver, db, make_user):
    login_id, wait = open_home(driver, make_user)
    # 別の端末でログインしている状態を、セッションを直接追加して作る
    other_hash = hashlib.sha256(b"other-device-token").hexdigest()
    db.execute(
        "INSERT INTO sessions (token_hash, user_id, expires_dt) "
        "SELECT %s, id, LOCALTIMESTAMP + interval '1 day' FROM users WHERE login_id = %s",
        (other_hash, login_id),
    )

    change_password(driver, wait, E2E_PASSWORD, NEW_PASSWORD)
    other = db.execute("SELECT 1 FROM sessions WHERE token_hash = %s", (other_hash,)).fetchone()
    assert other is None
    # 変更した端末はログインしたまま
    assert api(driver, "GET", "/api/me") == 200
