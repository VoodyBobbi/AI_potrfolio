# Портфолио + FAQ-ассистент

Сайт-портфолио с чат-виджетом. Чат отвечает на вопросы про Ивана: стек, проекты, процесс работы, цены, сроки. Ответы ищутся в локальной базе (`data/`), GigaChat только красиво их формулирует.

## Структура

- `frontend/` — сайт (HTML/CSS/JS).
- `backend/` — API на FastAPI.
- `data/qa_database.txt`, `data/tech_stack.json` — база знаний, редактируете сами.
- `data/synonyms.json` — редактируемый словарь синонимов и разговорных формулировок для резервного (без GigaChat) режима ответов. Позволяет добавлять новые разговорные варианты вопросов без правки базы знаний и кода.
- `data/chroma_db/`, `data/sessions.db` — создаются автоматически при локальном запуске. В Git не нужны. В Docker индекс и история лежат в именованных томах `chroma` и `history` (см. раздел про Docker).
- `deploy/` — конфигурация HTTPS: `Caddyfile` + `compose.https.yml` (Caddy, автоматический сертификат), а также пример `nginx.conf.example` для схемы с хостовым Nginx.
- `tests/` — автотесты (pytest).

## Запуск локально (Windows, Python 3.11)

1. `py -3.11 -m venv venv`
2. `venv\Scripts\activate`
3. `$env:PYTHONUTF8 = "1"` — нужно, если в пути к проекту есть русские буквы.
4. `pip install -r requirements.txt`
5. Создать `.env` в корне проекта (образец — `env.example`):
   ```env
   GIGACHAT_CREDENTIALS=ваш_ключ
   ```
   Без ключа бот тоже работает — просто отвечает готовыми фразами из базы, без GigaChat.
6. Запустить всё (сайт + API, индекс базы соберётся сам при первом запуске): `uvicorn backend.app:app --reload --host 127.0.0.1 --port 8000`

Сайт: http://127.0.0.1:8000
Проверка backend: http://127.0.0.1:8000/health

## Обновить базу знаний

1. Отредактировать `data/qa_database.txt` или `data/tech_stack.json`.
2. `python -m backend.build_index`
3. Перезапустить backend.

## Как это работает

Вопрос на сайте → backend ищет похожее в базе → если есть ключ GigaChat, формулирует ответ через него → если ключа нет или GigaChat недоступен, отвечает готовым ответом из базы.

## Доп. настройки в .env (не обязательны)

| Переменная | Зачем | Если не задано |
|---|---|---|
| `GIGACHAT_MODEL` | какую модель GigaChat использовать | `GigaChat-2` — самая дешёвая и быстрая |
| `ALLOWED_ORIGINS` | с каких доменов разрешены запросы к backend | только localhost |
| `SYSTEM_PROMPT` | полностью своя инструкция для ассистента | встроенная в код |
| `RATE_LIMIT_REQUESTS` | сколько запросов к `/chat` разрешено с одного IP | `20` |
| `RATE_LIMIT_WINDOW_SECONDS` | за какой период считается лимит | `60` |

## Тесты

```bash
pip install -r requirements-dev.txt
python -m pytest tests -v
```

Тесты не ходят в сеть и не требуют ключа GigaChat: генеративный контур в них подменяется тестовым провайдером, проверяются база знаний, поиск, фолбэк-ответы, лимит запросов, изоляция и параллельные сообщения сессий, определение IP за прокси, `/chat`, `/health` и отдача статики.

## Запуск в Docker (локально)

Требуется Docker с плагином Compose. Файл `.env` необязателен — без ключа GigaChat бот отвечает по базе знаний.

```bash
docker compose up -d --build
docker compose ps
curl http://127.0.0.1:8000/health
# {"status":"ok","indexed_documents":81,"llm_configured":false,"model":null}
```

- Сайт: http://127.0.0.1:8000 (порт опубликован только на `127.0.0.1`).
- При первом старте индекс ChromaDB собирается автоматически из `data/qa_database.txt` и `data/tech_stack.json`.
- Данные, изменяющиеся во время работы, лежат в именованных томах:
  - `chroma` → `/app/data/chroma_db` (индекс ChromaDB);
  - `history` → `/app/state` (SQLite `sessions.db`, переменная `HISTORY_DIR=/app/state`).
  Пересоздание контейнера (`docker compose down` без `-v`, `up -d --build`) и обновление образа данные не удаляет. Удаляет их только `docker compose down -v`.
- В контейнере процесс идёт от непривилегированного пользователя `appuser` (uid 10001), каталоги `/app/data/chroma_db` и `/app/state` принадлежат ему. Примонтируйте свои каталоги только с такими же правами.
- Код и база знаний (`data/*.txt`, `data/tech_stack.json`) вшиты в образ; ключи и секреты — только через `.env`/переменные окружения, не в образе.
- Остановить: `docker compose down` (данные в томах сохранятся).

### Резервное копирование и восстановление

```bash
# Бэкап обоих томов в архив
docker run --rm -v portfolio_chroma:/chroma:ro -v portfolio_history:/history:ro \
  -v "$PWD:/backup" alpine tar czf /backup/portfolio-backup-$(date +%F).tar.gz -C / chroma history

# Восстановление (контейнер остановлен, тома существуют)
docker compose stop app
docker run --rm -v portfolio_chroma:/chroma -v portfolio_history:/history \
  -v "$PWD:/backup" alpine sh -c "rm -rf /chroma/* /history/* && tar xzf /backup/portfolio-backup-ДАТА.tar.gz -C / && chown -R 10001:10001 /chroma /history"
docker compose start app
```

Имена томов — `<имя_проекта>_chroma` и `<имя_проекта>_history`; имя проекта по умолчанию — имя папки в нижнем регистре (для папки `AI_potrfolio` это `ai_potrfolio_chroma` и `ai_potrfolio_history`; точные имена покажет `docker volume ls`). Подставьте их в команды выше. После восстановления проверьте `/health`.

---

# Размещение в интернете

## Что выбрать и почему

Приложение — **один процесс uvicorn**: он отдаёт и сайт, и API, и картинки. Значит, самый простой и дешёвый вариант — **один маленький VPS с Docker**, один домен, HTTPS автоматически через **Caddy + Let's Encrypt** (готово в `deploy/compose.https.yml` и `deploy/Caddyfile`).

Почему не «frontend на Netlify + backend отдельно»:

- frontend здесь статический, но его отдаёт тот же backend; выносить его на Netlify — значит получить два домена, два деплоя и CORS на публичном `/chat`, то есть больше точек отказа ради нулевой выгоды;
- backend всё равно нужен на сервере с постоянным диском (индекс ChromaDB + SQLite), значит от сервера никуда не уйти;
- бесплатные PaaS-тарифы (Render, Railway, Koyeb и подобные) либо усыпляют сервис после простоя, либо не дают постоянный диск, либо не дают Docker одновременно.

**Рекомендация:**

| Вариант | Стоимость | Комментарий |
|---|---|---|
| **Oracle Cloud Always Free** (ARM Ampere, 1–4 OCPU, до 24 ГБ RAM) | 0 ₽/мес | Реально бесплатный навсегда тариф, есть Docker и постоянный диск. Минус — регистрация иногда требует карту для верификации и свободные ARM-ёмкости в регионе бывают не всегда. |
| **Hetzner CX22** (2 vCPU, 4 ГБ RAM, 40 ГБ SSD) | ~€3.79/мес | Самый дешёвый из «просто работает» европейских VPS, есть снапшоты и бэкапы. |
| **Timeweb Cloud / Beget** (1 vCPU, 1–2 ГБ RAM) | ~200–400 ₽/мес | Российский хостинг: удобнее, если аудитория и GigaChat в РФ; проще с оплатой и документами. |

Для этого приложения достаточно **1 vCPU и 1–2 ГБ RAM**: основной потребитель —
chromadb с индексом на несколько сотен коротких документов и uvicorn с одним
процессом. Точные замеры делаются на сервере после запуска:

```bash
docker stats --no-stream
```

Платные ресурсы мной не создавались.

## Пошагово: один сервер + Docker + HTTPS

Шаги одинаковы для любого VPS (Ubuntu 22.04/24.04).

**1. Подготовить сервер.** Создать VPS, добавить SSH-ключ, зайти:

```bash
ssh root@ВАШ_IP
```

**2. Установить Docker** (по официальной инструкции; скрипт ставит актуальный Docker Compose, нужен Compose 2.24+ — для `!reset` и `env_file.required` в `deploy/compose.https.yml`):

```bash
curl -fsSL https://get.docker.com | sh
systemctl enable --now docker
```

**3. Скопировать проект на сервер.** Например, из Git или архивом:

```bash
mkdir -p /srv/portfolio && cd /srv/portfolio
# git clone ВАШ_РЕПОЗИТОРИЙ .   либо   scp -r Portfolio/* root@ВАШ_IP:/srv/portfolio/
```

**4. Создать `.env`** на сервере (ключ GigaChat и домен):

```bash
cp env.example .env
nano .env
```

Минимально нужно заполнить `GIGACHAT_CREDENTIALS`; `ALLOWED_ORIGINS` при схеме с одним доменом можно не трогать.

**5. Запустить контейнеры с HTTPS (Caddy):**

Укажите домен в `.env` (`PORTFOLIO_DOMAIN=ваш.домен`) и добавьте запись DNS A на IP сервера. DNS должен уже резолвиться, а порты 80 и 443 — быть открыты (Caddy выпустит сертификат Let's Encrypt сам).

```bash
docker compose -f docker-compose.yml -f deploy/compose.https.yml up -d --build
docker compose ps
docker compose -f docker-compose.yml -f deploy/compose.https.yml exec -T app curl -s http://127.0.0.1:8000/health
```

`/health` должен вернуть `{"status":"ok","indexed_documents":81,...}`. В HTTPS-схеме порт 8000 наружу не публикуется (только внутренняя сеть и `reverse_proxy app:8000` из Caddy).

**6. Проверить:** открыть `https://ВАШ_ДОМЕН` — должна открыться визитка, виджет чата должен отвечать. Сертификат Caddy хранит в томе `certificates` и продлевает автоматически.

**7. (Рекомендуется) автозапуск и бэкап.** Контейнеры уже с `restart: unless-stopped`, Docker поднимается при загрузке. Данные лежат в именованных томах `chroma` и `history` — бэкап и восстановление описаны выше в разделе «Запуск в Docker».

## Обновление сайта после правок

```bash
cd /srv/portfolio
git pull        # или заменить файлы вручную
docker compose -f docker-compose.yml -f deploy/compose.https.yml up -d --build
```

Индекс пересобирается автоматически, если изменился `data/qa_database.txt` или версия алгоритма эмбеддингов. Если база знаний не менялась, пересборки не будет.

## Альтернатива: хостовый Nginx вместо Caddy

Можно использовать `deploy/nginx.conf.example` (порт 80→301, 443, ACME, gzip, таймауты под GigaChat). Тогда приложение публикуется на `127.0.0.1:8000` базовым `docker compose up -d`, а Nginx стоит на хосте и терминирует HTTPS.

ВАЖНО: чтобы лимит запросов считался по реальному IP посетителя, а не по IP шлюза Docker (тогда все посетители делили бы один лимит), укажите в `.env` адрес шлюза сети compose-проекта:

```bash
docker network inspect <имя_проекта>_default --format '{{(index .IPAM.Config 0).Gateway}}'   # обычно 172.17.0.1 или 172.18.0.1
# в .env:  FORWARDED_ALLOW_IPS=172.17.0.1
docker compose up -d
```

Uvicorn примет `X-Forwarded-For` только от этого адреса; подделанный клиентом заголовок игнорируется. При Caddy-схеме это прописано в `deploy/compose.https.yml` (`FORWARDED_ALLOW_IPS: "172.30.174.2"`).

## Если хостинг даёт готовый домен и HTTPS (PaaS)

Docker-образ из `Dockerfile` подходит и для PaaS: достаточно указать порт `8000` и подключить постоянный диск к `/app/data/chroma_db` и `/app/state` (или один диск с подпапками). Тогда Caddy/Nginx не нужны — HTTPS и домен даёт платформа. Но проверьте: **есть ли постоянный диск на выбранном тарифе** (без него история и индекс теряются при каждом рестарте), **не усыпляется ли сервис** после простоя и **доверяет ли платформа заголовку `X-Forwarded-For`** (иначе лимит запросов будет общим на всех — задайте `FORWARDED_ALLOW_IPS` под адрес прокси платформы).
