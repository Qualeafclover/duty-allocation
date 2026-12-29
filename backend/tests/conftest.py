import os

import pytest
from sqlalchemy import create_engine, text

engine = create_engine(os.environ["DATABASE_URL"])


@pytest.fixture
def conn():
    """テストごとにトランザクションを開き、終わったらロールバックする。
    テストで追加・変更・削除したデータは残らず、開発用のデータベースはそのまま"""
    with engine.connect() as connection:
        transaction = connection.begin()
        # デモ用の時計で時間をずらしていても、テストの中では実際の時刻にする（ロールバックで元に戻る）
        connection.execute(text("UPDATE demo_clock SET offset_interval = '0'"))
        try:
            yield connection
        finally:
            transaction.rollback()


@pytest.fixture
def raffle_world(conn):
    """抽選のテスト用の期間。始まっている期間なので、API ではなくデータベースに直接入れる。
    乱数は、drand のラウンド 1000000 の本物の値（docs/database.md の「当選者の決め方」の例と同じ）

    - 抽選: first（受付が終わった）→ second（first のあと。受付が終わった）→ open（受付中）。どれも結果はまだ
    - 任務: A（2 日後 9:00〜10:00、2 人）、B（9:30〜10:30。A と重なる。1 人）、C（13:00〜14:00、1 人）
    - users: 一般ユーザー 5 人（ID の小さい順）"""
    from types import SimpleNamespace
    from datetime import timedelta
    from test_schema import DRAND_CHAIN, DRAND_ROUND

    def insert(sql, **params):
        return conn.execute(text(sql + " RETURNING id"), params).scalar()

    def rand_source():
        return insert("INSERT INTO rand_source (chain_hash, round_number, avail_dt, randomness, signature, previous_signature) "
                      "VALUES (:c, 1000000, '2021-07-05 05:37', :randomness, :signature, :previous_signature)",
                      c=DRAND_CHAIN, **DRAND_ROUND)

    now = conn.execute(text("SELECT app_now()")).scalar()
    users = [insert("INSERT INTO users (login_id, name) VALUES (:l, :n)", l=f"unit-draw-{i}", n=f"抽選{i}") for i in range(5)]
    task_type = insert("INSERT INTO task_type (name, points) VALUES ('unit-抽選の任務', 2)")
    period = insert("INSERT INTO period (name, start_dt, end_dt, rand_source_id) VALUES ('unit-抽選の期間', :s, :e, :r)",
                    s=now - timedelta(days=3), e=now + timedelta(days=1), r=rand_source())
    raffles = {
        name: insert("INSERT INTO raffle (period_id, start_dt, end_dt, rand_source_id) VALUES (:p, :s, :e, :r)",
                     p=period, s=now + start, e=now + end, r=rand_source())
        for name, start, end in [("first", timedelta(days=-3), timedelta(days=-2)),
                                 ("second", timedelta(days=-2), timedelta(hours=-1)),
                                 ("open", timedelta(hours=-1), timedelta(days=1))]
    }
    base = (now + timedelta(days=2)).replace(hour=9, minute=0, second=0, microsecond=0)
    tasks = {
        key: insert("INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
                    "VALUES (:t, :p, :n, :s, :e)", t=task_type, p=period, n=need,
                    s=base + timedelta(minutes=start), e=base + timedelta(minutes=end))
        for key, start, end, need in [("A", 0, 60, 2), ("B", 30, 90, 1), ("C", 240, 300, 1)]
    }

    def apply(user, task, raffle="first", status="Applied"):
        """users[user] が、tasks[task] に、raffles[raffle] で応募した行を作る（raffle が None なら強制割り当て）"""
        return insert("INSERT INTO assignment (user_id, task_set_id, raffle_id, status) VALUES (:u, :t, :r, :s)",
                      u=users[user], t=tasks[task], r=raffles[raffle] if raffle else None, s=status)

    def status(user, task, raffle="first"):
        return conn.execute(text(
            "SELECT status FROM assignment WHERE user_id = :u AND task_set_id = :t AND raffle_id IS NOT DISTINCT FROM :r"),
            {"u": users[user], "t": tasks[task], "r": raffles[raffle] if raffle else None}).scalar()

    return SimpleNamespace(now=now, users=users, task_type=task_type, period=period, raffles=raffles, tasks=tasks,
                           randomness=DRAND_ROUND["randomness"], apply=apply, status=status, insert=insert,
                           rand_source=rand_source)
