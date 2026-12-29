"""1 つの期間を、始めから終わりまで通して動かすテスト（抽選 2 回・時間が重なる任務・非番・強制割り当て）。

ほかのテストは、抽選だけ・強制割り当てだけを、小さな例で確かめる。このテストでは、ユーザーが API で非番を登録して応募し、
デモ用の時計を進めて、サーバーの定期的な処理（backend/app/jobs.py）に、抽選 1 → 抽選 2 → 強制割り当て の順に結果を出させる。
そのあと、それぞれの結果を、このテストの中で別に計算した答え（docs/database.md の「当選者の決め方」「強制割り当ての決め方」）
と比べる。強制割り当ては、ありうる割り当てをすべて調べて、いちばんよいものと比べる。

`make up DEMO=1` で起動したときだけ動く（時計を進めるため）。終わったら（失敗しても）実際の時刻に戻す。

強制割り当ては、有効な一般ユーザー全員から選ぶ（ほかのテストで作ったユーザーも）。このテストのユーザーだけが選ばれるように、
ポイントをとても少なくしておき（test_forced.py と同じ考え方）、終わったら無効にする"""
import hashlib
import http.cookiejar
import itertools
import json
import secrets
import urllib.error
import urllib.request
import uuid
from datetime import timedelta

import pytest

from conftest import E2E_PASSWORD
# demo_clock はフィクスチャー（world で使う）
from test_demo_clock import DAY, clock_api, demo_clock  # noqa: F401
from test_forced import wait_for_forced
from test_login import BASE_URL
from test_periods import now_in_db
from test_results import DRAND_CHAIN, ticket, wait_for_result
from test_unavailable import user_id

# 任務: 名前 → (始まり, 終わり, 必要な人数, ポイント)。日付は、どれも 40 日後（時計を進めても、終わらないように）。
# A と B、B と C、C と F、D と E は時間が重なる。A と C、B と F は端が接するだけ（重ならない）
TASKS = {
    "A": ("9:00", "10:00", 2, 2),
    "B": ("9:30", "10:30", 1, 3),
    "C": ("10:00", "11:00", 2, 1),
    "F": ("10:30", "11:30", 1, 2),
    "D": ("13:00", "15:00", 1, 4),
    "E": ("14:00", "16:00", 2, 2),
}
# ユーザー 1〜8 の、始めのポイント（BASE_POINTS からの差）
BASE_POINTS = -100000
POINTS = {1: 0, 2: 3, 3: 5, 4: 6, 5: 8, 6: 9, 7: 12, 8: 15}
# 非番: ユーザー → (始まり, 終わり)。2 は A・B・C、5 は D・E、7 は A・B（C は空いている）、8 は 1 日中
UNAVAILABLE = {2: ("8:00", "10:15"), 5: ("13:30", "16:00"), 7: ("9:45", "9:50"), 8: ("0:00", "24:00")}
# 応募したい任務。非番と重なる任務や、担当の任務と重なる任務は、API が断る（期待どおりかを確かめる）。
# 応募の重なりのルールはオフにする（時間が重なる任務に、両方応募できる。当選したら、もう一方を抽選が外す）
FIRST = {1: "ABD", 2: "AD", 3: "AB", 4: "AD", 5: "AB", 6: "BC", 7: "AD"}
SECOND = {1: "E", 2: "D", 3: "D", 4: "B", 6: "A", 7: "B", 8: "A"}


def at(day, time):
    hours, minutes = map(int, time.split(":"))
    return day + timedelta(hours=hours, minutes=minutes)


def overlaps(a, b):
    """時間が重なるか（端が接するだけは重ならない）。a、b は (始まり, 終わり)"""
    return a[0] < b[1] and b[0] < a[1]


class Client:
    """1 人のユーザーとして API を呼ぶ（ログインの Cookie を持つ）"""

    def __init__(self, login_id):
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        status, body = self.call("POST", "/api/login", {"login_id": login_id, "password": E2E_PASSWORD})
        assert status == 200, body

    def call(self, method, path, body=None):
        """(ステータスコード, 返事の JSON) を返す"""
        request = urllib.request.Request(
            f"{BASE_URL}{path}", method=method, headers={"Content-Type": "application/json"},
            data=json.dumps(body).encode() if body is not None else None,
        )
        try:
            with self.opener.open(request, timeout=10) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"null")


def demo_source(db, now):
    """デモ用の乱数（drand から取得しなくても、すぐ結果を出せる）"""
    signature = secrets.token_hex(96)
    return db.execute(
        "INSERT INTO rand_source (chain_hash, round_number, avail_dt, randomness, signature, previous_signature, is_demo) "
        "VALUES (%s, 1, %s, %s, %s, %s, true) RETURNING id, randomness",
        (DRAND_CHAIN, now - timedelta(hours=1), hashlib.sha256(bytes.fromhex(signature)).hexdigest(), signature,
         secrets.token_hex(96)),
    ).fetchone()


@pytest.fixture
def world(db, make_task, make_user, rules, demo_clock):  # noqa: F811
    """期間（いまから 3 日間）と、その中の抽選 1（いま受付中、1 日後まで）・抽選 2（1 日 1 時間後から 2 日後まで）、
    任務（TASKS）、ユーザー 8 人（ポイントは POINTS。非番は UNAVAILABLE を API で登録する）"""
    # 前のテストが途中で止まって残ったユーザー（ポイントが 0 未満なのは、強制割り当てのテストのユーザーだけ）を無効にする
    db.execute("UPDATE users SET is_active = false WHERE login_id LIKE 'e2e-%' AND task_points < 0")
    rules(application=False)
    now = now_in_db(db)
    sources = {key: demo_source(db, now) for key in ["first", "second", "period"]}
    period = db.execute(
        "INSERT INTO period (name, start_dt, end_dt, rand_source_id) VALUES (%s, %s, %s, %s) RETURNING id",
        (f"E2E 通し-{uuid.uuid4().hex[:6]}", now - timedelta(hours=1), now + timedelta(days=3), sources["period"]["id"]),
    ).fetchone()["id"]
    raffles = {
        key: db.execute(
            "INSERT INTO raffle (period_id, start_dt, end_dt, rand_source_id) VALUES (%s, %s, %s, %s) RETURNING id",
            (period, start, end, sources[key]["id"]),
        ).fetchone()["id"]
        for key, start, end in [("first", now - timedelta(hours=1), now + timedelta(days=1)),
                                ("second", now + timedelta(days=1, hours=1), now + timedelta(days=2))]
    }
    day = (now + timedelta(days=40)).replace(hour=0, minute=0, second=0, microsecond=0)
    tasks = {}
    for key, (start, end, seats, points) in TASKS.items():
        task_id = db.execute(
            "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (make_task(points=points)["id"], period, seats, at(day, start), at(day, end)),
        ).fetchone()["id"]
        tasks[key] = {"id": task_id, "time": (at(day, start), at(day, end)), "seats": seats, "points": points}
    logins = {number: make_user() for number in POINTS}
    users = {number: user_id(db, login_id) for number, login_id in logins.items()}
    for number, points in POINTS.items():
        db.execute("UPDATE users SET task_points = %s WHERE id = %s", (BASE_POINTS + points, users[number]))
    clients = {number: Client(login_id) for number, login_id in logins.items()}
    unavailable = {}
    for number, (start, end) in UNAVAILABLE.items():
        unavailable[number] = (at(day, start), at(day, end))
        status, body = clients[number].call("POST", "/api/me/unavailable", {
            "start_dt": unavailable[number][0].isoformat(), "end_dt": unavailable[number][1].isoformat()})
        assert status == 201, body
    yield {"period": period, "raffles": raffles, "sources": sources, "tasks": tasks, "users": users,
           "clients": clients, "unavailable": unavailable}
    db.execute("UPDATE users SET is_active = false WHERE id = ANY(%s)", (list(users.values()),))


class Expected:
    """このテストの中で別に計算する、あるべき結果。applications は応募の ID → {user, task, raffle, status}（user は 1〜8、
    task は TASKS の名前）。held は、この期間の担当（当選・強制割り当て）の (user, task)。
    outside は、ほかの期間の担当の (user, (始まり, 終わり), ポイント)。時計を進めると、ほかの期間（サンプルデータや、
    ほかのテストのもの）も終わり、その強制割り当てで、ポイントのとても少ないこのテストのユーザーが選ばれることがある"""

    def __init__(self, world):
        self.world = world
        self.applications = {}
        self.held = set()
        self.outside = []

    def load_outside(self, db, forced_before=None):
        """ほかの期間の担当を読む。forced_before を渡したら、その日時より前に強制割り当てを終えた期間のものだけ
        （このテストのユーザーは、ほかの期間には応募しないので、ほかの期間の担当は強制割り当てのものだけ）"""
        numbers = {user: number for number, user in self.world["users"].items()}
        self.outside = [(numbers[row["user_id"]], (row["start_dt"], row["end_dt"]), row["points"]) for row in db.execute(
            "SELECT a.user_id, s.start_dt, s.end_dt, t.points FROM assignment a JOIN task_set s ON s.id = a.task_set_id "
            "JOIN task_type t ON t.id = s.task_type_id JOIN period p ON p.id = s.period_id "
            "WHERE a.user_id = ANY(%s) AND s.period_id <> %s AND a.status IN ('Selected', 'Completed') "
            "AND a.withdrawn_dt IS NULL AND (CAST(%s AS TIMESTAMP) IS NULL OR p.forced_dt < %s)",
            (list(numbers), self.world["period"], forced_before, forced_before))]

    def busy(self, user):
        """その人の担当の任務の時間（この期間とほかの期間）"""
        return [self.time(task) for holder, task in self.held if holder == user] + [
            time for holder, time, _ in self.outside if holder == user]

    def time(self, task):
        return self.world["tasks"][task]["time"]

    def conflict(self, user, task):
        """応募できない理由があるか（非番と重なる、担当の任務と同じか重なる）。応募中の任務との重なりは、ルールをオフにしたので見ない"""
        unavailable = self.world["unavailable"].get(user)
        return (unavailable is not None and overlaps(unavailable, self.time(task))) or (user, task) in self.held or any(
            overlaps(time, self.time(task)) for time in self.busy(user))

    def apply(self, db, raffle_key, wishes):
        """wishes のとおりに API で応募し、応募できたか・断られたかが期待どおりか確かめる"""
        raffle = self.world["raffles"][raffle_key]
        for user, keys in wishes.items():
            for task in keys:
                status, body = self.world["clients"][user].call(
                    "POST", "/api/me/applications", {"raffle_id": raffle, "task_set_id": self.world["tasks"][task]["id"]})
                expected = 409 if self.conflict(user, task) else 201
                assert status == expected, (user, task, body)
                if status == 201:
                    application = db.execute(
                        "SELECT id FROM assignment WHERE user_id = %s AND task_set_id = %s AND raffle_id = %s",
                        (self.world["users"][user], self.world["tasks"][task]["id"], raffle)).fetchone()["id"]
                    self.applications[application] = {"user": user, "task": task, "raffle": raffle, "status": "Applied"}

    def draw(self, raffle_key):
        """抽選の結果（docs の「当選者の決め方」）。任務は始まりの順。時間が重なる任務をもう担当している応募者は外し、
        空いている枠に、くじの点数の高い順に当選させ、当選した人の、時間が重なるほかの応募を外す"""
        raffle = self.world["raffles"][raffle_key]
        randomness = self.world["sources"][raffle_key]["randomness"]
        order = sorted(TASKS, key=lambda task: (self.time(task)[0], self.world["tasks"][task]["id"]))
        for task in order:
            mine = {key: app for key, app in self.applications.items()
                    if app["raffle"] == raffle and app["task"] == task and app["status"] == "Applied"}
            for app in mine.values():
                if any(overlaps(time, self.time(task)) for time in self.busy(app["user"])):
                    app["status"] = "Disqualified"
            applicants = [app for app in mine.values() if app["status"] == "Applied"]
            applicants.sort(key=lambda app: (-ticket(randomness, self.world["tasks"][task]["id"],
                                                     self.world["users"][app["user"]])[2], self.world["users"][app["user"]]))
            seats = self.world["tasks"][task]["seats"] - sum(1 for _, other in self.held if other == task)
            for rank, app in enumerate(applicants):
                app["status"] = "Selected" if rank < seats else "Rejected"
                if app["status"] == "Selected":
                    self.held.add((app["user"], task))
                    for other in self.applications.values():
                        if (other["user"] == app["user"] and other["status"] == "Applied"
                                and overlaps(self.time(other["task"]), self.time(task))):
                            other["status"] = "Disqualified"

    def forced(self, capsule):
        """強制割り当ての答え（docs の「強制割り当ての決め方」）。ありうる割り当てをすべて調べ、1: 埋まる枠が多い →
        2: ポイントの 2 乗の合計が小さい → 3: くじの数の合計が小さい の順にいちばんよいもの。このテストのユーザーだけで
        調べる（ほかのユーザーはポイントがずっと多いので選ばれない。選ばれたら、データベースと比べたときに失敗する）"""
        users, tasks = self.world["users"], self.world["tasks"]
        randomness = self.world["sources"]["period"]["randomness"]

        def weight(task, user):
            text = f"{randomness}:forced:{self.world['period']}:{tasks[task]['id']}:{users[user]}"
            return int(hashlib.sha256(text.encode()).hexdigest()[:8], 16)

        # 今のポイント = 始めのポイント + 担当の任務のポイント（この期間で当選したもの・ほかの期間のもの。完了したかに
        # かかわらず）。データベースに残したものと同じはず
        now = {user: BASE_POINTS + points + sum(tasks[task]["points"] for holder, task in self.held if holder == user)
               + sum(gained for holder, _, gained in self.outside if holder == user) for user, points in POINTS.items()}
        assert {user: capsule[users[user]] for user in POINTS} == now
        open_seats = {task: tasks[task]["seats"] - sum(1 for _, other in self.held if other == task) for task in TASKS}
        choices = []  # 任務ごとの、割り当てる人の組み合わせ
        for task, seats in open_seats.items():
            able = [user for user in POINTS if not self.conflict(user, task)]
            choices.append([(task, people) for size in range(min(seats, len(able)) + 1)
                            for people in itertools.combinations(able, size)])
        best = None
        for plan in itertools.product(*choices):
            chosen = [(task, user) for task, people in plan for user in people]
            if any(a[1] == b[1] and overlaps(self.time(a[0]), self.time(b[0]))
                   for a, b in itertools.combinations(chosen, 2)):
                continue
            totals = dict(now)
            for task, user in chosen:
                totals[user] += tasks[task]["points"]
            rank = (-len(chosen), sum(total * total for total in totals.values()),
                    sum(weight(task, user) for task, user in chosen))
            if best is None or rank < best[0]:
                best = (rank, chosen)
        # このテストのユーザーだけで、すべての枠が埋まる（そうなるように TASKS・非番・応募を決めてある）
        assert -best[0][0] == sum(open_seats.values())
        self.held.update((user, task) for task, user in best[1])
        return {(user, task) for task, user in best[1]}


def statuses_in_db(db, applications):
    return {row["id"]: row["status"] for row in db.execute(
        "SELECT id, status FROM assignment WHERE id = ANY(%s)", (list(applications),))}


def held_in_db(db, world):
    """期間の任務の担当（当選・強制割り当て。辞退していない）の (user, task)。user は 1〜8 か、ほかのユーザーの ID"""
    numbers = {user: number for number, user in world["users"].items()}
    names = {task["id"]: key for key, task in world["tasks"].items()}
    return {(numbers.get(row["user_id"], row["user_id"]), names[row["task_set_id"]], row["raffle_id"] is None)
            for row in db.execute(
                "SELECT a.user_id, a.task_set_id, a.raffle_id FROM assignment a JOIN task_set s ON s.id = a.task_set_id "
                "WHERE s.period_id = %s AND a.status = 'Selected' AND a.withdrawn_dt IS NULL", (world["period"],))}


def test_two_raffles_and_the_forced_assignment_follow_the_rules(db, world):
    expected = Expected(world)

    # 抽選 1: 受付中に応募する（非番と重なる任務は断られる）。時計を 1 日 1 時間半進めて、結果を出させる
    expected.apply(db, "first", FIRST)
    clock_api("POST", "/shift", {"seconds": DAY + 90 * 60})
    wait_for_result(db, world["raffles"]["first"])
    expected.draw("first")
    assert statuses_in_db(db, expected.applications) == {
        key: app["status"] for key, app in expected.applications.items()}

    # 抽選 2: 抽選 1 の結果が出たので受付中。当選した任務と重なる任務は断られる。期間の終わりまで時計を進めると、
    # 抽選 2 の結果が出て、そのあと強制割り当てが動く
    expected.load_outside(db)
    expected.apply(db, "second", SECOND)
    clock_api("POST", "/shift", {"seconds": 2 * DAY - 80 * 60})
    wait_for_result(db, world["raffles"]["second"], timeout=120)
    wait_for_forced(db, world["period"], timeout=120)
    expected.draw("second")
    assert statuses_in_db(db, expected.applications) == {
        key: app["status"] for key, app in expected.applications.items()}
    assert "Applied" not in statuses_in_db(db, expected.applications).values()

    # 強制割り当て: ありうる割り当てをすべて調べた、いちばんよいものと同じ
    capsule = {row["user_id"]: row["points"] + row["pending_points"] for row in db.execute(
        "SELECT user_id, points, pending_points FROM deadline_time_capsule WHERE period_id = %s", (world["period"],))}
    raffle_wins = set(expected.held)
    forced_dt = db.execute("SELECT forced_dt FROM period WHERE id = %s", (world["period"],)).fetchone()["forced_dt"]
    expected.load_outside(db, forced_before=forced_dt)
    forced = expected.forced(capsule)
    held = held_in_db(db, world)
    assert {(user, task) for user, task, is_forced in held if not is_forced} == raffle_wins
    assert {(user, task) for user, task, is_forced in held if is_forced} == forced

    # 全体として: すべての枠が埋まり、同じ人に時間が重なる任務はなく、非番と重なる任務もない
    for key, task in world["tasks"].items():
        assert sum(1 for _, other, _ in held if other == key) == task["seats"], key
    for (user, a, _), (other, b, _) in itertools.combinations(held, 2):
        assert user != other or not overlaps(world["tasks"][a]["time"], world["tasks"][b]["time"]), (user, a, b)
    for user, task, _ in held:
        busy = world["unavailable"].get(user)
        assert busy is None or not overlaps(busy, world["tasks"][task]["time"]), (user, task)
    # 抽選 1 → 抽選 2 → 強制割り当て の順に動いた
    first, second = (db.execute("SELECT drawn_dt FROM raffle WHERE id = %s", (world["raffles"][key],)).fetchone()["drawn_dt"]
                     for key in ["first", "second"])
    assert first <= second <= forced_dt
