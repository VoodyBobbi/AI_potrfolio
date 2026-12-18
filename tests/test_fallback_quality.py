"""
Регрессионные тесты качества резервного режима (без LLM).

Покрывают:
  * общие вопросы против специализированных (не предлагать выбор там, где
    ответ очевиден);
  * ложные совпадения по одному слову (цена/предмет вопроса вне базы знаний);
  * осмысленную обработку продолжений диалога;
  * независимые вопросы по основным направлениям базы знаний.
"""

import pytest


def _corpus_and_telegram():
    from backend import app
    from backend.fallback import corpus_for_collection

    corpus = corpus_for_collection(app.collection)
    assert corpus is not None
    return corpus, app.IVAN_TELEGRAM


def _ask(query, history=None):
    from backend.fallback import fallback_result

    corpus, telegram = _corpus_and_telegram()
    answer, context = fallback_result(
        query, [], history=history, corpus=corpus, ivan_telegram=telegram
    )
    return answer, context, telegram


def _find_doc(corpus, prefix):
    for doc in corpus.docs:
        if doc.question.startswith(prefix):
            return doc
    raise AssertionError(f"Документ не найден: {prefix}")


def _history_for(doc):
    return [
        {"role": "user", "content": doc.question},
        {"role": "assistant", "content": doc.answer},
    ]


# ---------------------------------------------------------------------------
# Общий вопрос -> общий ответ, специализированный -> специализированный
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "query, expected",
    [
        ("Какой стек технологий использует Иван?", "FastAPI"),
        ("Иван какой стек использует", "FastAPI"),
        ("Какой у тебя стек?", "FastAPI"),
        ("Какой AI/LLM-стек используешь?", "LangChain"),
        ("Какие базы данных используешь?", "PostgreSQL"),
        ("Что такое pgvector?", "pgvector"),
    ],
)
def test_общий_и_специализированный_вопросы_получают_нужный_ответ(query, expected):
    answer, _, telegram = _ask(query)
    assert telegram not in answer
    assert not answer.startswith("Уточните")
    assert expected in answer


# ---------------------------------------------------------------------------
# Ложные совпадения: намерение + предмет вопроса
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "query",
    [
        "Цена сайта",
        "Сколько стоит сайт?",
        "Сколько стоит ремонт автомобиля?",
        "Сколько стоит ремонт квартиры?",
        "Цена на газ",
        "Почём бензин?",
        "А почём час работы?",
    ],
)
def test_вопросы_вне_базы_не_подгоняются_под_цену_разработки(query):
    answer, _, telegram = _ask(query)
    assert telegram in answer


def test_вопрос_о_цене_разработки_бота_по_прежнему_отвечается():
    answer, _, telegram = _ask("Сколько стоит разработка Telegram-бота?")
    assert telegram not in answer
    assert "50 000" in answer


# ---------------------------------------------------------------------------
# Продолжение диалога
# ---------------------------------------------------------------------------
def test_продолжения_диалога_не_повторяют_предыдущий_ответ_буквально():
    corpus, _ = _corpus_and_telegram()
    hosting = _find_doc(corpus, "Какой хостинг")
    history = _history_for(hosting)

    checks = {
        "Ты о чём?": ("Речь идёт", "VPS"),
        "Расскажи": ("Уточните", None),
        "Не понял": ("Проще говоря", "VPS"),
        "Объясни проще": ("Проще говоря", "VPS"),
        "Я не это спрашивал": ("уточним", None),
        "А конкретнее?": ("Конкретнее", "VPS"),
        "Что дальше?": ("По теме", "VPS"),
    }
    for query, (marker, fact) in checks.items():
        answer, _, _ = _ask(query, history=history)
        assert answer != hosting.answer, query
        assert marker in answer, f"{query!r}: {answer!r}"
        if fact:
            assert fact in answer, f"{query!r}: {answer!r}"


@pytest.mark.parametrize(
    "query",
    [
        "Ты о чём?",
        "Расскажи",
        "Не понял",
        "А конкретнее?",
        "Что дальше?",
        "Я не это спрашивал",
    ],
)
def test_продолжение_без_истории_просит_уточнить_или_рассказать(query):
    answer, _, _ = _ask(query)
    assert answer.strip()
    assert "Уточните" in answer or "Расскажите" in answer


# ---------------------------------------------------------------------------
# Отрицания и смена темы
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "query, expected",
    [
        ("Не делаешь сайты?", "HTML"),
        ("Ты не знаешь Kubernetes?", "Kubernetes"),
    ],
)
def test_отрицание_не_меняет_предмет_вопроса(query, expected):
    answer, _, telegram = _ask(query)
    assert telegram not in answer
    assert expected in answer


def test_смена_темы_после_предыдущего_ответа_не_держится_за_старую():
    corpus, _ = _corpus_and_telegram()
    hosting = _find_doc(corpus, "Какой хостинг")
    answer, _, telegram = _ask(
        "Сколько стоит разработка Telegram-бота?", history=_history_for(hosting)
    )
    assert telegram not in answer
    assert "50 000" in answer
    assert "VPS" not in answer


# ---------------------------------------------------------------------------
# Независимые вопросы по основным направлениям базы знаний
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "query, expected",
    [
        ("Привет! Кто ты?", "виртуальный ассистент"),
        ("Чем занимается Иван?", "backend"),
        ("Ты работаешь удалённо?", "удалённо"),
        ("Какой у тебя опыт?", "опыт"),
        ("Какие у тебя сертификаты?", "VK Education"),
        ("На каком языке пишешь?", "Python"),
        ("Какой фреймворк используешь для API?", "FastAPI"),
        ("Какие базы данных используешь?", "PostgreSQL"),
        ("Как работаешь с очередями?", "Celery"),
        ("Какие библиотеки для AI используешь?", "LangChain"),
        ("Где запускаешь модели?", "vLLM"),
        ("Пишешь ли автотесты?", "Pytest"),
        ("Умеешь ли верстать?", "HTML"),
        ("Какие DevOps-инструменты используешь?", "Docker"),
        ("Как проверяешь качество кода?", "Ruff"),
        ("Как отслеживаешь ошибки?", "Sentry"),
        ("Какие примеры работ?", "AI-routing"),
        ("Можно подключить к CRM?", "CRM"),
        ("Какой у тебя подход к разработке?", "MVP"),
        ("Работаешь по договору?", "договор"),
        ("Есть ли гарантия?", "30 дней"),
        ("Нужна ли предоплата?", "50%"),
        ("Какой хостинг посоветуешь?", "VPS"),
        ("Можно развернуть на серверах заказчика?", "заказчика"),
        ("Работаешь один?", "самостоятельный"),
        ("Что если результат не понравится?", "правки"),
        ("Как с тобой связаться?", "Telegram"),
        ("Можем созвониться?", "звонк"),
        ("Спасибо!", "рад помочь"),
        ("Пока!", "До встречи"),
    ],
)
def test_основные_направления_базы_знаний(query, expected):
    answer, _, telegram = _ask(query)
    assert telegram not in answer, f"{query!r}: {answer!r}"
    assert expected in answer, f"{query!r}: {answer!r}"
