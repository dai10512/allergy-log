-- 日ごとの花粉（Google Pollen API の「当日の予報」の値）。地域（areas）× 日付 × 種類
-- 新しい DB では初回起動時に自動で流れる。既存の DB には、バックアップを取ってから手で1回流す（README 参照）
--
-- Google Pollen API は過去の値を返さないので、毎日その日の分を取って貯める。
-- 規約（Google Maps Platform Service Specific Terms の Pollen API の Caching）で、当日の予報の値は
-- 365日まで保存してよく、それを過ぎたら消す。翌日以降の予報（24時間まで）は保存しない。
-- 消すのは daily.py（毎日1回）が行う（repository.delete_old_pollen）。

CREATE TABLE daily_pollen (
    area_id       bigint NOT NULL REFERENCES areas (id) ON DELETE CASCADE,
    date          date NOT NULL,                     -- 日本時間の日付
    kind          text NOT NULL CHECK (kind IN ('type', 'plant')),  -- type=花粉の種類（GRASS/TREE/WEED）、plant=植物（スギなど）
    code          text NOT NULL,                     -- Google のコード（例: GRASS・JAPANESE_CEDAR）
    display_name  text,                              -- 日本語の名前（例: イネ科）
    upi           smallint CHECK (upi BETWEEN 0 AND 5),  -- 花粉指数（Universal Pollen Index 0=なし〜5=非常に高い）。季節外などで値がなければ NULL
    category      text,                              -- 指数の言葉（例: 低い）
    in_season     boolean,                           -- 飛ぶ季節か
    source        text NOT NULL DEFAULT 'google-pollen',
    fetched_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (area_id, date, kind, code)
);

CREATE INDEX daily_pollen_date ON daily_pollen (date);  -- 365日を過ぎた分を消すため
