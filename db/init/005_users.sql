-- 使う人（users）を作り、症状の記録に user_id を付ける（段階3。まだ認証はない）
-- 今ある記録は、最初の1人（owner）の分として埋める
-- 新しい DB では初回起動時に自動で流れる。既存の DB には、バックアップを取ってから手で1回流す（README 参照）
--
-- 人ごとに分けるのは症状（symptom_logs）だけ。
--   symptom_items・weather_snapshots は symptom_logs の1件にぶら下がるので、たどれば人ごとに分かれる
--   daily_weather・hourly_weather は地点（.env の LOCATION_LAT・LOCATION_LON）の天気で、人に属さないので共有のまま。
--   人ごとに地点が変わるようになったら、地点の表を作り、天気の表をそちらに結び付ける

CREATE TABLE users (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL UNIQUE,      -- 見分けるための短い名前（本名・メールは入れない）
    created_at  timestamptz NOT NULL DEFAULT now()
    -- 段階4（OAuth）で、ログインの相手（IdP の subject など）を結び付ける列をここに足す
);

-- 最初の1人。今ある記録はこの人の分にする
INSERT INTO users (name) VALUES ('owner');

-- 列を足し、今ある記録を owner で埋めてから NOT NULL にする（既定値は付けない。書くときに必ず人を指定させる）
-- 人を消しても記録が黙って消えないよう、ON DELETE は付けない（記録が残っている人は消せない）
ALTER TABLE symptom_logs ADD COLUMN user_id bigint REFERENCES users (id);
UPDATE symptom_logs SET user_id = (SELECT id FROM users WHERE name = 'owner');
ALTER TABLE symptom_logs ALTER COLUMN user_id SET NOT NULL;

-- 人ごとに、時刻の順で読むため（ダッシュボード・MCP の一覧は、いつも user_id で絞る）
CREATE INDEX symptom_logs_user_recorded_at_idx ON symptom_logs (user_id, recorded_at);

-- 分析用ビューに user_id を足す。CREATE OR REPLACE VIEW は列を最後に足すことしかできないので、いちばん後ろに置く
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
    s.user_id
FROM symptom_logs s
LEFT JOIN weather_snapshots w ON w.symptom_log_id = s.id;
