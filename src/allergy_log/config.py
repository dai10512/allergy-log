"""設定は環境変数だけから読む（コードに秘密情報や地点を書かない）。

ローカルでは .env を読み込む。Lambda に載せるときは、同じ名前の環境変数を設定すればそのまま動く。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# 日付・時刻はすべて日本時間で扱う（Lambda や RDS は UTC で動くため、実行環境のタイムゾーンに頼らない）
TZ = ZoneInfo("Asia/Tokyo")


def today_jst() -> date:
    return datetime.now(TZ).date()


def parse_jst(text: str) -> datetime:
    """ISO 8601 の時刻を読む。時差がなければ日本時間とみなす。"""
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=TZ)


def load_dotenv(path: Path = PROJECT_ROOT / ".env") -> None:
    """.env を読み、まだ設定されていない環境変数だけを埋める（外部ライブラリを使わない簡易版）。"""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


@dataclass(frozen=True)
class Config:
    database_url: str
    # 既定の地点（.env の LOCATION_LAT・LOCATION_LON）。areas の既定の地点（座標なし。今までの人）の天気に使う。
    # 両方空なら None（そのときは、住まいを登録した人だけ天気を取る）
    latitude: float | None = None
    longitude: float | None = None
    # 記録を読み書きする人（users.id）。None なら、users が1人だけのときその人（repository.resolve_user_id）
    # 段階4（認証）からは、MCP の HTTP ではログインした人を使う。ここは CLI・ダッシュボード・stdio 用
    user_id: int | None = None
    # Google Pollen API の鍵（GOOGLE_POLLEN_API_KEY）。None なら花粉は取らない（天気だけ）
    pollen_api_key: str | None = None


def parse_location(lat: str | None, lon: str | None) -> tuple[float | None, float | None]:
    """LOCATION_LAT・LOCATION_LON を読む。両方空なら (None, None)。片方だけは止める。"""
    lat, lon = (lat or "").strip(), (lon or "").strip()
    if not lat and not lon:
        return None, None
    if not lat or not lon:
        raise SystemExit("LOCATION_LAT と LOCATION_LON は両方入れるか、両方空にする")
    try:
        return float(lat), float(lon)
    except ValueError:
        raise SystemExit("LOCATION_LAT・LOCATION_LON は数（緯度・経度）で入れる") from None


def parse_user_id(text: str | None) -> int | None:
    """ALLERGY_LOG_USER_ID を読む。空なら None。1 以上の整数でなければ止める。"""
    if text is None or not text.strip():
        return None
    try:
        value = int(text.strip())
    except ValueError:
        raise SystemExit(f"ALLERGY_LOG_USER_ID は users.id（1 以上の整数）: {text}") from None
    if value < 1:
        raise SystemExit(f"ALLERGY_LOG_USER_ID は users.id（1 以上の整数）: {text}")
    return value


DUMMY_PASSWORD = "change-me"  # env.example のダミー。このままでは動かさない


def get_config() -> Config:
    load_dotenv()
    if os.environ.get("POSTGRES_PASSWORD") == DUMMY_PASSWORD:
        raise SystemExit(f"POSTGRES_PASSWORD が env.example のダミー（{DUMMY_PASSWORD}）のままです。"
                         ".env で自分だけのパスワードに変えてから起動する")
    url = os.environ.get("DATABASE_URL")
    if not url:
        # パスワードは URL の中に入るので、記号（@ / : # % など）をエスケープする。
        # AWS では RDS が作ったパスワード（Secrets Manager）を入れるので、記号が混ざる
        url = "postgresql://{u}:{p}@{h}:{port}/{db}".format(
            u=quote(os.environ["POSTGRES_USER"], safe=""),
            p=quote(os.environ["POSTGRES_PASSWORD"], safe=""),
            h=os.environ.get("POSTGRES_HOST", "127.0.0.1"),
            port=os.environ.get("POSTGRES_PORT", "5432"),
            db=os.environ["POSTGRES_DB"],
        )
    latitude, longitude = parse_location(os.environ.get("LOCATION_LAT"), os.environ.get("LOCATION_LON"))
    return Config(
        database_url=url,
        latitude=latitude,
        longitude=longitude,
        user_id=parse_user_id(os.environ.get("ALLERGY_LOG_USER_ID")),
        pollen_api_key=(os.environ.get("GOOGLE_POLLEN_API_KEY") or "").strip() or None,
    )
