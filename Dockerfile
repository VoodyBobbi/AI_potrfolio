# syntax=docker/dockerfile:1
#
# Образ для сайта-портфолио и FAQ-ассистента.
#
# Почему один контейнер, а не два (frontend + backend): backend уже отдаёт
# frontend/ и images/ сам (см. StaticFiles в backend/app.py), поэтому второй
# контейнер и второй домен ничего не добавляют, кроме CORS и лишней работы.
#
# Почему python:3.11-slim: в requirements.txt зафиксированы версии, проект
# рассчитан на 3.11 (см. README). slim — без компиляторов и лишних пакетов,
# итоговый образ заметно меньше и по диску, и по RAM.
#
# Многоступенчатая сборка: зависимости ставятся в wheels на первом этапе
# (там есть gcc, если какому-то пакету понадобится сборка), а в итоговый
# образ приходит только готовое окружение без инструментов сборки.

FROM python:3.11-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

# gcc нужен только на случай сборки из исходников (у части пакетов chromadb
# и его зависимостей бывают только sdist под некоторые версии Python).
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc g++ \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install -r requirements.txt \
    && /opt/venv/bin/pip check


FROM python:3.11-slim AS runtime

# PYTHONUNBUFFERED — логи uvicorn сразу уходят в docker logs, а не копятся
# в буфере процесса. PYTHONDONTWRITEBYTECODE — не создаём __pycache__ в
# контейнере. PYTHONUTF8 — в базе знаний и ответах русский текст; без UTF-8
# режима возможны сюрпризы при открытии файлов в контейнере с C-локалью.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    PATH="/opt/venv/bin:$PATH" \
    PORT=8000 \
    HISTORY_DIR=/app/state \
    FORWARDED_ALLOW_IPS="" \
    ANONYMIZED_TELEMETRY=False

# libgomp1 нужен onnxruntime (транзитивная зависимость chromadb) — без него
# импорт падает с "libgomp.so.1: cannot open shared object file".
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 curl \
    && rm -rf /var/lib/apt/lists/*

# Отдельный непривилегированный пользователь: процесс внутри контейнера не
# должен работать от root. UID фиксирован, чтобы права на смонтированный
# volume были предсказуемыми.
RUN useradd --create-home --uid 10001 appuser

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY backend ./backend
COPY frontend ./frontend
COPY data/*.txt data/tech_stack.json ./data/
COPY data/synonyms.json ./data/synonyms.json
COPY images ./images

RUN install -d -o appuser -g appuser /app/data/chroma_db /app/state

USER appuser

# Порт слушаем на всех интерфейсах внутри контейнера, чтобы Docker мог его
# опубликовать. Наружу открывайте только через обратный прокси.
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/health" || exit 1

# Блокировки диалогов и счётчики запросов действуют в одном процессе.
CMD ["sh", "-c", "exec uvicorn backend.app:app --workers 1 --host 0.0.0.0 --port \"$PORT\""]
