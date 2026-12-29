import os
import time
import uuid
from pathlib import Path

import psycopg
import pytest
from argon2 import PasswordHasher
from psycopg.rows import dict_row
from selenium import webdriver
from selenium.common.exceptions import ElementClickInterceptedException, ElementNotInteractableException
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.remote.webelement import WebElement

DOWNLOADS = Path(__file__).parent.parent / "downloads"
CHROME = DOWNLOADS / "chrome-linux64" / "chrome"
CHROMEDRIVER = DOWNLOADS / "chromedriver-linux64" / "chromedriver"
# docker-compose.yml で公開しているデータベース（make up で起動しておく）
DATABASE_URL = os.environ.get(
    "E2E_DATABASE_URL", "postgresql://duty:password@127.0.0.1:5432/duty"
)

# 要素が押せる・入力できるようになるまで待つ最大の秒数
INTERACT_TIMEOUT = 10


def until_interactable(action):
    """action を、要素が操作できるようになるまで繰り返す。

    ページの表示が終わる前（まだ隠れている、ほかの要素が上に重なっている）に操作すると、
    Selenium はすぐにエラーにする。少し待てば操作できることが多いので、
    INTERACT_TIMEOUT 秒までやり直し、それでもだめなら最後のエラーでテストを失敗させる
    """
    deadline = time.monotonic() + INTERACT_TIMEOUT
    while True:
        try:
            return action()
        except (ElementNotInteractableException, ElementClickInterceptedException):
            if time.monotonic() > deadline:
                raise
            time.sleep(0.1)


class WaitingWebElement(WebElement):
    """click・send_keys・clear を、操作できるようになるまで待ってから行う要素"""

    def click(self):
        until_interactable(super().click)

    def send_keys(self, *value):
        send_keys = super().send_keys
        until_interactable(lambda: send_keys(*value))

    def clear(self):
        until_interactable(super().clear)


def pytest_addoption(parser):
    parser.addoption(
        "--headed",
        action="store_true",
        help="Show the Chrome window instead of running headless.",
    )


@pytest.fixture
def driver(request):
    if not CHROME.exists() or not CHROMEDRIVER.exists():
        pytest.fail("Chrome not found. Run `make chrome` first.")

    options = webdriver.ChromeOptions()
    options.binary_location = str(CHROME)
    if not request.config.getoption("--headed"):
        options.add_argument("--headless=new")

    driver = webdriver.Chrome(service=Service(str(CHROMEDRIVER)), options=options)
    # find_element などで見つけた要素を、すべて WaitingWebElement にする
    driver._web_element_cls = WaitingWebElement
    yield driver
    driver.quit()


@pytest.fixture
def db():
    """画面の操作がデータベースに反映されたかを直接確かめるための接続。
    autocommit にして、アプリが書き込んだ最新の値を毎回読めるようにする"""
    with psycopg.connect(DATABASE_URL, autocommit=True, row_factory=dict_row) as conn:
        yield conn


@pytest.fixture(scope="session", autouse=True)
def demo_mode():
    """テストは、デモモード（`make up DEMO=1`）で作るサンプルユーザー（alice、admin など）を使う。
    いなければ、すべてのテストが失敗する前に、理由を出して止める。
    また、テストは実際の時刻（パソコンの時計や LOCALTIMESTAMP）で日時を決めるので、
    デモ用の時計で時間をずらしていたら、始める前に実際の時刻に戻す"""
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM users WHERE login_id = 'alice'").fetchone() is None:
            pytest.exit(
                "サンプルユーザー（alice など）がいません。E2E テストの前に、別のターミナルで "
                "`make up DEMO=1` を実行してください（`make up` だけでは、サンプルユーザーは作られません）",
                returncode=1,
            )
        conn.execute("UPDATE demo_clock SET offset_interval = '0'")


E2E_PASSWORD = "e2e-password"


@pytest.fixture
def rules(db):
    """管理者の「詳細設定」をテスト用に変える。設定はシステム全体で 1 つなので、
    最初はすべてオンにして、終わったら（失敗しても）テストの前の値に戻す"""
    before = db.execute(
        "SELECT reject_past_unavailable, reject_overlapping_unavailable, reject_overlapping_application, "
        "allow_withdrawal FROM app_settings"
    ).fetchone()

    def set_rules(past=True, overlap=True, application=True, withdrawal=True):
        db.execute(
            "UPDATE app_settings SET reject_past_unavailable = %s, reject_overlapping_unavailable = %s, "
            "reject_overlapping_application = %s, allow_withdrawal = %s",
            (past, overlap, application, withdrawal),
        )
    set_rules()
    yield set_rules
    set_rules(before["reject_past_unavailable"], before["reject_overlapping_unavailable"],
              before["reject_overlapping_application"], before["allow_withdrawal"])


@pytest.fixture
def make_user(db):
    """ユーザー（role="admin" で管理者）をデータベースに直接作り、ユーザーIDを返す。
    サンプルユーザーを無効にしたりすると他のテストに影響するので、テストごとに新しく作る"""
    def make(role="user"):
        login_id = f"e2e-{uuid.uuid4().hex[:8]}"
        db.execute(
            "INSERT INTO users (login_id, name, role, password_hash) VALUES (%s, %s, %s, %s)",
            (login_id, f"E2E {login_id}", role, PasswordHasher().hash(E2E_PASSWORD)),
        )
        return login_id
    return make


@pytest.fixture
def make_task(db):
    """任務をデータベースに直接作り、その行を返す"""
    def make(points=1):
        return db.execute(
            "INSERT INTO task_type (name, points) VALUES (%s, %s) RETURNING *",
            (f"E2E 任務-{uuid.uuid4().hex[:8]}", points),
        ).fetchone()
    return make
