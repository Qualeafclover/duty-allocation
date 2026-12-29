from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.main import check_schema


def test_current_schema_passes(conn):
    check_schema(conn)


def test_missing_sessions_table_fails_with_reset_message(conn):
    # 空のスキーマを検索先にして、sessions テーブルがない古いデータベースのふりをする
    conn.execute(text("CREATE SCHEMA old_db"))
    conn.execute(text("SET LOCAL search_path TO old_db"))
    with pytest.raises(RuntimeError, match="make reset"):
        check_schema(conn)


@pytest.mark.parametrize("table, column", [
    ("users", "role"),
    ("users", "is_active"),
    ("users", "last_login_dt"),
    ("sessions", "previous_login_dt"),
    ("task_type", "is_active"),
    ("assignment", "raffle_id"),
    ("assignment", "withdrawn_dt"),
    ("period", "rand_source_id"),
    ("period", "forced_dt"),
    ("raffle", "drawn_dt"),
    ("rand_source", "previous_signature"),
    ("rand_source", "is_demo"),
    ("app_settings", "reject_overlapping_application"),
    ("app_settings", "allow_withdrawal"),
    ("log", "admin_id"),
    ("log", "user_id"),
])
def test_missing_column_fails_with_reset_message(conn, table, column):
    # ロールバックされるので、実際の列は消えない
    conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
    with pytest.raises(RuntimeError, match="make reset"):
        check_schema(conn)


def test_column_with_timezone_fails_with_reset_message(conn):
    # 日時の列はタイムゾーンなし（TIMESTAMP）。以前の TIMESTAMPTZ のままのデータベースを作り直させる
    conn.execute(text("ALTER TABLE log ALTER COLUMN log_dt TYPE TIMESTAMPTZ"))
    with pytest.raises(RuntimeError, match="make reset"):
        check_schema(conn)


def test_role_without_master_fails_with_reset_message(conn):
    # マスター管理者（role = 'master'）を入れられない、以前の users テーブルのふりをする。
    # NOT VALID にして、すでにある master の行は確かめさせない（ロールバックされるので元に戻る）
    conn.execute(text("ALTER TABLE users DROP CONSTRAINT users_role_check"))
    conn.execute(text(
        "ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('admin', 'user')) NOT VALID"
    ))
    with pytest.raises(RuntimeError, match="make reset"):
        check_schema(conn)


def test_master_role_can_be_stored(conn):
    conn.execute(text("INSERT INTO users (login_id, name, role) VALUES ('unit-master', 'マスター', 'master')"))
    with pytest.raises(IntegrityError):
        conn.execute(text("INSERT INTO users (login_id, name, role) VALUES ('unit-bad', '不正', 'owner')"))


def test_missing_settings_table_fails_with_reset_message(conn):
    # 詳細設定のテーブルがない、以前のデータベースのふりをする（ロールバックされるので元に戻る）
    conn.execute(text("DROP TABLE app_settings"))
    with pytest.raises(RuntimeError, match="make reset"):
        check_schema(conn)


def test_settings_have_exactly_one_row_with_default_rules(conn):
    conn.execute(text("UPDATE app_settings SET reject_past_unavailable = DEFAULT, reject_overlapping_unavailable = DEFAULT, "
                      "reject_overlapping_application = DEFAULT, allow_withdrawal = DEFAULT"))
    rows = conn.execute(text("SELECT * FROM app_settings")).all()
    assert len(rows) == 1
    # 断るルールの初期値はオフ。辞退は初期値で受け付ける
    assert not rows[0].reject_past_unavailable and not rows[0].reject_overlapping_unavailable
    assert not rows[0].reject_overlapping_application
    assert rows[0].allow_withdrawal
    with pytest.raises(IntegrityError):
        conn.execute(text("INSERT INTO app_settings (id) VALUES (2)"))


@pytest.mark.parametrize("column", ["start_dt", "end_dt"])
def test_nullable_raffle_dates_fail_with_reset_message(conn, column):
    # 抽選の受付の開始・終了日時を空にできた、以前の raffle テーブルのふりをする
    conn.execute(text(f"ALTER TABLE raffle ALTER COLUMN {column} DROP NOT NULL"))
    with pytest.raises(RuntimeError, match="make reset"):
        check_schema(conn)


def test_status_without_check_fails_with_reset_message(conn):
    # assignment.status に何でも入れられた、以前の assignment テーブルのふりをする
    conn.execute(text("ALTER TABLE assignment DROP CONSTRAINT assignment_status_check"))
    with pytest.raises(RuntimeError, match="make reset"):
        check_schema(conn)


def test_status_without_disqualified_fails_with_reset_message(conn):
    # Disqualified を入れられない、以前の assignment テーブルのふりをする（NOT VALID で、今の行は確かめさせない）
    conn.execute(text("ALTER TABLE assignment DROP CONSTRAINT assignment_status_check"))
    conn.execute(text("ALTER TABLE assignment ADD CONSTRAINT assignment_status_check CHECK "
                      "(status IN ('Applied', 'Selected', 'Rejected', 'Completed', 'Withdrawn')) NOT VALID"))
    with pytest.raises(RuntimeError, match="make reset"):
        check_schema(conn)


def test_missing_time_capsule_table_fails_with_reset_message(conn):
    conn.execute(text("DROP TABLE deadline_time_capsule"))
    with pytest.raises(RuntimeError, match="make reset"):
        check_schema(conn)


# --- デモ用の時計 ---

def test_missing_demo_clock_table_fails_with_reset_message(conn):
    conn.execute(text("DROP TABLE demo_clock"))
    with pytest.raises(RuntimeError, match="make reset"):
        check_schema(conn)


def test_missing_app_now_fails_with_reset_message(conn):
    # log.log_dt の初期値が app_now() を使っているので、CASCADE で初期値ごと消す（ロールバックされる）
    conn.execute(text("DROP FUNCTION app_now() CASCADE"))
    with pytest.raises(RuntimeError, match="make reset"):
        check_schema(conn)


def test_demo_clock_has_exactly_one_row_starting_at_zero(conn):
    conn.execute(text("UPDATE demo_clock SET offset_interval = DEFAULT"))
    rows = conn.execute(text("SELECT * FROM demo_clock")).all()
    assert len(rows) == 1 and rows[0].offset_interval == timedelta(0)
    with pytest.raises(IntegrityError):
        conn.execute(text("INSERT INTO demo_clock (id) VALUES (2)"))


def test_app_now_adds_the_demo_clock_offset(conn):
    # 同じトランザクションの中では LOCALTIMESTAMP は変わらないので、ちょうどの差で比べられる
    assert conn.execute(text("SELECT app_now() = LOCALTIMESTAMP")).scalar()
    conn.execute(text("UPDATE demo_clock SET offset_interval = '3 days 2 hours'"))
    assert conn.execute(text("SELECT app_now() - LOCALTIMESTAMP")).scalar() == timedelta(days=3, hours=2)


# --- 抽選まわりの制約 ---

DRAND_CHAIN = "8990e7a9aaed2ffed73dbd7092123d6f289930540d7651336225dc172e51b2ce"
# drand の default チェーンのラウンド 1000000 の実際の値（https://api.drand.sh/{DRAND_CHAIN}/public/1000000）
DRAND_ROUND = {
    "randomness": "a26ba4d229c666f52a06f1a9be1278dcc7a80dbc1dd2004a1ae7b63cb79fd37e",
    "signature": "87e355169c4410a8ad6d3e7f5094b2122932c1062f603e6628aba2e4cb54f46c3bf1083c3537cd3b99e8296784f46fb4"
                 "0e090961cf9634f02c7dc2a96b69fc3c03735bc419962780a71245b72f81882cf6bb9c961bcf32da5624993bb747c9e5",
    "previous_signature": "86bbc40c9d9347568967add4ddf6e351aff604352a7e1eec9b20dea4ca531ed6c7d38de9956ffc3bb5a7fabe28b3a36b"
                          "069c8113bd9824135c3bff9b03359476f6b03beec179d4aeff456f4d34bbf702b9af78c3bb44e1892ace8e581bf4afa9",
}


@pytest.fixture
def raffle_rows(conn):
    """応募を 1 件入れられるだけの行を作り、その ID を返す"""
    def insert(sql, **params):
        return conn.execute(text(sql + " RETURNING id"), params).scalar()
    user = insert("INSERT INTO users (login_id, name) VALUES ('unit-applicant', '応募者')")
    task_type = insert("INSERT INTO task_type (name, points) VALUES ('unit-task', 1)")
    period = insert("INSERT INTO period (name, start_dt, end_dt) VALUES ('unit', '2030-01-01', '2030-01-08')")
    raffle = insert("INSERT INTO raffle (period_id, start_dt, end_dt) VALUES (:p, '2030-01-01', '2030-01-04')", p=period)
    task_set = insert(
        "INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt) "
        "VALUES (:t, :p, 1, '2030-01-10 09:00', '2030-01-10 10:00')", t=task_type, p=period)
    return {"user": user, "raffle": raffle, "task_set": task_set}


def apply(conn, rows, raffle_id):
    conn.execute(
        text("INSERT INTO assignment (user_id, task_set_id, raffle_id, status) VALUES (:u, :t, :r, 'Applied')"),
        {"u": rows["user"], "t": rows["task_set"], "r": raffle_id},
    )


def test_same_raffle_application_cannot_be_duplicated(conn, raffle_rows):
    apply(conn, raffle_rows, raffle_rows["raffle"])
    with pytest.raises(IntegrityError):
        apply(conn, raffle_rows, raffle_rows["raffle"])


def test_forced_assignment_cannot_be_duplicated(conn, raffle_rows):
    # 強制割り当て（raffle_id が NULL）も、同じ人に同じ task_set は 1 行だけ
    apply(conn, raffle_rows, None)
    with pytest.raises(IntegrityError):
        apply(conn, raffle_rows, None)


def insert_rand_source(conn, randomness=None, signature=None, previous_signature=None, chain_hash=DRAND_CHAIN,
                       is_demo=False):
    return conn.execute(
        text("INSERT INTO rand_source (chain_hash, round_number, avail_dt, randomness, signature, previous_signature, "
             "is_demo) VALUES (:c, 1000000, '2030-01-04 00:00:30', :r, :s, :p, :d) RETURNING id"),
        {"c": chain_hash, "r": randomness, "s": signature, "p": previous_signature, "d": is_demo},
    ).scalar()


@pytest.mark.parametrize("column", ["start_dt", "end_dt"])
def test_raffle_dates_are_required(conn, raffle_rows, column):
    period = conn.execute(text("SELECT period_id FROM raffle WHERE id = :id"), {"id": raffle_rows["raffle"]}).scalar()
    other = "end_dt" if column == "start_dt" else "start_dt"
    with pytest.raises(IntegrityError):
        conn.execute(text(f"INSERT INTO raffle (period_id, {other}) VALUES (:p, '2030-01-05')"), {"p": period})


def test_rand_source_accepts_drand_values(conn):
    insert_rand_source(conn)  # ラウンドだけ決めて、乱数はまだ取得していない
    insert_rand_source(conn, **DRAND_ROUND)


@pytest.mark.parametrize("values", [
    {**DRAND_ROUND, "randomness": "0" * 64},                  # 署名の SHA-256 と違う
    {**DRAND_ROUND, "randomness": DRAND_ROUND["randomness"][:63]},  # 64 文字ではない
    {**DRAND_ROUND, "randomness": DRAND_ROUND["randomness"].upper()},  # 大文字
    {**DRAND_ROUND, "previous_signature": "xy"},              # 16 進数ではない
    {**DRAND_ROUND, "signature": None},                       # 署名だけない
    {**DRAND_ROUND, "previous_signature": None},              # 前の署名だけない
    {"randomness": DRAND_ROUND["randomness"]},                # 乱数しかない
    {"chain_hash": "not-a-hash"},
])
def test_rand_source_rejects_bad_values(conn, values):
    with pytest.raises(IntegrityError):
        insert_rand_source(conn, **values)


def test_rand_source_is_not_demo_unless_marked(conn):
    source = insert_rand_source(conn)
    assert conn.execute(text("SELECT is_demo FROM rand_source WHERE id = :id"), {"id": source}).scalar() is False


def test_demo_rand_source_must_have_its_values(conn):
    # デモ用の乱数は、作ったときに値もすべて入れる（値のない「デモ用」の行は作れない）
    insert_rand_source(conn, **DRAND_ROUND, is_demo=True)
    with pytest.raises(IntegrityError):
        insert_rand_source(conn, is_demo=True)


# --- 時間が来たら動く処理の「終わった」印 ---

@pytest.mark.parametrize("table, column", [("raffle", "drawn_dt"), ("period", "forced_dt")])
def test_done_marker_starts_empty_and_needs_a_rand_source(conn, raffle_rows, table, column):
    """抽選の結果（drawn_dt）と期間の終わりの処理（forced_dt）は、まだなら NULL。乱数がないと「終わった」にできない"""
    row = raffle_rows["raffle"] if table == "raffle" else conn.execute(
        text("SELECT period_id FROM raffle WHERE id = :id"), {"id": raffle_rows["raffle"]}).scalar()
    assert conn.execute(text(f"SELECT {column} FROM {table} WHERE id = :id"), {"id": row}).scalar() is None
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(text(f"UPDATE {table} SET {column} = '2030-01-08' WHERE id = :id"), {"id": row})
    conn.execute(text(f"UPDATE {table} SET rand_source_id = :s, {column} = '2030-01-08' WHERE id = :id"),
                 {"s": insert_rand_source(conn), "id": row})


def test_status_accepts_disqualified_but_not_other_values(conn, raffle_rows):
    conn.execute(text("INSERT INTO assignment (user_id, task_set_id, raffle_id, status) VALUES (:u, :t, :r, 'Disqualified')"),
                 {"u": raffle_rows["user"], "t": raffle_rows["task_set"], "r": raffle_rows["raffle"]})
    with pytest.raises(IntegrityError):
        conn.execute(text("INSERT INTO assignment (user_id, task_set_id, status) VALUES (:u, :t, 'Skipped')"),
                     {"u": raffle_rows["user"], "t": raffle_rows["task_set"]})
