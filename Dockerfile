# AWS（ECS Fargate）で動かすイメージ。MCP サーバー（既定）・天気の取得（daily）・表の作成（db_init）に同じものを使う。
# Fargate は ARM（Graviton）で動かすので、Mac（Apple シリコン）でそのまま作れる：
#   docker build --platform linux/arm64 -t allergy-log .
# 秘密情報・地点は入れない（.dockerignore で .env を外す）。実行時に ECS が環境変数で渡す
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    TZ=Asia/Tokyo

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY db/init ./db/init

# root で動かさない
RUN useradd --system --uid 10001 app
USER 10001

EXPOSE 8766
CMD ["python", "-m", "allergy_log.mcp_server", "--http"]
