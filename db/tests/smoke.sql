-- 動作確認：1件入れて読み、最後に消す（トランザクションごと取り消すので本番データは残らない）
BEGIN;

WITH s AS (
    -- user_id は必須（005_users.sql）。最初の1人（owner）の分として入れる
    INSERT INTO symptom_logs (user_id, recorded_at, symptoms, severity, note, medication_status)
    VALUES ((SELECT id FROM users WHERE name = 'owner'),
            '2026-12-17 09:00+09', ARRAY['くしゃみ','鼻水'], 3, 'テスト用', 'before')
    RETURNING id
)
INSERT INTO weather_snapshots
    (symptom_log_id, latitude, longitude, observed_at, weather_text, weather_code, temperature, humidity,
     wind_speed, wind_direction, pressure, pm2_5, pm10, pollen, source)
SELECT id, 0.000, 0.000, '2026-12-17 09:00+09', '晴れ', 1, 21.4, 68, 4.2, 30, 1018.3, 12.5, 20.1,
       '{"grass": 1, "tree": 0, "weed": 0}', 'test'
FROM s;

-- 段階は ENUM（none < mild < severe）。NULL は値なし（max は NULL を除く）
INSERT INTO symptom_items (symptom_log_id, symptom, level)
SELECT id, s, l::symptom_level
FROM symptom_logs, (VALUES ('目のかゆみ', 'severe'), ('鼻水', 'mild'), ('くしゃみ', NULL)) AS t(s, l)
WHERE note = 'テスト用';

SELECT id, user_id, recorded_at, levels, max_level, medication_status, weather_text, humidity,
       wind_speed, wind_direction, wind_dir_16, pm2_5, pollen
FROM symptom_with_weather;

-- 最大は severe、levels に値なし（null）が入ること
DO $$
DECLARE r record;
BEGIN
    SELECT levels, max_level INTO r FROM symptom_with_weather WHERE note = 'テスト用';
    IF r.max_level IS DISTINCT FROM 'severe' OR NOT (r.levels ? 'くしゃみ') OR r.levels->'くしゃみ' <> 'null'::jsonb THEN
        RAISE EXCEPTION 'level の ENUM・値なし・max_level がずれています: %', r;
    END IF;
END $$;

ROLLBACK;

SELECT count(*) AS rows_after_rollback FROM symptom_logs;

-- 風力（beaufort）の境目：ok がすべて t になること
SELECT ms, beaufort(ms) AS got, expected, beaufort(ms) IS NOT DISTINCT FROM expected AS ok
FROM (VALUES (0.2, 0::smallint), (0.3, 1::smallint), (5.5, 4::smallint), (32.7, 12::smallint),
             (NULL::numeric, NULL::smallint)) AS t(ms, expected);

-- 境目が1つでもずれていたら止める（ON_ERROR_STOP=1 で流すと失敗として分かる）
DO $$
BEGIN
    IF beaufort(0.2) <> 0 OR beaufort(0.3) <> 1 OR beaufort(5.5) <> 4 OR beaufort(32.7) <> 12
       OR beaufort(NULL) IS NOT NULL THEN
        RAISE EXCEPTION 'beaufort の境目がずれています';
    END IF;
END $$;
