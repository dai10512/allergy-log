-- 動作確認：1件入れて読み、最後に消す（トランザクションごと取り消すので本番データは残らない）
BEGIN;

WITH s AS (
    INSERT INTO symptom_logs (recorded_at, symptoms, severity, note, medication_status)
    VALUES ('2026-12-17 09:00+09', ARRAY['くしゃみ','鼻水'], 3, 'テスト用', 'before')
    RETURNING id
)
INSERT INTO weather_snapshots
    (symptom_log_id, latitude, longitude, observed_at, weather_text, weather_code, temperature, humidity,
     wind_speed, wind_direction, pressure, pm2_5, pm10, pollen, source)
SELECT id, 0.000, 0.000, '2026-12-17 09:00+09', '晴れ', 1, 21.4, 68, 4.2, 30, 1018.3, 12.5, 20.1,
       '{"grass": 1, "tree": 0, "weed": 0}', 'test'
FROM s;

INSERT INTO symptom_items (symptom_log_id, symptom, level)
SELECT id, '目のかゆみ', 2 FROM symptom_logs WHERE note = 'テスト用';

SELECT id, recorded_at, levels, max_level, medication_status, weather_text, humidity,
       wind_speed, wind_direction, wind_dir_16, pm2_5, pollen
FROM symptom_with_weather;

ROLLBACK;

SELECT count(*) AS rows_after_rollback FROM symptom_logs;
