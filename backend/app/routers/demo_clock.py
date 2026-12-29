"""デモ用の時計。デモモード（`make up DEMO=1`）のときだけ使える（それ以外では API ごとない）。

発表やテストのために、アプリの時刻を進めたり戻したりする。
アプリの時刻 = 実際の時刻（LOCALTIMESTAMP）+ ずらす時間（demo_clock テーブルの 1 行）。
SQL では app_now() で読めるので、抽選の受付や、期間が始まったかなどの判定は、すべてアプリの時刻で動く。
ずらす時間はデータベースにあるので、サーバーを再起動しても残る（DEMO=1 なしで起動したときは 0 に戻す）。

- ログイン画面から開くので、ログインしていなくても使える。
- ログインのセッションの期限だけは、実際の時刻で決める（時間を進めてもログアウトされないように）"""
import logging
from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, NaiveDatetime
from sqlalchemy import text

from app import jobs
from app.db import engine
from app.demo import ENABLED

# アプリの時刻にできる範囲（画面やデータベースで扱いにくい、極端な日時にしないため）
EARLIEST = datetime(2000, 1, 1)
LATEST = datetime(2100, 1, 1)
MAX_SHIFT_SECONDS = 100 * 366 * 24 * 60 * 60

router = APIRouter()
logger = logging.getLogger("uvicorn.error")


def read_offset(conn, lock=False):
    """ずらしている時間と、実際の今の日本時間（秒より細かい部分は切り捨てる）。
    lock=True なら、変え終わるまでほかのリクエストが変えられないように行をロックする"""
    return conn.execute(text(
        "SELECT offset_interval, date_trunc('second', LOCALTIMESTAMP) AS real_now FROM demo_clock WHERE id = 1"
        + (" FOR UPDATE" if lock else "")
    )).one()


def clock_state(conn):
    offset, real = read_offset(conn)
    return {"now": real + offset, "real_now": real, "offset_seconds": int(offset.total_seconds())}


def set_offset(conn, offset, real):
    if not EARLIEST <= real + offset < LATEST:
        raise HTTPException(status_code=422, detail="デモ用の時計は、2000 年〜2099 年の日時にしてください")
    conn.execute(text("UPDATE demo_clock SET offset_interval = :offset WHERE id = 1"), {"offset": offset})
    return clock_state(conn)


def shift(conn, seconds):
    """アプリの時刻を seconds 秒進める（マイナスなら戻す）"""
    offset, real = read_offset(conn, lock=True)
    return set_offset(conn, offset + timedelta(seconds=seconds), real)


def set_time(conn, now):
    """アプリの時刻を now にする"""
    _, real = read_offset(conn, lock=True)
    return set_offset(conn, now.replace(microsecond=0) - real, real)


def reset(conn):
    """実際の時刻に戻す"""
    _, real = read_offset(conn, lock=True)
    return set_offset(conn, timedelta(0), real)


def reset_unless_enabled(conn):
    """DEMO=1 なしで起動したときは、前にずらした時間が残っていても実際の時刻に戻す（起動時に呼ぶ）"""
    if ENABLED:
        return
    changed = conn.execute(text(
        "UPDATE demo_clock SET offset_interval = '0' WHERE id = 1 AND offset_interval <> '0'"
    )).rowcount
    if changed:
        logger.info("デモ用の時計でずらしていた時間を、実際の時刻に戻しました（DEMO=1 なしで起動したため）")


class Shift(BaseModel):
    seconds: int = Field(ge=-MAX_SHIFT_SECONDS, le=MAX_SHIFT_SECONDS)


class SetTime(BaseModel):
    now: NaiveDatetime


@router.get("/api/demo-clock")
def read_clock():
    with engine.connect() as conn:
        return clock_state(conn)


# 時計を動かしたら、時間が来た処理（drand の乱数の取得など）を待たずに動かす（app/jobs.py）。
# 保存してから（トランザクションを閉じてから）呼ぶので、処理は新しい時刻で動く

@router.post("/api/demo-clock/shift")
def shift_clock(body: Shift):
    with engine.begin() as conn:
        state = shift(conn, body.seconds)
    jobs.wake()
    return state


@router.put("/api/demo-clock")
def set_clock(body: SetTime):
    with engine.begin() as conn:
        state = set_time(conn, body.now)
    jobs.wake()
    return state


@router.delete("/api/demo-clock")
def reset_clock():
    with engine.begin() as conn:
        state = reset(conn)
    jobs.wake()
    return state
