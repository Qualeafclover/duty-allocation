"""管理者が、ユーザーの非番日程を確認・削除するテスト。管理者は「詳細設定」のルールに関係なく、
いつでも削除できる。ユーザーと管理者はテストごとに新しく作る"""
from datetime import timedelta

import pytest
from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from conftest import E2E_PASSWORD
from test_access import api
from test_admin import show_page, wait_for_row
from test_login import log_in
from test_unavailable import entries_in_db, insert_entry, now_in_db, user_id


@pytest.fixture(autouse=True)
def rules_on(rules):
    """ユーザー本人は過去にかかる日程を削除できない設定（初期値）で確かめる。終わったら元に戻る"""


def open_user_unavailable(driver, make_user, login_id, role="admin"):
    """管理者でログインし、ユーザー管理からそのユーザーの「非番日程」を開く"""
    log_in(driver, make_user(role=role), E2E_PASSWORD)
    wait = WebDriverWait(driver, 10, ignored_exceptions=[StaleElementReferenceException])
    wait.until(EC.url_contains("/admin.html"))
    show_page(driver, wait, "users")
    wait_for_row(driver, wait, "userTableBody", login_id).find_element(By.CLASS_NAME, "unavailable-btn").click()
    wait.until(EC.visibility_of_element_located((By.ID, "adminUnavailableList")))
    return wait


def labels(driver):
    return [label.text for label in driver.find_elements(By.CSS_SELECTOR, "#adminUnavailableList .unavailable-label")]


def wait_for_labels(wait, driver, count):
    wait.until(lambda d: len(labels(d)) == count)
    return labels(driver)


def delete_button(driver, text):
    for item in driver.find_elements(By.CSS_SELECTOR, "#adminUnavailableList li"):
        if text in item.text:
            return item.find_element(By.TAG_NAME, "button")
    raise AssertionError(f"{text} の日程がありません")


def test_admin_deletes_a_finished_entry(driver, db, make_user):
    owner = make_user()
    now = now_in_db(db)
    insert_entry(db, owner, now - timedelta(days=2), now - timedelta(days=1), "終わった日程")
    insert_entry(db, owner, now + timedelta(days=1), now + timedelta(days=2), "これからの日程")
    finished_id = entries_in_db(db, owner)[0]["id"]

    # ユーザー本人は、終わった日程を削除できない
    log_in(driver, owner, E2E_PASSWORD)
    WebDriverWait(driver, 10).until(EC.url_contains("/home.html"))
    assert api(driver, "DELETE", f"/api/me/unavailable/{finished_id}") == 400
    driver.delete_all_cookies()

    wait = open_user_unavailable(driver, make_user, owner)
    shown = wait_for_labels(wait, driver, 2)
    # 過去の日程も表示され、終わったことが分かる
    assert shown[0].startswith("［終了］") and "終わった日程" in shown[0]
    assert "これからの日程" in shown[1] and not shown[1].startswith("［")

    delete_button(driver, "終わった日程").click()
    driver.switch_to.alert.accept()
    wait.until(EC.text_to_be_present_in_element((By.ID, "toast"), "削除しました"))
    wait.until(lambda d: [e["details"] for e in entries_in_db(db, owner)] == ["これからの日程"])
    assert "これからの日程" in wait_for_labels(wait, driver, 1)[0]


def test_admin_deletes_a_started_entry(driver, db, make_user):
    owner = make_user()
    now = now_in_db(db)
    insert_entry(db, owner, now - timedelta(hours=1), now + timedelta(hours=1), "進行中の日程")
    wait = open_user_unavailable(driver, make_user, owner)
    assert wait_for_labels(wait, driver, 1)[0].startswith("［進行中］")

    delete_button(driver, "進行中の日程").click()
    driver.switch_to.alert.accept()
    wait.until(lambda d: entries_in_db(db, owner) == [])
    wait.until(EC.text_to_be_present_in_element((By.ID, "adminUnavailableList"), "登録された日程はありません"))


def test_cancel_keeps_the_entry(driver, db, make_user):
    owner = make_user()
    now = now_in_db(db)
    insert_entry(db, owner, now - timedelta(days=2), now - timedelta(days=1), "消さない日程")
    wait = open_user_unavailable(driver, make_user, owner)
    wait_for_labels(wait, driver, 1)

    delete_button(driver, "消さない日程").click()
    driver.switch_to.alert.dismiss()
    assert len(entries_in_db(db, owner)) == 1
    assert len(labels(driver)) == 1


def test_master_can_delete_too(driver, db, make_user):
    owner = make_user()
    now = now_in_db(db)
    insert_entry(db, owner, now - timedelta(days=2), now - timedelta(days=1))
    entry_id = entries_in_db(db, owner)[0]["id"]
    log_in(driver, make_user(role="master"), E2E_PASSWORD)
    WebDriverWait(driver, 10).until(EC.url_contains("/admin.html"))
    assert api(driver, "DELETE", f"/api/users/{user_id(db, owner)}/unavailable/{entry_id}") == 204
    assert entries_in_db(db, owner) == []


def test_regular_user_cannot_use_admin_apis(driver, db, make_user):
    owner = make_user()
    now = now_in_db(db)
    insert_entry(db, owner, now - timedelta(days=2), now - timedelta(days=1), "他人の日程")
    entry_id = entries_in_db(db, owner)[0]["id"]

    log_in(driver, make_user(), E2E_PASSWORD)
    WebDriverWait(driver, 10).until(EC.url_contains("/home.html"))
    owner_id = user_id(db, owner)
    assert api(driver, "GET", f"/api/users/{owner_id}/unavailable") == 403
    assert api(driver, "DELETE", f"/api/users/{owner_id}/unavailable/{entry_id}") == 403
    assert len(entries_in_db(db, owner)) == 1


def test_wrong_user_id_does_not_delete(driver, db, make_user):
    owner, other = make_user(), make_user()
    now = now_in_db(db)
    insert_entry(db, owner, now - timedelta(days=2), now - timedelta(days=1))
    entry_id = entries_in_db(db, owner)[0]["id"]
    open_user_unavailable(driver, make_user, other)
    assert api(driver, "DELETE", f"/api/users/{user_id(db, other)}/unavailable/{entry_id}") == 404
    assert len(entries_in_db(db, owner)) == 1
