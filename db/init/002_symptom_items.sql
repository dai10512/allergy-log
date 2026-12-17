-- 症状ごとの3段階（0=なし, 1=ちょっと, 2=ひどい）
-- 1回の記録（symptom_logs）に、目のかゆみ・鼻づまりなどを1行ずつ持つ
-- 新しい DB では初回起動時に自動で流れる。既存の DB には手で1回流す（README 参照）

CREATE TABLE symptom_items (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    symptom_log_id  bigint   NOT NULL REFERENCES symptom_logs (id) ON DELETE CASCADE,
    symptom         text     NOT NULL,                              -- 例: 目のかゆみ, 鼻づまり
    level           smallint NOT NULL CHECK (level BETWEEN 0 AND 2), -- 0=なし 1=ちょっと 2=ひどい
    UNIQUE (symptom_log_id, symptom)
);

CREATE INDEX symptom_items_symptom_idx ON symptom_items (symptom, level);

-- 全体の重さ（1〜5）は任意にする。これからは symptom_items の3段階を主に使う
ALTER TABLE symptom_logs ALTER COLUMN severity DROP NOT NULL;

-- 分析用ビューに、症状ごとの段階（jsonb）と、その記録でいちばん重い段階を足す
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
    (SELECT max(i.level) FROM symptom_items i WHERE i.symptom_log_id = s.id) AS max_level
FROM symptom_logs s
LEFT JOIN weather_snapshots w ON w.symptom_log_id = s.id;
