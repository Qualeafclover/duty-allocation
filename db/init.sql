-- テーブルの関係と、割り当て・抽選の流れは docs/database.md を見てください。
--
-- 日時はすべてタイムゾーンなしの日本時間で保存する（例: 2026-12-01 09:00:00）。
-- 現在時刻は now() ではなく app_now() を使う（下の demo_clock を見てください）。
-- ログインのセッションの期限だけは、実際の時刻の LOCALTIMESTAMP を使う
-- （docker-compose.yml でデータベースを Asia/Tokyo にしているので、どちらも日本時間）
-- start_dt〜end_dt の期間は、start_dt を含み end_dt を含まない（9:00〜12:00 と 12:00〜15:00 は重ならない）

-- ユーザー（一般ユーザー、管理者、マスター管理者）
CREATE TABLE users (
    id SERIAL PRIMARY KEY,
    login_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    -- master: 管理者を管理するマスター管理者、admin: 管理者、user: 一般ユーザー
    role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('master', 'admin', 'user')),
    -- argon2 のハッシュ。NULL のユーザーはログインできない
    password_hash TEXT,
    -- 確定したポイント。任務が完了したときに加算する。管理者が調整することもある。
    -- 当選したがまだ完了していない任務のポイントは、ここには入れず assignment から計算する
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
    reject_overlapping_unavailable BOOLEAN NOT NULL DEFAULT false,
    -- 任務の応募: 応募中・担当の任務と時間が重なる任務への応募を断る（初期値はオン）。
    -- オフにしても、担当が決まっている（Selected の）任務と重なるものには応募できない
    reject_overlapping_application BOOLEAN NOT NULL DEFAULT true
);
INSERT INTO app_settings (id) VALUES (1);

-- デモ用の時計（`make up DEMO=1` のときだけ変えられる）で、アプリの時刻を実際の時刻からずらす時間。
-- 行は id = 1 の 1 行だけ。DEMO=1 なしで起動すると、バックエンドが 0 に戻す
CREATE TABLE demo_clock (
    id INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    offset_interval INTERVAL NOT NULL DEFAULT '0'
);
INSERT INTO demo_clock (id) VALUES (1);

-- アプリの現在時刻（日本時間）。抽選の受付、期間が始まったか、非番の日程が過去か などは、すべてこれで決める。
-- ふだんは LOCALTIMESTAMP と同じ
CREATE FUNCTION app_now() RETURNS TIMESTAMP LANGUAGE sql STABLE
    AS $$ SELECT LOCALTIMESTAMP + offset_interval FROM demo_clock WHERE id = 1 $$;

-- drand（https://docs.drand.love）から取得する乱数。抽選（raffle）1 回につき 1 行と、
-- 期間（period）の強制割り当てのタイブレークに 1 行使う。
-- どのラウンドを使うかは、抽選・期間を作るときに決めておく（あとから都合のよいラウンドを選べないように）
CREATE TABLE rand_source (
    id SERIAL PRIMARY KEY,
    -- drand のチェーンのハッシュ（16 進数 64 文字）。30 秒ごとの default チェーンは 8990e7a9…
    chain_hash TEXT NOT NULL CHECK (chain_hash ~ '^[0-9a-f]{64}$'),
    -- 使うラウンドの番号
    round_number BIGINT NOT NULL CHECK (round_number >= 1),
    -- そのラウンドの乱数が公開される日時（日本時間）。
    -- チェーンの genesis_time（UTC の UNIX 時刻）+ (round_number - 1) × period 秒 から計算できる
    avail_dt TIMESTAMP NOT NULL,
    -- 取得した乱数（32 バイトを 16 進数 64 文字で）。取得するまでは NULL
    randomness TEXT CHECK (randomness ~ '^[0-9a-f]{64}$'),
    -- 乱数の元になった署名（16 進数。default チェーンなら 192 文字）。drand の公開鍵で検証できる
    signature TEXT CHECK (signature ~ '^([0-9a-f]{2})+$'),
    -- 1 つ前のラウンドの署名。default チェーンでは、署名の検証に使う
    -- （署名されたメッセージは sha256(previous_signature + ラウンドの番号の 8 バイト)）
    previous_signature TEXT CHECK (previous_signature ~ '^([0-9a-f]{2})+$'),
    -- 乱数・署名・前の署名は、すべて取得済みか、すべてまだか
    CHECK ((randomness IS NULL) = (signature IS NULL) AND (signature IS NULL) = (previous_signature IS NULL)),
    -- 乱数は署名の SHA-256。違う値は保存できない（署名そのものの検証は、取得するときにバックエンドで行う）
    CHECK (randomness = encode(sha256(decode(signature, 'hex')), 'hex'))
);

-- 任務の種類（例: トイレ掃除）
CREATE TABLE task_type (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    -- 完了したときにもらえるポイント
    points INTEGER NOT NULL CHECK (points >= 1),
    -- 削除の代わりに無効にする
    is_active BOOLEAN NOT NULL DEFAULT true
);

-- 申し込みの期間。中に抽選（raffle）がある（なくてもよい。なければ、期間終了後にすべての枠を可能な限り強制的に割り当てる）。
-- task_set は期間が終わったあとに始まる
CREATE TABLE period (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    -- 申し込みの期間。この間は辞退できる。end_dt のあと（最後の抽選の結果が出てから）、埋まらなかった枠を可能な限り強制的に割り当てる
    start_dt TIMESTAMP NOT NULL,
    end_dt TIMESTAMP NOT NULL,
    -- 期間終了後に、埋まらなかった枠を強制的に割り当てるときのタイブレークに使う乱数
    rand_source_id INTEGER REFERENCES rand_source(id)
);

-- 抽選。期間の中に何回あるかは管理者が決める（0 回でもよい）。同じ期間の抽選どうしは重ならない
CREATE TABLE raffle (
    id SERIAL PRIMARY KEY,
    period_id INTEGER NOT NULL REFERENCES period(id),
    -- 応募を受け付ける期間。end_dt のあと、rand_source の乱数で、この抽選のすべての task_set の当選者を決める
    start_dt TIMESTAMP NOT NULL,
    end_dt TIMESTAMP NOT NULL,
    -- 当選者を決める乱数。使う drand のラウンドは、抽選を作るときに自動で決める（end_dt のあとに最初に公開されるラウンド）
    rand_source_id INTEGER REFERENCES rand_source(id)
);

-- 具体的な 1 件の任務（例: 12/8 9:00〜10:00 のトイレ掃除、3 人）。期間（period）で申し込みを受け付ける。
-- 抽選の回数とは関係なく、1 つの task_set の枠が、いくつかの抽選に分けて埋まることもある
CREATE TABLE task_set (
    id SERIAL PRIMARY KEY,
    task_type_id INTEGER NOT NULL REFERENCES task_type(id),
    -- 申し込みを受け付ける期間
    period_id INTEGER NOT NULL REFERENCES period(id),
    -- 必要な人数
    manpower_need INTEGER NOT NULL,
    -- 任務を行う時間帯。期間（period）が終わったあとに始まる。終わったら、システムが自動で完了にする
    start_dt TIMESTAMP NOT NULL,
    end_dt TIMESTAMP NOT NULL
);

-- ユーザーと task_set の組（応募・当選・完了など）。抽選のたびに応募し直すので、抽選ごとに 1 行
CREATE TABLE assignment (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    task_set_id INTEGER NOT NULL REFERENCES task_set(id),
    -- どの抽選への応募か。期間の終わりの強制割り当てで作った行は NULL
    raffle_id INTEGER REFERENCES raffle(id),
    -- Applied: 応募した（抽選の前）、Selected: 当選した・強制的に割り当てられた、Rejected: 落選した、
    -- Completed: 完了した、Withdrawn: 辞退した（withdrawn_dt も入れる）
    status TEXT NOT NULL CHECK (status IN ('Applied', 'Selected', 'Rejected', 'Completed', 'Withdrawn')),
    -- 辞退した日時。辞退していなければ NULL。抽選の end_dt より前なら、その抽選の応募者に含めない
    -- （status だけでは、抽選の前に辞退したのか、当選したあとに辞退したのかが分からないため）
    withdrawn_dt TIMESTAMP,
    -- 同じ抽選に同じ task_set へ 2 回応募できない。強制割り当て（raffle_id が NULL）も 1 人 1 行
    UNIQUE NULLS NOT DISTINCT (user_id, task_set_id, raffle_id)
);

-- 期間の締め切り時点の、有効な一般ユーザー全員のポイント（強制割り当てに使う）。
-- ポイントはあとから変わるので、強制割り当てを誰でも確かめられるように、その時点の値を残す
CREATE TABLE deadline_time_capsule (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    period_id INTEGER NOT NULL REFERENCES period(id),
    -- 締め切り時点の users.task_points
    points INTEGER NOT NULL,
    -- 当選したがまだ完了していない任務のポイントの合計（assignment から計算した値）
    pending_points INTEGER NOT NULL,
    UNIQUE (user_id, period_id)
);

-- ユーザーの非番の日時（マイページの「非番日時登録」）。この時間帯と重なる task_set には応募できない
CREATE TABLE unavailable (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    -- 終日の非番は、その日の 0:00〜次の日の 0:00 として保存する（画面では 23:59 までと表示する）
    start_dt TIMESTAMP NOT NULL,
    end_dt TIMESTAMP NOT NULL,
    -- 公開メモ（ほかのメンバーにも見える）。500 文字まで
    details TEXT
);

-- 記録（未実装）。ユーザーと管理者が見るためのもので、抽選などの処理には使わない。
-- ポイント調整の理由なども、ここに保存する予定
CREATE TABLE log (
    id SERIAL PRIMARY KEY,
    event_name TEXT NOT NULL,
    log_dt TIMESTAMP NOT NULL DEFAULT app_now(),
    -- この日時から公開する（予定）
    reveal_dt TIMESTAMP,
    details TEXT
);

-- サンプルユーザーは、パスワードをハッシュ化する必要があるため、
-- バックエンドの起動時に作成する（backend/app/seed.py）
