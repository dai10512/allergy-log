-- ログインした人（Amazon Cognito。Google でログイン）を users に結び付ける（段階4）
-- MCP の HTTP は、アクセストークンの sub がこの列にある人だけを通す。ない人は、Google でログインできても断る
-- 新しい DB では初回起動時に自動で流れる。既存の DB には、バックアップを取ってから手で1回流す（README 参照）
--
-- 入れる値は Cognito のユーザープールの sub（UUID）。Google のアカウントの ID ではない
--   （Google でログインした人も、Cognito が自分の sub を振る。初回のログインのあと、Cognito のユーザーの一覧で見られる）
-- 結び付け方（例）：UPDATE users SET cognito_sub = '<Cognito の sub>' WHERE name = 'owner';

ALTER TABLE users ADD COLUMN cognito_sub text UNIQUE
    CHECK (cognito_sub ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$');
