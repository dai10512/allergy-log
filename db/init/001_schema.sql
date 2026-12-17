-- アレルギー・花粉の症状記録：初期スキーマ
-- docker compose の初回起動時（ボリュームが空のとき）に自動で実行される

-- 症状の記録（Claude に話しかけた内容を1件ずつ入れる）
CREATE TABLE symptom_logs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    recorded_at  timestamptz NOT NULL DEFAULT now(),       -- 症状が出た時刻
    symptoms     text[]      NOT NULL,                     -- 例: {くしゃみ,鼻水,目のかゆみ}
    severity     smallint    NOT NULL CHECK (severity BETWEEN 1 AND 5),
    note         text,
    -- 薬を飲む前の記録か、飲んだ後の記録か（症状の重さの比較で、薬の影響を分けるため）
    medication_status text NOT NULL DEFAULT 'unknown'
        CHECK (medication_status IN ('before', 'after', 'none', 'unknown')),
    medicine_name     text,                              -- 任意。飲んだ薬の名前
    medicine_taken_at timestamptz,                       -- 任意。薬を飲んだ時刻
    created_at   timestamptz NOT NULL DEFAULT now()        -- 行を入れた時刻（後から記録したときに recorded_at と区別する）
);

CREATE INDEX symptom_logs_recorded_at_idx ON symptom_logs (recorded_at);
CREATE INDEX symptom_logs_symptoms_idx    ON symptom_logs USING gin (symptoms);

-- 記録した時点の気象・大気の状態（症状1件につき1件）。地点は .env の LOCATION_LAT・LOCATION_LON
CREATE TABLE weather_snapshots (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    symptom_log_id  bigint NOT NULL UNIQUE REFERENCES symptom_logs (id) ON DELETE CASCADE,
    observed_at     timestamptz,                    -- データが表す時刻（API の time。fetched_at とは別）
    latitude        numeric(6,3) NOT NULL,          -- 取得した地点（記録するときに .env の値を入れる）
    longitude       numeric(6,3) NOT NULL,
    weather_text    text,                           -- 例: 晴れのち雨（weather_code から作る）
    weather_code    smallint,                       -- WMO の天気コード（Open-Meteo の weather_code）
    temperature     numeric(4,1),                   -- ℃
    humidity        smallint CHECK (humidity BETWEEN 0 AND 100),        -- %
    wind_speed      numeric(4,1) CHECK (wind_speed >= 0),               -- m/s（Open-Meteo は wind_speed_unit=ms を指定）
    wind_direction  smallint CHECK (wind_direction BETWEEN 0 AND 360),  -- 度。風が吹いてくる方角（0=北, 90=東）
    pressure        numeric(5,1),                   -- hPa（海面気圧）
    pm2_5           numeric(6,1),                   -- μg/m³（Open-Meteo Air Quality API）
    pm10            numeric(6,1),                   -- μg/m³（同じ API で取れるので一緒に保存）
    pollen          jsonb,                          -- Google Pollen API の結果。例: {"grass": 2, "tree": 1, "weed": 0}（未取得なら NULL）
    source          text NOT NULL,                  -- 例: open-meteo, open-meteo+google-pollen
    raw             jsonb,                          -- API の応答そのもの（後で別の項目を分析したくなったとき用）
    fetched_at      timestamptz NOT NULL DEFAULT now()
);

-- 分析用：症状と気象を1行にまとめたビュー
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
    -- 16方位に丸めた風向き（集計しやすくするため）
    (ARRAY['北','北北東','北東','東北東','東','東南東','南東','南南東',
           '南','南南西','南西','西南西','西','西北西','北西','北北西'])
        [((round(w.wind_direction / 22.5)::int % 16) + 1)] AS wind_dir_16,
    w.pressure,
    w.pm2_5,
    w.pm10,
    w.pollen,
    w.source
FROM symptom_logs s
LEFT JOIN weather_snapshots w ON w.symptom_log_id = s.id;

-- 日ごとの天気（症状の有無に関係なく毎日1行）。「雨の次の日に出る」のような時間のずれを見るため
-- Open-Meteo の daily（past_days で過去分も取れる）から入れる
CREATE TABLE daily_weather (
    date               date PRIMARY KEY,               -- Asia/Tokyo の日付
    weather_code       smallint,                       -- その日の代表の天気コード（WMO）
    weather_text       text,
    temp_max           numeric(4,1),
    temp_min           numeric(4,1),
    precipitation_sum  numeric(5,1),                   -- mm
    humidity_mean      smallint,                       -- %（hourly の平均から計算）
    wind_speed_max     numeric(4,1),                   -- m/s
    wind_direction_dominant smallint,                  -- 度
    pm2_5_mean         numeric(6,1),                   -- μg/m³（hourly の平均から計算）
    source             text NOT NULL DEFAULT 'open-meteo',
    fetched_at         timestamptz NOT NULL DEFAULT now()
);
