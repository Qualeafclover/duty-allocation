"""起動時に作るアカウントとデータ（app/seed.py）"""
from datetime import timedelta

import pytest
from sqlalchemy import text

from app import seed
from app.auth import verify_password
from app.seed import MASTER, SAMPLE_TASK_TYPES, SAMPLE_USERS, create_users

TEST_USER = {"login_id": "seed-test", "name": "シード", "password": "seed-password", "role": "admin", "task_points": 4}
TEST_TASK_TYPE = {"name": "シードの任務", "points": 2}


def count_user(conn, login_id):
    return conn.execute(
        text("SELECT count(*) FROM users WHERE login_id = :login_id"), {"login_id": login_id}
    ).scalar()


def count_task_type(conn, name):
    return conn.execute(text("SELECT count(*) FROM task_type WHERE name = :name"), {"name": name}).scalar()


@pytest.fixture
def test_samples(monkeypatch):
    """開発用のデータベースにあるサンプルに影響しないよう、テスト用のサンプルだけを作らせる"""
    monkeypatch.setattr(seed, "SAMPLE_USERS", [TEST_USER])
    monkeypatch.setattr(seed, "SAMPLE_TASK_TYPES", [TEST_TASK_TYPE])
    monkeypatch.setattr(seed, "SAMPLE_PERIODS", [])


def test_creates_missing_users_with_hashed_password(conn):
    create_users(conn, [TEST_USER])

    user = conn.execute(text("SELECT * FROM users WHERE login_id = 'seed-test'")).one()
    assert (user.name, user.role, user.task_points, user.is_active) == ("シード", "admin", 4, True)
    assert verify_password(user.password_hash, "seed-password")
    assert "seed-password" not in user.password_hash


def test_role_defaults_to_user(conn):
    create_users(conn, [{"login_id": "seed-test", "name": "シード", "password": "seed-password", "task_points": 0}])
    assert conn.execute(text("SELECT role FROM users WHERE login_id = 'seed-test'")).scalar() == "user"


def test_without_demo_mode_only_the_master_admin_is_created(conn, test_samples):
    seed.seed(conn, demo=False)
    assert conn.execute(text("SELECT role FROM users WHERE login_id = :id"), {"id": MASTER["login_id"]}).scalar() == "master"
    assert count_user(conn, TEST_USER["login_id"]) == 0
    assert count_task_type(conn, TEST_TASK_TYPE["name"]) == 0


def test_demo_mode_creates_sample_users_and_task_types(conn, test_samples):
    seed.seed(conn, demo=True)
    assert count_user(conn, MASTER["login_id"]) == 1
    assert count_user(conn, TEST_USER["login_id"]) == 1
    task_type = conn.execute(text("SELECT * FROM task_type WHERE name = :name"), TEST_TASK_TYPE).one()
    assert (task_type.points, task_type.is_active) == (2, True)


def test_running_twice_does_not_duplicate(conn):
    seed.seed(conn, demo=True)
    seed.seed(conn, demo=True)
    for user in [MASTER, *SAMPLE_USERS]:
        assert count_user(conn, user["login_id"]) == 1
    for task_type in SAMPLE_TASK_TYPES:
        assert count_task_type(conn, task_type["name"]) == 1


def test_does_not_overwrite_existing_users(conn):
    # 再起動のたびに、管理者が変えた内容が元に戻ってはいけない
    seed.seed(conn, demo=True)
    before = conn.execute(text("SELECT password_hash FROM users WHERE login_id = 'alice'")).scalar()
    conn.execute(text(
        "UPDATE users SET name = '変更後', task_points = 99, is_active = false WHERE login_id = 'alice'"
    ))

    seed.seed(conn, demo=True)

    alice = conn.execute(text("SELECT * FROM users WHERE login_id = 'alice'")).one()
    assert (alice.name, alice.task_points, alice.is_active) == ("変更後", 99, False)
    assert alice.password_hash == before  # パスワードも作り直されない


def test_deactivated_task_type_is_not_recreated(conn, test_samples):
    seed.seed(conn, demo=True)
    conn.execute(text("UPDATE task_type SET is_active = false WHERE name = :name"), TEST_TASK_TYPE)
    seed.seed(conn, demo=True)
    rows = conn.execute(text("SELECT is_active FROM task_type WHERE name = :name"), TEST_TASK_TYPE).all()
    assert [row.is_active for row in rows] == [False]


# --- サンプルの期間（デモモード） ---

@pytest.fixture
def no_periods(conn):
    """期間が 1 つもないデータベース（`make reset` のあと）のふりをする。TRUNCATE もロールバックで元に戻る"""
    conn.execute(text("TRUNCATE period, raffle, task_set, assignment, deadline_time_capsule, rand_source CASCADE"))


def sample_periods(conn):
    return {row.name: row for row in conn.execute(text("SELECT * FROM period ORDER BY id"))}


def test_demo_mode_creates_sample_periods_when_there_are_none(conn, no_periods):
    seed.seed(conn, demo=True)
    now = conn.execute(text("SELECT app_now()")).scalar()
    periods = sample_periods(conn)
    assert list(periods) == [period["name"] for period in seed.SAMPLE_PERIODS]
    ongoing = periods["デモ: 受付中の期間"]
    assert ongoing.start_dt <= now < ongoing.end_dt  # 始まっている
    raffles = conn.execute(text("SELECT * FROM raffle WHERE period_id = :p ORDER BY start_dt"), {"p": ongoing.id}).all()
    assert raffles[0].start_dt <= now < raffles[0].end_dt  # 1 回目の抽選は受付中
    assert now < raffles[1].start_dt
    assert periods["デモ: これからの期間"].start_dt > now
    assert not conn.execute(text("SELECT 1 FROM raffle WHERE period_id = :p"),
                            {"p": periods["デモ: 抽選のない期間"].id}).first()
    # 使う drand のラウンドは、API で作ったときと同じく、終了日時のあと 30 秒以内に公開されるもの
    ends = conn.execute(text(
        "SELECT x.end_dt, s.avail_dt FROM (SELECT end_dt, rand_source_id FROM period "
        "UNION ALL SELECT end_dt, rand_source_id FROM raffle) x JOIN rand_source s ON s.id = x.rand_source_id")).all()
    assert len(ends) == 7 and all(end < avail <= end + timedelta(seconds=30) for end, avail in ends)
    assert periods["デモ: 終わった期間"].end_dt <= now  # 起動するとすぐに強制割り当てをする
    # 任務は、期間が終わったあとに始まる
    assert not conn.execute(text(
        "SELECT 1 FROM task_set s JOIN period p ON p.id = s.period_id WHERE s.start_dt < p.end_dt")).first()


def test_sample_raffle_already_has_applications_from_bob_and_carol(conn, no_periods):
    """alice で応募すると、当選を争うことになる。alice の応募は作らない（自分で試せるように）"""
    seed.seed(conn, demo=True)
    applied = conn.execute(text(
        "SELECT u.login_id, t.name, a.status FROM assignment a JOIN users u ON u.id = a.user_id "
        "JOIN task_set s ON s.id = a.task_set_id JOIN task_type t ON t.id = s.task_type_id "
        "JOIN raffle f ON f.id = a.raffle_id JOIN period p ON p.id = f.period_id "
        "WHERE p.name = 'デモ: 受付中の期間' ORDER BY u.login_id, s.start_dt")).all()
    assert [tuple(row) for row in applied] == [
        ("bob", "トイレ掃除", "Applied"), ("bob", "夜間の見回り", "Applied"),
        ("carol", "トイレ掃除", "Applied"), ("carol", "受付当番", "Applied"), ("carol", "共用スペースの掃除", "Applied")]


def test_ended_sample_period_gives_the_heavy_task_to_the_one_free_only_in_the_morning(conn, no_periods):
    """終わった期間の強制割り当て: carol（0 pt）がいちばん少ないが、トイレ掃除は、午後が非番の bob（1 pt）になる"""
    from app.forced import force_period
    from test_schema import DRAND_ROUND
    # このテストの中だけ、サンプルユーザーだけを有効にして、ポイントと非番をサンプルどおりにする
    seed.seed(conn, demo=True)
    conn.execute(text("UPDATE users SET is_active = (login_id IN ('alice', 'bob', 'carol')) WHERE role = 'user'"))
    for user in seed.SAMPLE_USERS:
        conn.execute(text("UPDATE users SET task_points = :p WHERE login_id = :l"), {"p": user["task_points"], "l": user["login_id"]})
    conn.execute(text("DELETE FROM unavailable WHERE user_id IN (SELECT id FROM users WHERE login_id IN ('alice', 'carol')) "
                      "OR (user_id = (SELECT id FROM users WHERE login_id = 'bob') AND details IS DISTINCT FROM '通院')"))
    period = sample_periods(conn)["デモ: 終わった期間"]
    conn.execute(text("UPDATE rand_source SET randomness = :randomness, signature = :signature, "
                      "previous_signature = :previous_signature WHERE id = :id"), {**DRAND_ROUND, "id": period.rand_source_id})
    force_period(conn, period.id)
    rows = conn.execute(text(
        "SELECT t.name, u.login_id FROM assignment a JOIN users u ON u.id = a.user_id "
        "JOIN task_set s ON s.id = a.task_set_id JOIN task_type t ON t.id = s.task_type_id "
        "WHERE s.period_id = :p ORDER BY s.start_dt"), {"p": period.id}).all()
    # ポイントは bob 1 + 3、carol 0 + 2 + 1、alice 3 のまま（2 乗の合計 34。carol をトイレ掃除にすると 38）
    assert [tuple(row) for row in rows] == [("トイレ掃除", "bob"), ("受付当番", "carol"), ("ゴミ出し", "carol")]


def test_sample_periods_are_not_created_twice_or_when_periods_exist(conn, no_periods):
    seed.seed(conn, demo=True)
    seed.seed(conn, demo=True)  # 再起動
    assert len(sample_periods(conn)) == len(seed.SAMPLE_PERIODS)
    # 期間がもうあれば（サンプルを作ったあとに作った期間だけでも）、作らない
    conn.execute(text("TRUNCATE period, raffle, task_set, assignment, deadline_time_capsule, rand_source CASCADE"))
    conn.execute(text("INSERT INTO period (name, start_dt, end_dt) VALUES ('unit-期間', '2030-01-01', '2030-01-08')"))
    seed.seed(conn, demo=True)
    assert list(sample_periods(conn)) == ["unit-期間"]


def test_without_demo_mode_no_sample_periods_are_created(conn, no_periods):
    seed.seed(conn, demo=False)
    assert sample_periods(conn) == {}

