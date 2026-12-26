"""起動時に作るアカウントとデータ。すでにあれば作らず、変更もしない（再起動しても元に戻らない）"""
from sqlalchemy import text

from app.auth import hash_password

# 必ず作る。最初にログインして、管理者を追加するためのアカウント
MASTER = {"login_id": "master", "name": "マスター管理者", "password": "master-password", "role": "master", "task_points": 0}

# デモモード（`make up DEMO=1`）のときだけ作る、開発・発表用のアカウント
SAMPLE_USERS = [
    {"login_id": "admin", "name": "管理者", "password": "admin-password", "role": "admin", "task_points": 0},
    {"login_id": "alice", "name": "Alice", "password": "alice-password", "task_points": 3},
    {"login_id": "bob", "name": "Bob", "password": "bob-password", "task_points": 1},
    {"login_id": "carol", "name": "Carol", "password": "carol-password", "task_points": 0},
]

# デモモードのときだけ作る、任務の種類（名前と、完了したときのポイント）
SAMPLE_TASK_TYPES = [
    {"name": "トイレ掃除", "points": 3},
    {"name": "ゴミ出し", "points": 1},
    {"name": "共用スペースの掃除", "points": 2},
    {"name": "受付当番", "points": 2},
    {"name": "備品の補充", "points": 1},
    {"name": "夜間の見回り", "points": 5},
]


def seed(conn, demo):
    """マスター管理者を作る。demo なら、サンプルのユーザーと任務の種類も作る"""
    create_users(conn, [MASTER, *SAMPLE_USERS] if demo else [MASTER])
    if demo:
        create_task_types(conn, SAMPLE_TASK_TYPES)


def create_users(conn, users):
    """ユーザーID が同じユーザーがまだいなければ作る"""
    for user in users:
        conn.execute(
            text(
                "INSERT INTO users (login_id, name, password_hash, role, task_points) "
                "VALUES (:login_id, :name, :password_hash, :role, :task_points) "
                "ON CONFLICT (login_id) DO NOTHING"
            ),
            {
                "login_id": user["login_id"],
                "name": user["name"],
                "password_hash": hash_password(user["password"]),
                "role": user.get("role", "user"),
                "task_points": user["task_points"],
            },
        )


def create_task_types(conn, task_types):
    """同じ名前の任務の種類がまだなければ作る（無効にしたものも「ある」とみなし、作り直さない）"""
    for task_type in task_types:
        conn.execute(
            text(
                "INSERT INTO task_type (name, points) SELECT :name, :points "
                "WHERE NOT EXISTS (SELECT 1 FROM task_type WHERE name = :name)"
            ),
            task_type,
        )
