"""「症状を記録する」処理。CLI・Lambda・将来の MCP サーバーから、同じ record_symptom を呼ぶ。

使い方（ローカル）:
    PYTHONPATH=src .venv/bin/python -m allergy_log.record --items "目のかゆみ=つらい,鼻づまり=少しある" --medication before
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta
from typing import Any

from . import area as areas
from . import pollen, repository, weather
from .config import TZ, get_config, parse_jst

MEDICATION_STATUSES = ("before", "after", "none", "unknown")
RECORD_POLLEN_TIMEOUT_SEC = 8  # 記録のときの花粉の取得。claude.ai のツール呼び出しを長く待たせない
_pollen_tried: set[tuple[int, object]] = set()  # 記録のときに取れた (area_id, 日)。空（対象外の地域など）も含む。失敗は覚えない


def _quiet_rollback(conn) -> None:
    try:
        conn.rollback()
    except Exception:  # 接続が切れているなど。症状はコミット済みなので、ここで例外にしない
        pass
FUTURE_SLACK = timedelta(minutes=10)  # 時計のずれを見込んで、これくらい先までは「今」とみなす
PAST_LIMIT = timedelta(days=365)      # これより古い時刻は、打ち間違い（年など）とみなして断る


def parse_items(text: str) -> dict[str, str | None]:
    """「目のかゆみ=つらい,鼻づまり=少しある」→ {"目のかゆみ": "severe", "鼻づまり": "mild"}（DB の値）。

    段階は なし/少しある/つらい（分からないときは null）。数字（0〜2）は受け付けない。
    """
    items: dict[str, str | None] = {}
    for part in text.split(","):
        if not part.strip():
            continue
        name, sep, lv = part.partition("=")
        name, lv = name.strip(), lv.strip()
        if not sep or not name:
            raise ValueError(f"「症状=段階」の形で書く（例: 目のかゆみ=つらい）: {part.strip()}")
        items[name] = repository.level_from_word(None if lv == "null" else lv)
    return items


def validate(items: dict[str, str | None] | None, medication_status: str) -> None:
    """DB の型（symptom_level）に当たる前に、入力（DB の値 none/mild/severe か None）を確かめる（Lambda で 400 相当を返すため）。"""
    if medication_status not in MEDICATION_STATUSES:
        raise ValueError(f"medication_status は {'/'.join(MEDICATION_STATUSES)}: {medication_status}")
    for name, level in (items or {}).items():
        if not str(name).strip() or (level is not None and level not in repository.LEVEL_NAMES):
            raise ValueError(f"症状の段階は {repository.LEVEL_HELP}: {name}")


def check_recorded_at(recorded_at: datetime | None, now: datetime | None = None) -> None:
    """記録の時刻が、未来でも1年より前でもないかを確かめる。

    未来の時刻だと、天気が予報の値になり、日付もずれる。1年より前は、年の打ち間違いとみなす。
    """
    if recorded_at is None:
        return
    if recorded_at.tzinfo is None:
        raise ValueError("時刻に時差（+09:00 など）がありません")
    now = now or datetime.now(TZ)
    if recorded_at > now + FUTURE_SLACK:
        raise ValueError(f"未来の時刻は記録できません: {recorded_at.astimezone(TZ):%Y-%m-%d %H:%M}")
    if recorded_at < now - PAST_LIMIT:
        raise ValueError(f"1年より前の時刻は記録できません（年を確かめる）: {recorded_at.astimezone(TZ):%Y-%m-%d %H:%M}")


NO_AREA = "NoHomeArea"  # 住まいが未登録（天気を取る地点がない）ときの weather_error


def record_place(conn, user_id: int, cfg, place: str | None = None,
                 coordinates=areas.coordinates) -> tuple[repository.Area | None, tuple[float, float] | None]:
    """記録の場所（areas の行）と、天気を取る座標を返す。

    place（答えた場所の市区町村の名前）があればそこ、なければその人の住まい。住まいも未登録なら (None, None)。
    place が決まらなければ areas.AreaError（候補つき）、位置が取れなければ OSError など（どちらも書き込む前に止まる）。
    areas にある市区町村はそのまま使う（住所検索をせず、住まいの座標も書き換えない）。
    新しい市区町村は areas に足すが、コミットは record_symptom がまとめて行う。
    そのため、記録の中身の検査は、これを呼ぶ前に済ませておく。
    """
    place = (place or "").strip()
    if place:
        m = areas.resolve(place)
        area = repository.area_by_code(conn, m.code)
        if area is None:
            lat, lon = coordinates(m)
            area = repository.upsert_area(conn, code=m.code, name=m.full_name, latitude=lat, longitude=lon)
    else:
        area = repository.user_area(conn, user_id)
    return area, (area.location(cfg.latitude, cfg.longitude) if area else None)


def snapshot_for(latitude: float, longitude: float, recorded_at: datetime | None) -> dict[str, Any]:
    """記録の時刻の天気。30分より前の記録なら、その時刻の1時間ごとの値を使う（今の天気ではなく）。"""
    past = recorded_at is not None and (datetime.now(TZ) - recorded_at).total_seconds() > 1800
    return (weather.fetch_snapshot_at(latitude, longitude, recorded_at) if past
            else weather.fetch_snapshot(latitude, longitude))


def pollen_for_record(conn, *, area_id: int | None, latitude: float | None, longitude: float | None,
                      day, api_key: str | None, today=None) -> list[dict[str, Any]]:
    """記録の場所・日の花粉（daily_pollen の行）。まだなく、その日が今日なら Google から取って貯める。

    過去の日は API が返さないので、貯めてある分だけ。鍵がなければ取らない。
    読み書き・取得に失敗しても例外にしない（症状はコミット済み。エラーを返すと、再送で記録が二重になる）。
    """
    if area_id is None:
        return []
    try:
        have = repository.pollen_by_day(conn, [(area_id, day)]).get((area_id, day), [])
    except Exception:  # 010 をまだ流していない DB など
        _quiet_rollback(conn)
        return []
    if have or not api_key or latitude is None or longitude is None or day != (today or datetime.now(TZ).date()):
        return have
    if (area_id, day) in _pollen_tried:  # 空で返った（対象外の地域など）日に、記録のたびに待たせない
        return []
    try:
        rows = pollen.fetch_today(latitude, longitude, api_key, day, timeout=RECORD_POLLEN_TIMEOUT_SEC)
        repository.upsert_daily_pollen(conn, area_id, rows)
        conn.commit()
    except Exception:  # 通信エラーなど。症状は残し、花粉だけあきらめる。覚えないので、次の記録でまた取りに行く
        _quiet_rollback(conn)
        return []
    _pollen_tried.add((area_id, day))  # 取れた（空を含む）。行があれば次からは DB から読む
    return rows


def record_symptom(conn, *, user_id: int, latitude: float | None, longitude: float | None,
                   items: dict[str, str | None] | None = None,
                   symptoms: list[str] | None = None, severity: int | None = None,
                   note: str | None = None,
                   recorded_at: datetime | None = None,
                   medication_status: str = "before", medicine_name: str | None = None,
                   medicine_taken_at: datetime | None = None, area_id: int | None = None) -> dict[str, Any]:
    """症状を1件、user_id の人の分として入れ、その時点の気象も保存する。

    area_id は答えた場所（areas.id）。latitude・longitude はその場所の座標で、天気はここと記録の時刻で取る。

    症状は先にコミットするので、気象の取得が失敗・時間切れになっても症状は残る。
    latitude・longitude が None（住まいが未登録）なら、天気は取らずに weather_error=NoHomeArea を返す。
    items は症状ごとの段階（DB の値 none/mild/severe。None は値なし）。symptoms は省略すると、items のうち少しある・つらいの名前になる。
    """
    items = items or {}
    validate(items, medication_status)
    check_recorded_at(recorded_at)
    if symptoms is None:
        symptoms = [k for k, v in items.items() if v in ("mild", "severe")]
    log_id = repository.insert_symptom(
        conn, user_id=user_id, symptoms=symptoms, severity=severity, note=note, recorded_at=recorded_at,
        medication_status=medication_status, medicine_name=medicine_name,
        medicine_taken_at=medicine_taken_at, area_id=area_id)
    repository.insert_symptom_items(conn, log_id, items)
    conn.commit()  # 症状はここで確定させる

    if latitude is None or longitude is None:
        return {"symptom_log_id": log_id, "weather": None, "weather_error": NO_AREA}
    try:
        snap = snapshot_for(latitude, longitude, recorded_at)
        repository.insert_weather_snapshot(conn, log_id, snap)
        conn.commit()
    except Exception as e:  # 通信エラーなど。症状は残し、天気だけあきらめる
        conn.rollback()
        # 例外の文には URL（座標入り）などが入ることがあるので、種類の名前だけを返す
        return {"symptom_log_id": log_id, "weather": None, "weather_error": type(e).__name__}
    summary = {k: snap[k] for k in ("observed_at", "weather_text", "temperature", "humidity",
                                    "wind_speed", "wind_direction", "pm2_5")}
    summary["dust"] = snap.get("dust")
    return {"symptom_log_id": log_id, "weather": summary}


def main() -> None:
    p = argparse.ArgumentParser(description="症状を記録する")
    p.add_argument("--items", help="症状ごとの段階。例: 目のかゆみ=つらい,鼻づまり=少しある（なし/少しある/つらい。分からないものは null）")
    p.add_argument("--symptoms", help="カンマ区切り。省略時は --items の少しある・つらいもの")
    p.add_argument("--severity", type=int, choices=range(1, 6), help="全体の重さ（任意・旧方式）")
    p.add_argument("--note")
    p.add_argument("--place", help="答えた場所の市区町村（政令市は区）。省略時は住まい。例: 那覇市")
    p.add_argument("--recorded-at", help="ISO 8601。省略時は今。時差がなければ日本時間。例: 2026-12-17T08:30")
    p.add_argument("--medication", default="before", choices=MEDICATION_STATUSES,
                   help="薬を飲む前(before。既定)・飲んだ後(after)・飲んでいない(none)・不明(unknown)")
    p.add_argument("--medicine-name")
    p.add_argument("--medicine-taken-at", help="ISO 8601。時差がなければ日本時間")
    a = p.parse_args()
    if not a.items and not a.symptoms:
        p.error("--items か --symptoms のどちらかが要る")
    try:
        items = parse_items(a.items) if a.items else None
        recorded_at = parse_jst(a.recorded_at) if a.recorded_at else None
        taken_at = parse_jst(a.medicine_taken_at) if a.medicine_taken_at else None
    except ValueError as e:
        p.error(str(e))

    cfg = get_config()
    with repository.connect(cfg.database_url) as conn:
        try:
            user_id = repository.resolve_user_id(conn, cfg.user_id)
        except LookupError as e:
            raise SystemExit(str(e)) from None
        try:
            area, loc = record_place(conn, user_id, cfg, a.place)
        except areas.AreaError as e:
            detail = f"。候補：{'、'.join(e.candidates)}" if e.candidates else ""
            raise SystemExit(f"{e}{detail}") from None
        except (OSError, LookupError, ValueError):  # 住所検索に繋がらない・応答が壊れている
            raise SystemExit("場所の位置を取れませんでした。--place を省けば住まいで記録できます") from None
        result = record_symptom(
            conn,
            user_id=user_id,
            items=items,
            symptoms=[s.strip() for s in a.symptoms.split(",") if s.strip()] if a.symptoms else None,
            severity=a.severity,
            note=a.note,
            recorded_at=recorded_at,
            medication_status=a.medication,
            medicine_name=a.medicine_name,
            medicine_taken_at=taken_at,
            area_id=area.id if area else None,
            latitude=loc[0] if loc else None,
            longitude=loc[1] if loc else None,
        )
    result["place"] = area.name if area else None
    print(json.dumps(result, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
