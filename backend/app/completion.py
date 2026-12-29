"""任務の完了とポイントの加算（docs/database.md の「割り当ての流れ」の 6・7 と、「時間が来たら動く処理」）。

任務の時間（task_set.end_dt）が app_now() で終わったら、その任務の担当を Completed にして、
任務の種類のポイント（task_type.points）を users.task_points に足す。
- 担当は、確定前のポイントに数えるものと同じ（当選した・割り当てられた Selected で、辞退していない。app/routers/points.py の PENDING）
- 無効にしたユーザーの担当も、ほかの人と同じように完了にして、ポイントを足す（チームで決めました）
- 状態を変えるのとポイントを足すのは、1 つの SQL 文（同じトランザクション）で行うので、2 回足さない。
  完了にする担当の行は先にロックする。同時に動いても、あとの方は行のロックが外れるのを待ってから条件を確かめ直し、
  もう Selected でない行は飛ばす
- 足すと task_points の上限（INTEGER。2147483647）を超える人は、その人の担当だけ完了にせず、ポイントも足さずに残す
  （管理者がポイントを減らせば、次の回で完了になる）。ほかの人の完了は止めない
- 抽選や強制割り当ての結果が、任務の時間が終わったあとに出たとき（drand の乱数を長いあいだ取得できなかったとき）も、
  ほかと同じように、次の回で完了にする（チームで決めました）
- 完了を取り消したり、管理者が手で変えたりする機能は、まだない（「未定のこと」）"""
from sqlalchemy import text

from app.routers.points import PENDING

MAX_POINTS = 2**31 - 1  # users.task_points（INTEGER）の上限


def complete_finished_tasks(conn):
    """時間が終わった任務の担当を完了にして、ポイントを足す。
    {"completed": 完了にした担当の数, "users": ポイントが増えた人数, "points": 足したポイントの合計,
    "over_limit": 上限を超えるので残した人の user_id（小さい順）} を返す"""
    rows = conn.execute(text(
        "WITH due AS ("
        "  SELECT a.id, a.user_id, t.points FROM assignment a "
        "  JOIN task_set s ON s.id = a.task_set_id JOIN task_type t ON t.id = s.task_type_id "
        f" WHERE s.end_dt <= app_now() AND {PENDING} FOR UPDATE OF a), "
        "gained AS (SELECT user_id, count(*) AS tasks, sum(points) AS points FROM due GROUP BY user_id), "
        # sum は bigint なので、足した値は INTEGER からあふれずに比べられる
        "added AS ("
        "  UPDATE users u SET task_points = u.task_points + g.points FROM gained g "
        "  WHERE u.id = g.user_id AND u.task_points + g.points <= :max_points RETURNING u.id), "
        "done AS ("
        "  UPDATE assignment a SET status = 'Completed' FROM due d "
        "  WHERE a.id = d.id AND d.user_id IN (SELECT id FROM added) RETURNING a.id) "
        "SELECT g.user_id, g.tasks, g.points, g.user_id IN (SELECT id FROM added) AS added "
        "FROM gained g ORDER BY g.user_id"
    ), {"max_points": MAX_POINTS}).all()
    added = [row for row in rows if row.added]
    return {"completed": sum(row.tasks for row in added), "users": len(added), "points": sum(row.points for row in added),
            "over_limit": [row.user_id for row in rows if not row.added]}
