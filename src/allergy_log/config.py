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
    latitude: float
    longitude: float
    # 記録を読み書きする人（users.id）。None なら、users が1人だけのときその人（repository.resolve_user_id）
    # 段階4（認証）からは、MCP の HTTP ではログインした人を使う。ここは CLI・ダッシュボード・stdio 用
    user_id: int | None = None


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
    return Config(
        database_url=url,
        latitude=float(os.environ["LOCATION_LAT"]),
        longitude=float(os.environ["LOCATION_LON"]),
        user_id=parse_user_id(os.environ.get("ALLERGY_LOG_USER_ID")),
    )
