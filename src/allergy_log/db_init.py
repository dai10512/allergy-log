"""DB に db/init/*.sql を流し、どれを流したかを schema_migrations に記録する。

RDS は外から繋げない場所に置くので、psql の代わりに、同じコンテナのイメージを ECS の1回きりのタスクで動かして使う。

使い方:
    PYTHONPATH=src .venv/bin/python -m allergy_log.db_init --migrate                # まだ流していないものを番号順に流す（本番に出すたびに打つ）
    PYTHONPATH=src .venv/bin/python -m allergy_log.db_init --status                 # 流していないものを出すだけ（何も変えない）
    PYTHONPATH=src .venv/bin/python -m allergy_log.db_init --check                  # 同じく何も変えず、流すものがあれば終了コード 10（自動の配信が使う）
    PYTHONPATH=src .venv/bin/python -m allergy_log.db_init                          # 空の DB に表を作る（あれば何もしない）
    PYTHONPATH=src .venv/bin/python -m allergy_log.db_init --cognito-sub <sub>      # owner に Cognito の sub を結び付ける
    PYTHONPATH=src .venv/bin/python -m allergy_log.db_init --apply 012_dust.sql     # 1つだけ流す（流したものは記録する）

記録の表（schema_migrations）がまだない DB（記録を始める前から動いている DB・docker の初回起動で作った DB）では、
今ある表・列・型（MARKERS）から、どのファイルまで流れているかを判定して記録を埋める。判定できなければ、何も流さずに止まる。
"""
from __future__ import annotations

import argparse
import logging
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from . import repository
from .config import PROJECT_ROOT, get_config

INIT_DIR = PROJECT_ROOT / "db" / "init"
SUB_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
LOCK_KEY = 7_350_011  # --migrate を2つ同時に動かさないための pg_advisory_lock の番号（ほかで使わない値）

CHECK_PENDING = 10  # --check で、--migrate の要る DB だったときの終了コード（scripts/deploy_ecs.py が読む。1 は失敗なので避ける）

log = logging.getLogger(__name__)

CREATE_RECORDS_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    name        text PRIMARY KEY,                    -- db/init のファイル名（例: 012_dust.sql）
    applied_at  timestamptz NOT NULL DEFAULT now()   -- 流した時刻。記録を始める前に流れていたものは、判定して埋めた時刻
)
"""


# ---- 記録の表がない DB で、どこまで流れているかを見分ける印 ----
# ファイルごとに、それが作るもの。すべてあれば「流れた」、1つもなければ「流れていない」、一部だけなら「途中」。
# db/init にファイルを足したら、ここにも印を足す（記録の表がない DB を判定するため。足し忘れは試験で止まる）

def _table(name: str) -> tuple[str, tuple]:
    return "to_regclass(%s) IS NOT NULL", (name,)


def _column(rel: str, col: str) -> tuple[str, tuple]:
    return ("EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass(%s) AND attname = %s"
            " AND attnum > 0 AND NOT attisdropped)", (rel, col))


def _nullable(rel: str, col: str) -> tuple[str, tuple]:
    return ("EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass(%s) AND attname = %s"
            " AND attnum > 0 AND NOT attisdropped AND NOT attnotnull)", (rel, col))


def _column_type(rel: str, col: str, typ: str) -> tuple[str, tuple]:
    return ("EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass(%s) AND attname = %s"
            " AND attnum > 0 AND NOT attisdropped AND atttypid = to_regtype(%s))", (rel, col, typ))


def _constraint(rel: str, name: str) -> tuple[str, tuple]:
    return "EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = to_regclass(%s) AND conname = %s)", (rel, name)


def _function(signature: str) -> tuple[str, tuple]:
    return "to_regprocedure(%s) IS NOT NULL", (signature,)


def _type(name: str) -> tuple[str, tuple]:
    return "to_regtype(%s) IS NOT NULL", (name,)


MARKERS: dict[str, tuple[tuple[str, tuple], ...]] = {
    "001_schema.sql": (_table("symptom_logs"), _table("weather_snapshots"), _table("daily_weather")),
    "002_symptom_items.sql": (_table("symptom_items"), _nullable("symptom_logs", "severity")),
    "003_daily_at7.sql": (_column("daily_weather", "at7_weather_code"), _function("beaufort(numeric)")),
    "004_hourly_weather.sql": (_table("hourly_weather"),),
    "005_users.sql": (_table("users"), _column("symptom_logs", "user_id")),
    "006_users_cognito.sql": (_column("users", "cognito_sub"),),
    "007_areas.sql": (_table("areas"), _column("users", "area_id"), _column("daily_weather", "area_id"),
                      _column("hourly_weather", "area_id")),
    "008_symptom_area.sql": (_column("symptom_logs", "area_id"), _column("symptom_with_weather", "place")),
    "009_signup_consent.sql": (_table("consents"), _table("pending_consents"), _nullable("users", "name")),
    "010_daily_pollen.sql": (_table("daily_pollen"),),
    "011_symptom_level_enum.sql": (_type("symptom_level"), _column_type("symptom_items", "level", "symptom_level")),
    "012_dust.sql": (_column("weather_snapshots", "dust"), _column("hourly_weather", "dust"),
                     _column("daily_weather", "dust_mean"), _column("daily_weather", "at7_dust"),
                     _column("symptom_with_weather", "dust")),
    "013_area_town.sql": (_constraint("areas", "areas_code_place_check"),),
}

# あとの番号が流れたあとに流しても、結果が同じになるファイル。これ以外は、番号の飛びがあれば止める
#   011：ビューを作り直すとき、012 の dust 列があれば足し直す（011 の末尾）
OUT_OF_ORDER_OK = frozenset({"011_symptom_level_enum.sql"})
# 途中（印の一部だけある）でも、流し直せば仕上がるファイル（IF NOT EXISTS・CREATE OR REPLACE だけでできている）
#   012：011 をあとから流して、ビューの dust だけが消えた DB（手で --apply していたころの落とし穴）
RERUNNABLE = frozenset({"012_dust.sql"})


@dataclass
class Plan:
    applied: list[str] = field(default_factory=list)    # 流れている（記録済み・判定で流れたと分かった）
    pending: list[str] = field(default_factory=list)    # これから流す（番号順）
    problems: list[str] = field(default_factory=list)   # 1つでもあれば、何も流さずに止める
    recorded: bool = True                               # 記録の表があったか（False なら判定で決めた）


def init_files(directory: Path = INIT_DIR) -> list[Path]:
    """流す順（名前の順。001_ → 012_）。1つもなければ止める（イメージに db/init を入れ忘れたとき）。"""
    files = sorted(directory.glob("[0-9][0-9][0-9]_*.sql"))
    if not files:
        raise SystemExit(f"{directory} に SQL がありません")
    return files


def check_sub(text: str) -> str:
    sub = text.strip().lower()
    if not SUB_RE.match(sub):
        raise SystemExit(f"--cognito-sub は Cognito の sub（UUID）: {text}")
    return sub


# ---- 判定（DB に繋がない部分） ----

def check_order(names: list[str], applied: set[str]) -> list[str]:
    """流していないファイルのあとに、流したファイルがあれば（番号の飛び）、OUT_OF_ORDER_OK のほかは問題にする。"""
    problems = []
    for i, name in enumerate(names):
        if name in applied or name in OUT_OF_ORDER_OK:
            continue
        later = [n for n in names[i + 1:] if n in applied]
        if later:
            problems.append(f"{name} が流れていないのに、あとの {', '.join(later)} が流れています（順に流すと壊れるおそれ）")
    return problems


def judge(names: list[str], states: dict[str, str | None]) -> Plan:
    """記録の表がない DB の判定。states は ファイル名 → "applied"・"missing"・"partial"（印がなければ None）。"""
    plan = Plan(recorded=False)
    if all(states.get(n) in ("missing", None) for n in names):
        plan.pending = list(names)  # 何もない DB：全部流す
        return plan
    for name in names:
        state = states.get(name)
        if state is None:
            plan.problems.append(f"{name} が流れているか判定できません（db_init.MARKERS に印がありません）")
        elif state == "partial" and name not in RERUNNABLE:
            plan.problems.append(f"{name} が途中までしか流れていません（作るものの一部だけがあります）")
        elif state == "applied":
            plan.applied.append(name)
        else:
            plan.pending.append(name)
    plan.problems += check_order(names, set(plan.applied))
    return plan


def plan_from_records(names: list[str], recorded: set[str]) -> Plan:
    plan = Plan(applied=[n for n in names if n in recorded], pending=[n for n in names if n not in recorded])
    plan.problems = check_order(names, recorded)
    return plan


# ---- DB を読む ----

def has_records_table(conn) -> bool:
    with conn.cursor() as cur:
        return cur.execute("SELECT to_regclass('schema_migrations') IS NOT NULL").fetchone()[0]


def marker_states(conn, names: list[str]) -> dict[str, str | None]:
    states: dict[str, str | None] = {}
    with conn.cursor() as cur:
        for name in names:
            markers = MARKERS.get(name)
            if not markers:
                states[name] = None
                continue
            found = [cur.execute(f"SELECT {sql}", params).fetchone()[0] for sql, params in markers]
            states[name] = "applied" if all(found) else "missing" if not any(found) else "partial"
    return states


def plan(conn, files: list[Path]) -> Plan:
    """今の DB で、流れているもの・流すもの・問題。何も書かない。"""
    names = [f.name for f in files]
    if has_records_table(conn):
        with conn.cursor() as cur:
            recorded = {r[0] for r in cur.execute("SELECT name FROM schema_migrations").fetchall()}
        return plan_from_records(names, recorded)
    return judge(names, marker_states(conn, names))


def needs_migrate(p: Plan) -> bool:
    """--migrate を流す要があるか。流す SQL がなくても、記録の表がなければ作るので、要る。"""
    return bool(p.pending) or not p.recorded


def _record(cur, names: list[str]) -> None:
    cur.execute(CREATE_RECORDS_SQL)
    for name in names:
        cur.execute("INSERT INTO schema_migrations (name) VALUES (%s) ON CONFLICT (name) DO NOTHING", (name,))


def _stop(p: Plan) -> SystemExit:
    return SystemExit("流せません。何も変えていません:\n" + "\n".join(f"  - {x}" for x in p.problems))


# ---- 流す ----

def migrate(conn, files: list[Path]) -> list[str]:
    """まだ流していないものを番号順に、1つずつ取引で流して記録する。流した名前を返す（何度流しても安全）。"""
    with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))  # 接続を閉じるまで持つ。ほかの --migrate は待つ
    conn.commit()
    try:
        p = plan(conn, files)
        if p.problems:
            conn.rollback()
            raise _stop(p)
        if not p.recorded:  # 記録の表がない：判定した結果で、記録を埋める（流れていたもの）
            with conn.cursor() as cur:
                _record(cur, p.applied)
            conn.commit()
            print(f"記録の表を作り、すでに流れている {len(p.applied)} 個を記録しました")
        by_name = {f.name: f for f in files}
        done = []
        for name in p.pending:
            with conn.cursor() as cur:
                print(f"  {name}")
                cur.execute(by_name[name].read_text())  # 値を渡さないので、1つのファイルの中の複数の文をまとめて流せる
                _record(cur, [name])
            conn.commit()  # 失敗したら、このファイルの分は何も残らない（前のファイルまでは記録済み。直してから打ち直す）
            done.append(name)
        return done
    finally:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
        conn.commit()


def apply_init(conn, files: list[Path]) -> bool:
    """表がなければ全部を1つの取引で流し、記録する。途中で失敗したら何も残さない。流したら True。"""
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.users') IS NOT NULL")
        if cur.fetchone()[0]:
            return False
        for f in files:
            print(f"  {f.name}")
            cur.execute(f.read_text())
        _record(cur, [f.name for f in files])
    conn.commit()
    return True


def apply_one(conn, name: str, files: list[Path]) -> None:
    """表がすでにある DB に、db/init の1つのファイルだけを1つの取引で流して記録する。ふだんは --migrate を使う。

    記録済みのファイルは流さない。記録の表がなければ、先に判定して記録を埋める（判定できなければ、記録せずに流すだけ）。
    """
    match = [f for f in files if f.name == name]
    if not match:
        raise SystemExit(f"db/init に {name} がありません")
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.users') IS NOT NULL")
        if not cur.fetchone()[0]:
            raise SystemExit("表がまだありません。先に --migrate で表を作ってください")
    p = plan(conn, files)
    if name in p.applied:
        conn.rollback()
        raise SystemExit(f"{name} はもう流れています（記録・判定済み）。流し直しません")
    keep = p.recorded or not p.problems
    with conn.cursor() as cur:
        print(f"  {name}")
        cur.execute(match[0].read_text())
        if keep:
            _record(cur, ([] if p.recorded else p.applied) + [name])
    conn.commit()
    if not keep:
        print("⚠️ どこまで流れているか判定できないので、記録はしていません:\n" + "\n".join(f"  - {x}" for x in p.problems))


def link_owner(conn, sub: str) -> None:
    """owner（005_users.sql で作る最初の人）に Cognito の sub を結び付ける。"""
    with conn.cursor() as cur:
        cur.execute("UPDATE users SET cognito_sub = %s WHERE name = 'owner'", (sub,))
        if cur.rowcount != 1:
            conn.rollback()
            raise SystemExit("users に owner がいません")
    conn.commit()


# ---- アプリの起動時の確かめ ----

def warn_pending(database_url: str, files: list[Path] | None = None) -> list[str] | None:
    """まだ流していない SQL があれば、ファイル名つきで警告をログに出す。流していないものの名前を返す。

    起動は止めない。DB につながらない・判定できないときも、警告だけ出して None を返す（例外にしない）。
    """
    try:
        with repository.connect(database_url, connect_timeout=5) as conn:
            p = plan(conn, files or init_files())
            conn.rollback()
    except BaseException as e:  # noqa: BLE001  SystemExit（db/init がない）も含めて、起動を止めない
        if isinstance(e, KeyboardInterrupt):
            raise
        log.warning("流した SQL を確かめられませんでした（%s）", type(e).__name__, exc_info=True)
        return None
    if p.problems:
        log.warning("流した SQL の状態を判定できません: %s", " / ".join(p.problems))
        return None
    if p.pending:
        log.warning("まだ流していない SQL があります: %s（db_init --migrate を流す）", ", ".join(p.pending))
    return p.pending


def warn_pending_in_background(database_url: str) -> threading.Thread:
    """warn_pending を別のスレッドで動かす（DB が遅くても、起動を待たせない）。"""
    t = threading.Thread(target=warn_pending, args=(database_url,), name="db-init-check", daemon=True)
    t.start()
    return t


def main() -> None:
    p = argparse.ArgumentParser(description="DB に db/init/*.sql を流し、流したものを記録する")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--migrate", action="store_true", help="まだ流していない db/init/*.sql を番号順に流して記録する")
    g.add_argument("--status", action="store_true", help="流したもの・流していないものを出すだけ（何も変えない）")
    g.add_argument("--check", action="store_true",
                   help=f"--status と同じ（何も変えない）。流すものがあれば、終了コード {CHECK_PENDING} で終わる")
    g.add_argument("--apply", metavar="FILE", help="表がある DB に、db/init の FILE（例：012_dust.sql）だけを流す")
    p.add_argument("--cognito-sub", type=check_sub, help="owner に結び付ける Cognito の sub")
    a = p.parse_args()
    if a.cognito_sub and (a.apply or a.status or a.check):
        p.error("--cognito-sub は --apply・--status・--check と一緒に使えません")
    cfg = get_config()
    files = init_files()
    with repository.connect(cfg.database_url, connect_timeout=10) as conn:
        if a.status or a.check:
            st = plan(conn, files)
            conn.rollback()
            print(f"記録の表: {'あり' if st.recorded else 'なし（今ある表から判定）'}")
            print(f"流れている: {', '.join(st.applied) or 'なし'}")
            print(f"流していない: {', '.join(st.pending) or 'なし'}")
            if st.problems:
                raise _stop(st)
            if a.check and needs_migrate(st):
                raise SystemExit(CHECK_PENDING)
            return
        if a.apply:
            apply_one(conn, a.apply, files)
            print(f"{a.apply} を流しました")
            return
        if a.migrate:
            done = migrate(conn, files)
            print(f"{len(done)} 個を流しました" if done else "流すものはありません（すべて流れています）")
        else:
            print("表を作りました" if apply_init(conn, files) else "表はすでにあります（何もしません。足したものは --migrate で流す）")
        if a.cognito_sub:
            link_owner(conn, a.cognito_sub)
            print("owner に Cognito の sub を結び付けました")


if __name__ == "__main__":
    main()
