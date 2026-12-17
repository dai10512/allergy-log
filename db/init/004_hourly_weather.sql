-- 1時間ごとの天気。日ごとの集計（daily_weather）はここから作り直せるので、元の値として残す
-- 0時〜24時の1時間ごとの値をそのまま貯める。どう区切って集計するか（表での見せ方）は、データがたまってから決める
-- 新しい DB では初回起動時に自動で流れる。既存の DB には手で1回流す（README 参照）

CREATE TABLE hourly_weather (
    time            timestamptz PRIMARY KEY,   -- Open-Meteo の時刻（正時）。雨はこの時刻までの1時間の量、ほかはこの時刻の値
    weather_code    smallint,
    temperature     numeric(4,1),              -- ℃
    humidity        smallint,                  -- %
    precipitation   numeric(5,1),              -- mm（その1時間の量）
    wind_speed      numeric(4,1),              -- m/s
    wind_direction  smallint,                  -- 度。風が吹いてくる方角
    pressure        numeric(5,1),              -- hPa
    pm2_5           numeric(6,1),              -- μg/m³
    pm10            numeric(6,1),              -- μg/m³
    source          text NOT NULL DEFAULT 'open-meteo',
    fetched_at      timestamptz NOT NULL DEFAULT now()
);
