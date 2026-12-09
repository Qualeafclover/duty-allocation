"""詳細設定のテスト。設定はシステム全体で 1 つなので、rules（conftest.py）でテストの前の値に戻す"""
from datetime import timedelta

from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from conftest import E2E_PASSWORD
from test_access import api
from test_admin import add_task, show_page, unique
from test_login import BASE_URL, log_in
from test_unavailable import (
    a_day_next_month, entries_in_db, insert_entry, local, now_in_db, open_page, set_field,
    submit, wait_for_list,
)

RULES = ("reject_past_unavailable", "reject_overlapping_unavailable")


def rules_in_db(db):
    return db.execute(f"SELECT {', '.join(RULES)} FROM app_settings").fetchone()


def open_settings(driver, make_user, role="admin"):
    log_in(driver, make_user(role=role), E2E_PASSWORD)
    # 一覧は操作のたびに描き直されるので、古くなった行を読んだときはやり直す
    wait = WebDriverWait(driver, 10, ignored_exceptions=[StaleElementReferenceException])
    wait.until(EC.url_contains("/admin.html"))
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="settings"]'))).click()
    wait.until(EC.visibility_of_element_located((By.ID, "settingsForm")))
    # 保存されている値が入るまで待つ
    wait.until(lambda d: d.find_element(By.NAME, RULES[0]).is_selected())
    return wait


def checkbox(driver, name):
    return driver.find_element(By.CSS_SELECTOR, f'#settingsForm input[name="{name}"]')


def save(driver, wait):
    message = driver.find_element(By.ID, "settingsMessage")
    driver.execute_script("arguments[0].hidden = true; arguments[0].textContent = ''", message)
    driver.find_element(By.ID, "saveSettings").click()
    wait.until(lambda d: message.is_displayed() and message.text.strip())
    return message


# --- 管理者画面 ---

def test_admin_turns_rules_off_and_on(driver, db, make_user, rules):
    wait = open_settings(driver, make_user)
    assert all(checkbox(driver, name).is_selected() for name in RULES)

    checkbox(driver, "reject_overlapping_unavailable").click()
    assert "設定を保存しました" in save(driver, wait).text
    assert rules_in_db(db) == {"reject_past_unavailable": True, "reject_overlapping_unavailable": False}

    # 読み込み直しても、保存した値が表示される
    driver.refresh()
    wait.until(EC.visibility_of_element_located((By.ID, "settingsForm")))
    wait.until(lambda d: d.find_element(By.NAME, RULES[0]).is_selected())
    assert not checkbox(driver, "reject_overlapping_unavailable").is_selected()

    checkbox(driver, "reject_past_unavailable").click()
    checkbox(driver, "reject_overlapping_unavailable").click()
    save(driver, wait)
    assert rules_in_db(db) == {"reject_past_unavailable": False, "reject_overlapping_unavailable": True}


def unsaved_rows(driver):
    return [row.find_element(By.TAG_NAME, "input").get_attribute("name")
            for row in driver.find_elements(By.CSS_SELECTOR, ".setting-row.unsaved")]


def test_save_button_shows_only_with_unsaved_changes(driver, db, make_user, rules):
    wait = open_settings(driver, make_user)
    save_button = driver.find_element(By.ID, "saveSettings")
    assert not save_button.is_displayed()
    assert unsaved_rows(driver) == []

    # 変えた項目にだけ印が付き、保存ボタンが出る
    checkbox(driver, "reject_past_unavailable").click()
    assert save_button.is_displayed()
    assert unsaved_rows(driver) == ["reject_past_unavailable"]

    # 元に戻すと、印もボタンも消える
    checkbox(driver, "reject_past_unavailable").click()
    assert not save_button.is_displayed()
    assert unsaved_rows(driver) == []

    # 保存すると、印もボタンも消える
    checkbox(driver, "reject_overlapping_unavailable").click()
    save(driver, wait)
    assert not save_button.is_displayed()
    assert unsaved_rows(driver) == []
    assert rules_in_db(db)["reject_overlapping_unavailable"] is False


def test_unsaved_changes_survive_other_actions(driver, db, make_user, rules):
    """ほかのページで一覧を読み直しても、保存していない変更は消えない"""
    wait = open_settings(driver, make_user)
    checkbox(driver, "reject_past_unavailable").click()

    add_task(driver, wait, unique("設定テスト"), 1)  # 一覧を読み直す（refresh）

    show_page(driver, wait, "settings")
    assert not checkbox(driver, "reject_past_unavailable").is_selected()
    assert unsaved_rows(driver) == ["reject_past_unavailable"]
    assert driver.find_element(By.ID, "saveSettings").is_displayed()
    assert rules_in_db(db)["reject_past_unavailable"] is True


def test_master_can_change_settings(driver, db, make_user, rules):
    driver.get(f"{BASE_URL}/master.html")
    login_id = make_user(role="master")
    driver.find_element(By.ID, "login-id").send_keys(login_id)
    driver.find_element(By.ID, "password").send_keys(E2E_PASSWORD)
    driver.find_element(By.ID, "login-button").click()
    wait = WebDriverWait(driver, 10)
    wait.until(EC.url_contains("/admin.html"))
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="settings"]'))).click()
    wait.until(lambda d: d.find_element(By.NAME, RULES[0]).is_selected())
    checkbox(driver, "reject_past_unavailable").click()
    save(driver, wait)
    assert rules_in_db(db)["reject_past_unavailable"] is False


def test_regular_user_cannot_change_settings(driver, db, make_user, rules):
    log_in(driver, make_user(), E2E_PASSWORD)
    WebDriverWait(driver, 10).until(EC.url_contains("/home.html"))
    assert api(driver, "GET", "/api/settings") == 200
    body = {"reject_past_unavailable": False, "reject_overlapping_unavailable": False}
    assert api(driver, "PUT", "/api/settings", body) == 403
    assert all(rules_in_db(db).values())


# --- マイページの動き ---

def open_calendar_again(driver, wait):
    driver.refresh()
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="calendar"]'))).click()


def test_overlap_is_allowed_when_rule_is_off(driver, db, make_user, rules):
    rules(overlap=False)
    login_id, wait = open_page(driver, make_user)
    day = a_day_next_month()
    insert_entry(db, login_id, local(day, 9), local(day, 12))
    set_field(driver, "start_date", day.isoformat())
    set_field(driver, "start_time", "11:00")
    set_field(driver, "end_time", "15:00")
    assert "登録しました" in submit(driver, wait).text
    wait.until(lambda d: len(entries_in_db(db, login_id)) == 2)


def test_past_date_is_allowed_when_rule_is_off(driver, db, make_user, rules):
    rules(past=False)
    login_id, wait = open_page(driver, make_user)
    yesterday = now_in_db(db).date() - timedelta(days=1)
    set_field(driver, "start_date", yesterday.isoformat())
    assert "登録しました" in submit(driver, wait).text
    wait.until(lambda d: len(entries_in_db(db, login_id)) == 1)


def test_finished_entry_has_buttons_when_past_rule_is_off(driver, db, make_user, rules):
    rules(past=False)
    login_id, wait = open_page(driver, make_user)
    now = now_in_db(db)
    insert_entry(db, login_id, now - timedelta(days=2), now - timedelta(days=1), "終わった日程")
    open_calendar_again(driver, wait)
    driver.find_element(By.ID, "show-past").click()
    wait_for_list(wait, driver, 1)
    buttons = [b.text for b in driver.find_elements(By.CSS_SELECTOR, "#unavailable-list button")]
    assert buttons == ["編集", "削除"]

    driver.find_element(By.XPATH, "//ul[@id='unavailable-list']//button[text()='削除']").click()
    wait.until(lambda d: entries_in_db(db, login_id) == [])


def test_rules_text_follows_settings(driver, make_user, rules):
    _, wait = open_page(driver, make_user)
    rules_text = lambda d: d.find_element(By.ID, "unavailable-rules").text
    wait.until(lambda d: rules_text(d) == "過去の日時や、登録済みの日程と重なる期間は登録できません。"
                                          "すでに始まっている日程は、変更も削除もできません。")

    rules(past=False)
    open_calendar_again(driver, wait)
    wait.until(lambda d: rules_text(d) == "登録済みの日程と重なる期間は登録できません。")

    rules(overlap=False)
    open_calendar_again(driver, wait)
    wait.until(lambda d: rules_text(d) == "過去の日時は登録できません。すでに始まっている日程は、変更も削除もできません。")

    rules(past=False, overlap=False)
    # 画面はルールを読み込んでから表示されるので、メニューを押せた時点で説明は書き換わっている
    open_calendar_again(driver, wait)
    assert rules_text(driver) == ""
