-- 日時はすべてタイムゾーンなしの日本時間で保存する（例: 2026-12-01 09:00:00）。
-- 現在時刻は now() ではなく LOCALTIMESTAMP を使う（docker-compose.yml でデータベースを Asia/Tokyo にしている）

CREATE TABLE users (
    id SERIAL PRIMARY KEY,
    login_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    -- master: 管理者を管理するマスター管理者、admin: 管理者、user: 一般ユーザー
    role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('master', 'admin', 'user')),
    -- argon2 のハッシュ。NULL のユーザーはログインできない
    password_hash TEXT,
    task_points INTEGER NOT NULL DEFAULT 0,
    -- 削除の代わりに無効にする。無効のユーザーはログインできない
    is_active BOOLEAN NOT NULL DEFAULT true
);

-- ログインセッション。トークンはブラウザーの Cookie に置き、DB にはそのハッシュだけを保存する
CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_dt TIMESTAMP NOT NULL DEFAULT LOCALTIMESTAMP,
    expires_dt TIMESTAMP NOT NULL
);

CREATE TABLE rand_source (
    id SERIAL PRIMARY KEY,
    avail_dt TIMESTAMP,
    rand_val TEXT
);

CREATE TABLE task_type (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    points INTEGER NOT NULL CHECK (points >= 1),
    -- 削除の代わりに無効にする
    is_active BOOLEAN NOT NULL DEFAULT true
);

CREATE TABLE period (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    start_dt TIMESTAMP NOT NULL,
    end_dt TIMESTAMP NOT NULL
);

CREATE TABLE raffle (
    id SERIAL PRIMARY KEY,
    period_id INTEGER NOT NULL REFERENCES period(id),
    start_dt TIMESTAMP,
    end_dt TIMESTAMP,
    rand_source_id INTEGER REFERENCES rand_source(id)
);

CREATE TABLE task_set (
    id SERIAL PRIMARY KEY,
    task_type_id INTEGER NOT NULL REFERENCES task_type(id),
    period_id INTEGER NOT NULL REFERENCES period(id),
    manpower_need INTEGER NOT NULL,
    start_dt TIMESTAMP NOT NULL,
    end_dt TIMESTAMP NOT NULL
);

CREATE TABLE assignment (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    task_set_id INTEGER NOT NULL REFERENCES task_set(id),
    status TEXT NOT NULL
);

CREATE TABLE unavailable (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    start_dt TIMESTAMP NOT NULL,
    end_dt TIMESTAMP NOT NULL,
    details TEXT
);

CREATE TABLE log (
    id SERIAL PRIMARY KEY,
    event_name TEXT NOT NULL,
    log_dt TIMESTAMP NOT NULL DEFAULT LOCALTIMESTAMP,
    reveal_dt TIMESTAMP,
    details TEXT
);

-- サンプルユーザーは、パスワードをハッシュ化する必要があるため、
-- バックエンドの起動時に作成する（backend/app/seed.py）
