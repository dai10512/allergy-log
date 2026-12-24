-- 場所（areas）に、市区町村の中の地名（町・字。例：沖縄県名護市屋部）も入れられるようにする
-- 新しい DB では初回起動時に自動で流れる。既存の DB には db_init --migrate で流れる
--
-- code：市区町村だけなら今までどおり5桁（47209）、地名までなら「5桁:地名」（47209:屋部）。番地は入れない。
-- 変えるのは code の形の検査だけ（ゆるめる）。今ある行と、それを指す記録・住まい・天気には触らない。
-- 列や一意の制約を変えないので、前の版のアプリが動いている間に流しても、前の版に戻しても動く。

ALTER TABLE areas DROP CONSTRAINT areas_code_check;
ALTER TABLE areas ADD CONSTRAINT areas_code_place_check CHECK (code ~ '^[0-9]{5}(:[^0-9]+)?$');
