FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first (cached layer), from the pinned runtime lock.
COPY requirements.lock .
RUN pip install -r requirements.lock

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-deps . && rm -rf src build

COPY data ./data

RUN useradd --create-home --uid 10001 app && mkdir -p /data && chown app:app /data
USER app

ENV DATA_DIR=/app/data \
    DB_PATH=/data/app.db \
    API_BIND_HOST=0.0.0.0 \
    API_BIND_PORT=8600 \
    UI_BIND_HOST=0.0.0.0 \
    UI_BIND_PORT=8601

EXPOSE 8600 8601
CMD ["python", "-m", "workplace_assistant.api"]
