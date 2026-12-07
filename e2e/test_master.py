"""マスター管理者のテスト。サンプルの master や admin を変えると他のテストに影響するので、
テストごとに新しいマスター管理者・管理者を作る"""
import hashlib
import uuid

from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from conftest import E2E_PASSWORD
from test_access import api
from test_login import BASE_URL, log_in

NEW_PASSWORD = "new-e2e-password"


def log_in_master(driver, login_id, password):
    driver.get(f"{BASE_URL}/master.html")
    driver.find_element(By.ID, "login-id").send_keys(login_id)
    driver.find_element(By.ID, "password").send_keys(password)
    driver.find_element(By.ID, "login-button").click()


def open_console(driver, make_user):
    login_id = make_user(role="master")
    log_in_master(driver, login_id, E2E_PASSWORD)
    # 一覧は操作のたびに描き直されるので、古くなった行を読んだときはやり直す
    wait = WebDriverWait(driver, 10, ignored_exceptions=[StaleElementReferenceException])
    wait.until(EC.url_contains("/admin.html"))
    show_admins_page(wait)
    return login_id, wait


def show_admins_page(wait):
    """マスター管理者だけに出る「管理者の管理」を開く"""
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="admins"]'))).click()
    wait.until(EC.visibility_of_element_located((By.ID, "adminTableBody")))


def admin_row(driver, wait, login_id):
    """管理者一覧からその管理者の行を探す（無効の管理者も見えるようにする）"""
    checkbox = driver.find_element(By.ID, "adminShowInactive")
    if not checkbox.is_selected():
        checkbox.click()

    def find(d):
        for row in d.find_elements(By.CSS_SELECTOR, "#adminTableBody tr"):
            if login_id in row.text:
                return row
        return False
    return wait.until(find)


def user_row(db, login_id):
    return db.execute("SELECT * FROM users WHERE login_id = %s", (login_id,)).fetchone()


def wait_for_user(wait, db, login_id, **expected):
    wait.until(lambda _: (row := user_row(db, login_id)) is not None
               and all(row[key] == value for key, value in expected.items()),
               message=f"DB が {expected} になりませんでした: {login_id}")


def modal_submit(driver, values):
    for name, value in values.items():
        driver.find_element(By.ID, f"field-{name}").send_keys(value)
    driver.find_element(By.ID, "saveModal").click()


def add_session(db, login_id):
    """別の端末でログインしている状態を、セッションを直接追加して作る"""
    token_hash = hashlib.sha256(uuid.uuid4().hex.encode()).hexdigest()
    db.execute(
        "INSERT INTO sessions (token_hash, user_id, expires_dt) "
        "SELECT %s, id, LOCALTIMESTAMP + interval '1 day' FROM users WHERE login_id = %s",
        (token_hash, login_id),
    )
    return token_hash


def session_exists(db, token_hash):
    return db.execute("SELECT 1 FROM sessions WHERE token_hash = %s", (token_hash,)).fetchone() is not None


# --- ログイン画面 ---

def test_sample_master_logs_in_from_master_page(driver):
    log_in_master(driver, "master", "master-password")
    wait = WebDriverWait(driver, 10)
    wait.until(EC.url_contains("/admin.html"))
    show_admins_page(wait)
    # サンプルの管理者が一覧に出る
    wait.until(EC.text_to_be_present_in_element((By.ID, "adminTableBody"), "admin"))


def test_master_cannot_log_in_from_normal_page(driver, make_user):
    login_id = make_user(role="master")
    log_in(driver, login_id, E2E_PASSWORD)
    WebDriverWait(driver, 10).until(
        EC.text_to_be_present_in_element((By.ID, "error"), "マスター管理者用のログイン画面"))
    assert api(driver, "GET", "/api/me") == 401


def test_admin_and_user_cannot_log_in_from_master_page(driver, make_user):
    for role in ("admin", "user"):
        log_in_master(driver, make_user(role=role), E2E_PASSWORD)
        WebDriverWait(driver, 10).until(
            EC.text_to_be_present_in_element((By.ID, "error"), "マスター管理者のアカウントではありません"))
        assert api(driver, "GET", "/api/me") == 401


def test_wrong_password_on_master_page(driver, make_user):
    log_in_master(driver, make_user(role="master"), "wrong-password")
    WebDriverWait(driver, 10).until(
        EC.text_to_be_present_in_element((By.ID, "error"), "パスワードが違います"))


def test_admin_does_not_see_admin_management(driver, make_user):
    log_in(driver, make_user(role="admin"), E2E_PASSWORD)
    wait = WebDriverWait(driver, 10)
    wait.until(EC.url_contains("/admin.html"))
    loaded = lambda d: d.find_element(By.ID, "userCount").text not in ("", "0")  # 一覧を読み込み終わった
    wait.until(loaded)
    assert not driver.find_element(By.CSS_SELECTOR, '.nav-item[data-page="admins"]').is_displayed()
    # URL で直接開こうとしても、管理者の管理は表示されない（ハッシュだけの変更では読み込み直さないので refresh する）
    driver.get(f"{BASE_URL}/admin.html#admins")
    driver.refresh()
    wait.until(loaded)
    assert not driver.find_element(By.ID, "page-admins").is_displayed()
    assert driver.find_element(By.ID, "page-dashboard").is_displayed()


def test_logout_returns_to_master_login(driver, make_user):
    _, wait = open_console(driver, make_user)
    driver.find_element(By.ID, "logoutButton").click()
    wait.until(EC.url_contains("/master.html"))
    assert api(driver, "GET", "/api/me") == 401


# --- 管理者の追加 ---

def test_added_admin_can_log_in_to_admin_page(driver, db, make_user):
    _, wait = open_console(driver, make_user)
    login_id = f"e2e-admin-{uuid.uuid4().hex[:8]}"
    driver.find_element(By.ID, "addAdminBtn").click()
    modal_submit(driver, {"name": "E2E 管理者", "login_id": login_id, "password": E2E_PASSWORD})
    admin_row(driver, wait, login_id)

    wait_for_user(wait, db, login_id, name="E2E 管理者", role="admin", is_active=True)
    assert user_row(db, login_id)["password_hash"].startswith("$argon2")

    driver.find_element(By.ID, "logoutButton").click()
    wait.until(EC.url_contains("/master.html"))
    log_in(driver, login_id, E2E_PASSWORD)
    wait.until(EC.url_contains("/admin.html"))


def test_duplicate_admin_id_shows_error(driver, db, make_user):
    _, wait = open_console(driver, make_user)
    driver.find_element(By.ID, "addAdminBtn").click()
    modal_submit(driver, {"name": "重複", "login_id": "admin", "password": E2E_PASSWORD})
    wait.until(EC.text_to_be_present_in_element((By.ID, "formError"), "すでに使われています"))
    assert user_row(db, "admin")["name"] != "重複"


# --- 有効・無効 ---

def test_deactivate_and_reactivate_admin(driver, db, make_user):
    _, wait = open_console(driver, make_user)
    admin_id = make_user(role="admin")
    other_device = add_session(db, admin_id)
    driver.refresh()

    admin_row(driver, wait, admin_id).find_element(By.CLASS_NAME, "deactivate-btn").click()
    driver.switch_to.alert.accept()
    wait_for_user(wait, db, admin_id, is_active=False)
    # ログイン中だった端末は、その場でログアウトする
    assert not session_exists(db, other_device)
    wait.until(lambda d: "無効" in admin_row(d, wait, admin_id).find_element(By.CLASS_NAME, "status-badge").text)

    admin_row(driver, wait, admin_id).find_element(By.CLASS_NAME, "activate-btn").click()
    wait_for_user(wait, db, admin_id, is_active=True)


def test_deactivated_admin_cannot_log_in(driver, db, make_user):
    admin_id = make_user(role="admin")
    db.execute("UPDATE users SET is_active = false WHERE login_id = %s", (admin_id,))
    log_in(driver, admin_id, E2E_PASSWORD)
    WebDriverWait(driver, 10).until(EC.text_to_be_present_in_element((By.ID, "error"), "無効"))


def test_master_does_not_list_users_or_masters(driver, make_user):
    regular, other_master = make_user(), make_user(role="master")
    _, wait = open_console(driver, make_user)
    driver.find_element(By.ID, "adminShowInactive").click()
    wait.until(EC.text_to_be_present_in_element((By.ID, "adminTableBody"), "admin"))
    text = driver.find_element(By.ID, "adminTableBody").text
    assert regular not in text and other_master not in text


# --- パスワード ---

def test_reset_admin_password(driver, db, make_user):
    _, wait = open_console(driver, make_user)
    admin_id = make_user(role="admin")
    other_device = add_session(db, admin_id)
    driver.refresh()

    admin_row(driver, wait, admin_id).find_element(By.CLASS_NAME, "adjust-btn").click()
    modal_submit(driver, {"password": NEW_PASSWORD})
    wait.until(EC.text_to_be_present_in_element((By.ID, "toast"), "再設定しました"))
    assert not session_exists(db, other_device)

    driver.find_element(By.ID, "logoutButton").click()
    wait.until(EC.url_contains("/master.html"))
    log_in(driver, admin_id, E2E_PASSWORD)
    wait.until(EC.text_to_be_present_in_element((By.ID, "error"), "パスワードが違います"))
    log_in(driver, admin_id, NEW_PASSWORD)
    wait.until(EC.url_contains("/admin.html"))


def test_master_changes_own_password(driver, make_user):
    login_id, wait = open_console(driver, make_user)
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="account"]'))).click()
    form = driver.find_element(By.ID, "passwordForm")
    form.find_element(By.NAME, "current_password").send_keys(E2E_PASSWORD)
    form.find_element(By.NAME, "new_password").send_keys(NEW_PASSWORD)
    form.find_element(By.CSS_SELECTOR, "button[type=submit]").click()
    wait.until(EC.text_to_be_present_in_element((By.ID, "passwordMessage"), "パスワードを変更しました"))

    driver.find_element(By.ID, "logoutButton").click()
    wait.until(EC.url_contains("/master.html"))
    log_in_master(driver, login_id, NEW_PASSWORD)
    wait.until(EC.url_contains("/admin.html"))


# --- 権限 ---

def test_master_can_use_admin_features(driver, db, make_user):
    # マスター管理者の画面は管理者と同じで、ユーザーや任務の管理もできる
    _, wait = open_console(driver, make_user)
    assert driver.find_element(By.CLASS_NAME, "admin-pill").text == "マスター管理者モード"
    assert api(driver, "GET", "/api/tasks") == 200
    regular = make_user()
    driver.refresh()
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="users"]'))).click()
    wait.until(EC.text_to_be_present_in_element((By.ID, "userTableBody"), regular))
    assert api(driver, "PATCH", f"/api/users/{user_row(db, regular)['id']}", {"is_active": False}) == 200
    assert user_row(db, regular)["is_active"] is False


def test_admin_cannot_use_master_apis(driver, db, make_user):
    target = make_user(role="admin")
    log_in(driver, make_user(role="admin"), E2E_PASSWORD)
    WebDriverWait(driver, 10).until(EC.url_contains("/admin.html"))
    target_id = user_row(db, target)["id"]
    assert api(driver, "GET", "/api/master/admins") == 403
    assert api(driver, "POST", "/api/master/admins", {"login_id": "x", "name": "x", "password": "12345678"}) == 403
    assert api(driver, "PATCH", f"/api/master/admins/{target_id}", {"is_active": False}) == 403
    assert api(driver, "POST", f"/api/master/admins/{target_id}/password", {"password": "12345678"}) == 403
    assert user_row(db, target)["is_active"] is True


def test_admin_cannot_deactivate_other_admins_or_see_masters(driver, db, make_user):
    other_admin, master = make_user(role="admin"), make_user(role="master")
    log_in(driver, make_user(role="admin"), E2E_PASSWORD)
    wait = WebDriverWait(driver, 10)
    wait.until(EC.url_contains("/admin.html"))
    # 管理者の有効・無効はマスター管理者だけが変更できる
    assert api(driver, "PATCH", f"/api/users/{user_row(db, other_admin)['id']}", {"is_active": False}) == 403
    assert api(driver, "PATCH", f"/api/users/{user_row(db, master)['id']}", {"is_active": False}) == 404
    assert user_row(db, other_admin)["is_active"] is True and user_row(db, master)["is_active"] is True

    users = driver.execute_async_script(
        "const done = arguments[0]; fetch('/api/users').then((r) => r.json()).then(done);")
    assert master not in [user["login_id"] for user in users]
    assert all(user["role"] != "master" for user in users)


def test_logged_in_master_is_sent_to_admin_page(driver, make_user):
    _, wait = open_console(driver, make_user)
    for page in ("/", "/home.html", "/master.html"):
        driver.get(f"{BASE_URL}{page}")
        wait.until(EC.url_contains("/admin.html"))


def test_sidebar_menu_is_clickable_on_a_short_screen(driver, make_user):
    # マスター管理者はメニューが多い。縦が短い画面でも、下のアカウント欄にメニューが隠れない
    driver.set_window_size(1200, 480)
    _, wait = open_console(driver, make_user)
    for page in ("dashboard", "users", "tasks", "settings", "admins", "account"):
        item = driver.find_element(By.CSS_SELECTOR, f'.nav-item[data-page="{page}"]')
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'})", item)
        wait.until(EC.element_to_be_clickable(item)).click()
        wait.until(EC.visibility_of_element_located((By.ID, f"page-{page}")))
