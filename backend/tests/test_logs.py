"""記録（app/routers/logs.py）。書く内容と、新しい順に読むこと。
管理者の操作の記録が、その操作と一緒に書かれることは、画面からのテスト（e2e/test_logs.py）で確かめる"""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.routers.logs import (
    add_log, list_logs, log_account_active, log_account_created, log_points_adjusted, log_task_type_active,
    log_task_type_created,
)


@pytest.fixture
def logs(conn):
    """テストの前からある記録を除いて、このテストで書いた記録を返す関数"""
    start = conn.execute(text("SELECT coalesce(max(id), 0) FROM log")).scalar()

    def written():
        return conn.execute(text("SELECT * FROM log WHERE id > :start ORDER BY id"), {"start": start}).all()
    return written


@pytest.fixture
def people(conn):
    def account(login_id, name, role="user", points=0):
        return conn.execute(text(
            "INSERT INTO users (login_id, name, role, task_points) VALUES (:l, :n, :r, :p) RETURNING id, login_id, name"),
            {"l": login_id, "n": name, "r": role, "p": points}).one()
    return SimpleNamespace(admin=account("unit-log-admin", "記録の管理者", "admin"),
                           user=account("unit-log-user", "記録のユーザー"))


def test_log_is_revealed_when_it_is_written(conn, logs, people):
    add_log(conn, "unit_event", "説明", admin_id=people.admin.id, user_id=people.user.id)
    [log] = logs()
    now = conn.execute(text("SELECT app_now()")).scalar()
    assert (log.event_name, log.details, log.admin_id, log.user_id) == ("unit_event", "説明", people.admin.id, people.user.id)
    # 公開日時は、今はどの記録も、記録した日時と同じ
    assert log.log_dt == log.reveal_dt == now


def test_log_time_follows_the_demo_clock(conn, logs):
    conn.execute(text("UPDATE demo_clock SET offset_interval = '3 days'"))
    add_log(conn, "unit_event", "説明")
    [log] = logs()
    real_now = conn.execute(text("SELECT LOCALTIMESTAMP")).scalar()
    assert log.log_dt == real_now + timedelta(days=3)
    assert (log.admin_id, log.user_id) == (None, None)  # サーバーが自動でしたこと


def test_points_adjustment_message_has_the_change_and_the_reason(conn, logs, people):
    log_points_adjusted(conn, people.admin, people.user, 5, 12, "当番を代わってもらったため")
    log_points_adjusted(conn, people.admin, people.user, -3, 9, "")
    added, removed = logs()
    assert (added.event_name, added.admin_id, added.user_id) == ("points_adjusted", people.admin.id, people.user.id)
    assert added.details == ("記録の管理者（unit-log-admin）が、記録のユーザー（unit-log-user）のポイントを 5 pt 加算しました"
                             "（7 pt → 12 pt）。理由: 当番を代わってもらったため")
    assert removed.details == ("記録の管理者（unit-log-admin）が、記録のユーザー（unit-log-user）のポイントを 3 pt 減算しました"
                               "（12 pt → 9 pt）。理由の入力はありません")


def test_account_and_task_type_messages(conn, logs, people):
    task_type = SimpleNamespace(name="トイレ掃除", points=3)
    log_account_created(conn, people.admin, people.user, "user")
    log_account_active(conn, people.admin, people.user, "user", False)
    log_account_active(conn, people.admin, people.admin, "admin", True)
    log_task_type_created(conn, people.admin, task_type)
    log_task_type_active(conn, people.admin, task_type, False)
    log_task_type_active(conn, people.admin, task_type, True)
    assert [(log.event_name, log.admin_id, log.user_id, log.details) for log in logs()] == [
        ("account_created", people.admin.id, people.user.id,
         "記録の管理者（unit-log-admin）が、一般ユーザーのアカウント「記録のユーザー（unit-log-user）」を作りました"),
        ("account_deactivated", people.admin.id, people.user.id,
         "記録の管理者（unit-log-admin）が、一般ユーザーのアカウント「記録のユーザー（unit-log-user）」を無効にしました"),
        ("account_activated", people.admin.id, people.admin.id,
         "記録の管理者（unit-log-admin）が、管理者のアカウント「記録の管理者（unit-log-admin）」を有効にしました"),
        ("task_type_created", people.admin.id, None, "記録の管理者（unit-log-admin）が、任務の種類「トイレ掃除」（3 pt）を作りました"),
        ("task_type_deactivated", people.admin.id, None, "記録の管理者（unit-log-admin）が、任務の種類「トイレ掃除」を無効にしました"),
        ("task_type_activated", people.admin.id, None, "記録の管理者（unit-log-admin）が、任務の種類「トイレ掃除」を有効にしました"),
    ]


def test_list_is_newest_first_and_continues_with_before_id(conn, logs):
    for number in range(3):
        add_log(conn, "unit_event", f"記録 {number}")
    first, second, third = [log.id for log in logs()]
    page = list_logs(conn, limit=2)
    assert [entry["id"] for entry in page["entries"]] == [third, second]
    assert page["more"] is True
    assert set(page["entries"][0]) == {"id", "event_name", "log_dt", "admin_id", "user_id", "details"}
    # 続きは、表示した一番古い記録より前から
    rest = list_logs(conn, before_id=second, limit=2)
    assert rest["entries"][0]["id"] == first
    assert list_logs(conn, before_id=first + 1, limit=1)["entries"][0]["id"] == first


def test_list_says_when_there_is_nothing_more(conn, logs):
    add_log(conn, "unit_event", "記録")
    [log] = logs()
    visible = conn.execute(text("SELECT count(*) FROM log WHERE id <= :id AND reveal_dt <= app_now()"),
                           {"id": log.id}).scalar()
    page = list_logs(conn, before_id=log.id + 1, limit=visible)
    assert (len(page["entries"]), page["more"]) == (visible, False)
    assert list_logs(conn, before_id=1) == {"entries": [], "more": False}


def test_log_is_hidden_until_its_reveal_time(conn, logs):
    conn.execute(text("INSERT INTO log (event_name, reveal_dt, details) VALUES ('unit_secret', app_now() + interval '1 day', '秘密')"))
    add_log(conn, "unit_event", "公開")
    secret, public = [log.id for log in logs()]
    shown = [entry["id"] for entry in list_logs(conn, limit=2)["entries"]]
    assert public in shown and secret not in shown
    # 公開日時を過ぎると見られる（デモ用の時計で進める）
    conn.execute(text("UPDATE demo_clock SET offset_interval = '2 days'"))
    assert [entry["id"] for entry in list_logs(conn, limit=2)["entries"]] == [public, secret]
