-- 抽選テスト用データ（開発DBに直接投入。テーブル構造は変更しない）
-- 期間は [start_dt, end_dt) の半開区間として扱う。日時はタイムゾーンなしの日本時間
-- alice・bob・carol はバックエンド起動時に作られるサンプルユーザー（SEED_SAMPLE_USERS）を使う
--
-- 投入: docker compose exec -T db psql -U duty -d duty < scripts/test_raffle/test_data.sql
BEGIN;

-- テスト用ユーザー（password_hash が NULL なのでログインはできない）
INSERT INTO users (login_id, name, role, task_points) VALUES
    ('test_dave',  'Dave',  'user', 2),
    ('test_eve',   'Eve',   'user', 0),
    ('test_frank', 'Frank', 'user', 1),
    ('test_grace', 'Grace', 'user', 4),
    ('test_heidi', 'Heidi', 'user', 0);

INSERT INTO task_type (name, points) VALUES ('テスト_掃除当番', 2);

-- 受付期間 12/7〜12/14 の中の3回
INSERT INTO period (name, start_dt, end_dt) VALUES
    ('テスト_第1回', '2026-12-07 00:00', '2026-12-09 00:00'),
    ('テスト_第2回', '2026-12-09 00:00', '2026-12-12 00:00'),
    ('テスト_第3回', '2026-12-12 00:00', '2026-12-15 00:00');

-- 案1: 1回分 = task_set 1行。受付期間は3行とも 12/7〜12/14
INSERT INTO task_set (task_type_id, period_id, manpower_need, start_dt, end_dt)
SELECT tt.id, p.id, 2, '2026-12-07 00:00', '2026-12-15 00:00'
FROM task_type tt, period p
WHERE tt.name = 'テスト_掃除当番' AND p.name LIKE 'テスト_第%回'
ORDER BY p.start_dt;

-- 応募（回ごと）。status は仮に 'applied'
INSERT INTO assignment (user_id, task_set_id, status)
SELECT u.id, ts.id, 'applied'
FROM (VALUES
    ('テスト_第1回', 'alice'), ('テスト_第1回', 'bob'),   ('テスト_第1回', 'carol'),
    ('テスト_第1回', 'test_eve'), ('テスト_第1回', 'test_frank'), ('テスト_第1回', 'test_grace'),
    ('テスト_第2回', 'alice'), ('テスト_第2回', 'bob'),   ('テスト_第2回', 'carol'),
    ('テスト_第2回', 'test_dave'), ('テスト_第2回', 'test_eve'), ('テスト_第2回', 'test_heidi'),
    ('テスト_第3回', 'alice'), ('テスト_第3回', 'bob'),   ('テスト_第3回', 'carol'),
    ('テスト_第3回', 'test_dave'), ('テスト_第3回', 'test_grace'), ('テスト_第3回', 'test_heidi')
) AS a(period_name, login_id)
JOIN users u ON u.login_id = a.login_id
JOIN period p ON p.name = a.period_name
JOIN task_set ts ON ts.period_id = p.id;

-- 都合の悪い期間
INSERT INTO unavailable (user_id, start_dt, end_dt, details)
SELECT u.id, x.s::timestamp, x.e::timestamp, x.d
FROM (VALUES
    ('carol',      '2026-12-07 09:00', '2026-12-08 18:00', 'テスト_第1回と重なる'),
    ('test_heidi', '2026-12-10 00:00', '2026-12-11 00:00', 'テスト_第2回と重なる'),
    ('test_dave',  '2026-12-20 00:00', '2026-12-21 00:00', 'テスト_どの回とも重ならない')
) AS x(login_id, s, e, d)
JOIN users u ON u.login_id = x.login_id;

COMMIT;
