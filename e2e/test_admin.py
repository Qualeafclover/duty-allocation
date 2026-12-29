import uuid

from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from test_access import api
from test_login import log_in

# 行は削除できないので、実行のたびに新しい名前を使う（テストのデータは残ってよい）
PASSWORD = "e2e-password"


def unique(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def open_admin(driver):
    log_in(driver, "admin", "admin-password")
    # 一覧は操作のたびに描き直されるので、古くなった行を読んだときはやり直す
    wait = WebDriverWait(driver, 10, ignored_exceptions=[StaleElementReferenceException])
    wait.until(EC.url_contains("/admin.html"))
    return wait


def show_page(driver, wait, page):
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, f'.nav-item[data-page="{page}"]'))).click()


def set_show_admins(driver, checked):
    """ユーザー一覧の「管理者も表示」のチェックを切り替える"""
    checkbox = driver.find_element(By.ID, "userShowAdmins")
    if checkbox.is_selected() != checked:
        checkbox.click()


def set_show_inactive(driver, page, checked):
    """「無効も表示」のチェックを切り替える（page は "users" か "tasks"）"""
    checkbox = driver.find_element(By.ID, f"{page[:-1]}ShowInactive")
    if checkbox.is_selected() != checked:
        checkbox.click()


def table_row(driver, table_id, text):
    for row in driver.find_elements(By.CSS_SELECTOR, f"#{table_id} tr"):
        if text in row.text:
            return row
    return None


def wait_for_row(driver, wait, table_id, text):
    wait.until(lambda d: table_row(d, table_id, text) is not None)
    return table_row(driver, table_id, text)


def row_is_active(row):
    """状態バッジで判定する（行の文字にはボタンの「有効にする」なども含まれるため）"""
    return "inactive" not in row.find_element(By.CLASS_NAME, "status-badge").get_attribute("class")


def wait_for_db(wait, db, query, params, expected):
    """画面の操作は非同期なので、データベースの値が期待どおりになるまで待つ"""
    def check(_):
        row = db.execute(query, params).fetchone()
        return row is not None and all(row[key] == value for key, value in expected.items())
    wait.until(check, message=f"DB が {expected} になりませんでした: {params}")


def user_in_db(wait, db, login_id, **expected):
    wait_for_db(wait, db, "SELECT * FROM users WHERE login_id = %s", (login_id,), expected)


def task_in_db(wait, db, name, **expected):
    wait_for_db(wait, db, "SELECT * FROM task_type WHERE name = %s", (name,), expected)


def add_user(driver, wait, login_id, name):
    show_page(driver, wait, "users")
    driver.find_element(By.ID, "addUserBtn").click()
    driver.find_element(By.ID, "field-name").send_keys(name)
    driver.find_element(By.ID, "field-login_id").send_keys(login_id)
    driver.find_element(By.ID, "field-password").send_keys(PASSWORD)
    driver.find_element(By.ID, "saveModal").click()
    wait_for_row(driver, wait, "userTableBody", login_id)


def add_task(driver, wait, name, points):
    show_page(driver, wait, "tasks")
    driver.find_element(By.ID, "addTaskBtn").click()
    driver.find_element(By.ID, "field-name").send_keys(name)
    points_input = driver.find_element(By.ID, "field-points")
    points_input.clear()
    points_input.send_keys(str(points))
    driver.find_element(By.ID, "saveModal").click()
    wait_for_row(driver, wait, "taskTableBody", name)


def set_active(driver, wait, page, text, active):
    """一覧の行の「有効にする」「無効にする」を押す。無効の行も探せるよう「無効も表示」をオンにする"""
    table_id = f"{page[:-1]}TableBody"
    show_page(driver, wait, page)
    set_show_inactive(driver, page, True)
    button_class = "activate-btn" if active else "deactivate-btn"
    wait_for_row(driver, wait, table_id, text).find_element(By.CLASS_NAME, button_class).click()
    if not active:
        driver.switch_to.alert.accept()  # 無効にするときだけ確認ダイアログが出る
    wait.until(lambda d: row_is_active(table_row(d, table_id, text)) == active)


def log_out(driver, wait):
    driver.find_element(By.ID, "logoutButton").click()
    wait.until(EC.presence_of_element_located((By.ID, "login-form")))


def test_dashboard_counts_users_and_admins_separately(driver, db):
    wait = open_admin(driver)
    counts = db.execute(
        "SELECT count(*) FILTER (WHERE role = 'user') AS users, count(*) FILTER (WHERE role = 'admin') AS admins "
        "FROM users WHERE is_active"
    ).fetchone()
    wait.until(lambda d: d.find_element(By.ID, "userCount").text == str(counts["users"]))
    assert driver.find_element(By.ID, "adminCount").text == str(counts["admins"])


def test_admins_are_hidden_until_toggled(driver, make_user):
    other_admin, regular = make_user(role="admin"), make_user()
    wait = open_admin(driver)
    show_page(driver, wait, "users")
    wait_for_row(driver, wait, "userTableBody", regular)
    assert table_row(driver, "userTableBody", other_admin) is None
    assert table_row(driver, "userTableBody", "管理者") is None  # サンプルの管理者（自分）も出ない

    set_show_admins(driver, True)
    wait_for_row(driver, wait, "userTableBody", other_admin)
    wait_for_row(driver, wait, "userTableBody", "管理者")
    assert table_row(driver, "userTableBody", regular) is not None

    set_show_admins(driver, False)
    wait.until(lambda d: table_row(d, "userTableBody", other_admin) is None)


def test_admin_cannot_deactivate_self(driver):
    wait = open_admin(driver)
    show_page(driver, wait, "users")
    set_show_admins(driver, True)
    row = wait_for_row(driver, wait, "userTableBody", "admin")
    assert row.find_elements(By.TAG_NAME, "button") == []


def test_added_user_is_saved_with_hashed_password(driver, db):
    login_id = unique("e2e-user")
    wait = open_admin(driver)
    add_user(driver, wait, login_id, "E2E ユーザー")

    user_in_db(wait, db, login_id, name="E2E ユーザー", role="user", is_active=True)
    password_hash = db.execute(
        "SELECT password_hash FROM users WHERE login_id = %s", (login_id,)
    ).fetchone()["password_hash"]
    assert password_hash.startswith("$argon2")
    assert PASSWORD not in password_hash


def test_user_deactivate_and_reactivate(driver, db):
    login_id = unique("e2e-user")
    wait = open_admin(driver)
    add_user(driver, wait, login_id, "E2E 切り替え")

    set_active(driver, wait, "users", login_id, active=False)
    user_in_db(wait, db, login_id, is_active=False)
    # 無効のユーザーは、「無効も表示」をオフにすると一覧から消える
    set_show_inactive(driver, "users", False)
    wait.until(lambda d: table_row(d, "userTableBody", login_id) is None)

    # 無効のあいだはログインできない
    log_out(driver, wait)
    log_in(driver, login_id, PASSWORD)
    wait.until(EC.text_to_be_present_in_element((By.ID, "error"), "無効"))
    assert "/home.html" not in driver.current_url

    # 有効に戻すとログインできる
    open_admin(driver)
    set_active(driver, wait, "users", login_id, active=True)
    user_in_db(wait, db, login_id, is_active=True)
    log_out(driver, wait)
    log_in(driver, login_id, PASSWORD)
    wait.until(EC.url_contains("/home.html"))


def test_task_add_deactivate_and_reactivate(driver, db):
    name = unique("E2E 任務")
    wait = open_admin(driver)
    add_task(driver, wait, name, 5)
    task_in_db(wait, db, name, points=5, is_active=True)

    set_active(driver, wait, "tasks", name, active=False)
    task_in_db(wait, db, name, is_active=False)

    set_active(driver, wait, "tasks", name, active=True)
    task_in_db(wait, db, name, is_active=True)


def test_mixed_users_and_tasks_change_only_the_right_rows(driver, db):
    """ユーザーと任務を交互に操作し、押した行だけが変わることを確かめる"""
    user_a, user_b = unique("e2e-a"), unique("e2e-b")
    task_a, task_b = unique("E2E 任務A"), unique("E2E 任務B")
    wait = open_admin(driver)

    add_user(driver, wait, user_a, "E2E A")
    add_task(driver, wait, task_a, 2)
    add_user(driver, wait, user_b, "E2E B")
    add_task(driver, wait, task_b, 3)

    set_active(driver, wait, "users", user_a, active=False)
    set_active(driver, wait, "tasks", task_b, active=False)
    user_in_db(wait, db, user_a, is_active=False)
    user_in_db(wait, db, user_b, is_active=True)
    task_in_db(wait, db, task_a, points=2, is_active=True)
    task_in_db(wait, db, task_b, points=3, is_active=False)

    set_active(driver, wait, "users", user_a, active=True)
    set_active(driver, wait, "users", user_b, active=False)
    set_active(driver, wait, "tasks", task_a, active=False)
    user_in_db(wait, db, user_a, is_active=True)
    user_in_db(wait, db, user_b, is_active=False)
    task_in_db(wait, db, task_a, is_active=False)
    task_in_db(wait, db, task_b, is_active=False)

    # 読み込み直しても、データベースと同じ状態が表示される
    driver.refresh()
    wait.until(EC.url_contains("/admin.html"))
    show_page(driver, wait, "users")
    set_show_inactive(driver, "users", True)
    assert row_is_active(wait_for_row(driver, wait, "userTableBody", user_a))
    assert not row_is_active(wait_for_row(driver, wait, "userTableBody", user_b))
    show_page(driver, wait, "tasks")
    set_show_inactive(driver, "tasks", True)
    assert not row_is_active(wait_for_row(driver, wait, "taskTableBody", task_a))
    assert not row_is_active(wait_for_row(driver, wait, "taskTableBody", task_b))


# --- ポイントの調整 ---


def open_points_form(driver, wait, login_id, points, reason=""):
    show_page(driver, wait, "users")
    wait_for_row(driver, wait, "userTableBody", login_id).find_element(By.CLASS_NAME, "adjust-btn").click()
    points_input = driver.find_element(By.ID, "field-points")
    points_input.clear()
    points_input.send_keys(str(points))
    if reason:
        driver.find_element(By.ID, "field-reason").send_keys(reason)
    driver.find_element(By.ID, "saveModal").click()


def test_points_are_added_and_subtracted(driver, db, make_user):
    target, other = make_user(), make_user()
    wait = open_admin(driver)

    # 上書きではなく加算され、負の数では減算される
    for points, total, toast_text in [(5, 5, "5 pt を加算しました"), (3, 8, "3 pt を加算しました"), (-2, 6, "2 pt を減算しました")]:
        open_points_form(driver, wait, target, points)
        user_in_db(wait, db, target, task_points=total)
        wait.until(lambda d: f"{total} pt" in table_row(d, "userTableBody", target).text)
        wait.until(EC.text_to_be_present_in_element((By.ID, "toast"), toast_text))
        wait.until(lambda d: not modal_is_open(d))
    user_in_db(wait, db, other, task_points=0)

    # 本人のマイページにも反映される
    log_out(driver, wait)
    log_in(driver, target, PASSWORD)
    wait.until(EC.text_to_be_present_in_element((By.ID, "points"), "6 pt"))


def test_points_cannot_go_below_zero(driver, db, make_user):
    login_id = make_user()
    db.execute("UPDATE users SET task_points = 3 WHERE login_id = %s", (login_id,))
    wait = open_admin(driver)

    open_points_form(driver, wait, login_id, -5)
    wait.until(EC.text_to_be_present_in_element((By.ID, "formError"), "0 未満にできません"))
    user_in_db(wait, db, login_id, task_points=3)

    # ちょうど 0 になるのはよい
    driver.find_element(By.ID, "cancelModal").click()
    open_points_form(driver, wait, login_id, -3)
    user_in_db(wait, db, login_id, task_points=0)


def test_invalid_points_are_rejected(driver, db, make_user):
    login_id = make_user()
    user_id = db.execute("SELECT id FROM users WHERE login_id = %s", (login_id,)).fetchone()["id"]
    wait = open_admin(driver)
    # ブラウザーの入力チェックで止まる値
    for points in (1.5, 100001, -100001):
        open_points_form(driver, wait, login_id, points)
        assert modal_is_open(driver)
        assert field_is_invalid(driver, "field-points")
        driver.find_element(By.ID, "cancelModal").click()
        assert api(driver, "POST", f"/api/users/{user_id}/points", {"points": points}) == 422
    # 0 はブラウザーでは止められないので、サーバーのエラーを表示する
    open_points_form(driver, wait, login_id, 0)
    wait.until(EC.text_to_be_present_in_element((By.ID, "formError"), "0 以外"))
    driver.find_element(By.ID, "cancelModal").click()
    assert api(driver, "POST", f"/api/users/{user_id}/points", {"points": 0}) == 422
    user_in_db(wait, db, login_id, task_points=0)


def test_reason_is_optional(driver, db, make_user):
    login_id = make_user()
    wait = open_admin(driver)
    open_points_form(driver, wait, login_id, 2)
    user_in_db(wait, db, login_id, task_points=2)
    assert driver.find_element(By.ID, "field-reason").get_attribute("required") is None
    # 理由がなくても、記録に残る（理由のある記録は e2e/test_logs.py）
    log = db.execute(
        "SELECT l.details FROM log l JOIN users u ON u.id = l.user_id "
        "WHERE u.login_id = %s AND l.event_name = 'points_adjusted'", (login_id,)
    ).fetchone()
    assert log["details"].endswith("（0 pt → 2 pt）。理由の入力はありません")


def test_points_total_over_limit_is_rejected(driver, db, make_user):
    login_id = make_user()
    limit = 2**31 - 1
    db.execute("UPDATE users SET task_points = %s WHERE login_id = %s", (limit, login_id))
    wait = open_admin(driver)
    open_points_form(driver, wait, login_id, 1)
    wait.until(EC.text_to_be_present_in_element((By.ID, "formError"), "上限"))
    user_in_db(wait, db, login_id, task_points=limit)


def test_points_only_for_active_regular_users(driver, db, make_user):
    login_id = make_user()
    user_id = db.execute(
        "UPDATE users SET is_active = false WHERE login_id = %s RETURNING id", (login_id,)
    ).fetchone()["id"]
    admin = db.execute("SELECT id, task_points FROM users WHERE login_id = 'admin'").fetchone()
    wait = open_admin(driver)
    show_page(driver, wait, "users")
    set_show_inactive(driver, "users", True)
    row = wait_for_row(driver, wait, "userTableBody", login_id)
    assert row.find_elements(By.CLASS_NAME, "adjust-btn") == []

    # 管理者の行にはポイントもボタンも出ない
    set_show_admins(driver, True)
    admin_row = wait_for_row(driver, wait, "userTableBody", "管理者")  # サンプルの管理者の表示名
    assert admin_row.find_elements(By.CLASS_NAME, "adjust-btn") == []
    assert admin_row.find_elements(By.TAG_NAME, "td")[2].text == "—"

    assert api(driver, "POST", f"/api/users/{user_id}/points", {"points": 1}) == 400
    assert api(driver, "POST", f"/api/users/{admin['id']}/points", {"points": 1}) == 400
    assert api(driver, "POST", "/api/users/2147483647/points", {"points": 1}) == 404
    user_in_db(wait, db, login_id, task_points=0)
    user_in_db(wait, db, "admin", task_points=admin["task_points"])


# --- 入力エラー ---
# ブラウザーの入力チェック（minlength など）と、それを通さずに API を呼んだときのサーバーのチェックの両方を確かめる


def open_user_form(driver, wait, login_id, name, password):
    show_page(driver, wait, "users")
    driver.find_element(By.ID, "addUserBtn").click()
    driver.find_element(By.ID, "field-name").send_keys(name)
    driver.find_element(By.ID, "field-login_id").send_keys(login_id)
    driver.find_element(By.ID, "field-password").send_keys(password)
    driver.find_element(By.ID, "saveModal").click()


def open_task_form(driver, wait, name, points):
    show_page(driver, wait, "tasks")
    driver.find_element(By.ID, "addTaskBtn").click()
    driver.find_element(By.ID, "field-name").send_keys(name)
    points_input = driver.find_element(By.ID, "field-points")
    points_input.clear()
    points_input.send_keys(str(points))
    driver.find_element(By.ID, "saveModal").click()


def modal_is_open(driver):
    return "hidden" not in driver.find_element(By.ID, "modalBackdrop").get_attribute("class")


def field_is_invalid(driver, field_id):
    return not driver.execute_script("return arguments[0].checkValidity()", driver.find_element(By.ID, field_id))


def test_duplicate_user_id_shows_error(driver, db):
    wait = open_admin(driver)
    open_user_form(driver, wait, "alice", "別のアリス", PASSWORD)

    wait.until(EC.text_to_be_present_in_element((By.ID, "formError"), "すでに使われています"))
    assert modal_is_open(driver)
    rows = db.execute("SELECT name FROM users WHERE login_id = 'alice'").fetchall()
    assert rows == [{"name": "Alice"}]  # 元のユーザーは上書きされない


def test_short_password_is_rejected(driver, db):
    login_id = unique("e2e-short")
    wait = open_admin(driver)
    open_user_form(driver, wait, login_id, "短いパスワード", "1234567")  # 7 文字

    assert modal_is_open(driver)
    assert field_is_invalid(driver, "field-password")
    # 画面のチェックを通さずに送っても、サーバーが断る
    assert api(driver, "POST", "/api/users",
               {"login_id": login_id, "name": "短いパスワード", "password": "1234567"}) == 422
    assert db.execute("SELECT 1 FROM users WHERE login_id = %s", (login_id,)).fetchone() is None


def test_task_points_must_be_positive(driver, db):
    name = unique("E2E 0点")
    wait = open_admin(driver)
    open_task_form(driver, wait, name, 0)

    assert modal_is_open(driver)
    assert field_is_invalid(driver, "field-points")
    for points in (0, -5):
        assert api(driver, "POST", "/api/tasks", {"name": name, "points": points}) == 422
    assert db.execute("SELECT 1 FROM task_type WHERE name = %s", (name,)).fetchone() is None


def test_blank_names_are_rejected_by_the_server(driver, db):
    """空白だけの名前は、ブラウザーの required では防げないのでサーバーが断る"""
    login_id = unique("e2e-blank")
    open_admin(driver)
    assert api(driver, "POST", "/api/users", {"login_id": login_id, "name": "   ", "password": PASSWORD}) == 422
    assert api(driver, "POST", "/api/tasks", {"name": "   ", "points": 1}) == 422
    assert db.execute("SELECT 1 FROM users WHERE login_id = %s", (login_id,)).fetchone() is None


# --- 管理者のパスワード変更 ---
# サンプルの admin のパスワードを変えると他のテストに影響するので、テストごとに管理者を作る

def open_account_page(driver, make_user):
    login_id = make_user(role="admin")
    log_in(driver, login_id, PASSWORD)
    wait = WebDriverWait(driver, 10)
    wait.until(EC.url_contains("/admin.html"))
    show_page(driver, wait, "account")
    wait.until(EC.visibility_of_element_located((By.ID, "passwordForm")))
    return login_id, wait


def change_admin_password(driver, wait, current, new):
    form = driver.find_element(By.ID, "passwordForm")
    form.find_element(By.NAME, "current_password").send_keys(current)
    form.find_element(By.NAME, "new_password").send_keys(new)
    form.find_element(By.CSS_SELECTOR, "button[type=submit]").click()
    message = driver.find_element(By.ID, "passwordMessage")
    wait.until(lambda d: message.is_displayed() and message.text.strip())
    return message


def test_admin_can_change_own_password(driver, make_user):
    login_id, wait = open_account_page(driver, make_user)
    message = change_admin_password(driver, wait, PASSWORD, "new-admin-password")
    assert "パスワードを変更しました" in message.text
    assert "success" in message.get_attribute("class")
    assert driver.find_element(By.NAME, "current_password").get_attribute("value") == ""

    log_out(driver, wait)
    log_in(driver, login_id, PASSWORD)
    wait.until(EC.text_to_be_present_in_element((By.ID, "error"), "パスワードが違います"))
    log_in(driver, login_id, "new-admin-password")
    wait.until(EC.url_contains("/admin.html"))


def test_admin_wrong_current_password_shows_error(driver, db, make_user):
    login_id, wait = open_account_page(driver, make_user)
    before = db.execute("SELECT password_hash FROM users WHERE login_id = %s", (login_id,)).fetchone()
    message = change_admin_password(driver, wait, "not-my-password", "new-admin-password")
    assert message.text == "現在のパスワードが違います"
    assert "error" in message.get_attribute("class")
    after = db.execute("SELECT password_hash FROM users WHERE login_id = %s", (login_id,)).fetchone()
    assert after == before


def test_account_page_opens_from_url(driver, make_user):
    _, wait = open_account_page(driver, make_user)
    driver.refresh()
    wait.until(EC.visibility_of_element_located((By.ID, "passwordForm")))
    assert driver.find_element(By.ID, "breadcrumbCurrent").text == "アカウント設定"
