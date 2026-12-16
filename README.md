# Портфолио + FAQ-ассистент

Сайт-портфолио с чат-виджетом. Чат отвечает на вопросы про Ивана: стек, проекты, процесс работы, цены, сроки. Ответы ищутся в локальной базе (`data/`), GigaChat только красиво их формулирует.

## Структура

- `frontend/` — сайт (HTML/CSS/JS).
- `backend/` — API на FastAPI.
- `data/qa_database.txt`, `data/tech_stack.json` — база знаний, редактируете сами.
- `data/chroma_db/`, `data/sessions.db` — создаются автоматически при запуске. В Git не нужны.
- `deploy/` — пример конфигурации Nginx для выкладки на сервер.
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

Тесты не ходят в сеть и не требуют ключа GigaChat: генеративный контур в них не вызывается, проверяются база знаний, поиск, фолбэк-ответы, лимит запросов, `/chat`, `/health` и отдача статики.

---

# Размещение в интернете

## Что выбрать и почему

Приложение — **один процесс uvicorn**: он отдаёт и сайт, и API, и картинки. Значит, самый простой и дешёвый вариант — **один маленький VPS с Docker**, один домен, HTTPS через Nginx + Let's Encrypt.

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

**2. Установить Docker** (по официальной инструкции):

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

**5. Запустить контейнер:**

```bash
docker compose up -d --build
docker compose ps
curl -s http://127.0.0.1:8000/health
```

`/health` должен вернуть `{"status":"ok","indexed_documents":<число больше 0>,...}`.

**6. Настроить Nginx и HTTPS:**

```bash
apt install -y nginx certbot python3-certbot-nginx
cp deploy/nginx.conf.example /etc/nginx/sites-available/portfolio
# заменить portfolio.example.com на свой домен:
sed -i 's/portfolio\.example\.com/ВАШ_ДОМЕН/g' /etc/nginx/sites-available/portfolio
ln -s /etc/nginx/sites-available/portfolio /etc/nginx/sites-enabled/portfolio
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx
certbot --nginx -d ВАШ_ДОМЕН
```

**7. Проверить:** открыть `https://ВАШ_ДОМЕН` — должна открыться визитка, виджет чата должен отвечать.

**8. (Рекомендуется) автообновление сертификата** — certbot ставит таймер сам, проверить: `systemctl list-timers | grep certbot`.

**9. (Рекомендуется) автозапуск и бэкап.** Контейнер уже с `restart: unless-stopped`, Docker поднимается при загрузке. База знаний, индекс и история диалогов лежат в `./data` — достаточно периодически копировать эту папку:

```bash
tar czf /root/portfolio-data-$(date +%F).tar.gz -C /srv/portfolio data
```

## Обновление сайта после правок

```bash
cd /srv/portfolio
git pull        # или заменить файлы вручную
docker compose up -d --build
```

Индекс пересобирается автоматически, если изменился `data/qa_database.txt` или версия алгоритма эмбеддингов. Если база знаний не менялась, пересборки не будет.

## Если хостинг даёт готовый домен и HTTPS (PaaS)

Docker-образ из `Dockerfile` подходит и для PaaS: достаточно указать порт `8000` и подключить постоянный диск к `/app/data`. Тогда Nginx и certbot не нужны — HTTPS и домен даёт платформа. Но проверьте две вещи: **есть ли постоянный диск на выбранном тарифе** (без него история и индекс теряются при каждом рестарте) и **не усыпляется ли сервис** после простоя (тогда первый запрос после паузы будет долгим).
