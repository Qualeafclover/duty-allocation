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


def test_settings_have_exactly_one_row_with_rules_off_by_default(conn):
    conn.execute(text("UPDATE app_settings SET reject_past_unavailable = DEFAULT, reject_overlapping_unavailable = DEFAULT"))
    rows = conn.execute(text("SELECT * FROM app_settings")).all()
    assert len(rows) == 1
    assert not rows[0].reject_past_unavailable and not rows[0].reject_overlapping_unavailable
    with pytest.raises(IntegrityError):
        conn.execute(text("INSERT INTO app_settings (id) VALUES (2)"))
