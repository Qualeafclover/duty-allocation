"""デモ用の時計。API を通さず、時刻のずらし方と範囲のチェック、アプリの判定が時計に合わせて動くことを直接確かめる。
ずらす時間は demo_clock テーブルにあり、テストのトランザクションはロールバックされるので、ほかのテストには残らない"""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.auth import create_session, get_session_user
from app.main import app
from app.routers import demo_clock
from app.routers.applications import open_raffles
from app.routers.periods import has_started
from app.routers.unavailable import touches_past

DAY = 24 * 60 * 60


def real_now(conn):
    return conn.execute(text("SELECT LOCALTIMESTAMP")).scalar()


def test_starts_at_real_time(conn):
    state = demo_clock.clock_state(conn)
    assert state["now"] == state["real_now"]
    assert state["offset_seconds"] == 0
    assert state["now"].microsecond == 0


def test_shifts_add_up_forward_and_back(conn):
    demo_clock.shift(conn, DAY)
    demo_clock.shift(conn, 2 * 3600)
    state = demo_clock.shift(conn, -600)
    assert state["offset_seconds"] == DAY + 2 * 3600 - 600
    assert state["now"] - state["real_now"] == timedelta(seconds=DAY + 2 * 3600 - 600)


def test_set_time_moves_the_clock_to_that_time(conn):
    state = demo_clock.set_time(conn, datetime(2030, 1, 15, 9, 30, 45, 123456))
    # 秒より細かい部分は切り捨てる
    assert state["now"] == datetime(2030, 1, 15, 9, 30, 45)
    state = demo_clock.set_time(conn, datetime(2001, 4, 1))
    assert state["now"] == datetime(2001, 4, 1)
    assert state["offset_seconds"] < 0


def test_reset_returns_to_real_time(conn):
    demo_clock.shift(conn, 3 * DAY)
    state = demo_clock.reset(conn)
    assert state["offset_seconds"] == 0
    assert state["now"] == state["real_now"]


@pytest.mark.parametrize("target", [datetime(1999, 12, 31, 23, 59), datetime(2100, 1, 1)])
def test_time_outside_the_range_is_rejected(conn, target):
    demo_clock.shift(conn, 600)
    with pytest.raises(HTTPException) as error:
        demo_clock.set_time(conn, target)
    assert error.value.status_code == 422
    assert "2000 年〜2099 年" in error.value.detail
    # 断ったときは、前の時刻のまま
    assert demo_clock.clock_state(conn)["offset_seconds"] == 600


def test_shift_past_the_range_is_rejected(conn):
    demo_clock.set_time(conn, datetime(2099, 12, 31, 12, 0))
    with pytest.raises(HTTPException):
        demo_clock.shift(conn, DAY)
    assert demo_clock.clock_state(conn)["now"].date() == datetime(2099, 12, 31).date()


def test_starting_without_demo_mode_resets_the_clock(conn):
    """DEMO=1 で進めたまま、DEMO=1 なしで起動し直したときは、実際の時刻に戻る"""
    demo_clock.shift(conn, 5 * DAY)
    demo_clock.reset_unless_enabled(conn)
    assert demo_clock.clock_state(conn)["offset_seconds"] == 0


def test_api_does_not_exist_without_demo_mode():
    """テストは DEMO=1 なしで動くので、時計の API は登録されていない"""
    assert not demo_clock.ENABLED
    assert not any(getattr(route, "path", "").startswith("/api/demo-clock") for route in app.routes)


# --- アプリの判定が、時計に合わせて動く ---

def test_raffle_opens_and_closes_with_the_clock(conn):
    now = real_now(conn)
    period = conn.execute(
        text("INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-時計', :s, :e) RETURNING id"),
        {"s": now + timedelta(days=1), "e": now + timedelta(days=5)},
    ).scalar()
    raffle = conn.execute(
        text("INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (:p, :s, :e) RETURNING id"),
        {"p": period, "s": now + timedelta(days=2), "e": now + timedelta(days=3)},
    ).scalar()
    is_open = lambda: raffle in [row.id for row in open_raffles(conn)]  # noqa: E731

    assert not is_open()
    demo_clock.shift(conn, 2 * DAY + 60)
    assert is_open()
    demo_clock.shift(conn, DAY)
    assert not is_open()


def test_period_start_and_past_unavailable_follow_the_clock(conn):
    tomorrow = real_now(conn) + timedelta(days=1)
    assert not has_started(conn, tomorrow)
    assert not touches_past(conn, SimpleNamespace(start_dt=tomorrow))
    demo_clock.shift(conn, 2 * DAY)
    assert has_started(conn, tomorrow)
    assert touches_past(conn, SimpleNamespace(start_dt=tomorrow))


def test_session_stays_valid_when_the_clock_moves_past_its_expiry(conn):
    """セッションの期限は実際の時刻で決める。表示するログイン日時と期限は、アプリの時刻に合わせる"""
    user = conn.execute(text("INSERT INTO users (login_id, name) VALUES ('unit-clock', '時計') RETURNING id")).scalar()
    token = create_session(conn, user)
    before = get_session_user(conn, token)

    demo_clock.shift(conn, 30 * DAY)
    after = get_session_user(conn, token)
    assert after is not None
    assert after.login_dt - before.login_dt == timedelta(days=30)
    assert after.expires_dt - before.expires_dt == timedelta(days=30)
    # 前回のログイン日時として残るのは、アプリの時刻
    create_session(conn, user)
    last = conn.execute(text("SELECT last_login_dt FROM users WHERE id = :id"), {"id": user}).scalar()
    assert last - real_now(conn) == timedelta(days=30)
