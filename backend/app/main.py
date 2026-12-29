"""アプリの入り口。起動時の確認と、API（app/routers/）の登録をする。
API を追加するときは、機能ごとのファイルを app/routers/ に作り、下の ROUTERS に加える"""
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app import jobs
from app.db import engine
from app.routers import (
    account, admins, applications, demo_clock, logs, periods, points, results, settings, tasks, timeline, unavailable,
    users,
)
from app import demo
from app.seed import seed

ROUTERS = [account, users, tasks, unavailable, timeline, settings, admins, periods, applications, results, points,
           logs]
# デモ用の時計は、デモモード（`make up DEMO=1`）のときだけ API を作る
if demo.ENABLED:
    ROUTERS.append(demo_clock)

# Uvicorn と同じ形式でターミナルに出すため、Uvicorn のロガーを使う
logger = logging.getLogger("uvicorn.error")


def check_schema(conn):
    """古い init.sql で作られたデータベースなら、分かりやすいメッセージで止める"""
    has_tables = conn.execute(
        text("SELECT to_regclass('sessions') IS NOT NULL AND to_regclass('app_settings') IS NOT NULL "
             "AND to_regclass('deadline_time_capsule') IS NOT NULL AND to_regclass('demo_clock') IS NOT NULL "
             # アプリの現在時刻を返す関数（デモ用の時計でずらせる）
             "AND to_regprocedure('app_now()') IS NOT NULL")
    ).scalar()
    has_columns = conn.execute(
        text(
            "SELECT count(*) = 16 FROM information_schema.columns "
            "WHERE (table_name = 'users' AND column_name IN ('role', 'is_active', 'last_login_dt')) "
            "   OR (table_name = 'sessions' AND column_name = 'previous_login_dt') "
            "   OR (table_name = 'task_type' AND column_name = 'is_active') "
            "   OR (table_name = 'app_settings' AND column_name IN ('reject_overlapping_application', 'allow_withdrawal')) "
            "   OR (table_name = 'assignment' AND column_name IN ('raffle_id', 'withdrawn_dt')) "
            "   OR (table_name = 'period' AND column_name IN ('rand_source_id', 'forced_dt')) "
            "   OR (table_name = 'raffle' AND column_name = 'drawn_dt') "
            "   OR (table_name = 'rand_source' AND column_name IN ('previous_signature', 'is_demo')) "
            "   OR (table_name = 'log' AND column_name IN ('admin_id', 'user_id'))"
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
    # 抽選（raffle）の受付の開始・終了日時は必ず入る（以前は空にできた）
    raffle_dates_required = conn.execute(
        text(
            "SELECT count(*) = 2 FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'raffle' "
            "AND column_name IN ('start_dt', 'end_dt') AND is_nullable = 'NO'"
        )
    ).scalar()
    # assignment.status に、決まった値（Applied など）しか入らないか。Disqualified を入れられない、以前の CHECK も古い
    checks_status = conn.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM pg_constraint "
            "WHERE conrelid = to_regclass('assignment') AND contype = 'c' "
            "AND pg_get_constraintdef(oid) LIKE '%''Disqualified''%')"
        )
    ).scalar()
    if (not has_tables or not has_columns or has_timezone_columns or not allows_master
            or not raffle_dates_required or not checks_status):
        raise RuntimeError(
            "データベースのスキーマが古いです。`make reset` でデータを削除してから、"
            "もう一度 `make up` を実行してください（データベースのデータはすべて削除されます）"
        )


@asynccontextmanager
async def lifespan(app):
    with engine.connect() as conn:
        check_schema(conn)
    with engine.begin() as conn:
        demo_clock.reset_unless_enabled(conn)
    # マスター管理者は必ず作る。デモモードなら、サンプルのユーザーと任務の種類も作る
    with engine.begin() as conn:
        seed(conn, demo=demo.ENABLED)
    # 時間が来たら動く処理（drand の乱数の取得など）を、別のスレッドで定期的に動かす（app/jobs.py）
    stop_jobs = jobs.start()

    # Uvicorn が表示する 0.0.0.0 はコンテナ内の待ち受けアドレスなので、
    # ブラウザーで開くべき URL を別に案内する
    url = os.environ.get("APP_URL", "http://127.0.0.1:8000")
    line = "=" * 60
    db_viewer_url = os.environ.get("DB_VIEWER_URL", "http://127.0.0.1:8081")
    demo_note = (
        "\n  デモモードです（サンプルのユーザーと任務の種類があります）。"
        f"\n  デモ用の時計:\n    {url}/time.html"
        f"\n  データベースを見る（読み取り専用）:\n    {db_viewer_url}"
    ) if demo.ENABLED else ""
    logger.info(f"{line}\n  起動しました。ブラウザーで次の URL を開いてください:\n    {url}{demo_note}\n{line}")
    yield
    stop_jobs()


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


for module in ROUTERS:
    app.include_router(module.router)

# Keep this last so it doesn't take over the /api routes
app.mount("/", StaticFiles(directory="../frontend", html=True))
