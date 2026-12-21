-- 黄砂（大気中の砂ぼこり。μg/m³、Open-Meteo Air Quality API の dust）を、PM2.5 と並べて記録する
-- 新しい DB では初回起動時に自動で流れる。既存の DB には、バックアップを取ってから手で1回流す（README 参照）
--   db_init --apply 012_dust.sql
-- 今までの記録の黄砂は空のまま（取り直さない）

ALTER TABLE weather_snapshots ADD COLUMN IF NOT EXISTS dust numeric(7,1);  -- μg/m³（記録した時刻）
ALTER TABLE hourly_weather    ADD COLUMN IF NOT EXISTS dust numeric(7,1);  -- μg/m³
ALTER TABLE daily_weather     ADD COLUMN IF NOT EXISTS dust_mean numeric(7,1),  -- μg/m³（hourly の平均）
                              ADD COLUMN IF NOT EXISTS at7_dust  numeric(7,1);  -- μg/m³（朝7時）

-- 分析用ビューに黄砂を足す（CREATE OR REPLACE VIEW は列を最後に足すことしかできないので、いちばん後ろに置く）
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
    a.name AS place,
    w.dust
FROM symptom_logs s
LEFT JOIN weather_snapshots w ON w.symptom_log_id = s.id
LEFT JOIN areas a ON a.id = s.area_id;
