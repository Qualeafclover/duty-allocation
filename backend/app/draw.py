"""抽選（docs/database.md の「当選者の決め方」）。時間が来た抽選に、app/jobs.py が draw_raffle を動かす。

- 応募者 1 人ずつに、抽選の乱数から「くじ」（lottery_ticket）を作り、点数の高い順に当選にする。
  くじは、ほかの人が応募したかどうかに関係なく決まる（同じ人・同じ任務・同じ乱数なら、いつも同じ）
- 任務（task_set）は start_dt の順（同じなら id の順）に処理する
- 誰かが任務の担当になったら、その人の、時間が重なるほかの応募（Applied）を Disqualified にする（disqualify_overlapping）。
  同じ抽選のあとの任務への応募も、ほかの抽選・ほかの期間への応募も、外す。くじはほかの人に関係ないので、
  外しても、残った人のくじは変わらない
- 抽選のときに、時間が重なる任務をもう担当している応募者も Disqualified にする（ふつうは、上の処理でもう外れている）"""
import hashlib

from sqlalchemy import text

# SHA-256 の最初の 13 文字（52 ビット）を使う。普通の小数（倍精度）で誤差なく扱えるので、表計算ソフトでも同じ値になる
TICKET_DIGITS = 13


def lottery_ticket(randomness, task_set_id, user_id, weight=1):
    """くじ（docs の「当選者の決め方」の手順 1〜4）。
    text: SHA-256 を計算する文字列、hash: SHA-256 の最初の 13 文字、u: 0〜1 の数、score: 点数（0〜1。大きいほど当たり）。
    weight（当たりやすさ）が 1 なら、点数は u そのもの。重み付き抽選にするときは u^(1/weight)（0〜1 のまま、大きいほど当たり）"""
    source = f"{randomness}:{task_set_id}:{user_id}"
    digest = hashlib.sha256(source.encode()).hexdigest()
    u = (int(digest[:TICKET_DIGITS], 16) + 0.5) / 16 ** TICKET_DIGITS
    return {"text": source, "hash": digest[:TICKET_DIGITS], "u": u, "score": u ** (1 / weight)}


def draw_order(randomness, task_set_id, user_ids):
    """くじの点数の高い順に並べた user_id。点数が同じなら user_id の小さい順"""
    return sorted(user_ids, key=lambda user_id: (-lottery_ticket(randomness, task_set_id, user_id)["score"], user_id))


# 抽選の前の抽選（同じ期間で、受付が先に終わるもの）の結果が、すべて出ているか（f は raffle）。
# 同じ期間の抽選は重ならないので、受付がこの抽選の始まりまでに終わるものが「前の抽選」
PREVIOUS_RAFFLES_DRAWN = (
    "NOT EXISTS (SELECT 1 FROM raffle e WHERE e.period_id = f.period_id "
    "AND e.end_dt <= f.start_dt AND e.drawn_dt IS NULL)"
)

# 応募（a、その任務は s）の人が、時間が重なる任務の担当（当選・強制割り当て・完了。辞退していない）をもう持っているか。
# 端がちょうど接するだけ（9:00〜10:00 と 10:00〜11:00）は重なりとみなさない
HOLDS_OVERLAPPING_TASK = (
    "EXISTS (SELECT 1 FROM assignment h JOIN task_set hs ON hs.id = h.task_set_id "
    "WHERE h.user_id = a.user_id AND h.status IN ('Selected', 'Completed') AND h.withdrawn_dt IS NULL "
    "AND hs.start_dt < s.end_dt AND hs.end_dt > s.start_dt)"
)


# 任務（s）の担当がもう決まった人数（当選・強制割り当て・完了。辞退していない）。抽選の空いている枠は、必要な人数からこれを引いたもの。
# 「任務の応募」の画面でも、同じ数で「残り」「満員」を出す
HELD_COUNT = (
    "(SELECT count(*) FROM assignment h WHERE h.task_set_id = s.id "
    "AND h.status IN ('Selected', 'Completed') AND h.withdrawn_dt IS NULL)"
)


def due_raffles(conn):
    """結果を出せる抽選の ID（受付の終わった順）。受付が終わり、乱数があり、前の抽選の結果がすべて出ていて、まだ結果を出していないもの"""
    return conn.execute(text(
        "SELECT f.id FROM raffle f JOIN rand_source r ON r.id = f.rand_source_id "
        "WHERE f.drawn_dt IS NULL AND f.end_dt <= app_now() AND r.randomness IS NOT NULL "
        f"AND {PREVIOUS_RAFFLES_DRAWN} ORDER BY f.end_dt, f.id"
    )).scalars().all()


def disqualify_overlapping(conn, user_id, task_set_id):
    """user_id の人が task_set_id の任務の担当になったので、その人の、時間が重なるほかの応募（Applied）を外す。外した数を返す"""
    return conn.execute(text(
        "UPDATE assignment a SET status = 'Disqualified' FROM task_set s, task_set won "
        "WHERE won.id = :task_set_id AND s.id = a.task_set_id AND a.user_id = :user_id "
        "AND a.status = 'Applied' AND a.withdrawn_dt IS NULL "
        "AND s.start_dt < won.end_dt AND s.end_dt > won.start_dt"
    ), {"user_id": user_id, "task_set_id": task_set_id}).rowcount


def set_status(conn, ids, status):
    if ids:
        conn.execute(text("UPDATE assignment SET status = :status WHERE id = ANY(:ids)"), {"status": status, "ids": ids})


def draw_raffle(conn, raffle_id):
    """抽選の結果を出す。呼ぶ側がトランザクションを開く。
    結果を出せない（もう出た、受付中、乱数がない、前の抽選の結果がまだ）ときは None、出したら人数の集計を返す"""
    raffle = conn.execute(text(
        "SELECT f.id, f.period_id, r.randomness, p.name AS period_name, "
        "(SELECT count(*) FROM raffle e WHERE e.period_id = f.period_id AND e.start_dt <= f.start_dt) AS number "
        "FROM raffle f JOIN rand_source r ON r.id = f.rand_source_id JOIN period p ON p.id = f.period_id "
        "WHERE f.id = :id AND f.drawn_dt IS NULL AND f.end_dt <= app_now() AND r.randomness IS NOT NULL "
        f"AND {PREVIOUS_RAFFLES_DRAWN} FOR UPDATE OF f"  # 同じ抽選を 2 つの処理が同時に進めないように、行をロックする
    ), {"id": raffle_id}).first()
    if raffle is None:
        return None
    counts = {"selected": 0, "rejected": 0, "disqualified": 0}
    for task in conn.execute(text(
        "SELECT id, manpower_need FROM task_set WHERE period_id = :period_id ORDER BY start_dt, id"
    ), {"period_id": raffle.period_id}).all():
        params = {"raffle_id": raffle.id, "task_set_id": task.id}
        # 時間が重なる任務をもう担当している応募者は、抽選に出さない
        counts["disqualified"] += conn.execute(text(
            "UPDATE assignment a SET status = 'Disqualified' FROM task_set s "
            "WHERE s.id = a.task_set_id AND a.raffle_id = :raffle_id AND a.task_set_id = :task_set_id "
            f"AND a.status = 'Applied' AND {HOLDS_OVERLAPPING_TASK}"
        ), params).rowcount
        # 空いている枠 = 必要な人数 − 前の抽選までに担当が決まった人数
        held = conn.execute(text(f"SELECT {HELD_COUNT} FROM task_set s WHERE s.id = :task_set_id"), params).scalar()
        applicants = dict(conn.execute(text(
            "SELECT user_id, id FROM assignment WHERE raffle_id = :raffle_id AND task_set_id = :task_set_id "
            "AND status = 'Applied'"
        ), params).all())
        order = draw_order(raffle.randomness, task.id, applicants)
        winners = order[:max(task.manpower_need - held, 0)]
        set_status(conn, [applicants[user_id] for user_id in winners], "Selected")
        set_status(conn, [applicants[user_id] for user_id in order[len(winners):]], "Rejected")
        counts["selected"] += len(winners)
        counts["rejected"] += len(order) - len(winners)
        for user_id in winners:
            counts["disqualified"] += disqualify_overlapping(conn, user_id, task.id)
    conn.execute(text("UPDATE raffle SET drawn_dt = app_now() WHERE id = :id"), {"id": raffle.id})
    return {"period_name": raffle.period_name, "number": raffle.number, **counts}
