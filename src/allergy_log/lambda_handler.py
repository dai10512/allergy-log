"""将来 AWS Lambda に載せるときの入り口（まだ使わない。形の見本）。

event の例: {"items": {"目のかゆみ": 2, "鼻づまり": 1}, "medication_status": "before", "note": "朝から", "place": "那覇市"}（place は省くと住まい）
環境変数: DATABASE_URL（または POSTGRES_*）, LOCATION_LAT・LOCATION_LON（既定の地点。任意）, ALLERGY_LOG_USER_ID（users が2人以上なら必須）
人は今は環境変数から決める。Function URL に認証を付けるとき（docs/TODO.md の (9)）に、ログインした人に替える
タイムアウトは、天気の取得（最大30秒×2）を見込んで長めにする。症状は天気より先にコミットされる。
"""
from __future__ import annotations

import logging

from . import repository
from .config import get_config, parse_jst
from .area import AreaError
from .record import check_recorded_at, record_place, record_symptom, validate

_conn = None  # 同じ実行環境が再利用される間は、接続を使い回す
log = logging.getLogger(__name__)
INTERNAL_ERROR = "中の不具合で止まりました。症状は記録できている場合があるので、送り直す前に記録を確かめてください"


def _log_failure(where: str, e: BaseException) -> None:
    """例外の文は出さず、種類の名前と起きた行だけをログに残す（文には接続先・SQL・入力の値が入りうるため）。"""
    tb = e.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    line = f"{tb.tb_frame.f_code.co_filename.rsplit('/', 1)[-1]}:{tb.tb_lineno}" if tb else "?"
    log.error("%sに失敗: %s (%s)", where, type(e).__name__, line)


def _connection(url: str):
    global _conn
    if _conn is None or _conn.closed or _conn.broken:
        _conn = repository.connect(url)
    return _conn


def handler(event, context):
    try:
        cfg = get_config()
    except (Exception, SystemExit) as e:  # 設定の誤り（環境変数の名前などを外に出さない）
        _log_failure("設定の読み込み", e)
        return {"statusCode": 500, "error": INTERNAL_ERROR}
    try:
        if not isinstance(event, dict):
            raise ValueError("event は JSON のオブジェクトで渡してください")
        items = event.get("items")
        if items is not None and not isinstance(items, dict):
            raise ValueError("items は {症状: 段階} の形で渡してください")  # 例: {"目のかゆみ": 2, "鼻づまり": 1}
        medication_status = event.get("medication_status", "before")
        if not items and not event.get("symptoms"):
            raise ValueError("items（症状と段階）か symptoms のどちらかが要ります")
        validate(items, medication_status)
        recorded_at = parse_jst(event["recorded_at"]) if event.get("recorded_at") else None
        check_recorded_at(recorded_at)
        severity = int(event["severity"]) if event.get("severity") else None
    except (ValueError, TypeError) as e:
        return {"statusCode": 400, "error": str(e)}

    conn = None
    try:
        conn = _connection(cfg.database_url)
        user_id = repository.resolve_user_id(conn, cfg.user_id)
        try:
            area, loc = record_place(conn, user_id, cfg, str(event.get("place") or ""))  # 答えた場所。省略時は住まい
        except AreaError as e:
            conn.rollback()
            return {"statusCode": 400, "error": str(e), "candidates": e.candidates}
        except (OSError, LookupError, ValueError):  # 住所検索に繋がらない・応答が壊れている（JSONDecodeError を含む）
            conn.rollback()
            return {"statusCode": 502, "error": "場所の市区町村の位置を取れませんでした。place を省けば住まいで記録できます"}
        result = record_symptom(
            conn,
            user_id=user_id,
            items=items,
            symptoms=event.get("symptoms"),
            severity=severity,
            note=event.get("note"),
            recorded_at=recorded_at,
            medication_status=medication_status,
            medicine_name=event.get("medicine_name"),
            area_id=area.id if area else None,
            latitude=loc[0] if loc else None,
            longitude=loc[1] if loc else None,
        )
    except Exception as e:
        # 例外の文には接続先・SQL・入力の値が入りうるので、呼び出し元にもログにも出さない（種類の名前だけ）
        _log_failure("記録", e)
        if conn is not None:
            try:
                conn.rollback()  # 失敗した取引を残すと、次の呼び出しがすべて失敗するため
            except Exception:
                pass  # 接続が切れているときは、次の呼び出しで繋ぎ直す
        return {"statusCode": 500, "error": INTERNAL_ERROR}
    return {"statusCode": 200, **result, "place": area.name if area else None}
