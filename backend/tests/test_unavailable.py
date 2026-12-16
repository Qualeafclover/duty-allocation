"""非番の日程の入力チェック。API を通さず、受け付ける形式とエラーを直接確かめる"""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import text

from app.routers.unavailable import (
    UnavailableCreate, admin_delete_unavailable, check_can_delete, check_unavailable, check_unavailable_rules,
)

# 日時はタイムゾーンなしの日本時間
START = datetime(2030, 6, 3, 9, 0)


def entry(start=START, end=START + timedelta(hours=3), details=""):
    return UnavailableCreate(start_dt=start, end_dt=end, details=details)


def test_valid_entry_passes():
    check_unavailable(entry())


def test_entry_keeps_the_time_as_written():
    body = UnavailableCreate(start_dt="2030-06-03T09:00:00", end_dt="2030-06-03T12:00:00")
    assert (body.start_dt, body.end_dt) == (datetime(2030, 6, 3, 9, 0), datetime(2030, 6, 3, 12, 0))


@pytest.mark.parametrize("start", ["2030-06-03T09:00:00+09:00", "2030-06-03T00:00:00Z"])
def test_datetime_with_timezone_is_rejected(start):
    # タイムゾーン付きだと、どちらの時刻で保存すべきか混乱するので受け付けない
    with pytest.raises(ValidationError):
        UnavailableCreate(start_dt=start, end_dt="2030-06-03T12:00:00")


@pytest.mark.parametrize("end", [START, START - timedelta(minutes=1)])
def test_end_must_be_after_start(end):
    with pytest.raises(HTTPException) as error:
        check_unavailable(entry(end=end))
    assert error.value.status_code == 422
    assert "終了日時は開始日時より後" in error.value.detail


def test_memo_up_to_500_characters():
    entry(details="あ" * 500)
    with pytest.raises(ValidationError):
        entry(details="あ" * 501)


# --- 過去の日時・期間の重なり（データベースを使う） ---

def set_rules(conn, past=True, overlap=True):
    """管理者の「詳細設定」を変える（テストの終わりにロールバックされる）"""
    conn.execute(
        text("UPDATE app_settings SET reject_past_unavailable = :past, reject_overlapping_unavailable = :overlap"),
        {"past": past, "overlap": overlap},
    )


@pytest.fixture
def user_id(conn):
    # 開発用のデータベースで設定がオフにされていても、ルールがオンの状態で確かめる
    set_rules(conn)
    return conn.execute(
        text("INSERT INTO users (login_id, name) VALUES ('unit-unavailable', 'ユニット') RETURNING id")
    ).scalar()


@pytest.fixture
def now(conn):
    """データベースの現在時刻。トランザクションの中では同じ値になる"""
    return conn.execute(text("SELECT LOCALTIMESTAMP")).scalar()


def insert(conn, user_id, start, end):
    row = conn.execute(
        text("INSERT INTO unavailable (user_id, start_dt, end_dt) VALUES (:user_id, :start, :end) "
             "RETURNING id, start_dt, end_dt"),
        {"user_id": user_id, "start": start, "end": end},
    ).first()
    return SimpleNamespace(**row._mapping)


def rejected(conn, user_id, body, editing=None):
    with pytest.raises(HTTPException) as error:
        check_unavailable_rules(conn, user_id, body, editing)
    return error.value


def test_future_entry_passes(conn, user_id, now):
    check_unavailable_rules(conn, user_id, entry(now + timedelta(days=1), now + timedelta(days=2)))


@pytest.mark.parametrize("start_offset", [timedelta(minutes=-1), timedelta(days=-3)])
def test_past_start_is_rejected(conn, user_id, now, start_offset):
    error = rejected(conn, user_id, entry(now + start_offset, now + timedelta(days=1)))
    assert error.status_code == 422
    assert "過去の日時は登録できません" in error.detail


def test_overlapping_entry_is_rejected(conn, user_id, now):
    day = now + timedelta(days=1)
    insert(conn, user_id, day, day + timedelta(hours=3))
    error = rejected(conn, user_id, entry(day + timedelta(hours=2), day + timedelta(hours=5)))
    assert error.status_code == 409
    assert "期間が重なっています" in error.detail
    assert f"{day:%Y/%m/%d %H:%M}" in error.detail


def test_entry_inside_or_around_another_is_rejected(conn, user_id, now):
    day = now + timedelta(days=1)
    insert(conn, user_id, day + timedelta(hours=2), day + timedelta(hours=4))
    rejected(conn, user_id, entry(day + timedelta(hours=3), day + timedelta(hours=3, minutes=30)))
    rejected(conn, user_id, entry(day, day + timedelta(hours=6)))


def test_touching_entries_do_not_overlap(conn, user_id, now):
    # 9:00〜12:00 と 12:00〜15:00 のように、端が接するだけなら登録できる
    day = now + timedelta(days=1)
    insert(conn, user_id, day, day + timedelta(hours=3))
    check_unavailable_rules(conn, user_id, entry(day + timedelta(hours=3), day + timedelta(hours=6)))
    check_unavailable_rules(conn, user_id, entry(day - timedelta(hours=3), day))


def test_other_users_entries_do_not_count(conn, user_id, now):
    other = conn.execute(
        text("INSERT INTO users (login_id, name) VALUES ('unit-other', 'ほか') RETURNING id")
    ).scalar()
    day = now + timedelta(days=1)
    insert(conn, other, day, day + timedelta(hours=3))
    check_unavailable_rules(conn, user_id, entry(day, day + timedelta(hours=3)))


def test_editing_does_not_overlap_with_itself(conn, user_id, now):
    day = now + timedelta(days=1)
    editing = insert(conn, user_id, day, day + timedelta(hours=3))
    check_unavailable_rules(conn, user_id, entry(day + timedelta(hours=1), day + timedelta(hours=4)), editing)


def test_editing_into_another_entry_is_rejected(conn, user_id, now):
    day = now + timedelta(days=1)
    editing = insert(conn, user_id, day, day + timedelta(hours=3))
    insert(conn, user_id, day + timedelta(hours=5), day + timedelta(hours=8))
    error = rejected(conn, user_id, entry(day, day + timedelta(hours=6)), editing)
    assert error.status_code == 409


def test_future_entry_can_be_edited(conn, user_id, now):
    editing = insert(conn, user_id, now + timedelta(days=1), now + timedelta(days=2))
    check_unavailable_rules(conn, user_id, entry(now + timedelta(days=3), now + timedelta(days=4)), editing)


def test_future_entry_cannot_be_moved_into_the_past(conn, user_id, now):
    editing = insert(conn, user_id, now + timedelta(days=1), now + timedelta(days=2))
    error = rejected(conn, user_id, entry(now - timedelta(hours=1), now + timedelta(days=2)), editing)
    assert error.status_code == 422
    assert "開始日時を現在より後" in error.detail


# 始まっている日程（一部が過去）も、終わった日程も、どう変えようとしても断る
@pytest.mark.parametrize("start, end", [
    (timedelta(hours=-1), timedelta(hours=1)),   # 始まっている
    (timedelta(days=-2), timedelta(days=-1)),    # 終わった
])
@pytest.mark.parametrize("new_start, new_end", [
    (None, timedelta(hours=5)),                  # 開始日時はそのままで、終了日時を延ばす
    (timedelta(days=1), timedelta(days=2)),      # 過去から外す
    (timedelta(days=-3), timedelta(days=-2)),    # 過去の中で動かす
])
def test_entry_touching_the_past_cannot_be_edited(conn, user_id, now, start, end, new_start, new_end):
    editing = insert(conn, user_id, now + start, now + end)
    body = entry(editing.start_dt if new_start is None else now + new_start, now + new_end)
    error = rejected(conn, user_id, body, editing)
    assert error.status_code == 400
    assert "すでに始まっている日程は変更できません" in error.detail


@pytest.mark.parametrize("start, end", [
    (timedelta(hours=-1), timedelta(hours=1)),   # 始まっている
    (timedelta(days=-2), timedelta(days=-1)),    # 終わった
])
def test_entry_touching_the_past_cannot_be_deleted(conn, user_id, now, start, end):
    with pytest.raises(HTTPException) as error:
        check_can_delete(conn, insert(conn, user_id, now + start, now + end))
    assert error.value.status_code == 400
    assert "すでに始まっている日程は削除できません" in error.value.detail


def test_future_entry_can_be_deleted(conn, user_id, now):
    check_can_delete(conn, insert(conn, user_id, now + timedelta(days=1), now + timedelta(days=2)))


# --- 詳細設定でルールをオフにしたとき ---

def test_past_entry_passes_when_past_rule_is_off(conn, user_id, now):
    set_rules(conn, past=False)
    check_unavailable_rules(conn, user_id, entry(now - timedelta(days=3), now - timedelta(days=2)))


def test_finished_entry_can_be_edited_when_past_rule_is_off(conn, user_id, now):
    set_rules(conn, past=False)
    editing = insert(conn, user_id, now - timedelta(days=2), now - timedelta(days=1))
    check_unavailable_rules(conn, user_id, entry(now - timedelta(days=3), now - timedelta(days=1)), editing)


def test_entry_touching_the_past_can_be_deleted_when_past_rule_is_off(conn, user_id, now):
    set_rules(conn, past=False)
    check_can_delete(conn, insert(conn, user_id, now - timedelta(hours=1), now + timedelta(hours=1)))


def test_overlap_passes_when_overlap_rule_is_off(conn, user_id, now):
    set_rules(conn, overlap=False)
    day = now + timedelta(days=1)
    insert(conn, user_id, day, day + timedelta(hours=3))
    check_unavailable_rules(conn, user_id, entry(day + timedelta(hours=1), day + timedelta(hours=4)))


def test_rules_are_independent(conn, user_id, now):
    day = now + timedelta(days=1)
    insert(conn, user_id, day, day + timedelta(hours=3))
    # 重なりだけオフ: 過去はまだ断る
    set_rules(conn, overlap=False)
    assert "過去の日時" in rejected(conn, user_id, entry(now - timedelta(hours=1), now + timedelta(hours=1))).detail
    # 過去だけオフ: 重なりはまだ断る
    set_rules(conn, past=False)
    assert rejected(conn, user_id, entry(day + timedelta(hours=1), day + timedelta(hours=4))).status_code == 409


# --- 管理者による削除（ルールに関係なく、いつでも削除できる） ---

def count_entries(conn, user_id):
    return conn.execute(text("SELECT count(*) FROM unavailable WHERE user_id = :id"), {"id": user_id}).scalar()


@pytest.mark.parametrize("start_offset, end_offset", [
    (timedelta(days=-2), timedelta(days=-1)),   # 終わった日程
    (timedelta(hours=-1), timedelta(hours=1)),  # 始まっている日程
    (timedelta(days=1), timedelta(days=2)),     # これからの日程
])
def test_admin_can_delete_any_entry_while_past_rule_is_on(conn, user_id, now, start_offset, end_offset):
    target = insert(conn, user_id, now + start_offset, now + end_offset)
    # ユーザー本人は、過去にかかる日程を削除できない
    if start_offset < timedelta(0):
        with pytest.raises(HTTPException):
            check_can_delete(conn, target)
    assert admin_delete_unavailable(conn, user_id, target.id)
    assert count_entries(conn, user_id) == 0


def test_admin_delete_removes_only_that_entry(conn, user_id, now):
    keep = insert(conn, user_id, now + timedelta(days=1), now + timedelta(days=2))
    target = insert(conn, user_id, now - timedelta(days=2), now - timedelta(days=1))
    assert admin_delete_unavailable(conn, user_id, target.id)
    remaining = conn.execute(text("SELECT id FROM unavailable WHERE user_id = :id"), {"id": user_id}).scalars().all()
    assert remaining == [keep.id]


def test_admin_delete_needs_the_right_user(conn, user_id, now):
    # 別のユーザーの ID を指定しても、その日程は消えない（画面の取り違えを防ぐ）
    other = conn.execute(
        text("INSERT INTO users (login_id, name) VALUES ('unit-other-admin-delete', 'ほか') RETURNING id")
    ).scalar()
    target = insert(conn, user_id, now - timedelta(days=2), now - timedelta(days=1))
    assert not admin_delete_unavailable(conn, other, target.id)
    assert not admin_delete_unavailable(conn, user_id, target.id + 100000)
    assert count_entries(conn, user_id) == 1
