"""記録（log テーブル）。残すのは、次のことです（docs/database.md の「記録」）。記録を書く関数は、すべてこのファイルの log_ で始まる関数です。

- 管理者の操作: ポイントの調整、アカウントの作成と有効・無効、任務の種類の作成と有効・無効
- サーバーが自動ですること: drand から乱数を取得できなくなった・できるようになった、デモ用の乱数を使った

記録は、その操作と同じトランザクションで書きます（操作だけ残って記録がない、ということがないように）。
ログインしている人なら誰でも（一般ユーザーも管理者も）、公開日時（reveal_dt）のあとに見られます（チームで決めました）"""
from fastapi import APIRouter, Cookie, Query
from sqlalchemy import text

from app.db import engine
from app.deps import require_user

router = APIRouter()

PAGE_SIZE = 100  # 1 回に返す記録の数。続きは before_id を付けて読む

ROLE_NAMES = {"user": "一般ユーザー", "admin": "管理者", "master": "マスター管理者"}


def who(account):
    """記録に書くアカウントの名前（例: 山田（yamada））。account は name と login_id を持つ行"""
    return f"{account.name}（{account.login_id}）"


def add_log(conn, event_name, details, admin_id=None, user_id=None):
    """記録を 1 件書く。admin_id は操作した管理者、user_id は記録の対象のユーザー（どちらも、いなければ None）。
    公開日時は、今はどの記録も、記録した日時と同じ（列の初めの値）"""
    conn.execute(
        text("INSERT INTO log (event_name, admin_id, user_id, details) VALUES (:event_name, :admin_id, :user_id, :details)"),
        {"event_name": event_name, "admin_id": admin_id, "user_id": user_id, "details": details},
    )


# --- 管理者の操作 ---

def log_points_adjusted(conn, admin, user, points, total, reason):
    """ポイントの調整。points は足した数（減らしたならマイナス）、total は調整のあとの確定したポイント"""
    change = f"{points} pt 加算" if points > 0 else f"{-points} pt 減算"
    note = f"理由: {reason}" if reason else "理由の入力はありません"
    add_log(conn, "points_adjusted",
            f"{who(admin)}が、{who(user)}のポイントを {change}しました（{total - points} pt → {total} pt）。{note}",
            admin_id=admin.id, user_id=user.id)


def log_account_created(conn, admin, account, role):
    add_log(conn, "account_created", f"{who(admin)}が、{ROLE_NAMES[role]}のアカウント「{who(account)}」を作りました",
            admin_id=admin.id, user_id=account.id)


def log_account_active(conn, admin, account, role, is_active):
    """アカウントを有効・無効にした。もともと同じ状態だったときは呼ばない"""
    event_name, state = ("account_activated", "有効") if is_active else ("account_deactivated", "無効")
    add_log(conn, event_name, f"{who(admin)}が、{ROLE_NAMES[role]}のアカウント「{who(account)}」を{state}にしました",
            admin_id=admin.id, user_id=account.id)


def log_task_type_created(conn, admin, task_type):
    add_log(conn, "task_type_created",
            f"{who(admin)}が、任務の種類「{task_type.name}」（{task_type.points} pt）を作りました", admin_id=admin.id)


def log_task_type_active(conn, admin, task_type, is_active):
    """任務の種類を有効・無効にした。もともと同じ状態だったときは呼ばない"""
    event_name, state = ("task_type_activated", "有効") if is_active else ("task_type_deactivated", "無効")
    add_log(conn, event_name, f"{who(admin)}が、任務の種類「{task_type.name}」を{state}にしました", admin_id=admin.id)


# --- サーバーが自動ですること（admin_id も user_id も NULL） ---

def log_drand_unreachable(conn, round_number, error):
    """drand から乱数を取得できなくなった（デモモードではないとき）。取得できるようになるまで、次は書かない"""
    add_log(conn, "drand_unreachable",
            f"drand からラウンド {round_number} の乱数を取得できません。取得できるまで、30 秒ごとに試し続けます。"
            f"それまで、この乱数を使う抽選の結果や強制割り当ては出ません（{error}）")


def log_drand_recovered(conn, minutes):
    """drand から、また取得できるようになった。minutes は、取得できなかったおよその時間（分）"""
    span = f"約 {minutes} 分" if minutes >= 1 else "1 分未満"
    add_log(conn, "drand_recovered", f"drand から乱数を取得できるようになりました（取得できなかった時間: {span}）")


def log_demo_randomness(conn, round_number, used_for, reason):
    """デモモードで、drand の代わりにデモ用の乱数を入れた。used_for は、その乱数を使う抽選・期間の説明（なければ空）"""
    purpose = f"（{used_for} に使います）" if used_for else ""
    add_log(conn, "demo_randomness",
            f"drand からラウンド {round_number} の乱数を取得できなかったので、デモ用の乱数を入れました{purpose}。"
            f"drand の値ではないので、確かめられません（{reason}）")


# --- 記録を読む ---

def list_logs(conn, before_id=None, limit=PAGE_SIZE):
    """公開日時を過ぎた記録を、新しい順（記録した順の逆）に limit 件。before_id を付けると、その記録より古いものだけ。
    デモ用の時計を戻すと log_dt の順と記録した順が違うことがあるので、ID の順に並べる"""
    rows = conn.execute(text(
        "SELECT id, event_name, log_dt, admin_id, user_id, details FROM log "
        "WHERE reveal_dt <= app_now() AND (CAST(:before_id AS INTEGER) IS NULL OR id < :before_id) "
        "ORDER BY id DESC LIMIT :limit"
    ), {"before_id": before_id, "limit": limit + 1}).all()
    return {"entries": [dict(row._mapping) for row in rows[:limit]], "more": len(rows) > limit}


@router.get("/api/logs")
def get_logs(before_id: int | None = Query(default=None, ge=1, le=2**31 - 1), session: str | None = Cookie(default=None)):
    """記録の一覧。ログインしている人なら誰でも見られる。more が true なら、続きがある（一番古い記録の ID を before_id にして読む）"""
    require_user(session)
    with engine.connect() as conn:
        return list_logs(conn, before_id)
