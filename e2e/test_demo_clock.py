"""デモ用の時計（time.html、ログイン画面のボタン、ページの上の帯）。

時計を使うテストは `make up DEMO=1` で起動したときだけ、時計がないことを確かめるテストは
`make up`（DEMO=1 なし）で起動したときだけ動き、もう一方はスキップされる。
時計を使うテストは、終わったら（失敗しても）実際の時刻に戻す"""
import json
import uuid
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import pytest
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from test_applications import open_applications
from test_login import BASE_URL, log_in
from test_unavailable import now_in_db

DAY = 24 * 60 * 60


def clock_api(method="GET", path="", body=None):
    request = urllib.request.Request(
        f"{BASE_URL}/api/demo-clock{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def demo_clock_enabled():
    try:
        clock_api()
        return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise


@pytest.fixture
def demo_clock():
    if not demo_clock_enabled():
        pytest.skip("`make up DEMO=1` で起動したときだけ確かめる")
    clock_api("DELETE")
    yield
    clock_api("DELETE")


@pytest.fixture
def no_demo_clock():
    if demo_clock_enabled():
        pytest.skip("`make up`（DEMO=1 なし）で起動したときだけ確かめる")


def open_clock(driver):
    driver.get(f"{BASE_URL}/time.html")
    wait = WebDriverWait(driver, 10)
    wait.until(EC.visibility_of_element_located((By.ID, "clock-panel")))
    return wait


def wait_for_offset(driver, wait, text):
    wait.until(EC.text_to_be_present_in_element((By.ID, "clock-offset"), text))


def demo_clock_checked(driver):
    """ページが /api/demo-clock の返事を受け取ったか（受け取る前は、ボタンも帯もまだ出ない）"""
    return driver.execute_script(
        "return performance.getEntriesByType('resource').some((e) => e.name.endsWith('/api/demo-clock'))"
    )


def test_without_demo_mode_there_is_no_clock(driver, no_demo_clock):
    driver.get(BASE_URL)
    wait = WebDriverWait(driver, 10)
    wait.until(demo_clock_checked)
    assert not driver.find_element(By.ID, "demo-clock-button").is_displayed()
    assert not driver.find_element(By.ID, "db-viewer-button").is_displayed()
    assert not driver.find_elements(By.ID, "demo-clock-banner")

    driver.get(f"{BASE_URL}/time.html")
    wait.until(EC.visibility_of_element_located((By.ID, "clock-disabled")))
    assert "make up DEMO=1" in driver.find_element(By.ID, "clock-disabled").text
    assert not driver.find_element(By.ID, "clock-panel").is_displayed()


def test_login_page_button_opens_the_clock(driver, demo_clock):
    driver.get(BASE_URL)
    wait = WebDriverWait(driver, 10)
    # データベースを見るツール（pgweb）へのボタンも出る。ツールは別のコンテナなので、ここではリンク先だけ確かめる
    viewer = wait.until(EC.visibility_of_element_located((By.ID, "db-viewer-button")))
    assert viewer.get_attribute("href").endswith(":8081/")
    driver.find_element(By.ID, "demo-clock-button").click()
    wait.until(EC.url_contains("/time.html"))
    wait.until(EC.visibility_of_element_located((By.ID, "clock-panel")))
    wait_for_offset(driver, wait, "実際の時刻と同じです")


def test_buttons_move_the_clock_forward_and_back(driver, demo_clock):
    wait = open_clock(driver)

    def press(seconds):
        driver.find_element(By.CSS_SELECTOR, f'[data-seconds="{seconds}"]').click()

    press(DAY)
    wait_for_offset(driver, wait, "実際より 1 日進んでいます")
    press(-3600)
    wait_for_offset(driver, wait, "実際より 23 時間進んでいます")
    press(-DAY)
    wait_for_offset(driver, wait, "実際より 1 時間遅れています")
    press(600)
    wait_for_offset(driver, wait, "実際より 50 分遅れています")
    assert clock_api()["offset_seconds"] == -3000


def test_set_time_and_reset(driver, demo_clock):
    wait = open_clock(driver)
    # 日付・時刻の入力欄は send_keys だと入力の順番がブラウザーの言語設定で変わるので、JavaScript で入れる
    driver.execute_script(
        "const form = document.getElementById('clock-form');"
        "form.elements.date.value = '2030-01-15'; form.elements.time.value = '09:30';"
    )
    driver.find_element(By.CSS_SELECTOR, "#clock-form button[type=submit]").click()
    wait.until(EC.text_to_be_present_in_element((By.ID, "clock-now"), "2030/01/15 09:30"))
    assert clock_api()["now"].startswith("2030-01-15T09:30")

    driver.find_element(By.ID, "clock-reset").click()
    wait_for_offset(driver, wait, "実際の時刻と同じです")


def test_time_outside_the_range_shows_error(driver, demo_clock):
    clock_api("PUT", body={"now": "2099-12-31T12:00:00"})
    wait = open_clock(driver)
    driver.find_element(By.CSS_SELECTOR, f'[data-seconds="{DAY}"]').click()
    wait.until(EC.text_to_be_present_in_element((By.ID, "clock-error"), "2000 年〜2099 年"))
    assert clock_api()["now"].startswith("2099-12-31")


def test_banner_shows_the_clock_on_pages(driver, demo_clock):
    clock_api("POST", "/shift", {"seconds": DAY})
    driver.get(BASE_URL)
    wait = WebDriverWait(driver, 10)
    wait.until(EC.text_to_be_present_in_element((By.ID, "demo-clock-banner"), "実際より 1 日進んでいます"))

    log_in(driver, "alice", "alice-password")
    wait.until(EC.url_contains("/home.html"))
    wait.until(EC.text_to_be_present_in_element((By.ID, "demo-clock-banner"), "実際より 1 日進んでいます"))
    assert driver.find_element(By.CSS_SELECTOR, "#demo-clock-banner [data-db-viewer-link]").get_attribute("href").endswith(":8081/")
    driver.find_element(By.CSS_SELECTOR, '#demo-clock-banner a[href="/time.html"]').click()
    wait.until(EC.url_contains("/time.html"))
    wait_for_offset(driver, wait, "実際より 1 日進んでいます")


def test_raffle_opens_when_the_clock_reaches_it(driver, db, make_task, make_user, demo_clock):
    """明日から受付の抽選は、時計を 1 日進めると、マイページの「任務の応募」に出る"""
    now = now_in_db(db)
    period = db.execute(
        "INSERT INTO period (name, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING id",
        (f"E2E 時計-{uuid.uuid4().hex[:6]}", now + timedelta(hours=12), now + timedelta(days=3)),
    ).fetchone()["id"]
    raffle = db.execute(
        "INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING id",
        (period, now + timedelta(days=1), now + timedelta(days=2)),
    ).fetchone()["id"]
    db.execute(
        "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) VALUES (%s, %s, 1, %s, %s)",
        (make_task()["id"], period, now + timedelta(days=4), now + timedelta(days=4, hours=1)),
    )

    clock_api("POST", "/shift", {"seconds": DAY + 3600})
    _, wait = open_applications(driver, make_user)
    wait.until(EC.visibility_of_element_located((By.CSS_SELECTOR, f'.application-raffle[data-raffle-id="{raffle}"]')))


def test_login_survives_moving_the_clock_past_the_session_expiry(driver, make_user, demo_clock):
    """セッションの期限（7 日）は実際の時刻で決まるので、30 日進めてもログアウトされない"""
    log_in(driver, make_user(), "e2e-password")
    wait = WebDriverWait(driver, 10)
    wait.until(EC.url_contains("/home.html"))
    wait.until(EC.visibility_of_element_located((By.ID, "expires-dt")))
    before = driver.find_element(By.ID, "expires-dt").text

    clock_api("POST", "/shift", {"seconds": 30 * DAY})
    driver.refresh()
    wait.until(EC.visibility_of_element_located((By.ID, "expires-dt")))
    assert "/home.html" in driver.current_url
    # 有効期限は、アプリの時刻に合わせて 30 日後の日時で表示される
    expected = datetime.strptime(before, "%Y/%m/%d %H:%M") + timedelta(days=30)
    assert driver.find_element(By.ID, "expires-dt").text == expected.strftime("%Y/%m/%d %H:%M")
