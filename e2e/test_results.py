"""抽選の結果のページ（マイページと管理者画面の「抽選の結果」。frontend/results.js）のテスト。受付が終わった抽選をデータベースに直接作り、
サーバーの定期的な処理（backend/app/jobs.py）が結果を出すのを待ってから、画面を確かめる"""
import hashlib
import secrets
import time
import uuid
from datetime import timedelta

import pytest
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select

from test_admin import open_admin
from test_applications import open_applications
from test_demo_clock import clock_api, demo_clock_enabled
from test_periods import now_in_db, open_detail
from test_unavailable import user_id

DRAND_CHAIN = "8990e7a9aaed2ffed73dbd7092123d6f289930540d7651336225dc172e51b2ce"


def ticket(randomness, task_set, user):
    """docs/database.md の「当選者の決め方」のくじを、画面とは別に計算する（weight は 1）"""
    text = f"{randomness}:{task_set}:{user}"
    digits = hashlib.sha256(text.encode()).hexdigest()[:13]
    return text, digits, (int(digits, 16) + 0.5) / 16 ** 13


def wait_for_result(db, raffle, timeout=45):
    """結果が出るまで待つ。デモモードなら時計の API で処理をすぐ動かす（そうでなければ 30 秒ごとに動く）"""
    if demo_clock_enabled():
        clock_api("POST", "/shift", {"seconds": 0})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if db.execute("SELECT drawn_dt FROM raffle WHERE id = %s", (raffle,)).fetchone()["drawn_dt"]:
            return
        time.sleep(0.5)
    pytest.fail("抽選の結果が出ませんでした（バックエンドのログを見てください）")


@pytest.fixture
def drawn(db, make_task, make_user):
    """受付が終わった抽選。任務 A（1 人）に 2 人、A と重なる B（1 人）に 1 人目が応募している。
    乱数はデモ用の値を入れておく（drand から取得しなくても、すぐ結果を出せる）"""
    now = now_in_db(db)
    signature = secrets.token_hex(96)
    source = db.execute(
        "INSERT INTO rand_source (chain_hash, round_number, avail_dt, randomness, signature, previous_signature, is_demo) "
        "VALUES (%s, 1, %s, %s, %s, %s, true) RETURNING id, randomness",
        (DRAND_CHAIN, now - timedelta(hours=1), hashlib.sha256(bytes.fromhex(signature)).hexdigest(), signature,
         secrets.token_hex(96)),
    ).fetchone()
    name = f"E2E 結果-{uuid.uuid4().hex[:6]}"
    period = db.execute("INSERT INTO period (name, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING id",
                        (name, now - timedelta(days=2), now + timedelta(days=3))).fetchone()["id"]
    # 乱数は最後につなぐ（つなぐまで、時間が来たら動く処理は、この抽選の結果を出さない。応募を入れている途中で
    # 結果が出ると、違う応募で抽選してしまう）
    raffle = db.execute(
        "INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (%s, %s, %s) RETURNING id",
        (period, now - timedelta(days=1), now - timedelta(hours=2)),
    ).fetchone()["id"]
    task_type = make_task(points=2)
    base = (now + timedelta(days=2)).replace(hour=9, minute=0, second=0, microsecond=0)
    tasks = {
        key: db.execute(
            "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
            "VALUES (%s, %s, 1, %s, %s) RETURNING id", (task_type["id"], period, start, start + timedelta(hours=1)),
        ).fetchone()["id"]
        for key, start in {"A": base, "B": base + timedelta(minutes=30)}.items()
    }
    users = [make_user() for _ in range(2)]
    ids = [user_id(db, login_id) for login_id in users]
    applications = {}
    for key, applicants in {"A": ids, "B": ids[:1]}.items():
        for user in applicants:
            applications[key, user] = db.execute(
                "INSERT INTO assignment (user_id, task_set_id, raffle_id, status) VALUES (%s, %s, %s, 'Applied') RETURNING id",
                (user, tasks[key], raffle),
            ).fetchone()["id"]
    db.execute("UPDATE raffle SET rand_source_id = %s WHERE id = %s", (source["id"], raffle))
    wait_for_result(db, raffle)
    # A の当選者を、画面とは別に計算しておく
    scores = {user: ticket(source["randomness"], tasks["A"], user)[2] for user in ids}
    winner = max(ids, key=lambda user: (scores[user], -user))
    return {"name": name, "raffle": raffle, "tasks": tasks, "users": users, "ids": ids, "winner": winner,
            "randomness": source["randomness"], "applications": applications}


def status(db, application):
    return db.execute("SELECT status FROM assignment WHERE id = %s", (application,)).fetchone()["status"]


def task_card(driver, drawn, key):
    return driver.find_element(By.CSS_SELECTOR, f'.results-task[data-task-set-id="{drawn["tasks"][key]}"]')


def test_job_draws_the_raffle_and_takes_out_overlapping_applications(db, drawn):
    first = drawn["ids"][0]
    assert status(db, drawn["applications"]["A", drawn["winner"]]) == "Selected"
    loser = next(user for user in drawn["ids"] if user != drawn["winner"])
    assert status(db, drawn["applications"]["A", loser]) == "Rejected"
    # 1 人目が A に当選したら、重なる B からは外れる。外れなければ、B に当選する
    assert status(db, drawn["applications"]["B", first]) == ("Disqualified" if drawn["winner"] == first else "Selected")


def shown_raffle(driver, page_id):
    """抽選の結果のページで表示している抽選の ID（まだなければ None）"""
    contents = driver.find_elements(By.CSS_SELECTOR, f"#{page_id} .results-content[data-raffle-id]")
    return int(contents[0].get_attribute("data-raffle-id")) if contents else None


def test_user_opens_the_results_from_own_applications(driver, db, drawn):
    login_id = drawn["users"][0]
    me = drawn["ids"][0]
    _, wait = open_applications(driver, None, login_id)
    application = drawn["applications"]["A", me]
    link = wait.until(EC.element_to_be_clickable(
        (By.CSS_SELECTOR, f'#my-applications tr[data-application-id="{application}"] .results-link')))
    link.click()
    # マイページの中の「抽選の結果」のページが開き、その抽選を表示する（左のメニューもそのまま）
    wait.until(EC.url_contains(f"/home.html#results={drawn['raffle']}"))
    wait.until(lambda d: shown_raffle(d, "page-results") == drawn["raffle"])
    assert driver.find_element(By.CSS_SELECTOR, '.sidebar [data-page="results"]').get_attribute("class").count("active")
    assert driver.find_element(By.CSS_SELECTOR, ".breadcrumb strong").text == "抽選の結果"

    assert drawn["name"] in driver.find_element(By.CSS_SELECTOR, ".results-summary").text
    assert drawn["randomness"] in driver.find_element(By.CSS_SELECTOR, ".results-randomness").text
    assert "デモ用の乱数" in driver.find_element(By.CSS_SELECTOR, ".results-randomness").text

    # A: 2 人とも名前・くじ・結果が出る。くじは、画面とは別に計算したものと同じ
    rows = task_card(driver, drawn, "A").find_elements(By.CSS_SELECTOR, "tbody tr")
    assert [int(row.get_attribute("data-user-id")) for row in rows][0] == drawn["winner"]
    assert [row.get_attribute("data-result") for row in rows] == ["selected", "rejected"]
    for row in rows:
        text, digits, _ = ticket(drawn["randomness"], drawn["tasks"]["A"], int(row.get_attribute("data-user-id")))
        assert digits in row.text
        row.find_element(By.CSS_SELECTOR, ".results-ticket summary").click()
        assert text in row.find_element(By.CSS_SELECTOR, ".results-source").text
    mine = task_card(driver, drawn, "A").find_element(By.CSS_SELECTOR, "tr.mine")
    assert int(mine.get_attribute("data-user-id")) == me and "あなた" in mine.text

    # B: 自分が A に当選していれば「対象外」として理由が出る。そうでなければ当選
    b = task_card(driver, drawn, "B")
    if drawn["winner"] == me:
        out = b.find_element(By.CSS_SELECTOR, f'.results-disqualified li[data-user-id="{me}"]')
        assert "対象外" in out.text and "の担当と重なるため" in out.text
    else:
        assert b.find_element(By.CSS_SELECTOR, "tbody tr").get_attribute("data-result") == "selected"

    # 再読み込みしても、同じ抽選を開く（アドレスの #results=抽選の ID）
    driver.refresh()
    wait.until(lambda d: shown_raffle(d, "page-results") == drawn["raffle"])
    assert driver.find_element(By.ID, "page-results").is_displayed()


def test_admin_opens_the_results_from_the_period_detail(driver, db, drawn):
    wait = open_admin(driver)
    open_detail(driver, wait, drawn["name"])
    wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, "#raffleTableBody .results-link"))).click()
    wait.until(EC.url_contains(f"/admin.html#results={drawn['raffle']}"))
    wait.until(lambda d: shown_raffle(d, "page-results") == drawn["raffle"])
    assert len(task_card(driver, drawn, "A").find_elements(By.CSS_SELECTOR, "tbody tr")) == 2
    assert driver.find_element(By.ID, "breadcrumbCurrent").text == "抽選の結果"
    # 管理者には自分の行がない
    assert not driver.find_elements(By.CSS_SELECTOR, "#page-results tr.mine")


def test_menu_opens_the_newest_result_and_the_list_picks_another(driver, db, drawn, make_user):
    """左のメニューから開くと、一番新しい結果。抽選の一覧から、ほかの抽選を選べる"""
    _, wait = open_applications(driver, make_user)
    driver.find_element(By.CSS_SELECTOR, '.sidebar [data-page="results"]').click()
    wait.until(lambda d: shown_raffle(d, "page-results") is not None)
    newest = db.execute("SELECT id FROM raffle WHERE drawn_dt IS NOT NULL ORDER BY end_dt DESC, id DESC LIMIT 1").fetchone()["id"]
    assert shown_raffle(driver, "page-results") == newest
    Select(driver.find_element(By.CSS_SELECTOR, "#page-results .results-select")).select_by_value(str(drawn["raffle"]))
    wait.until(lambda d: shown_raffle(d, "page-results") == drawn["raffle"])
    assert driver.current_url.endswith(f"#results={drawn['raffle']}")
