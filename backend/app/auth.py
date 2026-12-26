import hashlib
import secrets
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import text

SESSION_COOKIE = "session"
SESSION_LIFETIME = timedelta(days=7)

_hasher = PasswordHasher()
# 存在しないユーザーIDのときもこのハッシュで照合する。こうすると、ID 違いと
# パスワード違いで応答時間が変わらず、登録済みの ID を推測されない
_DUMMY_HASH = _hasher.hash("dummy-password")


def hash_password(password):
    return _hasher.hash(password)


def verify_password(password_hash, password):
    try:
        matched = _hasher.verify(password_hash or _DUMMY_HASH, password)
    except (VerificationError, InvalidHashError):
        return False
    return matched and password_hash is not None


def _hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def authenticate(conn, login_id, password):
    """ユーザーIDとパスワードが合えばユーザーの行を、合わなければ None を返す"""
    user = conn.execute(
        text("SELECT id, password_hash, is_active FROM users WHERE login_id = :login_id"),
        {"login_id": login_id},
    ).first()
    if not verify_password(user.password_hash if user else None, password):
        return None
    return user


def create_session(conn, user_id):
    """セッションを保存し、ブラウザーに渡すトークンを返す"""
    # 期限切れのセッションは使われないまま残るので、ログインのたびに片付ける
    conn.execute(text("DELETE FROM sessions WHERE expires_dt <= LOCALTIMESTAMP"))
    token = secrets.token_urlsafe(32)
    # 前回のログイン日時をセッションに写してから、最後のログイン日時を今に更新する
    conn.execute(
        text(
            "INSERT INTO sessions (token_hash, user_id, expires_dt, previous_login_dt) "
            "SELECT :token_hash, id, LOCALTIMESTAMP + :lifetime, last_login_dt FROM users WHERE id = :user_id"
        ),
        {"token_hash": _hash_token(token), "user_id": user_id, "lifetime": SESSION_LIFETIME},
    )
    # セッションの期限は実際の時刻（LOCALTIMESTAMP）で決めるが、ログインした日時はアプリの時刻（app_now()）で残す。
    # デモ用の時計（`make up DEMO=1`）で時間を進めても、ログアウトされないようにするため
    conn.execute(text("UPDATE users SET last_login_dt = app_now() WHERE id = :user_id"), {"user_id": user_id})
    return token


def get_session_user(conn, token):
    """トークンに対応するログイン中のユーザーを返す。トークンが無効・期限切れ、
    またはユーザーが無効にされていれば None。
    期限切れかどうかは実際の時刻で決める。画面に出すログイン日時と有効期限は、
    デモ用の時計でずらしている時間を足して、アプリの時刻に合わせる"""
    if not token:
        return None
    return conn.execute(
        text(
            "SELECT u.id, u.login_id, u.name, u.role, u.task_points, "
            "       s.created_dt + c.offset_interval AS login_dt, s.expires_dt + c.offset_interval AS expires_dt, "
            "       s.previous_login_dt "
            "FROM sessions s JOIN users u ON u.id = s.user_id CROSS JOIN demo_clock c "
            "WHERE s.token_hash = :token_hash AND s.expires_dt > LOCALTIMESTAMP AND u.is_active"
        ),
        {"token_hash": _hash_token(token)},
    ).first()


def delete_session(conn, token):
    if token:
        conn.execute(
            text("DELETE FROM sessions WHERE token_hash = :token_hash"),
            {"token_hash": _hash_token(token)},
        )


def delete_user_sessions(conn, user_id):
    """ユーザーのセッションをすべて削除し、ログアウトさせる"""
    conn.execute(text("DELETE FROM sessions WHERE user_id = :user_id"), {"user_id": user_id})


def delete_other_sessions(conn, user_id, token):
    """今使っているセッション以外を削除し、ほかの端末やブラウザーからログアウトさせる"""
    conn.execute(
        text("DELETE FROM sessions WHERE user_id = :user_id AND token_hash <> :token_hash"),
        {"user_id": user_id, "token_hash": _hash_token(token)},
    )
