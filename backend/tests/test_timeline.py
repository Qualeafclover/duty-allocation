"""全員の非番の日時のタイムライン。API を通さず、返す内容と期間のチェックを直接確かめる"""
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.routers.timeline import MAX_DAYS, check_range, timeline

# 日時はタイムゾーンなしの日本時間。2030/6/3 は月曜日
WEEK_START = datetime(2030, 6, 3)
WEEK_END = WEEK_START + timedelta(days=7)


def make_user(conn, login_id, role="user", is_active=True):
    return conn.execute(
        text("INSERT INTO users (login_id, name, role, is_active) "
             "VALUES (:login_id, :login_id, :role, :is_active) RETURNING id"),
        {"login_id": login_id, "role": role, "is_active": is_active},
    ).scalar()


def insert(conn, user_id, start, end, details=None):
    return conn.execute(
        text("INSERT INTO unavailable (user_id, start_dt, end_dt, details) "
             "VALUES (:user_id, :start, :end, :details) RETURNING id"),
        {"user_id": user_id, "start": start, "end": end, "details": details},
    ).scalar()


def week(conn):
    return timeline(conn, WEEK_START, WEEK_END)


def entry_ids(result):
    return [entry["id"] for entry in result["entries"]]


def test_members_are_active_regular_users_even_without_entries(conn):
    alice = make_user(conn, "unit-tl-alice")
    inactive = make_user(conn, "unit-tl-inactive", is_active=False)
    admin = make_user(conn, "unit-tl-admin", role="admin")
    members = [member["id"] for member in week(conn)["members"]]
    assert alice in members
    assert inactive not in members and admin not in members


def test_entries_of_everyone_in_the_week_with_memo(conn):
    alice, bob = make_user(conn, "unit-tl-alice"), make_user(conn, "unit-tl-bob")
    a = insert(conn, alice, WEEK_START + timedelta(hours=9), WEEK_START + timedelta(hours=12), "出張")
    b = insert(conn, bob, WEEK_START + timedelta(days=2), WEEK_START + timedelta(days=3))
    result = week(conn)
    assert {a, b} <= set(entry_ids(result))
    mine = next(entry for entry in result["entries"] if entry["id"] == a)
    assert (mine["user_id"], mine["details"]) == (alice, "出張")
    assert mine["start_dt"] == WEEK_START + timedelta(hours=9)


def test_entries_crossing_the_week_edges_are_included(conn):
    alice = make_user(conn, "unit-tl-alice")
    before = insert(conn, alice, WEEK_START - timedelta(days=1), WEEK_START + timedelta(hours=1))
    after = insert(conn, alice, WEEK_END - timedelta(hours=1), WEEK_END + timedelta(days=1))
    around = insert(conn, alice, WEEK_START - timedelta(days=3), WEEK_END + timedelta(days=3))
    assert {before, after, around} <= set(entry_ids(week(conn)))


def test_entries_only_touching_or_outside_the_week_are_left_out(conn):
    # 期間は「始めを含み、終わりを含まない」。端が接するだけの日程は入らない
    alice = make_user(conn, "unit-tl-alice")
    ends_at_start = insert(conn, alice, WEEK_START - timedelta(days=1), WEEK_START)
    starts_at_end = insert(conn, alice, WEEK_END, WEEK_END + timedelta(hours=3))
    next_month = insert(conn, alice, WEEK_END + timedelta(days=30), WEEK_END + timedelta(days=31))
    ids = entry_ids(week(conn))
    assert ends_at_start not in ids and starts_at_end not in ids and next_month not in ids


def test_entries_of_inactive_users_are_left_out(conn):
    inactive = make_user(conn, "unit-tl-inactive", is_active=False)
    hidden = insert(conn, inactive, WEEK_START + timedelta(hours=9), WEEK_START + timedelta(hours=12))
    assert hidden not in entry_ids(week(conn))


@pytest.mark.parametrize("end", [WEEK_START, WEEK_START - timedelta(days=1)])
def test_end_must_be_after_start(end):
    with pytest.raises(HTTPException) as error:
        check_range(WEEK_START, end)
    assert error.value.status_code == 422


def test_range_is_limited():
    check_range(WEEK_START, WEEK_START + timedelta(days=MAX_DAYS))
    with pytest.raises(HTTPException) as error:
        check_range(WEEK_START, WEEK_START + timedelta(days=MAX_DAYS, seconds=1))
    assert error.value.status_code == 422
