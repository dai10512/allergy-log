-- 日ごとの天気に「朝7時の時点の値」を足す。症状は7時半ごろに出ることが多いため、7時を基準にする
-- 雨（precipitation_sum）は1時間だけだと意味が薄いので、1日の合計のまま使う
-- 新しい DB では初回起動時に自動で流れる。既存の DB には手で1回流す（README 参照）

ALTER TABLE daily_weather
    ADD COLUMN at7_weather_code   smallint,
    ADD COLUMN at7_weather_text   text,
    ADD COLUMN at7_temperature    numeric(4,1),   -- ℃
    ADD COLUMN at7_humidity       smallint,       -- %
    ADD COLUMN at7_wind_speed     numeric(4,1),   -- m/s
    ADD COLUMN at7_wind_direction smallint,       -- 度。風が吹いてくる方角
    ADD COLUMN at7_pm2_5          numeric(6,1);   -- μg/m³

-- 風速（m/s）→ 風力（ビューフォート風力階級 0〜12）
CREATE FUNCTION beaufort(ms numeric) RETURNS smallint LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN ms IS NULL THEN NULL ELSE
        (SELECT count(*)::smallint FROM unnest(ARRAY[0.3,1.6,3.4,5.5,8.0,10.8,13.9,17.2,20.8,24.5,28.5,32.7]) t WHERE ms >= t)
    END
$$;
