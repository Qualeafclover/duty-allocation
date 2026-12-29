"""時間が来たら動く処理（docs/database.md の「時間が来たら動く処理」）。

アプリの起動時と、JOB_INTERVAL 秒ごとに、「時間が来たのに、まだ終わっていないもの」を探して処理する。
デモ用の時計を動かしたときも、すぐに動く（wake）。どの処理も「終わった」印があるものを飛ばすので、
何回動いても、サーバーが止まっていた間の分を次の起動で処理しても、同じものを 2 回処理しない。

drand から乱数を取得する処理（fill_rand_sources）、抽選（draw_raffles）、期間の終わりの強制割り当て（force_periods）、
任務の完了とポイントの加算（complete_tasks）を、この順に動かす"""
import hashlib
import json
import logging
import secrets
import threading
import time
import urllib.request
from datetime import timedelta

from py_ecc.bls import G2Basic
from sqlalchemy import text

from app import demo
from app.completion import MAX_POINTS, complete_finished_tasks
from app.db import engine
from app.draw import draw_raffle, due_raffles
from app.forced import InputsChanged, SolveError, decide, due_periods, prepare, save
from app.routers.logs import log_demo_randomness, log_drand_recovered, log_drand_unreachable
from app.routers.periods import DRAND_CHAIN

# Uvicorn と同じ形式でターミナルに出すため、Uvicorn のロガーを使う
logger = logging.getLogger("uvicorn.error")

JOB_INTERVAL = 30  # 秒。drand の default チェーンが乱数を公開する間隔と同じ


# --- drand から乱数を取得する ---

# default チェーンの公開鍵（https://api.drand.sh/{DRAND_CHAIN}/info の public_key）。署名が本物か確かめるのに使う
DRAND_PUBLIC_KEY = bytes.fromhex(
    "868f005eb8e6e4ca0a47c8a77ceaa5309a47978a7c71bc5cce96366b5d7a569937c529eeda66c7293784a9402801af31")
# 乱数を取得するサーバー。どれも同じ値を公開しているので、つながらなければ次のサーバーに聞く
DRAND_URLS = ["https://api.drand.sh", "https://drand.cloudflare.com"]
DRAND_TIMEOUT = 5  # 秒
# drand.cloudflare.com は、Python の初めの User-Agent（Python-urllib/3.12）だと 403 で断るので、別の名前を送る
DRAND_USER_AGENT = "drand-fetch/1.0"


def fetch_beacon(chain_hash, round_number):
    """drand から、そのラウンドの値（round、randomness、signature、previous_signature）を取得する。
    まだ公開されていないラウンド（drand は 425 を返す）や、どのサーバーにもつながらないときは、例外を投げる"""
    errors = []
    for base in DRAND_URLS:
        request = urllib.request.Request(f"{base}/{chain_hash}/public/{round_number}",
                                         headers={"User-Agent": DRAND_USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=DRAND_TIMEOUT) as response:
                return json.load(response)
        except Exception as error:
            errors.append(f"{base}: {error}")
    raise RuntimeError("、".join(errors))


def check_beacon(beacon, round_number):
    """取得した値が、そのラウンドの本物の drand の値か確かめ、保存する値を返す。違えば ValueError を投げる"""
    if beacon.get("round") != round_number:
        raise ValueError(f"ラウンドの番号が違います（{beacon.get('round')}）")
    try:
        signature = bytes.fromhex(beacon["signature"])
        previous = bytes.fromhex(beacon["previous_signature"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("署名の形が違います") from None
    # 署名されたメッセージは sha256(前の署名 + ラウンドの番号の 8 バイト（ビッグエンディアン）)
    message = hashlib.sha256(previous + round_number.to_bytes(8, "big")).digest()
    try:
        genuine = G2Basic.Verify(DRAND_PUBLIC_KEY, message, signature)
    except Exception:  # 署名の長さが違うときなど
        genuine = False
    if not genuine:
        raise ValueError("署名が drand の公開鍵で確かめられません")
    randomness = hashlib.sha256(signature).hexdigest()
    if beacon.get("randomness") != randomness:
        raise ValueError("乱数が署名の SHA-256 と違います")
    return {"randomness": randomness, "signature": signature.hex(), "previous_signature": previous.hex()}


def demo_values():
    """デモ用の乱数（docs/database.md の「デモ用の乱数」）。OS の乱数で、drand の署名と同じ長さ（96 バイト）の値を作る。
    乱数は drand と同じく署名の SHA-256 にする（データベースの CHECK もこれを求める）"""
    signature = secrets.token_bytes(96)
    return {"randomness": hashlib.sha256(signature).hexdigest(), "signature": signature.hex(),
            "previous_signature": secrets.token_bytes(96).hex()}


def due_rand_sources(conn):
    """乱数を取得する rand_source の行。まだ乱数がなく、公開される日時（avail_dt）を app_now() で過ぎていて、
    まだ終わっていない抽選（drawn_dt が NULL）か期間（forced_dt が NULL）が使うものだけ。
    default チェーン以外の行（テストで入れた行など）は、公開鍵が分からないので飛ばす"""
    return conn.execute(text(
        "SELECT s.id, s.round_number, s.avail_dt FROM rand_source s "
        "WHERE s.randomness IS NULL AND s.avail_dt <= app_now() AND s.chain_hash = :chain "
        "AND (EXISTS (SELECT 1 FROM raffle f WHERE f.rand_source_id = s.id AND f.drawn_dt IS NULL) "
        "     OR EXISTS (SELECT 1 FROM period p WHERE p.rand_source_id = s.id AND p.forced_dt IS NULL)) "
        "ORDER BY s.avail_dt, s.id"
    ), {"chain": DRAND_CHAIN}).all()


def save_rand_source(conn, source_id, values, is_demo):
    """乱数を保存する。もう入っていれば（ほかの処理が先に入れた）、何もしない。保存したら True"""
    return conn.execute(text(
        "UPDATE rand_source SET randomness = :randomness, signature = :signature, "
        "previous_signature = :previous_signature, is_demo = :is_demo "
        "WHERE id = :id AND randomness IS NULL"
    ), {**values, "id": source_id, "is_demo": is_demo}).rowcount == 1


def used_for(conn, source_id):
    """その rand_source の乱数を使う抽選・期間の説明（例: 12月第2週 の抽選 2）。記録に書く"""
    names = conn.execute(text(
        "SELECT p.name || ' の抽選 ' || (SELECT count(*) FROM raffle e "
        "  WHERE e.period_id = f.period_id AND e.start_dt <= f.start_dt) "
        "FROM raffle f JOIN period p ON p.id = f.period_id WHERE f.rand_source_id = :id "
        "UNION ALL SELECT name || ' の強制割り当て' FROM period WHERE rand_source_id = :id"
    ), {"id": source_id}).scalars().all()
    return "、".join(names)


# 公開されてから、この時間がたっても取得できないときだけ、「取得できない」と記録する。
# 公開の直後は、drand のサーバーにまだ届いていないことがあり、次の回（30 秒後）には取得できるため
DRAND_GRACE = timedelta(minutes=1)


class DrandStatus:
    """drand から乱数を取得できないことを、記録（log）に 1 回だけ残すための状態（デモモードではないとき）。
    取得できなくなったときと、また取得できるようになったときに 1 件ずつ書く（30 秒ごとに試すたびには書かない）。
    サーバーの中だけで覚えているので、取得できないまま起動し直すと、もう一度「取得できない」と書く"""

    def __init__(self, clock=time.monotonic):
        self.clock = clock  # 取得できなかった時間を測る時計（秒）。テストでは、進め方を決められる時計を渡す
        self.down_since = None  # 取得できなくなった時刻。取得できているなら None

    def failed(self, conn, round_number, error):
        if self.down_since is None:
            log_drand_unreachable(conn, round_number, error)
            self.down_since = self.clock()

    def succeeded(self, conn):
        if self.down_since is not None:
            log_drand_recovered(conn, int((self.clock() - self.down_since) // 60))
            self.down_since = None


drand_status = DrandStatus()


def fill_rand_sources(begin=engine.begin, fetch=fetch_beacon, demo_mode=demo.ENABLED, status=drand_status):
    """時間が来た rand_source の行に、drand の乱数を取得して入れる。1 行ずつ、取得 → 確かめる → 保存。
    - 取得できない・確かめられないとき: ふだんは空のままにして、次の回にもう一度試す。
      公開されてから DRAND_GRACE たっても取得できなければ、記録に残す（取得できるようになったときも。status）。
      デモモードなら、デモ用の乱数を入れて、記録に残す（一度入れたら、drand の値に置き換えない）
    - drand への問い合わせは、データベースのトランザクションの外で行う（遅くても、ほかの処理を止めない）

    begin はトランザクションを開く関数、fetch は drand から取得する関数、status は記録のための状態（DrandStatus）。
    テストでは、テストのトランザクションと、通信しない関数と、新しい状態を渡す"""
    with begin() as conn:
        rows = due_rand_sources(conn)
        now = conn.execute(text("SELECT app_now()")).scalar()
    for row in rows:
        try:
            values, is_demo, reason = check_beacon(fetch(DRAND_CHAIN, row.round_number), row.round_number), False, None
        except Exception as error:
            if not demo_mode:
                logger.warning(f"drand のラウンド {row.round_number} の乱数を取得できませんでした。"
                               f"{JOB_INTERVAL} 秒後にもう一度試します（{error}）")
                if row.avail_dt <= now - DRAND_GRACE:
                    with begin() as conn:
                        status.failed(conn, row.round_number, error)
                continue
            values, is_demo, reason = demo_values(), True, error
        with begin() as conn:
            saved = save_rand_source(conn, row.id, values, is_demo)
            if not is_demo:
                status.succeeded(conn)
            elif saved:
                log_demo_randomness(conn, row.round_number, used_for(conn, row.id), reason)
        if saved and is_demo:
            logger.info(f"drand のラウンド {row.round_number} の乱数を取得できなかったので、デモ用の乱数を入れました（{reason}）")
        elif saved:
            logger.info(f"drand のラウンド {row.round_number} の乱数を取得しました")


# --- 抽選 ---

def draw_raffles(begin=engine.begin):
    """結果を出せる抽選に、1 つずつ結果を出す（app/draw.py）。抽選ごとに 1 つのトランザクション。
    前の抽選の結果が出ると、同じ期間の次の抽選も出せるようになるので、出せるものがなくなるまで繰り返す"""
    while True:
        with begin() as conn:
            due = due_raffles(conn)
        drawn = 0
        for raffle_id in due:
            with begin() as conn:
                result = draw_raffle(conn, raffle_id)
            if result is not None:
                drawn += 1
                logger.info(f"抽選の結果を出しました（{result['period_name']} の抽選 {result['number']}。"
                            f"当選 {result['selected']} 件、落選 {result['rejected']} 件、外した応募 {result['disqualified']} 件）")
        if not drawn:
            return


# --- 期間の終わりの強制割り当て ---

# 計算しているあいだに材料が変わったとき、すぐに計算し直す回数。それでもだめなら、次の回にもう一度試す
FORCE_RETRIES = 3


def force_periods(begin=engine.begin):
    """処理できる期間に、1 つずつ強制割り当てをする（app/forced.py）。
    材料を読む → 割り当てを決める（トランザクションの外。時間がかかることがある）→ 材料が変わっていないことを確かめて保存する、の順。
    計算のあいだ、応募や非番の登録などを待たせないため。1 つの期間でエラーが起きても、ほかの期間は進める"""
    with begin() as conn:
        due = due_periods(conn)
    for period_id in due:
        for _ in range(FORCE_RETRIES):
            with begin() as conn:
                inputs = prepare(conn, period_id)
            if inputs is None:
                break
            try:
                result = decide(inputs)
                with begin() as conn:
                    summary = save(conn, inputs, result)
            except InputsChanged as error:
                logger.info(f"{error}。計算し直します")
                continue
            except SolveError as error:
                logger.error(f"{inputs.period_name} の強制割り当てを決められませんでした。{JOB_INTERVAL} 秒後にもう一度試します（{error}）")
                break
            if summary is not None:
                logger.info(f"強制割り当てをしました（{summary['period_name']}。割り当て {summary['assigned']} 件、"
                            f"埋まらなかった枠 {summary['unfilled']} 件、外した応募 {summary['disqualified']} 件）")
                if summary["backup"]:
                    logger.warning(f"{summary['period_name']} の強制割り当ては、時間内に、予備の割り当て（余裕の少ない任務から"
                                   "順に埋める方法）よりよいものが見つかりませんでした。予備の割り当てを使いました")
                elif not summary["proven"]:
                    logger.warning(f"{summary['period_name']} の強制割り当ては、時間内に、いちばんよい割り当てだとは"
                                   "確かめきれませんでした。見つかった中でいちばんよい割り当てを使いました")
            break


# --- 任務の完了とポイントの加算 ---

def complete_tasks(begin=engine.begin):
    """時間が終わった任務の担当を完了にして、ポイントを足す（app/completion.py）。1 つのトランザクションで行う"""
    with begin() as conn:
        result = complete_finished_tasks(conn)
    if result["completed"]:
        logger.info(f"終わった任務の担当を完了にしました（{result['completed']} 件。{result['users']} 人に、"
                    f"合わせて {result['points']} pt を足しました）")
    if result["over_limit"]:
        logger.error(f"ポイントが上限（{MAX_POINTS} pt）を超えるため、ユーザー ID {result['over_limit']} の終わった任務を"
                     f"完了にできませんでした。管理者がポイントを減らすと、次の回で完了になります")


# --- 定期的に動かす ---

# 1 回に動かす処理。この順に動かす（乱数を取得してから、抽選する。期間の終わりは、抽選の結果がすべて出てから。
# 完了は最後: 同じ回で決まった担当も、任務の時間が終わっていれば完了にする）
JOBS = [fill_rand_sources, draw_raffles, force_periods, complete_tasks]

_wake = threading.Event()


def run_jobs():
    """処理を 1 回ずつ順に動かす。1 つでエラーが起きても、ほかの処理と、次の回は動く"""
    for job in JOBS:
        try:
            job()
        except Exception:
            logger.exception(f"時間が来たら動く処理（{job.__name__}）でエラーが起きました")


def wake():
    """待たずに、すぐ次の回を動かす（デモ用の時計を動かしたときに呼ぶ）"""
    _wake.set()


def start():
    """別のスレッドで、今すぐと、そのあと JOB_INTERVAL 秒ごとに run_jobs を動かす。止める関数を返す"""
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            _wake.clear()  # 動いている間に wake されたら、待たずにもう 1 回動く
            run_jobs()
            _wake.wait(JOB_INTERVAL)

    thread = threading.Thread(target=loop, name="jobs", daemon=True)
    thread.start()

    def shutdown():
        stop.set()
        _wake.set()
        thread.join(timeout=5)  # drand に問い合わせている途中なら待たない（保存の前なら何も変わらない）

    return shutdown
