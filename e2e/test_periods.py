"""管理者画面の「期間の管理」のテスト。期間は削除できないので、実行のたびに新しい名前で作る
（テストのデータは残ってよい）"""
import re
from datetime import datetime, timedelta

from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select, WebDriverWait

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


# --- スケジュールとヒストグラム ---

def insert_period_with_schedule(db, make_task):
    """抽選 2 回と任務 3 件のある期間を、データベースに直接作る（10 日後の 0:00 から 7 日間）"""
    first, second = make_task(), make_task()
    start = days_later(db, 10).replace(hour=0)
    name = unique("E2E 期間")
    period = db.execute("INSERT INTO period (name, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING id",
                        (name, start, start + timedelta(days=7))).fetchone()["id"]
    for begin, end in [(0, 3), (3, 6)]:
        source = db.execute(
            "INSERT INTO rand_source (chain_hash, round_number, avail_dt) VALUES (%s, 1, %s) RETURNING id",
            ("0" * 64, start + timedelta(days=end, seconds=30))).fetchone()["id"]
        db.execute("INSERT INTO raffle (period_id, start_dt, end_dt, rand_source_id) VALUES (%s, %s, %s, %s)",
                   (period, start + timedelta(days=begin), start + timedelta(days=end), source))
    # 8 日目: first 9:00〜10:00 に 3 人と、second 13:00〜15:00 に 1 人。9 日目 22:00〜10 日目 2:00: first 2 人
    for task, day, hours, length, need in [(first, 8, 9, 1, 3), (second, 8, 13, 2, 1), (first, 9, 22, 4, 2)]:
        begin = start + timedelta(days=day, hours=hours)
        db.execute("INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
                   "VALUES (%s, %s, %s, %s, %s)", (task["id"], period, need, begin, begin + timedelta(hours=length)))
    return name, start, first, second


def open_detail(driver, wait, name):
    show_page(driver, wait, "periods")
    wait_for_row(driver, wait, "periodTableBody", name).find_element(By.CLASS_NAME, "detail-btn").click()
    wait.until(lambda d: d.find_element(By.ID, "periodDetailTitle").text == name)


def wait_for_availability(driver):
    """対応できる人数（点線）は、棒のあとに読み込むので、読み込むまで待つ"""
    WebDriverWait(driver, 10).until(lambda d: d.find_elements(
        By.CSS_SELECTOR, '#periodSchedule .schedule-histogram[data-availability="loaded"]'))


def available_in(bar):
    """棒の説明（aria-label）の「対応できる人: N 人」の N"""
    return int(re.search(r"対応できる人: (\d+) 人", bar.get_attribute("aria-label")).group(1))


def test_schedule_shows_period_raffles_and_tasks(driver, db, make_task):
    name, start, first, second = insert_period_with_schedule(db, make_task)
    # first の 8 日目 9:00〜10:00 と重なる、同じ種類の任務を足す（行の中で 2 段目に置く）
    period = db.execute("SELECT id FROM period WHERE name = %s", (name,)).fetchone()["id"]
    day8 = start + timedelta(days=8)
    db.execute("INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) VALUES (%s, %s, 1, %s, %s)",
               (first["id"], period, day8.replace(hour=9, minute=30), day8.replace(hour=10, minute=30)))
    wait = open_admin(driver)
    open_detail(driver, wait, name)
    rows = driver.find_elements(By.CSS_SELECTOR, "#periodSchedule .schedule-row")
    # 同じ期間の抽選は重ならないので 1 行。任務は種類ごとに 1 行（最初の任務が早い種類から）
    assert [row.get_attribute("data-kind") for row in rows] == ["period", "raffle", "task", "task"]
    names = [row.find_element(By.CLASS_NAME, "timeline-name").text for row in rows]
    assert names == ["申し込み期間", "抽選", first["name"], second["name"]]
    # 列は、期間の開始日から最後の任務の日まで（10 日目の 2:00 に終わる任務があるので 11 日分）
    assert len(driver.find_elements(By.CSS_SELECTOR, "#periodSchedule .timeline-day")) == 11
    # 抽選の行に 2 本。抽選 1 は全体（11 日）のうち最初の 3 日分、抽選 2 はその次の 3 日分
    bars = rows[1].find_elements(By.CLASS_NAME, "schedule-bar")
    assert [bar.text for bar in bars] == ["抽選 1", "抽選 2"]
    assert bars[0].get_attribute("aria-label").startswith(f"抽選 1 の受付: {start:%Y/%m/%d} 00:00")
    for bar, begin in zip(bars, [0, 3]):
        left, width = driver.execute_script("return [arguments[0].style.left, arguments[0].style.width]", bar)
        assert abs(float(left.rstrip("%")) - begin / 11 * 100) < 0.01
        assert abs(float(width.rstrip("%")) - 3 / 11 * 100) < 0.01
    # first の行には 3 本。重なる任務だけ 2 段目で、行も 2 段分の高さになる
    tasks = rows[2].find_elements(By.CLASS_NAME, "schedule-bar")
    assert [bar.get_attribute("aria-label").split(":")[0] for bar in tasks] == [
        f"{first['name']}（3 人）", f"{first['name']}（1 人）", f"{first['name']}（2 人）"]
    assert [driver.execute_script("return arguments[0].style.getPropertyValue('--lane')", bar) for bar in tasks] == [
        "0", "1", "0"]
    track = rows[2].find_element(By.CLASS_NAME, "timeline-track")
    assert driver.execute_script("return arguments[0].style.getPropertyValue('--lanes')", track) == "2"
    # 1 時間の任務の棒は細いので、中の文字（「3 人」）は出さない。説明（カーソルを合わせたとき）には出る
    assert tasks[0].text == ""
    assert driver.execute_script("return arguments[0].querySelector('.timeline-bar-text').hidden", tasks[0])
    # 今の時刻（期間より前）は表示している範囲の外なので、赤い線は出さない
    assert not [line for line in driver.find_elements(By.CSS_SELECTOR, "#periodSchedule .timeline-now")
                if line.is_displayed()]


def test_raffle_without_drand_round_still_shows_the_detail(driver, db, make_task):
    """データベースに直接入れた抽選（テストなど）には drand のラウンドがないことがある。
    そのときも、抽選の一覧は「—」にして、任務の一覧とスケジュールを表示する（前は、ここで止まって何も出なかった）"""
    task, name, now = make_task(), unique("E2E 期間"), now_in_db(db)
    period = db.execute("INSERT INTO period (name, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING *",
                        (name, now + timedelta(days=10), now + timedelta(days=17))).fetchone()
    db.execute("INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (%s, %s, %s)",
               (period["id"], period["start_dt"], period["end_dt"]))
    db.execute("INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) VALUES (%s, %s, 1, %s, %s)",
               (task["id"], period["id"], period["end_dt"], period["end_dt"] + timedelta(hours=1)))
    wait = open_admin(driver)
    open_detail(driver, wait, name)
    assert "—" in driver.find_element(By.ID, "raffleTableBody").text
    wait_for_row(driver, wait, "taskSetTableBody", task["name"])
    assert [row.get_attribute("data-kind") for row in
            driver.find_elements(By.CSS_SELECTOR, "#periodSchedule .schedule-row")] == ["period", "raffle", "task"]


def test_histogram_shows_people_needed_at_the_same_time(driver, db, make_task):
    name, start, first, second = insert_period_with_schedule(db, make_task)
    period = db.execute("SELECT id FROM period WHERE name = %s", (name,)).fetchone()["id"]
    # 8 日目に 2 件足す: first の 9:00〜10:00（3 人）と重なる 9:30〜11:00（1 人）と、
    # second の 13:00〜15:00 のすぐ後の 15:00〜16:00（1 人。端が接するだけなので足さない）
    day8 = start + timedelta(days=8)
    for task, begin, end in [(second, day8.replace(hour=9, minute=30), day8.replace(hour=11)),
                             (first, day8.replace(hour=15), day8.replace(hour=16))]:
        db.execute("INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
                   "VALUES (%s, %s, 1, %s, %s)", (task["id"], period, begin, end))
    wait = open_admin(driver)
    open_detail(driver, wait, name)
    wait_for_availability(driver)
    bars = driver.find_elements(By.CSS_SELECTOR, "#periodSchedule .schedule-histogram-bar")
    labels = [bar.get_attribute("aria-label") for bar in bars]
    # 9:00〜9:30 は 3 人、重なる 9:30〜10:00 は 3 + 1 = 4 人、10:00〜11:00 は 1 人。
    # 13:00〜15:00 と 15:00〜16:00 は 1 人ずつ。日をまたぐ任務は 22:00〜2:00 の 1 本
    assert [int(bar.get_attribute("data-total")) for bar in bars] == [3, 4, 1, 1, 1, 2]
    assert labels[1].startswith(f"{day8:%Y/%m/%d} 09:30 〜 {day8:%Y/%m/%d} 10:00: 4 人")
    assert f"{first['name']} 3 人" in labels[1] and f"{second['name']} 1 人" in labels[1]
    day9, day10 = start + timedelta(days=9), start + timedelta(days=10)
    assert labels[5].startswith(f"{day9:%Y/%m/%d} 22:00 〜 {day10:%Y/%m/%d} 02:00: 2 人")
    # 棒は、上のスケジュールと同じ時間の軸に置く（全体は 11 日。日をまたぐ任務は 9 日目の 22:00 から 4 時間）
    left, width = driver.execute_script("return [arguments[0].style.left, arguments[0].style.width]", bars[5])
    assert abs(float(left.rstrip("%")) - (9 * 24 + 22) / (11 * 24) * 100) < 0.01
    assert abs(float(width.rstrip("%")) - 4 / (11 * 24) * 100) < 0.01
    # 一番多い区間の数だけ、棒の上に書く
    assert [value.text for value in driver.find_elements(By.CSS_SELECTOR, ".schedule-histogram-value")] == ["4"]
    assert "一番多いとき: 4 人" in driver.find_element(By.CLASS_NAME, "schedule-histogram-name").text
    # カーソルを合わせると、その区間の説明が出る
    ActionChains(driver).move_to_element(bars[1]).perform()
    tip = driver.find_element(By.CLASS_NAME, "schedule-histogram-tip")
    WebDriverWait(driver, 5).until(lambda d: tip.is_displayed())
    assert tip.text == labels[1]
    # 表でも見られる
    driver.find_element(By.CSS_SELECTOR, ".schedule-table summary").click()
    cells = [row.find_elements(By.TAG_NAME, "td")[1].text
             for row in driver.find_elements(By.CSS_SELECTOR, "#scheduleTableBody tr")]
    assert cells == ["3 人", "4 人", "1 人", "1 人", "1 人", "2 人"]



def test_availability_line_leaves_out_members_who_are_unavailable(driver, db, make_task, make_user):
    """点線は、有効な一般ユーザーのうち、その時間に非番ではない人の数。非番が重なっている人も 1 人と数える"""
    name, start, first, second = insert_period_with_schedule(db, make_task)
    users = [db.execute("SELECT id FROM users WHERE login_id = %s", (make_user(),)).fetchone()["id"] for _ in range(2)]
    wait = open_admin(driver)
    open_detail(driver, wait, name)
    wait_for_availability(driver)
    first_bar = lambda d: d.find_elements(By.CSS_SELECTOR, "#periodSchedule .schedule-histogram-bar")[0]  # noqa: E731
    before = available_in(first_bar(driver))  # 8 日目の 9:00〜10:00（ほかのテストの非番もあるので、前後で比べる）
    assert driver.find_elements(By.CSS_SELECTOR, "#periodSchedule .schedule-availability")

    # 作った 2 人が、8 日目の 8:00〜12:00 に非番。1 人目は、重なる 9:00〜11:00 にも非番
    day8 = start + timedelta(days=8)
    for user, begin, end in [(users[0], 8, 12), (users[1], 8, 12), (users[0], 9, 11)]:
        db.execute("INSERT INTO unavailable (user_id, start_dt, end_dt) VALUES (%s, %s, %s)",
                   (user, day8.replace(hour=begin), day8.replace(hour=end)))
    driver.refresh()
    open_detail(driver, wait, name)
    wait_for_availability(driver)
    assert available_in(first_bar(driver)) == before - 2
    # 点線の高さの人数（data-available）にも出る
    lines = driver.find_elements(By.CSS_SELECTOR, "#periodSchedule .schedule-availability")
    assert str(before - 2) in [line.get_attribute("data-available") for line in lines]


def test_shortage_is_shown_in_red(driver, db, make_task):
    """必要な人数が、対応できる人数より多い区間は、赤い棒にして知らせる"""
    name, start, first, second = insert_period_with_schedule(db, make_task)
    # 8 日目の first の任務（9:00〜10:00）を、ユーザーの数より多い人数にする
    db.execute("UPDATE task_set SET manpower_need = 100000 WHERE id = (SELECT s.id FROM task_set s "
               "JOIN period p ON p.id = s.period_id WHERE p.name = %s ORDER BY s.start_dt LIMIT 1)", (name,))
    wait = open_admin(driver)
    open_detail(driver, wait, name)
    wait_for_availability(driver)
    bars = driver.find_elements(By.CSS_SELECTOR, "#periodSchedule .schedule-histogram-bar")
    assert ["short" in bar.get_attribute("class") for bar in bars] == [True, False, False]
    assert "（足りません）" in bars[0].get_attribute("aria-label")
    assert "対応できる人が足りない時間があります（赤い棒。1 か所）" in driver.find_element(
        By.CLASS_NAME, "schedule-histogram-name").text

def test_histogram_without_tasks_says_so(driver, db):
    wait = open_admin(driver)
    name, start = unique("E2E 期間"), days_later(db, 10)
    add_period(driver, wait, name, start, start + timedelta(days=7))
    wait.until(lambda d: d.find_element(By.ID, "periodDetailTitle").text == name)
    assert "任務がありません" in driver.find_element(By.CLASS_NAME, "schedule-histogram-name").text
    assert not driver.find_elements(By.CSS_SELECTOR, "#periodSchedule .schedule-histogram-bar")


# --- 任務の削除 ---

def task_set_ids(db, name):
    return [row["id"] for row in db.execute(
        "SELECT s.id FROM task_set s JOIN period p ON p.id = s.period_id WHERE p.name = %s ORDER BY s.start_dt", (name,))]


def test_admin_deletes_a_task_before_the_period_starts(driver, db, make_task):
    name, start, first, second = insert_period_with_schedule(db, make_task)
    wait = open_admin(driver)
    open_detail(driver, wait, name)
    before = task_set_ids(db, name)
    # 2 件目（second の任務）を削除する
    row = wait_for_row(driver, wait, "taskSetTableBody", second["name"])
    row.find_element(By.CLASS_NAME, "delete-task-set-btn").click()
    assert "元に戻せません" in driver.switch_to.alert.text
    driver.switch_to.alert.accept()
    wait.until(lambda d: task_set_ids(db, name) == [before[0], before[2]])
    wait.until(lambda d: second["name"] not in d.find_element(By.ID, "taskSetTableBody").text)
    # スケジュールとグラフも変わる（8 日目の 13:00〜15:00 の 1 人がなくなる）
    wait.until(lambda d: [int(bar.get_attribute("data-total")) for bar in
                          d.find_elements(By.CSS_SELECTOR, "#periodSchedule .schedule-histogram-bar")] == [3, 2])
    row = wait_for_row(driver, wait, "periodTableBody", name)
    assert "2 件" in row.text


def test_cancelling_the_confirmation_keeps_the_task(driver, db, make_task):
    name, start, first, second = insert_period_with_schedule(db, make_task)
    wait = open_admin(driver)
    open_detail(driver, wait, name)
    wait_for_row(driver, wait, "taskSetTableBody", second["name"]).find_element(By.CLASS_NAME, "delete-task-set-btn").click()
    driver.switch_to.alert.dismiss()
    assert len(task_set_ids(db, name)) == 3


def test_tasks_of_a_started_period_cannot_be_deleted(driver, db, make_task):
    task = make_task()
    name, now = unique("E2E 始まった期間"), now_in_db(db)
    period = db.execute("INSERT INTO period (name, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING *",
                        (name, now - timedelta(days=1), now + timedelta(days=6))).fetchone()
    task_set = db.execute(
        "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
        "VALUES (%s, %s, 1, %s, %s) RETURNING id",
        (task["id"], period["id"], period["end_dt"], period["end_dt"] + timedelta(hours=1))).fetchone()["id"]
    wait = open_admin(driver)
    open_detail(driver, wait, name)
    row = wait_for_row(driver, wait, "taskSetTableBody", task["name"])
    assert not row.find_elements(By.CLASS_NAME, "delete-task-set-btn")
    # 画面を通さずに API を呼んでも、サーバーが断る
    assert api(driver, "DELETE", f"/api/periods/{period['id']}/task_sets/{task_set}") == 409
    assert task_set_ids(db, name) == [task_set]


def test_general_user_cannot_delete_tasks(driver, db, make_user, make_task):
    name, start, first, second = insert_period_with_schedule(db, make_task)
    period = period_in_db(db, name)
    log_in_as_new_user(driver, make_user)
    assert api(driver, "DELETE", f"/api/periods/{period['id']}/task_sets/{task_set_ids(db, name)[0]}") == 403
    assert len(task_set_ids(db, name)) == 3


def test_detail_shows_the_same_state_as_the_users_see(driver, db, make_task, make_user):
    """「詳細」の任務の一覧の「人数」と、抽選の状態は、一般ユーザーの「任務の応募」と同じ。
    開き直すと、そのあいだに変わった人数も出る"""
    task = make_task()
    name, now = unique("E2E 状態の期間"), now_in_db(db)
    period = db.execute("INSERT INTO period (name, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING *",
                        (name, now - timedelta(days=1), now + timedelta(days=1))).fetchone()
    # 前の抽選は結果が出ていない（乱数がないので出ない）ので、受付中の抽選は、前の結果を待っている
    for begin, end in [(-20, -2), (-1, 1)]:
        db.execute("INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (%s, %s, %s)",
                   (period["id"], now + timedelta(hours=begin), now + timedelta(hours=end)))
    task_sets = [db.execute(
        "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (task["id"], period["id"], need, period["end_dt"] + timedelta(hours=hour),
         period["end_dt"] + timedelta(hours=hour + 1))).fetchone()["id"] for hour, need in [(1, 2), (3, 1), (5, 1)]]

    def hold(task_set):
        db.execute("INSERT INTO assignment (user_id, task_set_id, raffle_id, status) VALUES "
                   "((SELECT id FROM users WHERE login_id = %s), %s, NULL, 'Selected')", (make_user(), task_set))
    hold(task_sets[0])
    hold(task_sets[1])
    def column(table, index):
        """表の列の文字（開いたときに読み込み直して描き直すので、毎回探し直す）"""
        try:
            return [row.find_elements(By.TAG_NAME, "td")[index].text
                    for row in driver.find_elements(By.CSS_SELECTOR, f"#{table} tr")]
        except StaleElementReferenceException:
            return None

    wait = open_admin(driver)
    open_detail(driver, wait, name)
    wait.until(lambda d: column("taskSetTableBody", 2) == [
        "残り 1 人\n必要な人数 2 人のうち 1 人決定",
        "今は満員\n必要な人数 1 人が決まっています。辞退する人がいれば、当選することがあります",
        "1 人",
    ])
    assert column("raffleTableBody", 3) == ["結果待ち", "前の抽選の結果待ち（まだ応募できません）"]

    # ほかのページから開き直すと、読み込み直す
    hold(task_sets[2])
    show_page(driver, wait, "dashboard")
    open_detail(driver, wait, name)
    wait.until(lambda d: (column("taskSetTableBody", 2) or [""])[-1].startswith("今は満員"))

