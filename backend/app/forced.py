"""期間の終わりの強制割り当て（docs/database.md の「強制割り当ての決め方」）。時間が来た期間に、app/jobs.py が動かす。

抽選で埋まらなかった枠を、有効な一般ユーザーに割り当てる。決め方は、次の優先順:

1. 埋まる枠をいちばん多くする
2. その中で、ポイントをいちばん平らにする（割り当てたあとの、全員のポイントの 2 乗の合計をいちばん小さくする）
3. それでも同じくらいよい割り当てがいくつもあるときは、drand の乱数で決める
   （(任務, 人) の組ごとのくじの数の合計が、いちばん小さいもの）

OR-Tools の CP-SAT（整数だけで計算するソルバー）で、1 → 2 → 3 の順に解く。小数を使わないので、誤差で結果が変わらない。
ふつうの大きさの期間なら数秒で、いちばんよいと確かめられる。とても大きな期間で、時間内（SOLVE_SECONDS）に確かめきれない
ときは、それまでに見つかったいちばんよい割り当てを使う（proven が False になる。ログに出る）。

ソルバーの前に、一瞬で終わる簡単な方法（backup_plan。いちばんよいとは限らない）で「予備の割り当て」を作り、ソルバーは
そこから探し始める。時間内に、ソルバーが予備よりよい割り当てを見つけられなければ、予備を使う（backup が True になる）。
そのため、結果が予備より悪くなることはなく、ソルバーが何も見つけられなくても、割り当てられないことはない。
あとで誰でも確かめられるように、そのときの全員のポイントを deadline_time_capsule に残す"""
import hashlib
import os
from collections import namedtuple

from ortools.sat.python import cp_model
from sqlalchemy import text

from app.draw import HELD_COUNT, disqualify_overlapping
from app.routers.points import PENDING

# 1 → 2 → 3 の 1 つずつの、計算の上限（秒）。ふつうは数秒で終わる。超えたら、それまでに見つかったいちばんよい割り当てを使う。
# 見つかる割り当ては、時間をかけてもほとんど変わらない（いちばんよいと確かめるのに時間がかかる）
SOLVE_SECONDS = 60
# ソルバーが同時に使うスレッドの数。数を変えても答えは同じ（速さだけが変わる）
SOLVE_WORKERS = min(8, os.cpu_count() or 1)
# くじの数に使う、SHA-256 の 16 進数の桁数（8 桁 = 32 ビット。合計しても、ソルバーの整数の範囲に十分収まる）
WEIGHT_DIGITS = 8

Task = namedtuple("Task", "id start_dt end_dt points seats")


class SolveError(RuntimeError):
    """ソルバーが答えを返せなかった（モデルの誤りなど。起きないはず）"""


class InputsChanged(RuntimeError):
    """計算しているあいだに、材料（非番・担当・ポイントなど）が変わった。計算し直す"""


def pair_ticket(randomness, period_id, task_id, user_id):
    """3 で使う、(任務, 人) の組のくじ。SHA-256 の最初の 8 文字を 16 進数の整数として読んだもの（weight）。
    抽選のくじ（app/draw.py の lottery_ticket）と同じ考え方で、文字列に :forced: を入れて、抽選のくじと同じにならないようにする"""
    source = f"{randomness}:forced:{period_id}:{task_id}:{user_id}"
    digest = hashlib.sha256(source.encode()).hexdigest()[:WEIGHT_DIGITS]
    return {"text": source, "hash": digest, "weight": int(digest, 16)}


def overlaps(a, b):
    """時間が重なるか。端がちょうど接するだけ（9:00〜10:00 と 10:00〜11:00）は重ならない"""
    return a.start_dt < b.end_dt and b.start_dt < a.end_dt


def spread(points, tasks, chosen):
    """ポイントの 2 乗の合計（2 の点数。小さいほど平ら）。points は全員のポイント、chosen は割り当てる (task_id, user_id) の組"""
    totals = dict(points)
    by_id = {task.id: task for task in tasks}
    for task_id, user_id in chosen:
        totals[user_id] += by_id[task_id].points
    return sum(total * total for total in totals.values())


def most_points(tasks, task_ids):
    """task_ids（その人が割り当てられる任務）から、時間が重ならないように選んだときの、ポイントの合計のいちばん大きい値。
    終わる順に並べて、「その任務を選ぶ・選ばない」の大きいほうを順に求める（区間スケジューリング）。2 乗の直線の数を減らすため"""
    mine = sorted((task for task in tasks if task.id in task_ids), key=lambda task: task.end_dt)
    best = []  # best[i]: mine[:i+1] から選んだときのいちばん大きい合計
    for i, task in enumerate(mine):
        before = max((best[j] for j in range(i) if mine[j].end_dt <= task.start_dt), default=0)
        best.append(max(best[i - 1] if i else 0, before + task.points))
    return best[-1] if best else 0


def backup_plan(tasks, points, candidates, weights):
    """予備の割り当て（割り当てる (task_id, user_id) の集合）。一瞬で終わるが、いちばんよいとは限らない
    （枠を残したり、ポイントが平らでなかったりすることがある。docs の「計算にかかる時間」）。
    枠を 1 つずつ埋める。毎回、余裕（空いている人の数 − 残りの枠の数）のいちばん少ない任務を選び（同じなら始まりの早い順、
    ID の小さい順）、空いている人のうち、今のポイントがいちばん少ない人に割り当てる（同じならくじの数の小さい人、ID の小さい人）。
    空いている人は、その任務に割り当てられる人（candidates）のうち、その任務も、時間が重なる任務もまだ持っていない人。
    埋められる任務がなくなったら終わる"""
    by_id = {task.id: task for task in tasks}
    able = {task.id: [] for task in tasks}
    for task_id, user_id in sorted(candidates):
        able[task_id].append(user_id)
    totals = dict(points)
    mine = {user_id: [] for user_id in points}  # その人に割り当てた任務
    left = {task.id: task.seats for task in tasks}
    chosen = set()

    def free(task):
        return [user_id for user_id in able[task.id]
                if not any(overlaps(task, by_id[task_id]) for task_id in mine[user_id])]  # 同じ任務も「重なる」

    while True:
        open_tasks = [(len(people) - left[task.id], task.start_dt, task.id, people)
                      for task in tasks if left[task.id] > 0 and (people := free(task))]
        if not open_tasks:
            return chosen
        _, _, task_id, people = min(open_tasks, key=lambda row: row[:3])
        user_id = min(people, key=lambda user_id: (totals[user_id], weights[(task_id, user_id)], user_id))
        chosen.add((task_id, user_id))
        mine[user_id].append(task_id)
        totals[user_id] += by_id[task_id].points
        left[task_id] -= 1


def rank(points, tasks, weights, chosen):
    """割り当ての良さ。小さいほどよい（1: 埋まる枠が多い → 2: 2 乗の合計が小さい → 3: くじの数の合計が小さい の順に比べる）"""
    return (-len(chosen), spread(points, tasks, chosen), sum(weights[pair] for pair in chosen))


def solve(tasks, points, candidates, weights):
    """1 → 2 → 3 の順に解く。{"filled": 埋めた枠の数, "spread": 2 乗の合計, "chosen": 割り当てる (task_id, user_id) の集合,
    "proven": 1〜3 のすべてで、いちばんよいと確かめられたか, "backup": 予備の割り当て（backup_plan）を使ったか} を返す。

    - tasks: 埋まらなかった枠がある任務（Task）
    - points: 有効な一般ユーザー全員の、user_id → 今のポイント（確定 + 未完了）
    - candidates: 割り当てられる (task_id, user_id) の組（非番・担当と重なる組などを除いたもの）
    - weights: 組 → くじの数（pair_ticket の weight）"""
    if not candidates:
        return {"filled": 0, "spread": spread(points, tasks, set()), "chosen": set(), "proven": True, "backup": False}
    backup = backup_plan(tasks, points, candidates, weights)
    model = cp_model.CpModel()
    x = {pair: model.NewBoolVar(f"x_{pair[0]}_{pair[1]}") for pair in sorted(candidates)}
    by_task, by_user = {}, {}
    for (task_id, user_id), var in x.items():
        by_task.setdefault(task_id, []).append(var)
        by_user.setdefault(user_id, {})[task_id] = var
    for task in tasks:
        if task.id in by_task:
            model.Add(sum(by_task[task.id]) <= task.seats)
    # 同じ人に、時間が重なる任務を 2 つ割り当てない。どれかの任務の始まりの時刻を、そろって含む任務の集まりが
    # 「互いに重なる任務の集まり」になる（その中から 1 人 1 つまで）。重なる 2 つは、遅く始まるほうの始まりを両方が含む
    groups = {frozenset(other.id for other in tasks if other.start_dt <= task.start_dt < other.end_dt) for task in tasks}
    for mine in by_user.values():
        for group in groups:
            same_time = [mine[task_id] for task_id in group if task_id in mine]
            if len(same_time) > 1:
                model.AddAtMostOne(same_time)

    # 1: 埋まる枠をいちばん多く
    filled = sum(x.values())
    model.Maximize(filled)
    _hint(model, x, backup)  # 予備の割り当てから探し始める
    chosen, proven = _solve(model, x, backup)
    model.Add(filled == len(chosen))

    # 2: その中で、ポイントの 2 乗の合計をいちばん小さく。
    # 割り当ての前の 2 乗（low²）はどの割り当てでも同じなので、割り当てで増える分 (low + g)² − low² = 2·low·g + g²
    # （g はその人に割り当てたポイント）の合計を小さくすればよい。2 乗そのもの（low² は、ポイントがとても大きい人だと
    # 10 の 18 乗にもなる）を使わないので、ソルバーの整数（64 ビット）からあふれない。割り当てられない人の分は 0。
    # g² は直線で表す: 整数 g の 2 乗は、k = 0〜most-1 の直線 (2k+1)g − k(k+1) のいちばん大きいものと、ぴったり同じ
    # （(k, k²) と (k+1, (k+1)²) を通る直線。2 乗のグラフは下に凸なので、整数のところでは誤差がない）。
    # ソルバーは、2 乗をそのまま扱うより、直線のほうがずっと速く解ける
    task_points = {task.id: task.points for task in tasks}
    extras = []  # 割り当てで増える 2 乗
    modeled = []  # 増える 2 乗を計算に入れた人

    def increase(low, gained):
        return 2 * low * gained + gained * gained

    for user_id, mine in by_user.items():
        low = points[user_id]
        most = most_points(tasks, mine)
        if most == 0:
            continue
        gained = model.NewIntVar(0, most, f"gained_{user_id}")
        model.Add(gained == sum(task_points[task_id] * var for task_id, var in mine.items()))
        # 増える分のいちばん小さい値は、g = −low のとき（ポイントがマイナスの人だけ。0〜most の中に収める）。
        # いちばん大きい値は、g = 0 か most のとき
        extra = model.NewIntVar(increase(low, min(max(-low, 0), most)), max(0, increase(low, most)), f"extra_{user_id}")
        for k in range(most):
            model.Add(extra >= (2 * low + 2 * k + 1) * gained - k * (k + 1))
        # 任務ごとの増え方の合計より小さくはならない（(a+b+c)² − a² ≥ ((a+b)² − a²) + ((a+c)² − a²)。b、c ≥ 0）。
        # 答えは変わらない（いつも成り立つ式なので）が、ソルバーが「これより小さくはできない」と早く分かる
        model.Add(extra >= sum(increase(low, task_points[task_id]) * var for task_id, var in mine.items()))
        extras.append(extra)
        modeled.append(user_id)
    if extras:
        model.Minimize(sum(extras))
        _hint(model, x, chosen)  # 前の答えから探し始める（速くなるだけで、答えは変わらない）
        chosen, ok = _solve(model, x, chosen)
        proven = proven and ok
        # 増える 2 乗の合計を、いちばん小さい値のまま動かさない（直線で表した 2 乗は、本当の 2 乗より小さくならないので、
        # 合計がこの値以下なら、本当の増える 2 乗の合計もこの値になる）
        gained_now = {user_id: 0 for user_id in modeled}
        for task_id, user_id in chosen:
            if user_id in gained_now:
                gained_now[user_id] += task_points[task_id]
        model.Add(sum(extras) <= sum(increase(points[user_id], g) for user_id, g in gained_now.items()))

    # 3: その中で、くじの数の合計がいちばん小さいもの
    model.Minimize(sum(weights[pair] * var for pair, var in x.items()))
    _hint(model, x, chosen)
    chosen, ok = _solve(model, x, chosen)
    proven = proven and ok
    # 確かめきれなかったときは、予備の割り当てと比べる。ソルバーの答えのほうがよいときだけ、それを使う
    # （確かめられたときは、ソルバーの答えがいちばんよいので、比べなくてよい）
    used_backup = not proven and rank(points, tasks, weights, backup) <= rank(points, tasks, weights, chosen)
    if used_backup:
        chosen = backup
    return {"filled": len(chosen), "spread": spread(points, tasks, chosen), "chosen": chosen, "proven": proven,
            "backup": used_backup}


def _hint(model, x, chosen):
    model.ClearHints()
    for pair, var in x.items():
        model.AddHint(var, pair in chosen)


def _solve(model, x, previous):
    """(割り当てる組の集合, いちばんよいと確かめられたか) を返す。時間内に確かめきれなければ、見つかったいちばんよいもの。
    何も見つからなければ、前の段の答え（previous。今の段の条件をいつも満たす。1 では予備の割り当て）"""
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = SOLVE_SECONDS
    solver.parameters.num_workers = SOLVE_WORKERS
    status = solver.Solve(model)
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {pair for pair, var in x.items() if solver.Value(var)}, status == cp_model.OPTIMAL
    if status == cp_model.UNKNOWN and previous is not None:
        return set(previous), False
    raise SolveError(f"ソルバーが答えを返せませんでした（{solver.StatusName(status)}）")


# --- データベース ---

# 期間の終わりの処理をしてよい期間（p。乱数は r）: 終了日時を過ぎ、乱数があり、抽選の結果がすべて出ていて、まだ処理していない
DUE_PERIOD = (
    "p.forced_dt IS NULL AND p.end_dt <= app_now() AND r.randomness IS NOT NULL "
    "AND NOT EXISTS (SELECT 1 FROM raffle f WHERE f.period_id = p.id AND f.drawn_dt IS NULL)"
)

# 強制割り当ての材料。randomness は期間の乱数、tasks は埋まらなかった枠がある任務（確かめる順）、
# points は有効な一般ユーザー全員の user_id → (確定したポイント, 当選したがまだ完了していない任務のポイント)、
# blocked は割り当てられない (task_id, user_id) の組の集合
Inputs = namedtuple("Inputs", "period_id period_name randomness tasks points blocked")


def due_periods(conn):
    """期間の終わりの処理をしてよい期間の ID（終わった順）"""
    return conn.execute(text(
        f"SELECT p.id FROM period p JOIN rand_source r ON r.id = p.rand_source_id WHERE {DUE_PERIOD} "
        "ORDER BY p.end_dt, p.id"
    )).scalars().all()


def due_period(conn, period_id, lock=False):
    lock_sql = " FOR UPDATE OF p" if lock else ""
    return conn.execute(text(
        "SELECT p.id, p.name, r.randomness FROM period p JOIN rand_source r ON r.id = p.rand_source_id "
        f"WHERE p.id = :id AND {DUE_PERIOD}{lock_sql}"
    ), {"id": period_id}).first()


def load_inputs(conn, period):
    """強制割り当ての材料を読む（Inputs）"""
    # 一般ユーザーの今のポイント = 確定したポイント + 当選したがまだ完了していない任務のポイント（docs の「確定前のポイント」）
    points = {user_id: (confirmed, pending) for user_id, confirmed, pending in conn.execute(text(
        "SELECT u.id, u.task_points, COALESCE((SELECT sum(t.points) FROM assignment a "
        "JOIN task_set s ON s.id = a.task_set_id JOIN task_type t ON t.id = s.task_type_id "
        f"WHERE a.user_id = u.id AND {PENDING}), 0)::int "
        "FROM users u WHERE u.role = 'user' AND u.is_active ORDER BY u.id"
    )).all()}
    tasks = [Task(*row) for row in conn.execute(text(
        f"SELECT s.id, s.start_dt, s.end_dt, t.points, (s.manpower_need - {HELD_COUNT})::int AS seats "
        "FROM task_set s JOIN task_type t ON t.id = s.task_type_id "
        "WHERE s.period_id = :period_id ORDER BY s.start_dt, s.id"
    ), {"period_id": period.id}).all()]
    tasks = [task for task in tasks if task.seats > 0]
    ids = [task.id for task in tasks]
    blocked = set()
    for sql in [
        # 時間が重なるほかの任務の担当（当選・強制割り当て・完了。辞退していない。ほかの期間のものも）
        "SELECT s.id, h.user_id FROM task_set s JOIN task_set hs ON hs.id <> s.id "
        "AND hs.start_dt < s.end_dt AND hs.end_dt > s.start_dt "
        "JOIN assignment h ON h.task_set_id = hs.id AND h.status IN ('Selected', 'Completed') "
        "AND h.withdrawn_dt IS NULL WHERE s.id = ANY(:ids)",
        # 非番と時間が重なる
        "SELECT s.id, n.user_id FROM task_set s JOIN unavailable n "
        "ON n.start_dt < s.end_dt AND n.end_dt > s.start_dt WHERE s.id = ANY(:ids)",
        # 抽選で、この任務の担当がもう決まっている（当選してから辞退した人は、強制割り当てで戻ることがある）
        "SELECT a.task_set_id, a.user_id FROM assignment a WHERE a.task_set_id = ANY(:ids) "
        "AND a.status IN ('Selected', 'Completed') AND a.withdrawn_dt IS NULL",
    ]:
        blocked.update(tuple(row) for row in conn.execute(text(sql), {"ids": ids}).all() if row.user_id in points)
    return Inputs(period.id, period.name, period.randomness, tasks, points, frozenset(blocked))


def prepare(conn, period_id):
    """材料を読む。処理できない（もう処理した、終わっていない、乱数がない、抽選の結果がまだ）期間なら None"""
    period = due_period(conn, period_id)
    return None if period is None else load_inputs(conn, period)


def decide(inputs):
    """割り当てを決める（solve）。データベースは使わないので、トランザクションの外で動かす（時間がかかることがある）"""
    points = {user_id: confirmed + pending for user_id, (confirmed, pending) in inputs.points.items()}
    candidates = [(task.id, user_id) for task in inputs.tasks for user_id in points
                  if (task.id, user_id) not in inputs.blocked]
    weights = {pair: pair_ticket(inputs.randomness, inputs.period_id, *pair)["weight"] for pair in candidates}
    return solve(inputs.tasks, points, candidates, weights)


def save(conn, inputs, result):
    """決めた割り当てを保存する。呼ぶ側がトランザクションを開く。
    もう処理できない期間なら None。材料が変わっていたら InputsChanged（何も保存しない。計算し直す）"""
    period = due_period(conn, inputs.period_id, lock=True)  # 同じ期間を 2 つの処理が同時に保存しないように、行をロックする
    if period is None:
        return None
    # 保存し終わるまで、応募・非番の登録・辞退などを待たせる（それらの API は、同じユーザーの行を FOR UPDATE でロックする。
    # unavailable.py の lock_user）。FOR KEY SHARE なので、ログイン日時の更新などは待たせない
    conn.execute(text("SELECT id FROM users WHERE role = 'user' AND is_active ORDER BY id FOR KEY SHARE"))
    if load_inputs(conn, period) != inputs:
        raise InputsChanged(f"{inputs.period_name} の強制割り当ての計算中に、非番・担当・ポイントなどが変わりました")
    # そのときの全員のポイント（あとで誰でも確かめられるように。ポイントはあとから変わるため）
    if inputs.points:
        conn.execute(text(
            "INSERT INTO deadline_time_capsule (user_id, period_id, points, pending_points) "
            "VALUES (:user_id, :period_id, :points, :pending_points)"
        ), [{"user_id": user_id, "period_id": period.id, "points": confirmed, "pending_points": pending}
            for user_id, (confirmed, pending) in inputs.points.items()])
    order = {task.id: index for index, task in enumerate(inputs.tasks)}
    disqualified = 0
    for task_id, user_id in sorted(result["chosen"], key=lambda pair: (order[pair[0]], pair[1])):
        conn.execute(text(
            "INSERT INTO assignment (user_id, task_set_id, raffle_id, status) VALUES (:user_id, :task_id, NULL, 'Selected')"
        ), {"user_id": user_id, "task_id": task_id})
        # 割り当てた人の、時間が重なるほかの応募（ほかの期間の、受付中の抽選への応募）を外す
        disqualified += disqualify_overlapping(conn, user_id, task_id)
    assigned = len(result["chosen"])
    conn.execute(text("UPDATE period SET forced_dt = app_now() WHERE id = :id"), {"id": period.id})
    seats = sum(task.seats for task in inputs.tasks)
    return {"period_name": period.name, "assigned": assigned, "unfilled": seats - assigned, "disqualified": disqualified,
            "proven": result["proven"], "backup": result["backup"]}


def force_period(conn, period_id):
    """prepare → decide → save を、1 つのトランザクションで続けて行う（テスト用。jobs.py は分けて動かす）"""
    inputs = prepare(conn, period_id)
    return None if inputs is None else save(conn, inputs, decide(inputs))
