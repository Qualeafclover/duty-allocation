import pytest
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from conftest import E2E_PASSWORD

BASE_URL = "http://localhost:8000"


def log_in(driver, login_id, password):
    driver.get(BASE_URL)
    driver.find_element(By.ID, "login-id").send_keys(login_id)
    driver.find_element(By.ID, "password").send_keys(password)
    driver.find_element(By.ID, "login-button").click()


def test_login_shows_home_page(driver):
    log_in(driver, "alice", "alice-password")
    wait = WebDriverWait(driver, 10)
    wait.until(EC.url_contains("/home.html"))
    wait.until(EC.text_to_be_present_in_element((By.ID, "welcome"), "Alice"))
    wait.until(EC.text_to_be_present_in_element((By.ID, "users"), "Bob"))


def test_session_survives_reload(driver):
    log_in(driver, "alice", "alice-password")
    WebDriverWait(driver, 10).until(EC.url_contains("/home.html"))
    driver.get(BASE_URL)  # ログイン済みならログインページからマイページへ戻される
    WebDriverWait(driver, 10).until(EC.url_contains("/home.html"))


def test_wrong_password_shows_error(driver):
    log_in(driver, "alice", "wrong-password")
    WebDriverWait(driver, 10).until(
        EC.text_to_be_present_in_element((By.ID, "error"), "パスワードが違います")
    )
    assert "/home.html" not in driver.current_url


def test_logout_returns_to_login(driver):
    log_in(driver, "alice", "alice-password")
    wait = WebDriverWait(driver, 10)
    wait.until(EC.element_to_be_clickable((By.ID, "logout-button"))).click()
    wait.until(EC.presence_of_element_located((By.ID, "login-form")))
    driver.get(f"{BASE_URL}/home.html")  # セッションが消えたので、ログインページへ戻される
    wait.until(EC.presence_of_element_located((By.ID, "login-form")))


def test_home_page_requires_login(driver):
    driver.get(f"{BASE_URL}/home.html")
    WebDriverWait(driver, 10).until(
        EC.presence_of_element_located((By.ID, "login-form"))
    )


def test_member_list_hides_admins(driver):
    log_in(driver, "alice", "alice-password")
    wait = WebDriverWait(driver, 10)
    wait.until(EC.text_to_be_present_in_element((By.ID, "users"), "Bob"))
    assert "管理者" not in driver.find_element(By.ID, "users").text


# --- 前回のログイン ---
# 一般ユーザーはマイページ、管理者とマスター管理者はダッシュボードに表示する

PREVIOUS_LOGIN = {"user": ("/home.html", "previous-login-dt"), "admin": ("/admin.html", "previousLogin"),
                  "master": ("/admin.html", "previousLogin")}


@pytest.mark.parametrize("role", ["user", "admin", "master"])
def test_previous_login_is_shown(driver, db, make_user, role):
    page, element_id = PREVIOUS_LOGIN[role]
    login_id = make_user(role=role)
    wait = WebDriverWait(driver, 10)

    # 初めてのログイン
    log_in(driver, login_id, E2E_PASSWORD)
    wait.until(EC.url_contains(page))
    wait.until(EC.text_to_be_present_in_element((By.ID, element_id), "初めてのログインです"))

    # 2 回目は、1 回目のログイン日時を表示する（分かりやすい日時に書き換えて確かめる）
    driver.delete_all_cookies()
    db.execute("UPDATE users SET last_login_dt = '2030-01-02 03:04:00' WHERE login_id = %s", (login_id,))
    log_in(driver, login_id, E2E_PASSWORD)
    wait.until(EC.url_contains(page))
    wait.until(EC.text_to_be_present_in_element((By.ID, element_id), "2030/01/02 03:04"))
    # 最後のログイン日時は、今回のログインで更新される
    last = db.execute("SELECT last_login_dt FROM users WHERE login_id = %s", (login_id,)).fetchone()
    assert last["last_login_dt"].year != 2030
