"""抽選（結果を表示するだけで、データベースには書き込まない）

1セット = 同じ任務（task_type）で、受付期間（task_set の start_dt〜end_dt）が同じ task_set の集まり。
task_set 1行が1回分で、回の期間は period から取る。

ルール:
- 候補者: その回に応募（assignment.status = 'applied'）した、有効な一般ユーザー
- その回の期間と、非番の日程（unavailable）が重なる人は除外
- 同じセットの前の回で当選した人は除外
- task_points が少ない順に manpower_need 人を選ぶ。同じポイントの人の順番は乱数で決める
- 回の期間が受付期間からはみ出している回は、抽選しない
- 期間はすべて [start_dt, end_dt) の半開区間。日時はタイムゾーンなしの日本時間
"""
import random

from sqlalchemy import text

SEED_MAX = 999_999


def list_sets(conn):
    """抽選できるセットの一覧"""
    rows = conn.execute(text("""
        SELECT tt.id AS task_type_id, tt.name AS task_type_name,
               ts.start_dt, ts.end_dt, count(*) AS round_count
        FROM task_set ts JOIN task_type tt ON tt.id = ts.task_type_id
        GROUP BY tt.id, tt.name, ts.start_dt, ts.end_dt
        ORDER BY ts.start_dt, tt.id, ts.end_dt
    """))
    return [dict(row._mapping) for row in rows]


def person(row):
    return {"id": row.id, "login_id": row.login_id, "name": row.name, "task_points": row.task_points}


def draw(conn, task_type_id, start_dt, end_dt, seed=None):
    """セットを抽選した結果を返す。セットがなければ None。同じ seed なら同じ結果になる"""
    if seed is None:
        seed = random.randint(0, SEED_MAX)
    rng = random.Random(seed)

    rounds = conn.execute(text("""
        SELECT ts.id, ts.manpower_need, tt.name AS task_type_name,
               p.name AS period_name, p.start_dt, p.end_dt
        FROM task_set ts
        JOIN task_type tt ON tt.id = ts.task_type_id
        JOIN period p ON p.id = ts.period_id
        WHERE ts.task_type_id = :task_type_id AND ts.start_dt = :start_dt AND ts.end_dt = :end_dt
        ORDER BY p.start_dt, ts.id
    """), {"task_type_id": task_type_id, "start_dt": start_dt, "end_dt": end_dt}).all()
    if not rounds:
        return None

    winners_so_far = set()
    results = []
    for r in rounds:
        result = {
            "task_set_id": r.id, "period_name": r.period_name,
            "start_dt": r.start_dt, "end_dt": r.end_dt, "manpower_need": r.manpower_need,
            "skipped": False, "excluded": [], "candidates": [], "winners": [], "shortage": 0,
        }
        results.append(result)
        if r.start_dt < start_dt or r.end_dt > end_dt:
            result["skipped"] = True
            continue

        # 乱数を使う順番を毎回同じにするため、ユーザー ID 順に並べる
        applicants = conn.execute(text("""
            SELECT u.id, u.login_id, u.name, u.task_points,
                   EXISTS (SELECT 1 FROM unavailable un
                           WHERE un.user_id = u.id
                             AND un.start_dt < :end_dt AND un.end_dt > :start_dt) AS busy
            FROM assignment a JOIN users u ON u.id = a.user_id
            WHERE a.task_set_id = :task_set_id AND a.status = 'applied'
              AND u.is_active AND u.role = 'user'
            ORDER BY u.id
        """), {"task_set_id": r.id, "start_dt": r.start_dt, "end_dt": r.end_dt}).all()

        candidates = []
        for a in applicants:
            if a.busy:
                result["excluded"].append({**person(a), "reason": "unavailable"})
            elif a.id in winners_so_far:
                result["excluded"].append({**person(a), "reason": "already_won"})
            else:
                candidates.append((a.task_points, rng.random(), a))
        candidates.sort(key=lambda c: c[:2])

        result["candidates"] = [person(a) for _, _, a in candidates]
        result["winners"] = result["candidates"][:r.manpower_need]
        result["shortage"] = r.manpower_need - len(result["winners"])
        winners_so_far.update(w["id"] for w in result["winners"])

    return {
        "seed": seed, "task_type_id": task_type_id, "task_type_name": rounds[0].task_type_name,
        "start_dt": start_dt, "end_dt": end_dt, "rounds": results,
    }
