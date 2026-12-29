"""起動時に作るアカウントとデータ。すでにあれば作らず、変更もしない（再起動しても元に戻らない）"""
from datetime import timedelta

from sqlalchemy import text

from app.auth import hash_password
from app.routers.periods import insert_rand_source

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

# デモモードで、期間がまだ 1 つもないとき（`make reset` のあと）だけ作る、サンプルの期間。
# 日時は、作るときのアプリの時刻の「今日の 0 時」から数える。days は何日後か（-1 は昨日）。
# 任務は（任務の種類, 何日後, その日の何時から何時まで（24 を超えると翌日）, 必要な人数, 1 回目の抽選に応募している人）。
# unavailable は、サンプルユーザーの非番（ユーザーID, 何日後, 何時から何時まで, メモ）
SAMPLE_PERIODS = [
    {
        # もう終わった期間（抽選なし）。起動するとすぐに強制割り当てをする（「強制割り当ての結果」のページで見られる）。
        # carol（0 pt）がいちばん少ないが、bob（1 pt）は午後が非番で、朝のトイレ掃除にしか出られない。
        # ポイントが平らになるのは、bob がトイレ掃除、carol が受付当番とゴミ出し（carol をトイレ掃除にすると、bob は
        # ゴミ出ししかできず、受付当番を carol か alice が担当して 5 pt になる）
        "name": "デモ: 終わった期間",
        "days": (-3, -1),
        "raffles": [],
        "tasks": [
            ("トイレ掃除", 1, (9, 10), 1, []),
            ("受付当番", 1, (13, 15), 1, []),
            ("ゴミ出し", 2, (8, 8.5), 1, []),
        ],
        "unavailable": [("bob", 1, (12, 16), "通院")],
    },
    {
        # 1 回目の抽選の受付中。bob と carol がもう応募しているので、alice で応募すると当選を争う
        "name": "デモ: 受付中の期間",
        "days": (-1, 3),
        "raffles": [(-1, 1), (1, 3)],
        "tasks": [
            ("ゴミ出し", 4, (8, 8.5), 1, []),
            ("トイレ掃除", 4, (9, 10), 2, ["bob", "carol"]),
            ("受付当番", 4, (10, 17), 2, ["carol"]),
            ("受付当番", 4, (13, 19), 1, []),
            ("共用スペースの掃除", 5, (14, 16), 3, ["carol"]),
            ("夜間の見回り", 5, (22, 30), 1, ["bob"]),
            ("トイレ掃除", 6, (9, 10), 2, []),
            ("備品の補充", 6, (10, 11), 1, []),
        ],
    },
    {
        # 抽選の受付がまだ始まっていない（「任務の応募」の「これからの抽選・期間」に出る）
        "name": "デモ: これからの期間",
        "days": (7, 10),
        "raffles": [(7, 10)],
        "tasks": [
            ("ゴミ出し", 11, (8, 8.5), 1, []),
            ("トイレ掃除", 11, (9, 10), 2, []),
            ("夜間の見回り", 12, (22, 30), 1, []),
        ],
    },
    {
        # 抽選がない。期間が終わったら、すべての枠を強制的に割り当てる
        "name": "デモ: 抽選のない期間",
        "days": (14, 17),
        "raffles": [],
        "tasks": [
            ("備品の補充", 18, (10, 11), 1, []),
            ("共用スペースの掃除", 18, (14, 16), 2, []),
        ],
    },
]


def seed(conn, demo):
    """マスター管理者を作る。demo なら、サンプルのユーザーと任務の種類と、（期間がまだなければ）サンプルの期間も作る"""
    create_users(conn, [MASTER, *SAMPLE_USERS] if demo else [MASTER])
    if demo:
        create_task_types(conn, SAMPLE_TASK_TYPES)
        create_sample_periods(conn, SAMPLE_PERIODS)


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


def create_sample_periods(conn, periods):
    """期間がまだ 1 つもなければ、サンプルの期間を、抽選・任務・応募と一緒に作る。
    始まっている期間も作るので、API（期間が始まる前しか作れない）は通さず、直接入れる。
    使う drand のラウンドは、API と同じく、終了日時のあとに最初に公開されるもの"""
    if conn.execute(text("SELECT EXISTS (SELECT 1 FROM period)")).scalar():
        return
    today = conn.execute(text("SELECT date_trunc('day', app_now())")).scalar()

    def day(n):
        return today + timedelta(days=n)

    def insert(sql, **params):
        return conn.execute(text(sql + " RETURNING id"), params).scalar()

    task_types = dict(conn.execute(text("SELECT name, id FROM task_type")).all())
    users = dict(conn.execute(text("SELECT login_id, id FROM users")).all())
    for period in periods:
        start, end = day(period["days"][0]), day(period["days"][1])
        period_id = insert("INSERT INTO period (name, start_dt, end_dt, rand_source_id) VALUES (:name, :start, :end, :rand)",
                           name=period["name"], start=start, end=end, rand=insert_rand_source(conn, end))
        raffles = [insert("INSERT INTO raffle (period_id, start_dt, end_dt, rand_source_id) VALUES (:p, :start, :end, :rand)",
                          p=period_id, start=day(a), end=day(b), rand=insert_rand_source(conn, day(b)))
                   for a, b in period["raffles"]]
        for type_name, n, (begin, finish), need, applicants in period["tasks"]:
            task_set_id = insert(
                "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
                "VALUES (:type, :p, :need, :start, :end)",
                type=task_types[type_name], p=period_id, need=need,
                start=day(n) + timedelta(hours=begin), end=day(n) + timedelta(hours=finish))
            for login_id in applicants:
                insert("INSERT INTO assignment (user_id, task_set_id, raffle_id, status) VALUES (:u, :t, :r, 'Applied')",
                       u=users[login_id], t=task_set_id, r=raffles[0])
        for login_id, n, (begin, finish), details in period.get("unavailable", []):
            insert("INSERT INTO unavailable (user_id, start_dt, end_dt, details) VALUES (:u, :start, :end, :details)",
                   u=users[login_id], start=day(n) + timedelta(hours=begin), end=day(n) + timedelta(hours=finish),
                   details=details)
