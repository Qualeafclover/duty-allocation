"""非番タイムラインのテスト。マイページと管理者画面で、メンバー全員の非番の日時を 1 週間ずつ見られる。
ユーザーはテストごとに新しく作る（開発用のデータベースのほかのユーザーも表示されるが、確かめるのは作った人の行だけ）"""
from datetime import datetime, timedelta

from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from conftest import E2E_PASSWORD
from test_access import api
from test_login import log_in
from test_unavailable import insert_entry, now_in_db, user_id


def monday(now):
    """その日を含む週の月曜日の 0:00（画面の週の始まり）"""
    day = datetime(now.year, now.month, now.day)
    return day - timedelta(days=day.weekday())


def open_timeline(driver, login_id, home="/home.html"):
    log_in(driver, login_id, E2E_PASSWORD)
    # 表示は読み込みのたびに描き直されるので、古くなった要素を読んだときはやり直す
    wait = WebDriverWait(driver, 10, ignored_exceptions=[StaleElementReferenceException])
    wait.until(EC.url_contains(home))
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, '.nav-item[data-page="timeline"]'))).click()
    wait.until(EC.visibility_of_element_located((By.CSS_SELECTOR, ".page.active .timeline")))
    return wait


def row(driver, db, login_id):
    """その人の行（なければ None）"""
    rows = driver.find_elements(By.CSS_SELECTOR, f'.page.active .timeline-row[data-user-id="{user_id(db, login_id)}"]')
    return rows[0] if rows else None


def bar_titles(driver, db, login_id):
    found = row(driver, db, login_id)
    return [bar.get_attribute("title") for bar in found.find_elements(By.CLASS_NAME, "timeline-bar")] if found else []


def week_label(driver):
    return driver.find_element(By.CSS_SELECTOR, ".page.active .timeline-week").text


def press(driver, text):
    for button in driver.find_elements(By.CSS_SELECTOR, ".page.active .timeline-toolbar button"):
        if button.text == text:
            button.click()
            return
    raise AssertionError(f"「{text}」のボタンがありません")


def test_user_sees_everyones_entries_with_memo(driver, db, make_user):
    me, other = make_user(), make_user()
    start = monday(now_in_db(db)) + timedelta(days=2)
    insert_entry(db, me, start + timedelta(hours=9), start + timedelta(hours=12), "自分の予定")
    insert_entry(db, other, start + timedelta(days=1), start + timedelta(days=2), "出張")

    wait = open_timeline(driver, me)
    wait.until(lambda d: bar_titles(d, db, other))
    # ほかのメンバーの日程も、公開メモと一緒に見られる。終日は「〜 23:59」と表示する
    assert any("出張" in title and "00:00" in title and "23:59" in title for title in bar_titles(driver, db, other))
    assert any("自分の予定" in title and "09:00" in title and "12:00" in title for title in bar_titles(driver, db, me))
    # 自分の行は一番上で、「あなた」と出る
    first = driver.find_element(By.CSS_SELECTOR, ".page.active .timeline-row:not(.timeline-head)")
    assert first.get_attribute("data-user-id") == str(user_id(db, me))
    assert "あなた" in first.text


def test_inactive_users_are_not_shown(driver, db, make_user):
    me, inactive = make_user(), make_user()
    start = monday(now_in_db(db))
    insert_entry(db, inactive, start + timedelta(days=1), start + timedelta(days=2), "見えない予定")
    db.execute("UPDATE users SET is_active = false WHERE login_id = %s", (inactive,))
    wait = open_timeline(driver, me)
    wait.until(lambda d: row(d, db, me) is not None)
    assert row(driver, db, inactive) is None


def test_week_navigation(driver, db, make_user):
    me = make_user()
    next_week = monday(now_in_db(db)) + timedelta(days=7)
    insert_entry(db, me, next_week + timedelta(days=3, hours=10), next_week + timedelta(days=3, hours=11), "来週の予定")
    wait = open_timeline(driver, me)
    wait.until(lambda d: row(d, db, me) is not None)
    this_week = week_label(driver)
    assert not any("来週の予定" in title for title in bar_titles(driver, db, me))

    press(driver, "次の週 ›")
    wait.until(lambda d: week_label(d) != this_week)
    wait.until(lambda d: any("来週の予定" in title for title in bar_titles(d, db, me)))

    press(driver, "今週")
    wait.until(lambda d: week_label(d) == this_week)
    press(driver, "‹ 前の週")
    wait.until(lambda d: week_label(d) not in (this_week, ""))


def test_entry_crossing_weeks_is_shown_in_both(driver, db, make_user):
    me = make_user()
    start = monday(now_in_db(db))
    # 日曜日の夜から、次の週の月曜日の朝まで
    insert_entry(db, me, start + timedelta(days=6, hours=20), start + timedelta(days=7, hours=8), "週をまたぐ")
    wait = open_timeline(driver, me)
    wait.until(lambda d: bar_titles(d, db, me))
    bar = row(driver, db, me).find_element(By.CLASS_NAME, "timeline-bar")
    assert "continues-after" in bar.get_attribute("class")

    press(driver, "次の週 ›")
    wait.until(lambda d: "continues-before" in row(d, db, me).find_element(By.CLASS_NAME, "timeline-bar").get_attribute("class"))


def test_new_entry_appears_when_page_is_opened_again(driver, db, make_user):
    me = make_user()
    wait = open_timeline(driver, me)
    wait.until(lambda d: row(d, db, me) is not None)
    assert bar_titles(driver, db, me) == []
    start = monday(now_in_db(db))
    insert_entry(db, me, start + timedelta(days=4, hours=9), start + timedelta(days=4, hours=10), "あとから登録")

    # ほかのページへ移ってから戻ると、読み込み直す
    driver.find_element(By.CSS_SELECTOR, '.nav-item[data-page="home"]').click()
    driver.find_element(By.CSS_SELECTOR, '.nav-item[data-page="timeline"]').click()
    wait.until(lambda d: any("あとから登録" in title for title in bar_titles(d, db, me)))


def test_admin_and_master_see_the_timeline(driver, db, make_user):
    member = make_user()
    start = monday(now_in_db(db))
    insert_entry(db, member, start + timedelta(days=1, hours=13), start + timedelta(days=1, hours=17), "通院")
    for role in ("admin", "master"):
        driver.delete_all_cookies()
        wait = open_timeline(driver, make_user(role=role), home="/admin.html")
        wait.until(lambda d: any("通院" in title for title in bar_titles(d, db, member)))
        # 管理者とマスター管理者は、タイムラインのメンバーに入らない
        assert not driver.find_elements(By.CSS_SELECTOR, ".page.active .timeline-row.me")


def test_timeline_api_checks(driver, db, make_user):
    assert_status = lambda path, status: api(driver, "GET", path) == status
    driver.get("http://localhost:8000/")
    # ログインしていなければ見られない
    assert api(driver, "GET", "/api/unavailable/timeline?start=2030-06-03T00:00:00&end=2030-06-10T00:00:00") == 401

    open_timeline(driver, make_user())
    assert assert_status("/api/unavailable/timeline?start=2030-06-03T00:00:00&end=2030-06-10T00:00:00", 200)
    # 終わりが始めより前、長すぎる期間、タイムゾーン付きの日時は受け付けない
    assert assert_status("/api/unavailable/timeline?start=2030-06-10T00:00:00&end=2030-06-03T00:00:00", 422)
    assert assert_status("/api/unavailable/timeline?start=2030-06-01T00:00:00&end=2030-08-01T00:00:00", 422)
    assert assert_status("/api/unavailable/timeline?start=2030-06-03T00:00:00%2B09:00&end=2030-06-10T00:00:00", 422)


def bar_colors(driver, db, login_id):
    return {bar.value_of_css_property("background-color")
            for bar in row(driver, db, login_id).find_elements(By.CLASS_NAME, "timeline-bar")}


def test_each_member_has_own_color(driver, db, make_user):
    # 続けて作ったユーザーは ID が続くので、違う色になる。同じ人の棒は、どれも同じ色
    me, other = make_user(), make_user()
    start = monday(now_in_db(db)) + timedelta(days=2)
    insert_entry(db, me, start + timedelta(hours=9), start + timedelta(hours=10))
    insert_entry(db, me, start + timedelta(days=1, hours=9), start + timedelta(days=1, hours=10))
    insert_entry(db, other, start + timedelta(hours=9), start + timedelta(hours=10))
    wait = open_timeline(driver, me)
    wait.until(lambda d: len(bar_titles(d, db, me)) == 2 and len(bar_titles(d, db, other)) == 1)

    mine, theirs = bar_colors(driver, db, me), bar_colors(driver, db, other)
    assert len(mine) == 1
    assert mine != theirs

