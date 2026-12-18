-- symptom_logs に地域の列を足す（areas を指す。市区町村まで）。天気は、この地域と記録の時刻で取る
-- 新しい DB では初回起動時に自動で流れる。既存の DB には、バックアップを取ってから手で1回流す（README 参照）
-- 既存の行は users の地域の列で埋める（NULL の人の行は NULL のまま）

ALTER TABLE symptom_logs ADD COLUMN IF NOT EXISTS area_id bigint REFERENCES areas (id);
UPDATE symptom_logs s SET area_id = u.area_id FROM users u WHERE u.id = s.user_id AND s.area_id IS NULL;  -- 流し直しても、出先の記録を書き換えない

-- 分析用ビューに場所の名前を足す（CREATE OR REPLACE VIEW は列を最後に足すことしかできないので、いちばん後ろに置く）
CREATE OR REPLACE VIEW symptom_with_weather AS
SELECT
    s.id,
    s.recorded_at,
    s.symptoms,
    s.severity,
    s.note,
    s.medication_status,
    s.medicine_name,
    w.weather_text,
    w.weather_code,
    w.temperature,
    w.humidity,
    w.wind_speed,
    w.wind_direction,
    (ARRAY['北','北北東','北東','東北東','東','東南東','南東','南南東',
           '南','南南西','南西','西南西','西','西北西','北西','北北西'])
        [((round(w.wind_direction / 22.5)::int % 16) + 1)] AS wind_dir_16,
    w.pressure,
    w.pm2_5,
    w.pm10,
    w.pollen,
    w.source,
    (SELECT jsonb_object_agg(i.symptom, i.level) FROM symptom_items i WHERE i.symptom_log_id = s.id) AS levels,
    (SELECT max(i.level) FROM symptom_items i WHERE i.symptom_log_id = s.id) AS max_level,
    s.user_id,
    s.area_id,
    a.name AS place
FROM symptom_logs s
LEFT JOIN weather_snapshots w ON w.symptom_log_id = s.id
LEFT JOIN areas a ON a.id = s.area_id;
