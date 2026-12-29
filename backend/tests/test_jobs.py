"""時間が来たら動く処理（app/jobs.py）。drand には問い合わせず、取得する関数をテスト用のものに替える"""
import hashlib
import io
import json
import threading
from contextlib import nullcontext
from datetime import timedelta

import pytest
from sqlalchemy import text

from app import jobs
from app.jobs import check_beacon, fill_rand_sources
from app.routers.periods import DRAND_CHAIN, drand_round_dt, first_drand_round_after
from test_schema import DRAND_ROUND

# drand の default チェーンのラウンド 1000000 の、本物の値（公開鍵で確かめられる）
REAL = {"round": 1000000, **DRAND_ROUND}


def fake_drand(*beacons):
    """beacons のラウンドだけ返し、ほかは「まだ公開されていない」にする、drand の代わり。呼ばれたラウンドを calls に残す"""
    def fetch(chain_hash, round_number):
        fetch.calls.append(round_number)
        for beacon in beacons:
            if beacon["round"] == round_number:
                return beacon
        raise RuntimeError("HTTP Error 425: Too Early")
    fetch.calls = []
    return fetch


def failing_fetch(chain_hash, round_number):
    raise RuntimeError("つながりません")


class FakeClock:
    """drand から取得できなかった時間を測る時計の代わり。seconds を変えて、時間を進める"""
    seconds = 0.0

    def __call__(self):
        return self.seconds


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def run(conn, clock):
    """テストのトランザクションの中で fill_rand_sources を動かす。drand から取得できないことの記録のための状態は、
    テストごとに新しくする（ほかのテストで取得できなかったことを、引き継がない）"""
    status = jobs.DrandStatus(clock=clock)

    def run(fetch, demo_mode=False):
        fill_rand_sources(begin=lambda: nullcontext(conn), fetch=fetch, demo_mode=demo_mode, status=status)
    return run


@pytest.fixture
def logs(conn):
    """このテストで書いた記録（log）の、種類と説明と、管理者・対象のユーザー"""
    start = conn.execute(text("SELECT coalesce(max(id), 0) FROM log")).scalar()

    def written():
        return conn.execute(text("SELECT event_name, details, admin_id, user_id FROM log WHERE id > :start ORDER BY id"),
                            {"start": start}).all()
    return written


@pytest.fixture
def source(conn):
    """rand_source の行を作り、used_by（raffle・period・None）が使うようにして、ID を返す。done なら、使う側を終わったことにする"""
    period = conn.execute(text(
        "INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-乱数', '2021-01-01', '2021-01-08') RETURNING id")).scalar()

    def make(round_number=REAL["round"], used_by="raffle", done=False, chain_hash=DRAND_CHAIN, avail_dt=None):
        source_id = conn.execute(text(
            "INSERT INTO rand_source (chain_hash, round_number, avail_dt) VALUES (:c, :r, :a) RETURNING id"),
            {"c": chain_hash, "r": round_number, "a": avail_dt or drand_round_dt(round_number)}).scalar()
        if used_by == "raffle":
            conn.execute(text(
                "INSERT INTO raffle (period_id, start_dt, end_dt, rand_source_id, drawn_dt) "
                "VALUES (:p, '2021-01-01', '2021-01-04', :s, CASE WHEN :done THEN LOCALTIMESTAMP END)"),
                {"p": period, "s": source_id, "done": done})
        elif used_by == "period":
            conn.execute(text(
                "INSERT INTO period (name, start_dt, end_dt, rand_source_id, forced_dt) "
                "VALUES ('unit-乱数', '2021-01-01', '2021-01-08', :s, CASE WHEN :done THEN LOCALTIMESTAMP END)"),
                {"s": source_id, "done": done})
        return source_id
    return make


def row(conn, source_id):
    return conn.execute(text("SELECT * FROM rand_source WHERE id = :id"), {"id": source_id}).one()


# --- drand の値を確かめる ---

def test_real_drand_round_passes_the_check():
    assert check_beacon(REAL, REAL["round"]) == DRAND_ROUND


def flip(hex_text):
    """16 進数の最後の 1 文字を変える"""
    return hex_text[:-1] + ("0" if hex_text[-1] != "0" else "1")


@pytest.mark.parametrize("beacon, round_number", [
    (REAL, REAL["round"] + 1),                                         # 違うラウンドの値
    ({**REAL, "randomness": flip(REAL["randomness"])}, REAL["round"]),  # 乱数が署名の SHA-256 と違う
    ({**REAL, "signature": flip(REAL["signature"])}, REAL["round"]),    # 署名を書き換えた
    ({**REAL, "previous_signature": flip(REAL["previous_signature"])}, REAL["round"]),  # 署名したメッセージが違う
    ({**REAL, "signature": REAL["signature"][:64]}, REAL["round"]),     # 署名の長さが違う
    ({**REAL, "signature": "xyz"}, REAL["round"]),                      # 16 進数ではない
    ({"round": REAL["round"], "randomness": REAL["randomness"]}, REAL["round"]),  # 署名がない
])
def test_wrong_drand_values_fail_the_check(beacon, round_number):
    with pytest.raises(ValueError):
        check_beacon(beacon, round_number)


# --- drand に問い合わせる ---

def test_fetch_asks_the_next_server_when_one_fails(monkeypatch):
    """最初のサーバーがだめなら、次のサーバーに聞く。どちらにも、決めた User-Agent を送る"""
    asked = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def urlopen(request, timeout):
        asked.append((request.full_url, request.get_header("User-agent")))
        if len(asked) == 1:
            raise OSError("つながりません")
        return Response(json.dumps(REAL).encode())
    monkeypatch.setattr(jobs.urllib.request, "urlopen", urlopen)
    assert jobs.fetch_beacon(DRAND_CHAIN, REAL["round"]) == REAL
    assert [url for url, _ in asked] == [f"{base}/{DRAND_CHAIN}/public/{REAL['round']}" for base in jobs.DRAND_URLS]
    assert {agent for _, agent in asked} == {jobs.DRAND_USER_AGENT}


def test_fetch_fails_when_every_server_fails(monkeypatch):
    def urlopen(request, timeout):
        raise OSError("つながりません")
    monkeypatch.setattr(jobs.urllib.request, "urlopen", urlopen)
    with pytest.raises(RuntimeError, match="drand.cloudflare.com"):
        jobs.fetch_beacon(DRAND_CHAIN, REAL["round"])


# --- 乱数を取得して保存する ---

@pytest.mark.parametrize("used_by", ["raffle", "period"])
def test_due_source_gets_real_drand_values(conn, run, source, used_by):
    source_id = source(used_by=used_by)
    run(fake_drand(REAL))
    saved = row(conn, source_id)
    assert (saved.randomness, saved.signature, saved.previous_signature) == (
        REAL["randomness"], REAL["signature"], REAL["previous_signature"])
    assert saved.is_demo is False


def test_only_sources_that_are_due_and_needed_are_fetched(conn, run, source):
    future = first_drand_round_after(drand_round_dt(REAL["round"]) + timedelta(days=365 * 50))
    skipped = {
        "まだ公開されていない": source(round_number=future),
        "結果が出た抽選のもの": source(round_number=REAL["round"] + 1, done=True),
        "終わった期間のもの": source(round_number=REAL["round"] + 2, used_by="period", done=True),
        "どこにも使われていない": source(round_number=REAL["round"] + 3, used_by=None),
        "default チェーンではない": source(chain_hash="1" * 64, avail_dt=drand_round_dt(REAL["round"])),
    }
    fetch = fake_drand(REAL)
    run(fetch)
    for reason, source_id in skipped.items():
        assert row(conn, source_id).randomness is None, reason
    assert not {future, REAL["round"], REAL["round"] + 1, REAL["round"] + 2, REAL["round"] + 3} & set(fetch.calls)


def test_filled_source_is_not_fetched_again(conn, run, source):
    source(used_by="raffle")
    run(fake_drand(REAL))
    fetch = fake_drand(REAL)
    run(fetch)
    assert REAL["round"] not in fetch.calls


@pytest.mark.parametrize("fetch", [failing_fetch, fake_drand({**REAL, "signature": flip(REAL["signature"])})])
def test_failure_leaves_the_source_empty_to_retry_later(conn, run, source, caplog, fetch):
    """つながらない・確かめられないときは、空のままにして、次の回にもう一度試す（デモモードではないとき）"""
    source_id = source()
    run(fetch)
    assert row(conn, source_id).randomness is None
    assert f"drand のラウンド {REAL['round']} の乱数を取得できませんでした" in caplog.text


# --- drand から取得できないことの記録 ---

def test_drand_failure_is_logged_once_until_it_works_again(conn, run, source, clock, logs):
    """30 秒ごとに試すたびには書かない。取得できなくなったときと、また取得できたときに 1 件ずつ"""
    source_id = source()
    run(failing_fetch)
    run(failing_fetch)
    [down] = logs()
    assert (down.event_name, down.admin_id, down.user_id) == ("drand_unreachable", None, None)
    assert f"ラウンド {REAL['round']}" in down.details and "つながりません" in down.details
    clock.seconds += 5 * 60 + 10
    run(fake_drand(REAL))
    assert row(conn, source_id).randomness == REAL["randomness"]
    assert [(log.event_name, log.details) for log in logs()[1:]] == [
        ("drand_recovered", "drand から乱数を取得できるようになりました（取得できなかった時間: 約 5 分）")]
    # また取得できなくなったら、もう一度書く
    source(round_number=REAL["round"] + 1)
    run(failing_fetch)
    assert [log.event_name for log in logs()] == ["drand_unreachable", "drand_recovered", "drand_unreachable"]


def test_short_failure_is_logged_as_under_a_minute(conn, run, source, clock, logs):
    source()
    run(failing_fetch)
    clock.seconds += 40
    run(fake_drand(REAL))
    assert logs()[-1].details == "drand から乱数を取得できるようになりました（取得できなかった時間: 1 分未満）"


def test_failure_right_after_the_round_is_published_is_not_logged(conn, run, source, caplog, logs):
    """公開の直後は、drand のサーバーにまだ届いていないことがある。次の回には取得できるので、記録には書かない"""
    now = conn.execute(text("SELECT app_now()")).scalar()
    source(avail_dt=now - jobs.DRAND_GRACE + timedelta(seconds=10))
    run(failing_fetch)
    assert logs() == []
    assert "取得できませんでした" in caplog.text  # ターミナルには出す
    # 公開から時間がたっても取得できなければ、書く
    source(round_number=REAL["round"] + 1, avail_dt=now - jobs.DRAND_GRACE)
    run(failing_fetch)
    assert [log.event_name for log in logs()] == ["drand_unreachable"]


def test_success_without_a_failure_is_not_logged(conn, run, source, logs):
    source()
    run(fake_drand(REAL))
    assert logs() == []


# --- デモモード ---

def test_demo_mode_logs_each_stand_in_and_what_it_is_for(conn, run, source, logs):
    """デモモードでは「取得できない」とは書かず、デモ用の乱数を入れた行ごとに書く（デモ用の時計を進めると、よく起きるため）"""
    source(used_by="raffle")
    source(round_number=REAL["round"] + 1, used_by="period")
    run(failing_fetch, demo_mode=True)
    stand_ins = logs()
    assert [(log.event_name, log.admin_id, log.user_id) for log in stand_ins] == [("demo_randomness", None, None)] * 2
    assert stand_ins[0].details == (f"drand からラウンド {REAL['round']} の乱数を取得できなかったので、デモ用の乱数を入れました"
                                    "（unit-乱数 の抽選 1 に使います）。drand の値ではないので、確かめられません（つながりません）")
    assert "（unit-乱数 の強制割り当て に使います）" in stand_ins[1].details
    # 一度入れたら、もう取得しないので、書かない
    run(failing_fetch, demo_mode=True)
    assert len(logs()) == 2


def test_demo_mode_with_drand_working_logs_nothing(conn, run, source, logs):
    source()
    run(fake_drand(REAL), demo_mode=True)
    assert logs() == []


def test_demo_mode_uses_a_stand_in_when_drand_fails(conn, run, source):
    first, second = source(), source(round_number=REAL["round"] + 1)
    run(failing_fetch, demo_mode=True)
    stand_ins = [row(conn, source_id) for source_id in (first, second)]
    for saved in stand_ins:
        assert saved.is_demo is True
        assert saved.randomness == hashlib.sha256(bytes.fromhex(saved.signature)).hexdigest()
        assert len(saved.signature) == len(saved.previous_signature) == 192  # drand の署名と同じ 96 バイト
    # OS の乱数で作るので、行ごとに違う
    assert stand_ins[0].randomness != stand_ins[1].randomness


def test_demo_mode_still_uses_drand_when_it_can(conn, run, source):
    source_id = source()
    run(fake_drand(REAL), demo_mode=True)
    saved = row(conn, source_id)
    assert (saved.randomness, saved.is_demo) == (REAL["randomness"], False)


def test_demo_clock_ahead_makes_future_rounds_due(conn, run, source):
    """デモ用の時計を進めると、まだ公開されていないラウンドも時間が来たことになり、drand に聞く。
    drand は「まだ」と答えるので、デモ用の乱数を入れる"""
    future_dt = conn.execute(text("SELECT LOCALTIMESTAMP")).scalar() + timedelta(days=3)
    future = first_drand_round_after(future_dt)
    source_id = source(round_number=future)
    fetch = fake_drand(REAL)
    run(fetch, demo_mode=True)
    assert row(conn, source_id).randomness is None and future not in fetch.calls  # 時計がそのままなら、まだ
    conn.execute(text("UPDATE demo_clock SET offset_interval = '4 days'"))
    run(fetch, demo_mode=True)
    assert future in fetch.calls and row(conn, source_id).is_demo is True


# --- 定期的に動かす ---

def test_one_failing_job_does_not_stop_the_others(monkeypatch, caplog):
    done = []

    def broken():
        raise RuntimeError("こわれた")
    monkeypatch.setattr(jobs, "JOBS", [broken, lambda: done.append(True)])
    jobs.run_jobs()
    assert done == [True]
    assert "broken" in caplog.text


def test_loop_runs_at_start_and_again_when_woken(monkeypatch):
    """起動するとすぐ 1 回動き、wake すると、JOB_INTERVAL を待たずにもう 1 回動く"""
    runs = []
    ran = threading.Event()

    def job():
        runs.append(True)
        ran.set()
    monkeypatch.setattr(jobs, "JOBS", [job])
    monkeypatch.setattr(jobs, "JOB_INTERVAL", 60)
    shutdown = jobs.start()
    try:
        assert ran.wait(5)
        ran.clear()
        jobs.wake()
        assert ran.wait(5)
        assert len(runs) == 2
    finally:
        shutdown()
