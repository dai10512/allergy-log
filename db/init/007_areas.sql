-- 住まいの地域（市区町村）を作り、人（users）と天気の表を地域ごとにする（人ごとに天気の地点を変えるため）
-- 新しい DB では初回起動時に自動で流れる。既存の DB には、バックアップを取ってから手で1回流す（README 参照）
--
-- 細かい住所は持たない。市区町村（政令市は区）までで、座標はその役所の位置（国土地理院の住所検索）。
-- 天気の格子（気象庁 MSM で約5km）より細かくしても、値はほぼ変わらないため。
--
-- 今までの天気は .env の LOCATION_LAT・LOCATION_LON の地点のもの。それを「既定の地点」（id=1・座標なし）として残し、
-- 今いる人（owner など）もそこに入れる。座標なしの地域は、.env の地点で天気を取る。
-- 住まいを登録すると（MCP の set_home_area）、その人は新しい地域に移る。

CREATE TABLE areas (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code        text UNIQUE CHECK (code ~ '^[0-9]{5}$'),  -- 全国地方公共団体コード（5桁）。既定の地点は NULL
    name        text NOT NULL UNIQUE,                     -- 例: 神奈川県横浜市港北区
    latitude    numeric(6,3),                             -- 役所の位置。NULL なら .env の地点（既定の地点だけ）
    longitude   numeric(6,3),
    created_at  timestamptz NOT NULL DEFAULT now(),
    CHECK ((latitude IS NULL) = (longitude IS NULL)),
    CHECK ((code IS NULL) = (latitude IS NULL))
);

INSERT INTO areas (name) VALUES ('既定の地点（.env）');

-- 人の住まい。NULL は未登録（天気なしで記録する）。今いる人は既定の地点にする
ALTER TABLE users ADD COLUMN area_id bigint REFERENCES areas (id);
UPDATE users SET area_id = (SELECT id FROM areas WHERE code IS NULL);

-- 天気の表を「地域 × 日付・時刻」にする。今の行は既定の地点のもの
ALTER TABLE daily_weather ADD COLUMN area_id bigint REFERENCES areas (id);
UPDATE daily_weather SET area_id = (SELECT id FROM areas WHERE code IS NULL);
ALTER TABLE daily_weather ALTER COLUMN area_id SET NOT NULL;
ALTER TABLE daily_weather DROP CONSTRAINT daily_weather_pkey;
ALTER TABLE daily_weather ADD PRIMARY KEY (area_id, date);

ALTER TABLE hourly_weather ADD COLUMN area_id bigint REFERENCES areas (id);
UPDATE hourly_weather SET area_id = (SELECT id FROM areas WHERE code IS NULL);
ALTER TABLE hourly_weather ALTER COLUMN area_id SET NOT NULL;
ALTER TABLE hourly_weather DROP CONSTRAINT hourly_weather_pkey;
ALTER TABLE hourly_weather ADD PRIMARY KEY (area_id, time);
