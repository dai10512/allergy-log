-- 新しい人の登録と、利用規約・プライバシーポリシーへの同意の記録
-- 新しい DB では初回起動時に自動で流れる。既存の DB には、バックアップを取ってから1回流す（README・infra/app/README.md）
--
-- 登録の流れ（src/allergy_log/signup.py）：
--   1. /authorize の同意画面で「同意して Google でログイン」を押す → pending_consents に、その手続きの code_challenge（PKCE）を残す
--   2. Google でログイン → claude.ai が /token でトークンを取る。そのとき code_verifier から code_challenge を出し直し、
--      1 の行と照らす。合えば users を作り（初めての人）、consents に同意を書く
--   画面で同意した手続きと、トークンを取った手続きが同じものだと、PKCE の値で確かめられる

-- 自動で作る人には名前を付けない（あだ名は作らない。docs/TODO.md）。UNIQUE はそのまま（NULL は重複に数えない）
ALTER TABLE users ALTER COLUMN name DROP NOT NULL;

-- 同意の記録。規約の版ごとに1行。人を消すと一緒に消える（退会で残さない）
CREATE TABLE consents (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id        bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    terms_version  text NOT NULL,              -- 同意した規約・プライバシーポリシーの版（signup.TERMS_VERSION）
    consented_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, terms_version)
);

-- 同意画面で同意したが、まだトークンを取っていない手続き。誰のものかは、まだ分からない（ログインの前なので）
-- 中身は PKCE の code_challenge（使い捨ての乱数のハッシュ）と版だけ。古い行は、次の同意のときに消す
CREATE TABLE pending_consents (
    code_challenge text PRIMARY KEY CHECK (code_challenge ~ '^[A-Za-z0-9_-]{43}$'),
    terms_version  text NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now()
);

-- 古い行を消すとき（同意のたび）に、全件を見ないように
CREATE INDEX pending_consents_created_at ON pending_consents (created_at);
