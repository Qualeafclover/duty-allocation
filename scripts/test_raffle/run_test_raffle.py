"""1セット分（同じ task_type・同じ受付期間の task_set 群）のテスト抽選。DBには書き込まない。

ルール（本番の raffle アルゴリズムではない、テスト用の簡易版）:
- 候補者: その回に応募（status='applied'）した有効な一般ユーザー
- その回の period と unavailable が重なる人は除外
- 前の回で当選した人は除外
- task_points が少ない順、同点は乱数ライブラリでランダム
- 各回 manpower_need 人を選ぶ
- period が task_set の期間（受付期間）の外にはみ出す回は、警告して抽選しない
- 期間はすべて [start_dt, end_dt) の半開区間。表示は終わりの日を含む形にする
- 日時はタイムゾーンなしの日本時間（TIMESTAMP）として扱う

実行（シードは省略可。同じシードなら同じ結果になる）:
    docker compose exec -T backend python - [シード] < scripts/test_raffle/run_test_raffle.py
"""
import os
import random
import sys
from datetime import datetime, time, timedelta

import psycopg

seed = int(sys.argv[1]) if len(sys.argv) > 1 else random.randrange(10**6)
rng = random.Random(seed)


def fmt_range(start: datetime, end: datetime) -> str:
    """[start, end) を人が読む形にする。両端が 0:00 なら日付だけで、終わりの日を含めて表示する"""
    if start.time() == time(0) and end.time() == time(0):
        return f"{start:%m/%d}〜{end - timedelta(days=1):%m/%d}"
    return f"{start:%m/%d %H:%M}〜{end:%m/%d %H:%M}"

url = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")

with psycopg.connect(url) as conn:
    rounds = conn.execute("""
        SELECT ts.id, ts.manpower_need, ts.start_dt, ts.end_dt, tt.name,
               p.id, p.name, p.start_dt, p.end_dt
        FROM task_set ts
        JOIN task_type tt ON tt.id = ts.task_type_id
        JOIN period p ON p.id = ts.period_id
        WHERE tt.name = 'テスト_掃除当番'
        ORDER BY p.start_dt
    """).fetchall()

    print(f"乱数シード: {seed}")
    print(f"仕事の種類: {rounds[0][4]}  受付期間: {fmt_range(rounds[0][2], rounds[0][3])}\n")
    winners_so_far: set[int] = set()

    for ts_id, need, ts_start, ts_end, _, period_id, pname, pstart, pend in rounds:
        print(f"■ {pname}（{fmt_range(pstart, pend)}）募集 {need} 人")
        if pstart < ts_start or pend > ts_end:
            print(f"   警告: この回の期間が受付期間（{fmt_range(ts_start, ts_end)}）の外にはみ出しているため、抽選しません")
            print()
            continue

        applicants = conn.execute("""
            SELECT u.id, u.login_id, u.task_points,
                   EXISTS (SELECT 1 FROM unavailable un
                           WHERE un.user_id = u.id
                             AND un.start_dt < %s AND un.end_dt > %s) AS busy
            FROM assignment a JOIN users u ON u.id = a.user_id
            WHERE a.task_set_id = %s AND a.status = 'applied'
              AND u.is_active AND u.role = 'user'
        """, (pend, pstart, ts_id)).fetchall()

        candidates = []
        for uid, login, pts, busy in applicants:
            if busy:
                print(f"   除外 {login}: 都合の悪い期間と重なる")
            elif uid in winners_so_far:
                print(f"   除外 {login}: 前の回で当選済み")
            else:
                candidates.append((pts, rng.random(), uid, login))
        candidates.sort()
        print("   候補(優先順): " + ", ".join(f"{l}({p}pt)" for p, _, _, l in candidates))
        chosen = candidates[:need]
        for _, _, uid, _ in chosen:
            winners_so_far.add(uid)
        print("   当選: " + (", ".join(l for _, _, _, l in chosen) or "なし")
              + ("" if len(chosen) == need else f"  ※{need - len(chosen)}人不足"))
        print()
