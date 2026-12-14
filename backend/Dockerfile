# syntax=docker/dockerfile:1
#
# API Recova для Fly.io (fly.toml рядом). Один процесс: API, расписание синка, разбор дня и бот Telegram.
#   fly deploy            — сборка на удалённом сборщике Fly, Docker локально не нужен
#   docker build -t recova-api .
#
# Данные, которые не помещаются в базу (токены Garmin, FIT-файлы), — на томе Fly в /data (GC_DATA_DIR).
# База — Postgres (GC_DATABASE_URL, секрет Fly).

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_NO_CACHE=1 \
    GC_DATA_DIR=/data

WORKDIR /app

# Зависимости строго по uv.lock (как локально) — слой пересобирается, только когда меняется lock.
COPY pyproject.toml uv.lock ./
RUN pip install uv \
    && uv export --frozen --no-dev --no-hashes --no-emit-project -o requirements.txt \
    && uv pip install --system -r requirements.txt

# Пользователь без прав; /data — том Fly.
RUN useradd --system --uid 10001 --create-home --home-dir /home/app app \
    && mkdir -p /data && chown app:app /data

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY mcp_stdio.py ./

USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"]

# Один процесс намеренно: замок синка, бот и фоновые задачи живут в этом процессе.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
