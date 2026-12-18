"""空の DB（AWS の RDS など）に db/init/*.sql を順に流して、表を作る。表がすでにあれば何もしない。

RDS は外から繋げない場所に置くので、psql の代わりに、同じコンテナのイメージを ECS の1回きりのタスクで動かして使う。

使い方:
    PYTHONPATH=src .venv/bin/python -m allergy_log.db_init                        # 表を作る（あれば何もしない）
    PYTHONPATH=src .venv/bin/python -m allergy_log.db_init --cognito-sub <sub>    # owner に Cognito の sub を結び付ける
    PYTHONPATH=src .venv/bin/python -m allergy_log.db_init --apply 009_signup_consent.sql  # 表がある DB に、足した1つを流す
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from . import repository
from .config import PROJECT_ROOT, get_config

INIT_DIR = PROJECT_ROOT / "db" / "init"
SUB_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def init_files(directory: Path = INIT_DIR) -> list[Path]:
    """流す順（名前の順。001_ → 006_）。1つもなければ止める（イメージに db/init を入れ忘れたとき）。"""
    files = sorted(directory.glob("[0-9][0-9][0-9]_*.sql"))
    if not files:
        raise SystemExit(f"{directory} に SQL がありません")
    return files


def check_sub(text: str) -> str:
    sub = text.strip().lower()
    if not SUB_RE.match(sub):
        raise SystemExit(f"--cognito-sub は Cognito の sub（UUID）: {text}")
    return sub


def apply_init(conn, files: list[Path]) -> bool:
    """表がなければ全部を1つの取引で流す。途中で失敗したら何も残さない。流したら True。"""
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.users') IS NOT NULL")
        if cur.fetchone()[0]:
            return False
        for f in files:
            print(f"  {f.name}")
            cur.execute(f.read_text())  # 値を渡さないので、1つのファイルの中の複数の文をまとめて流せる
    conn.commit()
    return True


def apply_one(conn, name: str, files: list[Path]) -> None:
    """表がすでにある DB に、db/init の1つのファイルだけを1つの取引で流す（あとから足した変更を、動いている DB に入れる）。

    同じファイルを2回流すと、たいてい「すでにある」で失敗し、何も変えずに止まる。
    """
    match = [f for f in files if f.name == name]
    if not match:
        raise SystemExit(f"db/init に {name} がありません")
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.users') IS NOT NULL")
        if not cur.fetchone()[0]:
            raise SystemExit("表がまだありません。先に --apply なしで表を作ってください")
        print(f"  {name}")
        cur.execute(match[0].read_text())
    conn.commit()


def link_owner(conn, sub: str) -> None:
    """owner（005_users.sql で作る最初の人）に Cognito の sub を結び付ける。"""
    with conn.cursor() as cur:
        cur.execute("UPDATE users SET cognito_sub = %s WHERE name = 'owner'", (sub,))
        if cur.rowcount != 1:
            conn.rollback()
            raise SystemExit("users に owner がいません")
    conn.commit()


def main() -> None:
    p = argparse.ArgumentParser(description="空の DB に表を作る")
    p.add_argument("--cognito-sub", type=check_sub, help="owner に結び付ける Cognito の sub")
    p.add_argument("--apply", metavar="FILE", help="表がある DB に、db/init の FILE（例：009_signup_consent.sql）だけを流す")
    a = p.parse_args()
    if a.apply and a.cognito_sub:
        p.error("--apply と --cognito-sub は一緒に使えません")
    cfg = get_config()
    with repository.connect(cfg.database_url, connect_timeout=10) as conn:
        if a.apply:
            apply_one(conn, a.apply, init_files())
            print(f"{a.apply} を流しました")
            return
        print("表を作りました" if apply_init(conn, init_files()) else "表はすでにあります（何もしません）")
        if a.cognito_sub:
            link_owner(conn, a.cognito_sub)
            print("owner に Cognito の sub を結び付けました")


if __name__ == "__main__":
    main()
