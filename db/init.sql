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
    is_active BOOLEAN NOT NULL DEFAULT true,
    -- 最後にログインした日時。一度もログインしていなければ NULL
    last_login_dt TIMESTAMP
);

-- ログインセッション。トークンはブラウザーの Cookie に置き、DB にはそのハッシュだけを保存する
CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_dt TIMESTAMP NOT NULL DEFAULT LOCALTIMESTAMP,
    expires_dt TIMESTAMP NOT NULL,
    -- このセッションでログインする前の、最後のログイン日時（画面の「前回のログイン」）。初めてなら NULL
    previous_login_dt TIMESTAMP
);

-- 管理者が「詳細設定」で変更できる設定。行は id = 1 の 1 行だけ
CREATE TABLE app_settings (
    id INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    -- 非番の日程: 一部でも過去にかかる日程の登録・変更・削除を断る（初期値はオフ）
    reject_past_unavailable BOOLEAN NOT NULL DEFAULT false,
    -- 非番の日程: 同じユーザーの登録済みの日程と期間が重なる登録・変更を断る（初期値はオフ）
    reject_overlapping_unavailable BOOLEAN NOT NULL DEFAULT false
);
INSERT INTO app_settings (id) VALUES (1);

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
