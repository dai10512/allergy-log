-- 症状の段階を、数字（smallint 0〜2）から ENUM の3段階＋値なし（NULL）にする
--   なし < 少しある < つらい（none < mild < severe の順で大小がつくので、max() が効く）
--   NULL（値なし）は「薬のあとなどで、その症状が分からない・参考にならない」。「なし」とは別物。集計・グラフ・分析では数えない
-- 新しい DB では初回起動時に自動で流れる。既存の DB には、バックアップを取ってから手で1回流す（README 参照）
--   db_init --migrate（1つの取引で流れる。012 のあとに流しても、ビューの dust は末尾で足し直す）
-- level に依存する分析用ビュー symptom_with_weather（008 の定義）は、いったん消して、同じ中身で作り直す

DROP VIEW symptom_with_weather;

CREATE TYPE symptom_level AS ENUM ('none', 'mild', 'severe');

ALTER TABLE symptom_items DROP CONSTRAINT IF EXISTS symptom_items_level_check;  -- 002 の CHECK (level BETWEEN 0 AND 2)
ALTER TABLE symptom_items ALTER COLUMN level DROP NOT NULL;
ALTER TABLE symptom_items ALTER COLUMN level TYPE symptom_level
    USING (CASE level WHEN 0 THEN 'none' WHEN 1 THEN 'mild' WHEN 2 THEN 'severe' END)::symptom_level;

COMMENT ON COLUMN symptom_items.level IS 'none=なし mild=少しある severe=つらい。NULL=値なし（分からない・参考にならない。なしとは別物）';

-- 008 の定義と同じ。levels は症状ごとの段階（値なしは JSON の null）、max_level は NULL を除いたいちばん重い段階（全部 NULL なら NULL）
CREATE VIEW symptom_with_weather AS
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

-- 012（黄砂）のあとに流したとき（順序が入れ替わったとき）は、上で消えた dust 列を、012 の定義と同じく最後に足し直す
-- 012 より前に流すとき（ふつうの順・docker の初回起動）は weather_snapshots に dust がないので、何もしない
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_attribute
               WHERE attrelid = 'weather_snapshots'::regclass AND attname = 'dust' AND attnum > 0 AND NOT attisdropped) THEN
        EXECUTE $view$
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
LEFT JOIN areas a ON a.id = s.area_id
$view$;
    END IF;
END
$$;
