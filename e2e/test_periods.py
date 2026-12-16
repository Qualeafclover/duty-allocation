"""管理者画面の「期間の管理」のテスト。期間は削除できないので、実行のたびに新しい名前で作る
（テストのデータは残ってよい）"""
from datetime import datetime, timedelta

from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select

from test_access import api, log_in_as_new_user
from test_admin import open_admin, show_page, unique, wait_for_db, wait_for_row


def now_in_db(db):
    """データベースの現在時刻（日本時間）。テストを動かすパソコンのタイムゾーンに左右されない"""
    return db.execute("SELECT LOCALTIMESTAMP AS now").fetchone()["now"].replace(second=0, microsecond=0)


def days_later(db, days):
    """days 日後の 9:00。終了時刻の 23:59 は次の日の 0:00 として保存されるので、23:59 にならない時刻を使う"""
    return (now_in_db(db) + timedelta(days=days)).replace(hour=9, minute=0)


def set_value(driver, field_id, value):
    """日付・時刻の入力欄に値を入れる。send_keys だと入力の順番がブラウザーの言語設定で変わるため、
    JavaScript で値を入れて、人が選んだときと同じ change イベントを起こす"""
    driver.execute_script(
        "const field = document.getElementById(arguments[0]); field.value = arguments[1];"
        "field.dispatchEvent(new Event('input')); field.dispatchEvent(new Event('change'));",
        field_id, value,
    )


def set_field(driver, field_id, dt):
    """日時の入力欄（日付と時刻）に dt を入れる"""
    set_value(driver, field_id, f"{dt:%Y-%m-%d}")
    set_value(driver, f"{field_id}-time", f"{dt:%H:%M}")


def add_period(driver, wait, name, start, end):
    show_page(driver, wait, "periods")
    driver.find_element(By.ID, "addPeriodBtn").click()
    driver.find_element(By.ID, "field-name").send_keys(name)
    set_field(driver, "field-start_dt", start)
    set_field(driver, "field-end_dt", end)
    driver.find_element(By.ID, "saveModal").click()


def add_raffle(driver, start, end):
    driver.find_element(By.ID, "addRaffleBtn").click()
    set_field(driver, "field-start_dt", start)
    set_field(driver, "field-end_dt", end)
    driver.find_element(By.ID, "saveModal").click()


def form_error(driver, wait):
    wait.until(lambda d: d.find_element(By.ID, "formError").text.strip())
    return driver.find_element(By.ID, "formError").text


def period_in_db(db, name):
    return db.execute("SELECT * FROM period WHERE name = %s", (name,)).fetchone()


def test_admin_registers_a_period_with_raffles_and_tasks(driver, db, make_task):
    task = make_task(points=3)
    wait = open_admin(driver)
    name, start = unique("E2E 期間"), days_later(db, 10)
    add_period(driver, wait, name, start, start + timedelta(days=7))
    wait_for_row(driver, wait, "periodTableBody", name)
    period = period_in_db(db, name)
    assert (period["start_dt"], period["end_dt"]) == (start, start + timedelta(days=7))
    # 期間の強制割り当てに使う drand のラウンドが、期間の終わりのあとで決まっている
    source = db.execute("SELECT * FROM rand_source WHERE id = %s", (period["rand_source_id"],)).fetchone()
    assert period["end_dt"] < source["avail_dt"] <= period["end_dt"] + timedelta(seconds=30)

    # 登録した期間の詳細が表示されるので、そのまま抽選を登録できる
    wait.until(lambda d: d.find_element(By.ID, "periodDetailTitle").text == name)
    add_raffle(driver, start, start + timedelta(days=3))
    wait_for_db(wait, db, "SELECT count(*) AS count FROM raffle WHERE period_id = %s", (period["id"],), {"count": 1})
    raffle = db.execute("SELECT * FROM raffle WHERE period_id = %s", (period["id"],)).fetchone()
    assert raffle["end_dt"] == start + timedelta(days=3)
    round_number = db.execute("SELECT round_number FROM rand_source WHERE id = %s", (raffle["rand_source_id"],)).fetchone()["round_number"]
    wait_for_row(driver, wait, "raffleTableBody", str(round_number))

    task_start = start + timedelta(days=8)
    driver.find_element(By.ID, "addTaskSetBtn").click()
    Select(driver.find_element(By.ID, "field-task_type_id")).select_by_value(str(task["id"]))
    manpower = driver.find_element(By.ID, "field-manpower_need")
    manpower.clear()
    manpower.send_keys("4")
    set_field(driver, "field-start_dt", task_start)
    set_field(driver, "field-end_dt", task_start + timedelta(hours=1))
    driver.find_element(By.ID, "saveModal").click()
    wait_for_row(driver, wait, "taskSetTableBody", task["name"])
    wait_for_db(wait, db, "SELECT * FROM task_set WHERE period_id = %s", (period["id"],),
                {"task_type_id": task["id"], "manpower_need": 4, "start_dt": task_start})
    # 一覧の回数・件数も変わる
    row = wait_for_row(driver, wait, "periodTableBody", name)
    assert "1 回" in row.text and "1 件" in row.text


def test_overlapping_raffle_shows_error(driver, db):
    wait = open_admin(driver)
    name, start = unique("E2E 期間"), days_later(db, 10)
    add_period(driver, wait, name, start, start + timedelta(days=7))
    wait.until(lambda d: d.find_element(By.ID, "periodDetailTitle").text == name)
    add_raffle(driver, start, start + timedelta(days=3))
    wait.until(lambda d: len(d.find_elements(By.CSS_SELECTOR, "#raffleTableBody tr")) == 1)

    add_raffle(driver, start + timedelta(days=2), start + timedelta(days=4))
    assert "重なっています" in form_error(driver, wait)
    count = db.execute("SELECT count(*) AS count FROM raffle WHERE period_id = %s", (period_in_db(db, name)["id"],)).fetchone()
    assert count["count"] == 1


def test_period_that_has_started_shows_error(driver, db):
    # 期間は、これから始まるものだけ登録できる（始まると抽選と任務を追加できないため）
    wait = open_admin(driver)
    name, now = unique("E2E 期間"), now_in_db(db)
    add_period(driver, wait, name, now - timedelta(days=1), now + timedelta(days=6))
    assert "開始日時が過去" in form_error(driver, wait)
    assert period_in_db(db, name) is None


def test_started_period_cannot_get_raffles_or_tasks(driver, db):
    # 画面からは作れないので、データベースに直接入れる（作ったあとに時間がたって始まった期間と同じ）
    name, now = unique("E2E 始まった期間"), now_in_db(db)
    db.execute("INSERT INTO period (name, start_dt, end_dt) VALUES (%s, %s, %s)",
               (name, now - timedelta(days=1), now + timedelta(days=6)))
    wait = open_admin(driver)
    show_page(driver, wait, "periods")
    wait_for_row(driver, wait, "periodTableBody", name).find_element(By.CLASS_NAME, "detail-btn").click()
    wait.until(lambda d: d.find_element(By.ID, "periodDetailTitle").text == name)
    assert driver.find_element(By.ID, "periodLocked").is_displayed()
    assert not driver.find_element(By.ID, "addRaffleBtn").is_displayed()
    assert not driver.find_element(By.ID, "addTaskSetBtn").is_displayed()


def test_period_that_has_not_started_can_get_raffles_and_tasks(driver, db):
    wait = open_admin(driver)
    name, start = unique("E2E 期間"), days_later(db, 10)
    add_period(driver, wait, name, start, start + timedelta(days=7))
    wait.until(lambda d: d.find_element(By.ID, "periodDetailTitle").text == name)
    assert not driver.find_element(By.ID, "periodLocked").is_displayed()
    assert driver.find_element(By.ID, "addRaffleBtn").is_displayed()
    assert driver.find_element(By.ID, "addTaskSetBtn").is_displayed()


def test_task_before_the_period_ends_shows_error(driver, db, make_task):
    task = make_task()
    wait = open_admin(driver)
    name, start = unique("E2E 期間"), days_later(db, 10)
    add_period(driver, wait, name, start, start + timedelta(days=7))
    wait.until(lambda d: d.find_element(By.ID, "periodDetailTitle").text == name)
    driver.find_element(By.ID, "addTaskSetBtn").click()
    Select(driver.find_element(By.ID, "field-task_type_id")).select_by_value(str(task["id"]))
    set_field(driver, "field-start_dt", start + timedelta(days=6))
    set_field(driver, "field-end_dt", start + timedelta(days=6, hours=1))
    driver.find_element(By.ID, "saveModal").click()
    assert "期間が終わったあと" in form_error(driver, wait)


def test_general_user_cannot_use_period_api(driver, db, make_user):
    log_in_as_new_user(driver, make_user)
    start = days_later(db, 10)
    body = {"name": unique("E2E 不正"), "start_dt": f"{start:%Y-%m-%dT%H:%M:%S}",
            "end_dt": f"{start + timedelta(days=1):%Y-%m-%dT%H:%M:%S}"}
    assert api(driver, "GET", "/api/periods") == 403
    assert api(driver, "POST", "/api/periods", body) == 403
    assert period_in_db(db, body["name"]) is None


def test_times_start_at_midnight_and_end_at_2359(driver, db):
    """時刻の初期値は、開始が 00:00、終了が 23:59。終了の 23:59 は次の日の 0:00 として保存し、23:59 と表示する"""
    wait = open_admin(driver)
    name, day = unique("E2E 期間"), days_later(db, 10).date()
    show_page(driver, wait, "periods")
    driver.find_element(By.ID, "addPeriodBtn").click()
    assert driver.find_element(By.ID, "field-start_dt-time").get_attribute("value") == "00:00"
    assert driver.find_element(By.ID, "field-end_dt-time").get_attribute("value") == "23:59"
    driver.find_element(By.ID, "field-name").send_keys(name)
    # 開始日を選ぶと、終了日も同じ日になる
    set_value(driver, "field-start_dt", f"{day:%Y-%m-%d}")
    assert driver.find_element(By.ID, "field-end_dt").get_attribute("value") == f"{day:%Y-%m-%d}"
    set_value(driver, "field-end_dt", f"{day + timedelta(days=6):%Y-%m-%d}")
    driver.find_element(By.ID, "saveModal").click()

    row = wait_for_row(driver, wait, "periodTableBody", name)
    period = period_in_db(db, name)
    assert period["start_dt"] == datetime.combine(day, datetime.min.time())
    assert period["end_dt"] == datetime.combine(day + timedelta(days=7), datetime.min.time())
    assert f"{day + timedelta(days=6):%Y/%m/%d} 23:59" in row.text

    # 抽選の入力欄も同じ初期値
    wait.until(lambda d: d.find_element(By.ID, "periodDetailTitle").text == name)
    driver.find_element(By.ID, "addRaffleBtn").click()
    assert driver.find_element(By.ID, "field-start_dt-time").get_attribute("value") == "00:00"
    assert driver.find_element(By.ID, "field-end_dt-time").get_attribute("value") == "23:59"


def test_period_name_cannot_exceed_the_limit(driver, db):
    """期間名は 100 文字まで（サーバーの上限と同じ）。項目名に上限が出て、それより長くは入力できないので、
    長すぎてエラーになることがない"""
    wait = open_admin(driver)
    show_page(driver, wait, "periods")
    driver.find_element(By.ID, "addPeriodBtn").click()
    # 開いた直後は、まだ表示されていない（表示されていない要素の text は空になる）ので待つ
    wait.until(lambda d: "100文字まで" in d.find_element(By.CSS_SELECTOR, "label[for='field-name']").text)

    field = driver.find_element(By.ID, "field-name")
    long_name = unique("E2E 長い期間名") + "あ" * 200
    field.send_keys(long_name)
    assert field.get_attribute("value") == long_name[:100]
    count = driver.find_element(By.CSS_SELECTOR, "#field-name ~ .char-count")
    assert count.text == "100 / 100"
    assert "full" in count.get_attribute("class")

    start = days_later(db, 10)
    set_field(driver, "field-start_dt", start)
    set_field(driver, "field-end_dt", start + timedelta(days=7))
    driver.find_element(By.ID, "saveModal").click()
    wait.until(lambda d: period_in_db(db, long_name[:100]))
