"""起動時に作るアカウントとデータ（app/seed.py）"""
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
