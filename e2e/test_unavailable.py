"""非番日時登録のテスト。テストごとに新しいユーザーを作るので、
ほかのテストや開発用のデータには影響しない"""
from datetime import date, datetime, timedelta

import pytest
from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from conftest import E2E_PASSWORD
from test_access import api
from test_login import log_in


@pytest.fixture(autouse=True)
def rules_on(rules):
    """このファイルのテストは、非番日時登録のルールがどちらもオンの状態で確かめる（終わったら元に戻る）"""


def a_day_next_month():
    """カレンダーの移動が 1 回で済むよう、来月の 10 日を使う"""
    first_of_next_month = (date.today().replace(day=1) + timedelta(days=32)).replace(day=1)
    return first_of_next_month.replace(day=10)


def local(day, hour=0, minute=0):
    """タイムゾーンなしの日本時間（データベースに保存される形）"""
    return datetime(day.year, day.month, day.day, hour, minute)


def now_in_db(db):
    """データベースの現在時刻（日本時間）。テストを動かすパソコンのタイムゾーンに左右されない"""
    return db.execute("SELECT LOCALTIMESTAMP AS now").fetchone()["now"]


def open_page(driver, make_user):
    login_id = make_user()
    log_in(driver, login_id, E2E_PASSWORD)
    # 一覧は操作のたびに描き直されるので、古くなった要素を読んだときはやり直す
    wait = WebDriverWait(driver, 10, ignored_exceptions=[StaleElementReferenceException])
    wait.until(EC.url_contains("/home.html"))
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="calendar"]'))).click()
    wait.until(EC.visibility_of_element_located((By.ID, "unavailable-form")))
    return login_id, wait


def user_id(db, login_id):
    return db.execute("SELECT id FROM users WHERE login_id = %s", (login_id,)).fetchone()["id"]


def entries_in_db(db, login_id):
    return db.execute(
        "SELECT * FROM unavailable WHERE user_id = %s ORDER BY start_dt", (user_id(db, login_id),)
    ).fetchall()


def insert_entry(db, login_id, start, end, details=None):
    db.execute(
        "INSERT INTO unavailable (user_id, start_dt, end_dt, details) VALUES (%s, %s, %s, %s)",
        (user_id(db, login_id), start, end, details),
    )


def set_field(driver, name, value):
    """日付・時刻の入力欄に値を入れる。send_keys だと入力の順番がブラウザーの言語設定で
    変わるため、JavaScript で値を入れて、人が選んだときと同じ change イベントを起こす"""
    driver.execute_script(
        """
        const field = document.getElementById("unavailable-form").elements[arguments[0]];
        field.value = arguments[1];
        field.dispatchEvent(new Event("change"));
        """,
        name, value,
    )


def submit(driver, wait):
    message = driver.find_element(By.ID, "unavailable-message")
    driver.execute_script("arguments[0].textContent = ''", message)
    driver.find_element(By.CSS_SELECTOR, "#unavailable-form button[type=submit]").click()
    wait.until(lambda d: message.text.strip())
    return message


def list_labels(driver):
    return [label.text for label in driver.find_elements(By.CLASS_NAME, "unavailable-label")]


def wait_for_list(wait, driver, count):
    wait.until(lambda d: len(list_labels(d)) == count)
    return list_labels(driver)


def calendar_cell(driver, day):
    """カレンダーをその月まで進め、その日のマスを返す"""
    for _ in range(24):
        if driver.find_element(By.ID, "calendar-month").text == f"{day.year}年{day.month}月":
            break
        driver.find_element(By.ID, "calendar-next").click()
    for cell in driver.find_elements(By.CSS_SELECTOR, "#unavailable-calendar .calendar-day"):
        if cell.text == str(day.day):
            return cell
    raise AssertionError(f"カレンダーに {day} がありません")


# --- 登録 ---

def test_picking_one_date_registers_a_full_day(driver, db, make_user):
    login_id, wait = open_page(driver, make_user)
    day = a_day_next_month()
    # 開始日だけ選ぶと、終了日が同じ日になり、時刻は初期値の 0:00〜23:59 のまま
    set_field(driver, "start_date", day.isoformat())
    assert driver.find_element(By.NAME, "end_date").get_attribute("value") == day.isoformat()
    submit(driver, wait)

    wait.until(lambda d: len(entries_in_db(db, login_id)) == 1)
    entry = entries_in_db(db, login_id)[0]
    # 23:59 は「その日の終わりまで」として、翌日 0:00 で保存される
    assert (entry["start_dt"], entry["end_dt"]) == (local(day), local(day + timedelta(days=1)))
    label = wait_for_list(wait, driver, 1)[0]
    assert "00:00" in label and "23:59" in label
    assert "unavailable" in calendar_cell(driver, day).get_attribute("class")


def test_part_of_a_day_is_striped(driver, db, make_user):
    login_id, wait = open_page(driver, make_user)
    day = a_day_next_month()
    set_field(driver, "start_date", day.isoformat())
    set_field(driver, "start_time", "09:00")
    set_field(driver, "end_time", "12:30")
    submit(driver, wait)

    wait.until(lambda d: len(entries_in_db(db, login_id)) == 1)
    entry = entries_in_db(db, login_id)[0]
    assert (entry["start_dt"], entry["end_dt"]) == (local(day, 9), local(day, 12, 30))
    wait_for_list(wait, driver, 1)
    assert "partial" in calendar_cell(driver, day).get_attribute("class")


def test_two_halves_make_a_full_day(driver, db, make_user):
    login_id, wait = open_page(driver, make_user)
    day = a_day_next_month()
    insert_entry(db, login_id, local(day), local(day, 12))
    insert_entry(db, login_id, local(day, 12), local(day + timedelta(days=1)))
    driver.refresh()
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="calendar"]'))).click()
    wait_for_list(wait, driver, 2)
    assert "unavailable" in calendar_cell(driver, day).get_attribute("class")


# --- 編集・削除 ---

def test_edit_fills_the_form_and_saves(driver, db, make_user):
    login_id, wait = open_page(driver, make_user)
    day = a_day_next_month()
    insert_entry(db, login_id, local(day), local(day + timedelta(days=1)), "編集前")
    driver.refresh()
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="calendar"]'))).click()
    wait_for_list(wait, driver, 1)

    driver.find_element(By.XPATH, "//ul[@id='unavailable-list']//button[text()='編集']").click()
    form = driver.find_element(By.ID, "unavailable-form")
    filled = [form.find_element(By.NAME, name).get_attribute("value")
              for name in ("start_date", "start_time", "end_date", "end_time", "details")]
    # 翌日 0:00 で終わる日程は、その日の 23:59 までとして入力欄に入る
    assert filled == [day.isoformat(), "00:00", day.isoformat(), "23:59", "編集前"]

    set_field(driver, "start_time", "10:00")
    assert "変更しました" in submit(driver, wait).text
    wait.until(lambda d: entries_in_db(db, login_id)[0]["start_dt"] == local(day, 10))


def test_delete_removes_the_entry(driver, db, make_user):
    login_id, wait = open_page(driver, make_user)
    insert_entry(db, login_id, local(a_day_next_month()), local(a_day_next_month(), 12))
    driver.refresh()
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="calendar"]'))).click()
    wait_for_list(wait, driver, 1)

    driver.find_element(By.XPATH, "//ul[@id='unavailable-list']//button[text()='削除']").click()
    wait.until(EC.text_to_be_present_in_element((By.ID, "unavailable-message"), "削除しました"))
    wait.until(lambda d: entries_in_db(db, login_id) == [])
    wait_for_list(wait, driver, 0)


def test_other_users_entries_are_off_limits(driver, db, make_user):
    owner = make_user()
    insert_entry(db, owner, local(a_day_next_month()), local(a_day_next_month(), 12), "他人の日程")
    entry_id = entries_in_db(db, owner)[0]["id"]

    open_page(driver, make_user)
    assert "他人の日程" not in driver.find_element(By.ID, "unavailable-list").text
    body = {"start_dt": "2030-01-01T00:00:00", "end_dt": "2030-01-02T00:00:00", "details": "乗っ取り"}
    assert api(driver, "PUT", f"/api/me/unavailable/{entry_id}", body) == 404
    assert api(driver, "DELETE", f"/api/me/unavailable/{entry_id}") == 404
    assert entries_in_db(db, owner)[0]["details"] == "他人の日程"


# --- 過去の日程 ---

def test_past_entries_are_hidden_until_toggled(driver, db, make_user):
    login_id, wait = open_page(driver, make_user)
    now = now_in_db(db)
    insert_entry(db, login_id, now - timedelta(days=2), now - timedelta(days=1), "終わった日程")
    insert_entry(db, login_id, now - timedelta(hours=1), now + timedelta(hours=1), "今の日程")
    driver.refresh()
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="calendar"]'))).click()

    # 終了日時を過ぎた日程だけ隠れる（始まっていても、終わっていなければ表示する）
    labels = wait_for_list(wait, driver, 1)
    assert "今の日程" in labels[0]

    driver.find_element(By.ID, "show-past").click()
    labels = wait_for_list(wait, driver, 2)
    assert "終わった日程" in labels[0]
    assert "past" in driver.find_element(By.CSS_SELECTOR, "#unavailable-list li").get_attribute("class")

    driver.find_element(By.ID, "show-past").click()
    wait_for_list(wait, driver, 1)


# --- エラー表示 ---

def test_end_before_start_shows_error(driver, db, make_user):
    login_id, wait = open_page(driver, make_user)
    day = a_day_next_month()
    set_field(driver, "start_date", day.isoformat())
    set_field(driver, "start_time", "12:00")
    set_field(driver, "end_time", "09:00")
    message = submit(driver, wait)
    assert "終了日時は開始日時より後" in message.text
    assert "error" in message.get_attribute("class")
    assert entries_in_db(db, login_id) == []


def test_impossible_date_shows_error(driver, db, make_user):
    login_id, wait = open_page(driver, make_user)
    # ブラウザーの日付欄には 6 桁の年も入力できてしまう
    driver.execute_script("""
        const form = document.getElementById("unavailable-form");
        form.noValidate = true;
        form.elements.start_date.type = "text";
        form.elements.end_date.type = "text";
    """)
    set_field(driver, "start_date", "202600-01-01")
    set_field(driver, "end_date", "202600-01-02")
    assert submit(driver, wait).text == "日時を正しく入力してください。"
    assert entries_in_db(db, login_id) == []


def test_server_validation_error_is_readable(driver, db, make_user):
    # FastAPI の入力チェック（422）では detail が配列になる。[object Object] と出ないこと
    login_id, wait = open_page(driver, make_user)
    set_field(driver, "start_date", a_day_next_month().isoformat())
    driver.execute_script("""
        const details = document.getElementById("details");
        details.removeAttribute("maxlength");
        details.value = "あ".repeat(501);
    """)
    assert submit(driver, wait).text == "入力内容を確認してください。"
    assert entries_in_db(db, login_id) == []


# --- 過去の日時・期間の重なり ---

def test_past_date_is_rejected(driver, db, make_user):
    login_id, wait = open_page(driver, make_user)
    yesterday = now_in_db(db).date() - timedelta(days=1)
    set_field(driver, "start_date", yesterday.isoformat())
    message = submit(driver, wait)
    assert "過去の日時は登録できません" in message.text
    assert "error" in message.get_attribute("class")
    assert entries_in_db(db, login_id) == []


def test_overlapping_entry_is_rejected(driver, db, make_user):
    login_id, wait = open_page(driver, make_user)
    day = a_day_next_month()
    insert_entry(db, login_id, local(day, 9), local(day, 12))
    set_field(driver, "start_date", day.isoformat())
    set_field(driver, "start_time", "11:00")
    set_field(driver, "end_time", "15:00")
    message = submit(driver, wait)
    assert "期間が重なっています" in message.text
    assert "error" in message.get_attribute("class")
    assert len(entries_in_db(db, login_id)) == 1


def test_editing_into_another_entry_is_rejected(driver, db, make_user):
    login_id, wait = open_page(driver, make_user)
    day = a_day_next_month()
    insert_entry(db, login_id, local(day, 9), local(day, 12), "朝")
    insert_entry(db, login_id, local(day, 13), local(day, 15), "昼")
    driver.refresh()
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="calendar"]'))).click()
    wait_for_list(wait, driver, 2)

    driver.find_element(By.XPATH, "//ul[@id='unavailable-list']/li[1]//button[text()='編集']").click()
    set_field(driver, "end_time", "14:00")
    assert "期間が重なっています" in submit(driver, wait).text
    assert entries_in_db(db, login_id)[0]["end_dt"] == local(day, 12)


def test_only_future_entries_have_buttons(driver, db, make_user):
    """すでに始まっている日程（終わった日程も含む）は、変更も削除もできないのでボタンを出さない"""
    login_id, wait = open_page(driver, make_user)
    now = now_in_db(db)
    insert_entry(db, login_id, now - timedelta(days=2), now - timedelta(days=1), "終わった日程")
    insert_entry(db, login_id, now - timedelta(hours=1), now + timedelta(hours=1), "今の日程")
    insert_entry(db, login_id, now + timedelta(days=1), now + timedelta(days=2), "これからの日程")
    driver.refresh()
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="calendar"]'))).click()
    driver.find_element(By.ID, "show-past").click()
    wait_for_list(wait, driver, 3)
    buttons = [[b.text for b in item.find_elements(By.TAG_NAME, "button")]
               for item in driver.find_elements(By.CSS_SELECTOR, "#unavailable-list li")]
    assert buttons == [[], [], ["編集", "削除"]]


def test_entry_touching_the_past_cannot_be_changed_by_api(driver, db, make_user):
    """画面にボタンがなくても、API を直接呼べば送れるので、サーバーでも断る"""
    login_id, _ = open_page(driver, make_user)
    now = now_in_db(db)
    insert_entry(db, login_id, now - timedelta(hours=1), now + timedelta(hours=1), "今の日程")
    entry_id = entries_in_db(db, login_id)[0]["id"]
    body = {"start_dt": "2030-01-01T00:00:00", "end_dt": "2030-01-02T00:00:00", "details": "過去から外す"}
    assert api(driver, "PUT", f"/api/me/unavailable/{entry_id}", body) == 400
    assert api(driver, "DELETE", f"/api/me/unavailable/{entry_id}") == 400
    assert entries_in_db(db, login_id)[0]["details"] == "今の日程"


# --- 公開メモ ---

def test_memo_is_limited_to_500_characters(driver, make_user):
    open_page(driver, make_user)
    driver.find_element(By.ID, "details").send_keys("あ" * 505)
    assert len(driver.find_element(By.ID, "details").get_attribute("value")) == 500
    count = driver.find_element(By.ID, "details-count")
    assert count.text == "500 / 500"
    assert "full" in count.get_attribute("class")


def test_long_memo_keeps_buttons_on_screen(driver, db, make_user):
    login_id, wait = open_page(driver, make_user)
    # 空白のない長い文字列が、いちばん折り返しにくい
    insert_entry(db, login_id, local(a_day_next_month()), local(a_day_next_month(), 12), "x" * 500)
    driver.set_window_size(390, 900)  # スマートフォンの幅
    driver.refresh()
    if not driver.find_element(By.ID, "unavailable-form").is_displayed():
        driver.find_element(By.ID, "mobile-menu").click()
        wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="calendar"]'))).click()
    wait_for_list(wait, driver, 1)

    overflow = driver.execute_script("""
        const width = document.documentElement.clientWidth;
        return [...document.querySelectorAll("#unavailable-list button")]
            .filter((button) => button.getBoundingClientRect().right > width).length;
    """)
    assert overflow == 0
