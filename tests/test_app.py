"""
pytest — автотесты для того, что реально можно проверить без внешних сервисов.

Запуск (из папки Portfolio, внутри venv):
    python -m pytest tests -v

Что здесь проверяется и почему именно это:
  * сборка индекса из базы знаний даёт непустой индекс — это ловит поломку
    парсера QA-блоков, из-за которой бот начал бы отвечать «по воздуху»;
  * поиск находит тематически правильный ответ, а не что попало — базовая
    проверка качества RAG без вызова LLM;
  * фолбэк-ответ не содержит запрещённых «я не знаю» и всегда ведёт в Telegram;
  * лимит запросов действительно режет всплески и отпускает окно по времени;
  * /chat через TestClient отдаёт ответ и 429 при превышении лимита;
  * GigaChat в тестах не вызывается (сеть не нужна), поэтому тесты
    проходят и на машине без ключа.
"""

import hashlib
import sqlite3
import sys
from pathlib import Path

import pytest

# Тесты лежат в Portfolio/tests, пакет backend — в Portfolio/backend.
# Добавляем корень проекта в sys.path, чтобы `import backend.*` работал,
# когда pytest запускают прямо из Portfolio или из Portfolio/tests.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend import history_store  # noqa: E402
from backend.build_index import parse_qa_pairs  # noqa: E402
from backend.rag_index import (  # noqa: E402
    COLLECTION_NAME,
    TOKEN_RE,
    create_embedding_function,
    load_tech_stack,
)
from backend.rate_limit import SlidingWindowLimiter  # noqa: E402


# --------------------------------------------------------------------------
# Парсер базы знаний
# --------------------------------------------------------------------------
def test_parse_qa_pairs_разбирает_блоки():
    content = """
Вопрос: Какой стек?
Ответ: Python, FastAPI.
Ещё строка ответа.

БЛОК 2. ТЕСТ
-----------
Вопрос: Цены?
Ответ: Обсуждаются индивидуально.
"""
    docs = parse_qa_pairs(content, "qa_database.txt")

    assert len(docs) == 2
    assert docs[0]["question"] == "Какой стек?"
    assert "Python" in docs[0]["answer"]
    assert "Ещё строка ответа." in docs[0]["answer"]
    assert docs[1]["question"] == "Цены?"


def test_parse_qa_pairs_игнорирует_мусор_без_ответа():
    content = "Вопрос: Без ответа\n\nВопрос: С ответом\nОтвет: Есть."
    docs = parse_qa_pairs(content, "x.txt")
    assert [d["question"] for d in docs] == ["С ответом"]


# --------------------------------------------------------------------------
# База знаний и индексация
# --------------------------------------------------------------------------
def test_база_знаний_на_месте_и_не_пустая():
    """Проверка, что data/qa_database.txt существует и из него извлекаются блоки.

    Это защита от случайного «похудания» базы знаний (запрещено ТЗ): если
    кто-то заменит базу карточками готовых ответов или урежет её, число
    извлечённых блоков резко упадёт и тест это заметит.
    """
    from backend.build_index import load_txt_documents
    from backend.rag_index import DATA_DIR

    docs = load_txt_documents(DATA_DIR)
    # В data/qa_database.txt сейчас 49 блоков «Вопрос/Ответ». Порог ниже с
    # запасом, но достаточно высокий, чтобы заметить урезание базы.
    assert len(docs) >= 45, f"Подозрительно мало документов в базе: {len(docs)}"

    questions = [d["question"] for d in docs]
    # Ключевые темы, которые обязаны остаться в базе — контроль сохранности.
    assert any("стек" in q.lower() for q in questions)
    assert any("цен" in q.lower() or "стоит" in q.lower() for q in questions)


def test_tech_stack_загружается_с_keywords():
    from backend.rag_index import TECH_JSON_PATH

    docs = load_tech_stack(TECH_JSON_PATH)
    assert len(docs) >= 10

    python_doc = next(d for d in docs if d["question"].lower() == "python")
    # keywords должны попадать в индексируемый текст — это была реальная
    # ошибка, которую исправляли: поле писалось в JSON, но в поиск не шло.
    assert "Ключевые слова:" in python_doc["answer"]


def test_embedding_вектор_нормирован_и_стабилен():
    from backend.rag_index import LOCAL_EMBEDDING_DIMENSIONS

    fn = create_embedding_function()
    vector_a = fn(["стоимость разработки бота"])[0]
    vector_b = fn(["стоимость разработки бота"])[0]

    assert list(vector_a) == list(vector_b), "эмбеддинг должен быть детерминированным"
    assert len(vector_a) == LOCAL_EMBEDDING_DIMENSIONS

    norm = sum(v * v for v in vector_a) ** 0.5
    assert abs(norm - 1.0) < 1e-6


def test_поиск_возвращает_ответ_по_теме(tmp_path):
    """Собирает индекс во временной папке и проверяет, что тема находится."""
    import chromadb

    from backend.rag_index import LOCAL_EMBEDDING_VERSION, load_index, search_similar

    items = [
        ("Какой стек технологий использует Иван?", "Python, FastAPI, PostgreSQL, Redis, Celery, Docker."),
        ("Сколько стоит разработка Telegram-бота?", "Стоимость зависит от объёма задач и обсуждается индивидуально."),
        ("Работает ли Иван удалённо?", "Да, Иван работает удалённо с заказчиками из разных городов."),
    ]

    embedding_function = create_embedding_function()
    client = chromadb.PersistentClient(path=str(tmp_path))
    collection = client.get_or_create_collection(
        name=COLLECTION_NAME,
        embedding_function=embedding_function,
        metadata={"local_embedding_version": LOCAL_EMBEDDING_VERSION},
    )
    collection.add(
        ids=[str(i) for i in range(len(items))],
        documents=[f"{q}\n{a}" for q, a in items],
        metadatas=[{"question": q, "answer": a, "source": "test"} for q, a in items],
    )

    loaded = load_index(str(tmp_path), COLLECTION_NAME, embedding_function)
    found = search_similar(loaded, "какой стек технологий", k=1)

    assert found
    assert "стек" in found[0]["question"].lower()


# --------------------------------------------------------------------------
# Фолбэк-ответ
# --------------------------------------------------------------------------
def test_фолбэк_ведёт_в_telegram_и_не_говорит_я_не_знаю():
    # Импортируем приложение только здесь: на импорте оно читает .env и
    # открывает/собирает индекс, что тестам вроде парсера не нужно.
    from backend.app import IVAN_TELEGRAM, build_fallback_answer

    no_items = build_fallback_answer("Есть ли у вас опыт с Kubernetes?", [])
    assert IVAN_TELEGRAM in no_items
    assert "не знаю" not in no_items.lower()

    items = [
        {"question": "Какой стек?", "answer": "Python."},
        {"question": "Сколько стоит бот?", "answer": "Стоимость обсуждается."},
    ]
    answer = build_fallback_answer("сколько стоит бот", items)
    assert answer == "Стоимость обсуждается."


def test_токенизатор_работает_с_кириллицей():
    tokens = TOKEN_RE.findall("Стоимость разработки 24/7 бота".lower())
    assert "стоимость" in tokens
    assert "24" in tokens and "7" in tokens


# --------------------------------------------------------------------------
# Ограничитель частоты
# --------------------------------------------------------------------------
def test_лимит_пропускает_ровно_limit_запросов():
    limiter = SlidingWindowLimiter(limit=3, window_seconds=60)
    assert [limiter.allow("1.1.1.1") for _ in range(3)] == [True, True, True]
    assert limiter.allow("1.1.1.1") is False


def test_лимит_считает_каждый_ключ_отдельно():
    limiter = SlidingWindowLimiter(limit=1, window_seconds=60)
    assert limiter.allow("a") is True
    assert limiter.allow("a") is False
    assert limiter.allow("b") is True


def test_лимит_отпускает_окно_по_времени(monkeypatch):
    import backend.rate_limit as rate_limit_module

    class _FakeTime:
        """Часы, которыми управляет тест. Подменяем модуль целиком, а не
        глобальный time.monotonic — иначе на время теста «стопорится» время
        во всём процессе, включая pytest и logging."""

        value = 1000.0

        @classmethod
        def monotonic(cls) -> float:
            return cls.value

    monkeypatch.setattr(rate_limit_module, "time", _FakeTime)

    limiter = SlidingWindowLimiter(limit=1, window_seconds=60)
    assert limiter.allow("ip") is True
    assert limiter.allow("ip") is False

    _FakeTime.value += 61  # окно истекло
    assert limiter.allow("ip") is True


def test_лимит_не_пухнет_бесконечно():
    limiter = SlidingWindowLimiter(limit=1, window_seconds=0.001, max_keys=10)
    for i in range(500):
        limiter.allow(f"ip-{i}")
    assert len(limiter._hits) <= 10


# --------------------------------------------------------------------------
# /chat и /health через TestClient
# --------------------------------------------------------------------------
@pytest.fixture()
def client(tmp_path, monkeypatch):
    """TestClient с изолированной SQLite-базой и отключённым GigaChat."""
    monkeypatch.setattr(history_store, "DB_PATH", str(tmp_path / "sessions.db"))
    monkeypatch.setattr(history_store, "_connection", None)
    monkeypatch.setattr(history_store, "_last_cleanup", 0.0)

    import backend.app as app_module

    monkeypatch.setattr(app_module, "giga", None)
    monkeypatch.setattr(app_module, "_rate_limiter", SlidingWindowLimiter(limit=5, window_seconds=60))

    from fastapi.testclient import TestClient

    with TestClient(app_module.app) as test_client:
        yield test_client

    if history_store._connection is not None:
        history_store._connection.close()
        history_store._connection = None


def test_health_отдаёт_состояние_индекса(client):
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["indexed_documents"] > 0
    assert payload["llm_configured"] is False


def test_chat_отвечает_без_llm_по_базе(client):
    response = client.post("/chat", json={"message": "Какой стек технологий используется?"})
    assert response.status_code == 200

    payload = response.json()
    assert payload["answer"].strip()
    assert payload["session_id"]
    assert isinstance(payload["context"], list)


def test_chat_помнит_сессию_в_sqlite(client):
    first = client.post("/chat", json={"message": "Привет, кто ты?"}).json()
    session_id = first["session_id"]

    second = client.post("/chat", json={"message": "А что по ценам?", "session_id": session_id}).json()
    assert second["session_id"] == session_id

    rows = sqlite3.connect(history_store.DB_PATH).execute(
        "SELECT history_json FROM sessions WHERE session_id = ?", (session_id,)
    ).fetchall()
    assert len(rows) == 1
    assert "Привет" in rows[0][0]


def test_chat_отклоняет_пустой_запрос(client):
    # "" не проходит min_length=1 (422), а строка из пробелов — проходит
    # валидацию и отсекается уже в обработчике (400).
    assert client.post("/chat", json={"message": ""}).status_code == 422
    assert client.post("/chat", json={"message": "   "}).status_code == 400


def test_chat_отклоняет_слишком_длинный_session_id(client):
    response = client.post("/chat", json={"message": "Привет", "session_id": "x" * 200})
    assert response.status_code == 422


def test_chat_ограничивает_частоту(client):
    for _ in range(5):
        assert client.post("/chat", json={"message": "Привет"}).status_code == 200

    response = client.post("/chat", json={"message": "Привет"})
    assert response.status_code == 429
    assert "Подождите" in response.json()["detail"]


def test_top_k_ограничен_разумными_пределами(client):
    assert client.post("/chat", json={"message": "Привет", "top_k": 0}).status_code == 422
    assert client.post("/chat", json={"message": "Привет", "top_k": 999}).status_code == 422


def test_генеративный_контур_работает_на_тестовом_провайдере(client, monkeypatch):
    """Проверяет путь «ответ пришёл от LLM», не обращаясь к GigaChat.

    Реальный API здесь не вызывается намеренно: у проекта может не быть ключа,
    да и тесты не должны зависеть от сети и тарифов. Вместо этого подменяем
    клиент тестовым провайдером, который возвращает заранее известный ответ,
    и проверяем всё, что от нас зависит:
      * запрос действительно собран и отправлен (системный промпт на месте);
      * ответ модели уходит посетителю как есть;
      * в историю пишется чистый вопрос без FAQ-контекста;
      * при падении провайдера включается фолбэк, а не 500.
    """
    import backend.app as app_module

    class _Message:
        content = "Ответ от тестового провайдера."

    class _Choice:
        message = _Message()

    class _Completion:
        choices = [_Choice()]

    class _FakeGiga:
        def __init__(self):
            self.payloads = []

        def chat(self, payload):
            self.payloads.append(payload)
            return _Completion()

    fake = _FakeGiga()
    monkeypatch.setattr(app_module, "giga", fake)

    response = client.post("/chat", json={"message": "Какой у тебя стек?"})
    assert response.status_code == 200
    assert response.json()["answer"] == "Ответ от тестового провайдера."

    assert len(fake.payloads) == 1
    payload = fake.payloads[0]
    assert payload.temperature == 0.2 and payload.max_tokens == 500
    assert hashlib.sha256(payload.messages[0].content.encode()).hexdigest() == (
        "6f9901dc525be6ee3102a77d30ce2aace42b0efcb1ed113dec00302789ed26ce"
    )
    assert len(response.json()["context"]) == 3
    roles = [m.role for m in payload.messages]
    assert roles[0] == "system"
    assert "Иван" in payload.messages[0].content
    # Последнее сообщение содержит вопрос и свежий RAG-контекст.
    assert "Какой у тебя стек?" in payload.messages[-1].content

    # В историю сессии попал чистый вопрос, без служебного «Контекст FAQ».
    session_id = response.json()["session_id"]
    stored = sqlite3.connect(history_store.DB_PATH).execute(
        "SELECT history_json FROM sessions WHERE session_id = ?", (session_id,)
    ).fetchone()[0]
    assert "Какой у тебя стек?" in stored
    assert "Контекст FAQ" not in stored


def test_генеративный_контур_падает_в_фолбэк_при_ошибке_провайдера(client, monkeypatch):
    import backend.app as app_module

    class _BrokenGiga:
        def chat(self, payload):
            raise RuntimeError("провайдер недоступен")

    monkeypatch.setattr(app_module, "giga", _BrokenGiga())

    response = client.post("/chat", json={"message": "Привет, кто ты?"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["answer"] in {item["answer"] for item in payload["context"]}


def test_chat_таймаут_провайдера_даёт_фолбэк(client, monkeypatch):
    import backend.app as app_module

    class _SlowGiga:
        def chat(self, payload):
            raise TimeoutError("провайдер не ответил вовремя")

    monkeypatch.setattr(app_module, "giga", _SlowGiga())

    response = client.post("/chat", json={"message": "Какой стек технологий используется?"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["answer"] in {item["answer"] for item in payload["context"]}


def test_chat_неизвестный_вопрос_ведёт_в_telegram(client, monkeypatch):
    import backend.app as app_module

    monkeypatch.setattr(app_module, "search_similar", lambda *args, **kwargs: [])

    response = client.post("/chat", json={"message": "Расскажите про квантовую физику"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["context"] == []
    assert app_module.IVAN_TELEGRAM in payload["answer"]
    assert "не знаю" not in payload["answer"].lower()


def test_chat_игнорирует_поддельный_x_forwarded_for(client, monkeypatch):
    import backend.app as app_module

    keys = []
    monkeypatch.setattr(app_module._rate_limiter, "allow", lambda key: keys.append(key) or True)

    response = client.post(
        "/chat",
        headers={"X-Forwarded-For": "203.0.113.7"},
        json={"message": "Привет"},
    )
    assert response.status_code == 200
    # Без доверенного прокси uvicorn не подменяет адрес клиента заголовком.
    assert len(keys) == 1
    assert keys[0] != "203.0.113.7"


# --------------------------------------------------------------------------
# Статика отдаётся тем же процессом
# --------------------------------------------------------------------------
def test_главная_страница_отдаётся(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Портфолио" in response.text or "<!DOCTYPE html>" in response.text


def test_картинки_отдаются(client):
    response = client.get("/images/momentum-1.png")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/")


def test_original_knowledge_and_local_fallback(client):
    from backend import app, build_index, rag_index

    questions = build_index.load_txt_documents(rag_index.DATA_DIR)
    technologies = load_tech_stack(rag_index.TECH_JSON_PATH)
    assert (len(questions), len(technologies)) == (49, 32)
    assert isinstance(app.embedding_function, rag_index.LocalEmbeddingFunction)
    assert len(app.embedding_function(["Python"])[0]) == 1536
    expected = {(d["source"], d["question"], d["answer"]) for d in questions + technologies}
    indexed = app.collection.get(include=["metadatas"])["metadatas"]
    assert len(indexed) == 81
    assert {(d["source"], d["question"], d["answer"]) for d in indexed} == expected
    assert client.get("/health").json()["llm_configured"] is False
    question = questions[0]
    result = client.post("/chat", json={"message": question["question"]}).json()
    assert result["answer"] == question["answer"]
    assert history_store.load_history(result["session_id"])[-1]["content"] == result["answer"]


def test_index_startup_build_reuse_and_version_change(tmp_path, monkeypatch):
    from backend import app, build_index

    directory = tmp_path / "chroma"
    monkeypatch.setattr(app, "CHROMA_DIR", str(directory))
    monkeypatch.setattr(build_index, "CHROMA_DIR", str(directory))
    calls = []
    build = build_index.main

    def counted_build():
        calls.append(True)
        build()

    monkeypatch.setattr(build_index, "main", counted_build)
    assert not directory.exists()
    assert app._load_or_build_index().count() == 81
    reopened = app._load_or_build_index()
    assert reopened.count() == 81 and len(calls) == 1
    reopened.modify(metadata={"local_embedding_version": "old-test-version"})
    rebuilt = app._load_or_build_index()
    assert len(calls) == 2 and rebuilt.count() == 81
    assert rebuilt.metadata["local_embedding_version"] == build_index.LOCAL_EMBEDDING_VERSION


def test_index_unavailable_at_runtime(client, monkeypatch):
    from backend import app

    class Unavailable:
        def count(self):
            raise RuntimeError("index unavailable")

        def query(self, **kwargs):
            raise RuntimeError("index unavailable")

    monkeypatch.setattr(app, "collection", Unavailable())
    assert client.get("/health").status_code == 503
    result = client.post("/chat", json={"message": "Python"}).json()
    assert result["context"] == [] and app.IVAN_TELEGRAM in result["answer"]
