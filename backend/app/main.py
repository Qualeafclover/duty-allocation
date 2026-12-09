import logging
import os
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import Cookie, FastAPI, HTTPException, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, NaiveDatetime
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DataError, IntegrityError

from app import auth, raffle
from app.seed import seed_sample_users

engine = create_engine(os.environ["DATABASE_URL"])
# Uvicorn と同じ形式でターミナルに出すため、Uvicorn のロガーを使う
logger = logging.getLogger("uvicorn.error")


def check_schema(conn):
    """古い init.sql で作られたデータベースなら、分かりやすいメッセージで止める"""
    has_tables = conn.execute(
        text("SELECT to_regclass('sessions') IS NOT NULL AND to_regclass('app_settings') IS NOT NULL")
    ).scalar()
    has_columns = conn.execute(
        text(
            "SELECT count(*) = 5 FROM information_schema.columns "
            "WHERE (table_name = 'users' AND column_name IN ('role', 'is_active', 'last_login_dt')) "
            "   OR (table_name = 'sessions' AND column_name = 'previous_login_dt') "
            "   OR (table_name = 'task_type' AND column_name = 'is_active')"
        )
    ).scalar()
    # 日時の列はタイムゾーンなし（TIMESTAMP）。TIMESTAMPTZ が残っていれば古いスキーマ
    has_timezone_columns = conn.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND data_type = 'timestamp with time zone')"
        )
    ).scalar()
    # users.role に 'master'（マスター管理者）を入れられるか
    allows_master = conn.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM pg_constraint "
            "WHERE conrelid = to_regclass('users') AND contype = 'c' "
            "AND pg_get_constraintdef(oid) LIKE '%''master''%')"
        )
    ).scalar()
    if not has_tables or not has_columns or has_timezone_columns or not allows_master:
        raise RuntimeError(
            "データベースのスキーマが古いです。`make reset` でデータを削除してから、"
            "もう一度 `make up` を実行してください（データベースのデータはすべて削除されます）"
        )


@asynccontextmanager
async def lifespan(app):
    with engine.connect() as conn:
        check_schema(conn)
    if os.environ.get("SEED_SAMPLE_USERS") == "true":
        with engine.begin() as conn:
            seed_sample_users(conn)

    # Uvicorn が表示する 0.0.0.0 はコンテナ内の待ち受けアドレスなので、
    # ブラウザーで開くべき URL を別に案内する
    url = os.environ.get("APP_URL", "http://127.0.0.1:8000")
    line = "=" * 60
    logger.info(f"{line}\n  起動しました。ブラウザーで次の URL を開いてください:\n    {url}\n{line}")
    yield


app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def no_cache(request, call_next):
    """ブラウザーが古い HTML/CSS/JS を使い続けないよう、毎回サーバーに確認させる。
    変更がなければ 304 が返るだけなので、遅くはならない"""
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/api/health")
def health():
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.get("/api/users")
def list_users(session: str | None = Cookie(default=None)):
    """管理者とマスター管理者にはマスター管理者以外のすべてのユーザーを、一般ユーザーには有効な一般ユーザーだけを返す（管理者は含めない）"""
    user = require_user(session)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, login_id, name, role, task_points, is_active FROM users "
                "WHERE role <> 'master' AND (:is_admin OR (is_active AND role = 'user')) ORDER BY id"
            ),
            {"is_admin": user.role in ("admin", "master")},
        )
        return [dict(row._mapping) for row in rows]


def require_user(session):
    with engine.connect() as conn:
        user = auth.get_session_user(conn, session)
    if user is None:
        raise HTTPException(status_code=401, detail="ログインしていません")
    return user


def require_admin(session):
    """管理者の機能を使えるか確かめる。マスター管理者も、管理者と同じ機能を使える"""
    user = require_user(session)
    if user.role not in ("admin", "master"):
        raise HTTPException(status_code=403, detail="管理者権限が必要です")
    return user


def require_master(session):
    user = require_user(session)
    if user.role != "master":
        raise HTTPException(status_code=403, detail="マスター管理者の権限が必要です")
    return user


class UserCreate(BaseModel):
    login_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=200)


@app.post("/api/users", status_code=201)
def create_user(body: UserCreate, session: str | None = Cookie(default=None)):
    require_admin(session)
    login_id, name = body.login_id.strip(), body.name.strip()
    if not login_id or not name:
        raise HTTPException(status_code=422, detail="ユーザーIDと名前を入力してください")
    try:
        with engine.begin() as conn:
            row = conn.execute(
                text("INSERT INTO users (login_id, name, password_hash) VALUES (:login_id, :name, :password_hash) RETURNING id, login_id, name, role, task_points, is_active"),
                {"login_id": login_id, "name": name, "password_hash": auth.hash_password(body.password)},
            ).first()
    except IntegrityError:
        raise HTTPException(status_code=409, detail="そのユーザーIDはすでに使われています")
    return dict(row._mapping)


class ActiveUpdate(BaseModel):
    is_active: bool


# ユーザーと任務は削除せず、有効・無効を切り替える。行を消さないので、
# 割り当てなどの履歴から参照されていても ID がそのまま残る
@app.patch("/api/users/{user_id}")
def set_user_active(user_id: int, body: ActiveUpdate, session: str | None = Cookie(default=None)):
    admin = require_admin(session)
    # 自分自身は無効にできない（画面にもボタンを出していない）
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="自分自身の状態は変更できません")
    with engine.begin() as conn:
        row = conn.execute(
            text("UPDATE users SET is_active = :is_active WHERE id = :id AND role = 'user' "
                 "RETURNING id, login_id, name, role, task_points, is_active"),
            {"id": user_id, "is_active": body.is_active},
        ).first()
        if row is None:
            target = conn.execute(text("SELECT role FROM users WHERE id = :id"), {"id": user_id}).first()
            # マスター管理者はユーザー一覧に出さないので、存在しないユーザーと同じ 404 にする
            if target is None or target.role == "master":
                raise HTTPException(status_code=404, detail="ユーザーが見つかりません")
            raise HTTPException(status_code=403, detail="管理者の有効・無効は、マスター管理者だけが変更できます")
        if not body.is_active:
            # ログイン中なら、その場でログアウトさせる
            auth.delete_user_sessions(conn, user_id)
    return dict(row._mapping)


class PointsAdjust(BaseModel):
    # 正の数で加算、負の数で減算する
    points: int = Field(ge=-100000, le=100000)


@app.post("/api/users/{user_id}/points")
def adjust_points(user_id: int, body: PointsAdjust, session: str | None = Cookie(default=None)):
    """有効な一般ユーザーのポイントを加算・減算する。合計を 0 未満にはできない"""
    require_admin(session)
    if body.points == 0:
        raise HTTPException(status_code=422, detail="0 以外のポイントを入力してください")
    try:
        with engine.begin() as conn:
            # 読んでから書き戻すと同時の調整が失われるので、データベース側で加算する。
            # 0 未満にならないかの確認も同じ文で行い、同時に減算されても 0 未満にならないようにする
            row = conn.execute(
                text(
                    "UPDATE users SET task_points = task_points + :points "
                    "WHERE id = :id AND role = 'user' AND is_active AND task_points + :points >= 0 "
                    "RETURNING id, login_id, name, role, task_points, is_active"
                ),
                {"id": user_id, "points": body.points},
            ).first()
            if row is None:
                # 更新できなかった理由を調べて、分かりやすいエラーにする
                target = conn.execute(
                    text("SELECT role, is_active, task_points FROM users WHERE id = :id"), {"id": user_id}
                ).first()
                if target is None:
                    raise HTTPException(status_code=404, detail="ユーザーが見つかりません")
                if target.role != "user" or not target.is_active:
                    raise HTTPException(status_code=400, detail="ポイントを調整できるのは、有効な一般ユーザーだけです")
                raise HTTPException(
                    status_code=400,
                    detail=f"ポイントは 0 未満にできません（現在のポイント: {target.task_points} pt）",
                )
    except DataError:
        # 合計が INTEGER の上限を超えた
        raise HTTPException(status_code=400, detail="ポイントの合計が上限を超えるため、調整できません")
    return dict(row._mapping)


class TaskCreate(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    points: int = Field(ge=1, le=100000)  # 任務は 1 ポイント以上


@app.get("/api/tasks")
def list_tasks(session: str | None = Cookie(default=None)):
    """すべての任務を返す。今のところ一般ユーザーは任務を見る必要がないので、管理者だけ"""
    require_admin(session)
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT id, name, points, is_active FROM task_type ORDER BY id"))
        return [dict(row._mapping) for row in rows]


@app.post("/api/tasks", status_code=201)
def create_task(body: TaskCreate, session: str | None = Cookie(default=None)):
    require_admin(session)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="任務名を入力してください")
    with engine.begin() as conn:
        row = conn.execute(text("INSERT INTO task_type (name, points) VALUES (:name, :points) RETURNING id, name, points, is_active"), {"name": name, "points": body.points}).first()
    return dict(row._mapping)


@app.patch("/api/tasks/{task_id}")
def set_task_active(task_id: int, body: ActiveUpdate, session: str | None = Cookie(default=None)):
    require_admin(session)
    with engine.begin() as conn:
        row = conn.execute(
            text("UPDATE task_type SET is_active = :is_active WHERE id = :id RETURNING id, name, points, is_active"),
            {"id": task_id, "is_active": body.is_active},
        ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="任務が見つかりません")
    return dict(row._mapping)


class RaffleDraw(BaseModel):
    # 抽選するセット。GET /api/raffle/sets が返す task_type_id・start_dt・end_dt をそのまま送る
    task_type_id: int
    start_dt: NaiveDatetime
    end_dt: NaiveDatetime
    # 省略すると乱数で決める。同じ値なら同じ結果になる
    seed: int | None = Field(default=None, ge=0, le=raffle.SEED_MAX)


@app.get("/api/raffle/sets")
def list_raffle_sets(session: str | None = Cookie(default=None)):
    require_admin(session)
    with engine.connect() as conn:
        return raffle.list_sets(conn)


@app.post("/api/raffle/draw")
def draw_raffle(body: RaffleDraw, session: str | None = Cookie(default=None)):
    """抽選して結果を返す。結果はまだデータベースに保存しない"""
    require_admin(session)
    with engine.connect() as conn:
        result = raffle.draw(conn, body.task_type_id, body.start_dt, body.end_dt, body.seed)
    if result is None:
        raise HTTPException(status_code=404, detail="抽選するセットが見つかりません")
    return result


class LoginRequest(BaseModel):
    login_id: str
    password: str


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


@app.post("/api/me/password")
def change_password(body: PasswordChange, session: str | None = Cookie(default=None)):
    user = require_user(session)
    with engine.begin() as conn:
        row = conn.execute(
            text("SELECT password_hash FROM users WHERE id = :id"), {"id": user.id}
        ).first()
        if row is None or not auth.verify_password(row.password_hash, body.current_password):
            raise HTTPException(status_code=400, detail="現在のパスワードが違います")
        conn.execute(
            text("UPDATE users SET password_hash = :password_hash WHERE id = :id"),
            {"id": user.id, "password_hash": auth.hash_password(body.new_password)},
        )
        # 古いパスワードでログインしていたほかの端末は、ログアウトさせる
        auth.delete_other_sessions(conn, user.id, session)
    return {"status": "ok"}


class UnavailableCreate(BaseModel):
    # 日時はタイムゾーンなしの日本時間（例: 2026-12-01T09:00:00）。
    # タイムゾーン付き（+09:00 や Z）は、どちらの時刻か混乱するので受け付けない
    start_dt: NaiveDatetime
    end_dt: NaiveDatetime
    details: str = Field(default="", max_length=500)


UNAVAILABLE_COLUMNS = "id, start_dt, end_dt, details"


def check_unavailable(body):
    if body.end_dt <= body.start_dt:
        raise HTTPException(status_code=422, detail="終了日時は開始日時より後にしてください")


def format_range(start_dt, end_dt):
    """エラーメッセージ用に "2026/12/01 09:00〜2026/12/01 23:59" の形にする（画面の日時と同じ形）。
    画面と同じく、0:00 で終わる日程は前の日の 23:59 までとして見せる"""
    if end_dt.hour == 0 and end_dt.minute == 0:
        end_dt -= timedelta(minutes=1)
    return f"{start_dt:%Y/%m/%d %H:%M}〜{end_dt:%Y/%m/%d %H:%M}"


def check_unavailable_rules(conn, user_id, body, editing=None):
    """過去の日時と、ほかの日程との重なりを確かめる。editing は変更する日程の行（新規登録なら None）。
    どちらの確認も、管理者の「詳細設定」でオフにできる。呼ぶ前に lock_user でユーザーの行をロックしておく"""
    settings = get_settings(conn)
    if settings.reject_past_unavailable:
        check_not_past(conn, body, editing)
    if settings.reject_overlapping_unavailable:
        check_no_overlap(conn, user_id, body, editing)


def touches_past(conn, entry):
    """開始日時が現在より前なら、一部でも過去にかかっている（終わった日程も、始まっている日程も含む）"""
    return entry.start_dt < conn.execute(text("SELECT LOCALTIMESTAMP")).scalar()


def check_not_past(conn, body, editing):
    """一部でも過去にかかる日程は、登録も変更もできない。
    過去にかかるように変更することも、過去にかかっている日程を変更して過去から外すこともできない"""
    if editing is not None and touches_past(conn, editing):
        raise HTTPException(status_code=400, detail="すでに始まっている日程は変更できません")
    # 開始日時が現在より後なら、終了日時も現在より後（終了日時は開始日時より後なので）
    if touches_past(conn, body):
        raise HTTPException(status_code=422, detail="過去の日時は登録できません。開始日時を現在より後にしてください")


def check_can_delete(conn, entry):
    """過去の日時を断る設定のときは、一部でも過去にかかっている日程は削除できない"""
    if get_settings(conn).reject_past_unavailable and touches_past(conn, entry):
        raise HTTPException(status_code=400, detail="すでに始まっている日程は削除できません")


def check_no_overlap(conn, user_id, body, editing):
    # 端がちょうど接するだけ（9:00〜12:00 と 12:00〜15:00）は重なりとみなさない
    overlap = conn.execute(
        text("SELECT start_dt, end_dt FROM unavailable "
             "WHERE user_id = :user_id AND id IS DISTINCT FROM CAST(:editing_id AS INTEGER) "
             "AND start_dt < :end_dt AND end_dt > :start_dt "
             "ORDER BY start_dt LIMIT 1"),
        {"user_id": user_id, "editing_id": editing.id if editing is not None else None,
         "start_dt": body.start_dt, "end_dt": body.end_dt},
    ).first()
    if overlap is not None:
        raise HTTPException(
            status_code=409,
            detail=f"登録済みの日程（{format_range(overlap.start_dt, overlap.end_dt)}）と期間が重なっています",
        )


def lock_user(conn, user_id):
    """同じユーザーの日程の登録・変更を 1 件ずつ処理させる。同時に送られた 2 件が、
    どちらも重なりの確認を通って保存されてしまわないようにする"""
    conn.execute(text("SELECT 1 FROM users WHERE id = :id FOR UPDATE"), {"id": user_id})


@app.get("/api/me/unavailable")
def list_unavailable(session: str | None = Cookie(default=None)):
    user = require_user(session)
    with engine.connect() as conn:
        rows = conn.execute(
            text(f"SELECT {UNAVAILABLE_COLUMNS} FROM unavailable "
                 "WHERE user_id = :user_id ORDER BY start_dt, id"),
            {"user_id": user.id},
        )
        return [dict(row._mapping) for row in rows]


@app.post("/api/me/unavailable", status_code=201)
def add_unavailable(body: UnavailableCreate, session: str | None = Cookie(default=None)):
    user = require_user(session)
    check_unavailable(body)
    with engine.begin() as conn:
        lock_user(conn, user.id)
        check_unavailable_rules(conn, user.id, body)
        row = conn.execute(
            text("INSERT INTO unavailable (user_id, start_dt, end_dt, details) "
                 "VALUES (:user_id, :start_dt, :end_dt, :details) "
                 f"RETURNING {UNAVAILABLE_COLUMNS}"),
            {"user_id": user.id, "start_dt": body.start_dt, "end_dt": body.end_dt,
             "details": body.details.strip() or None},
        ).first()
    return dict(row._mapping)


@app.put("/api/me/unavailable/{unavailable_id}")
def update_unavailable(
    unavailable_id: int, body: UnavailableCreate, session: str | None = Cookie(default=None)
):
    user = require_user(session)
    check_unavailable(body)
    with engine.begin() as conn:
        lock_user(conn, user.id)
        editing = conn.execute(
            text(f"SELECT {UNAVAILABLE_COLUMNS} FROM unavailable WHERE id = :id AND user_id = :user_id"),
            {"id": unavailable_id, "user_id": user.id},
        ).first()
        if editing is None:
            raise HTTPException(status_code=404, detail="日程が見つかりません")
        check_unavailable_rules(conn, user.id, body, editing)
        row = conn.execute(
            text("UPDATE unavailable SET start_dt = :start_dt, end_dt = :end_dt, details = :details "
                 "WHERE id = :id "
                 f"RETURNING {UNAVAILABLE_COLUMNS}"),
            {"id": unavailable_id, "start_dt": body.start_dt,
             "end_dt": body.end_dt, "details": body.details.strip() or None},
        ).first()
    return dict(row._mapping)


@app.delete("/api/me/unavailable/{unavailable_id}", status_code=204)
def remove_unavailable(unavailable_id: int, session: str | None = Cookie(default=None)):
    user = require_user(session)
    with engine.begin() as conn:
        entry = conn.execute(
            text("SELECT start_dt FROM unavailable WHERE id = :id AND user_id = :user_id FOR UPDATE"),
            {"id": unavailable_id, "user_id": user.id},
        ).first()
        if entry is None:
            raise HTTPException(status_code=404, detail="日程が見つかりません")
        check_can_delete(conn, entry)
        conn.execute(text("DELETE FROM unavailable WHERE id = :id"), {"id": unavailable_id})


# ===== 詳細設定 =====

SETTINGS_COLUMNS = "reject_past_unavailable, reject_overlapping_unavailable"


def get_settings(conn):
    return conn.execute(text(f"SELECT {SETTINGS_COLUMNS} FROM app_settings WHERE id = 1")).one()


class SettingsUpdate(BaseModel):
    reject_past_unavailable: bool
    reject_overlapping_unavailable: bool


@app.get("/api/settings")
def read_settings(session: str | None = Cookie(default=None)):
    """一般ユーザーも、画面にルールを表示するために読む"""
    require_user(session)
    with engine.connect() as conn:
        return dict(get_settings(conn)._mapping)


@app.put("/api/settings")
def update_settings(body: SettingsUpdate, session: str | None = Cookie(default=None)):
    require_admin(session)
    with engine.begin() as conn:
        row = conn.execute(
            text("UPDATE app_settings SET reject_past_unavailable = :reject_past_unavailable, "
                 "reject_overlapping_unavailable = :reject_overlapping_unavailable "
                 f"WHERE id = 1 RETURNING {SETTINGS_COLUMNS}"),
            body.model_dump(),
        ).one()
    return dict(row._mapping)


@app.post("/api/login")
def login(body: LoginRequest, response: Response):
    """一般ユーザー、管理者、マスター管理者のどれも、同じログイン画面からログインする"""
    with engine.begin() as conn:
        user = auth.authenticate(conn, body.login_id, body.password)
        if user is None:
            raise HTTPException(status_code=401, detail="ユーザーIDまたはパスワードが違います")
        if not user.is_active:
            raise HTTPException(status_code=403, detail="このアカウントは無効になっています。管理者に連絡してください")
        token = auth.create_session(conn, user.id)

    response.set_cookie(
        auth.SESSION_COOKIE,
        token,
        max_age=int(auth.SESSION_LIFETIME.total_seconds()),
        httponly=True,
        samesite="lax",
        # HTTPS で公開するときは COOKIE_SECURE=true にする
        secure=os.environ.get("COOKIE_SECURE") == "true",
    )
    return {"status": "ok"}


# ===== マスター管理者による管理者の管理 =====
# 管理者も削除せず、有効・無効を切り替える（ほかのユーザーと同じく、履歴の ID を残すため）

ADMIN_COLUMNS = "id, login_id, name, is_active"


@app.get("/api/master/admins")
def list_admins(session: str | None = Cookie(default=None)):
    require_master(session)
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT {ADMIN_COLUMNS} FROM users WHERE role = 'admin' ORDER BY id"))
        return [dict(row._mapping) for row in rows]


@app.post("/api/master/admins", status_code=201)
def create_admin(body: UserCreate, session: str | None = Cookie(default=None)):
    require_master(session)
    login_id, name = body.login_id.strip(), body.name.strip()
    if not login_id or not name:
        raise HTTPException(status_code=422, detail="ユーザーIDと名前を入力してください")
    try:
        with engine.begin() as conn:
            row = conn.execute(
                text("INSERT INTO users (login_id, name, role, password_hash) "
                     "VALUES (:login_id, :name, 'admin', :password_hash) "
                     f"RETURNING {ADMIN_COLUMNS}"),
                {"login_id": login_id, "name": name, "password_hash": auth.hash_password(body.password)},
            ).first()
    except IntegrityError:
        raise HTTPException(status_code=409, detail="そのユーザーIDはすでに使われています")
    return dict(row._mapping)


@app.patch("/api/master/admins/{admin_id}")
def set_admin_active(admin_id: int, body: ActiveUpdate, session: str | None = Cookie(default=None)):
    require_master(session)
    with engine.begin() as conn:
        row = conn.execute(
            text("UPDATE users SET is_active = :is_active WHERE id = :id AND role = 'admin' "
                 f"RETURNING {ADMIN_COLUMNS}"),
            {"id": admin_id, "is_active": body.is_active},
        ).first()
        if row is None:
            raise HTTPException(status_code=404, detail="管理者が見つかりません")
        if not body.is_active:
            # ログイン中なら、その場でログアウトさせる
            auth.delete_user_sessions(conn, admin_id)
    return dict(row._mapping)


class PasswordReset(BaseModel):
    password: str = Field(min_length=8, max_length=200)


@app.post("/api/master/admins/{admin_id}/password")
def reset_admin_password(admin_id: int, body: PasswordReset, session: str | None = Cookie(default=None)):
    """管理者がパスワードを忘れたときに、マスター管理者が新しいパスワードを設定する"""
    require_master(session)
    with engine.begin() as conn:
        row = conn.execute(
            text("UPDATE users SET password_hash = :password_hash WHERE id = :id AND role = 'admin' "
                 f"RETURNING {ADMIN_COLUMNS}"),
            {"id": admin_id, "password_hash": auth.hash_password(body.password)},
        ).first()
        if row is None:
            raise HTTPException(status_code=404, detail="管理者が見つかりません")
        # 古いパスワードでログインしていた端末は、ログアウトさせる
        auth.delete_user_sessions(conn, admin_id)
    return dict(row._mapping)


@app.post("/api/logout")
def logout(response: Response, session: str | None = Cookie(default=None)):
    with engine.begin() as conn:
        auth.delete_session(conn, session)
    response.delete_cookie(auth.SESSION_COOKIE)
    return {"status": "ok"}


@app.get("/api/me")
def me(session: str | None = Cookie(default=None)):
    with engine.connect() as conn:
        user = auth.get_session_user(conn, session)
    if user is None:
        raise HTTPException(status_code=401, detail="ログインしていません")
    return dict(user._mapping)


# Keep this last so it doesn't take over the /api routes
app.mount("/", StaticFiles(directory="../frontend", html=True))
