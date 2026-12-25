FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    TZ=Europe/Kyiv \
    DB_PATH=/app/data/rates.db \
    BACKUP_DIR=/app/data/backups \
    LOG_DIR=/app/data/logs \
    SOURCES_PATH=/app/sources.json

RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY sources.json ./sources.json

RUN mkdir -p /app/data/backups /app/data/logs

CMD ["python", "-m", "currency_bot"]
